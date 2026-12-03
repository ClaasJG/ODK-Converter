"""Connection to ODK Central: one session for the whole run, re-login on expiry."""

from __future__ import annotations

import logging
from typing import Any

from pyodk._utils.config import CentralConfig, Config
from pyodk._utils.session import Session
from pyodk.client import Client
from requests import Response

log = logging.getLogger(__name__)


class CentralError(RuntimeError):
    """Raised for configuration problems found while talking to Central."""


class ReloginSession(Session):
    """pyodk session that logs in again when Central rejects the token.

    pyodk logs in once and keeps the token in the ``Authorization`` header, but never
    renews it. Central answers an expired or revoked token with 401, so on a 401 we
    drop the header, let pyodk log in again and resend the request once.
    (Requests with a streamed body cannot be resent; we don't send any.)
    """

    # *args/**kwargs pass straight through to requests, which accepts many types.
    def request(
        self, method: str, url: str, *args: Any, **kwargs: Any  # noqa: ANN401
    ) -> Response:
        response = super().request(method, url, *args, **kwargs)
        if response.status_code == 401 and not url.lstrip("/").startswith("sessions"):
            log.info("ODK Central session expired or was revoked, logging in again")
            self.headers.pop("Authorization", None)
            self.auth.login()
            response = super().request(method, url, *args, **kwargs)
        return response


class CentralApi:
    """The few Central operations the converter needs, on top of pyodk."""

    page_size = 250

    def __init__(self, client: Client) -> None:
        self.client = client
        self.session: Session = client.session

    @classmethod
    def connect(cls, url: str, user: str, password: str) -> CentralApi:
        """Set up the client; the login itself happens on the first request."""
        session = ReloginSession(
            base_url=url,
            api_version="v1",
            username=user,
            password=password,
            cache_path=None,  # keep the token in memory only
        )
        config = Config(central=CentralConfig(base_url=url, username=user, password=password))
        return cls(Client(config=config, session=session))

    def login(self) -> None:
        """Log in now (otherwise this happens on the first request)."""
        self.session.auth.login()

    def logout(self) -> None:
        """End the session in Central. Best effort, used on shutdown."""
        if "Authorization" not in self.session.headers:
            return
        try:
            self.session.delete("sessions/current", timeout=10)
        except Exception as e:  # shutting down anyway, never fail here
            log.debug("logout failed: %s: %s", type(e).__name__, e)
        finally:
            self.session.headers.pop("Authorization", None)

    def resolve_project(self, name: str) -> int:
        matches = [p for p in self.client.projects.list() if p.name == name]
        if not matches:
            user = self.client.config.central.username
            raise CentralError(f"no project named {name!r} is visible to user {user!r}")
        if len(matches) > 1:
            ids = ", ".join(str(p.id) for p in matches)
            raise CentralError(f"several projects are named {name!r} (ids {ids})")
        return matches[0].id

    def _call(self, method: str, url: str, **kwargs: Any) -> Response:  # noqa: ANN401
        """Send a request; raise CentralError on failure (logged once, by the caller)."""
        response = self.session.request(method, url, **kwargs)
        if not response.ok:
            raise CentralError(
                f"{method} {url} failed: HTTP {response.status_code} {response.text[:300]}"
            )
        return response

    def list_forms(self, project_id: int) -> dict[str, str]:
        """xmlFormId -> title of all published forms (the id if the form has no title)."""
        forms = self.client.forms.list(project_id=project_id)
        return {f.xmlFormId: f.name or f.xmlFormId for f in forms if f.publishedAt is not None}

    def pending_submissions(self, project_id: int, form_id: str) -> list[dict[str, Any]]:
        """All submissions of a form that are not marked 'hasIssues', oldest first."""
        url = self.session.urlformat(
            "projects/{project_id}/forms/{form_id}.svc/Submissions",
            project_id=project_id,
            form_id=form_id,
        )
        rows: list[dict[str, Any]] = []
        skip = 0
        while True:
            params = {
                "$expand": "*",
                "$filter": "__system/reviewState ne 'hasIssues'",
                "$orderby": "__system/submissionDate asc",
                "$top": self.page_size,
                "$skip": skip,
            }
            response = self._call("GET", url, params=params)
            page = response.json().get("value", [])
            rows.extend(page)
            if len(page) < self.page_size:
                return rows
            skip += self.page_size

    def _submission_url(self, project_id: int, form_id: str, instance_id: str) -> str:
        return self.session.urlformat(
            "projects/{project_id}/forms/{form_id}/submissions/{instance_id}",
            project_id=project_id,
            form_id=form_id,
            instance_id=instance_id,
        )

    def download_attachments(
        self, project_id: int, form_id: str, instance_id: str
    ) -> dict[str, bytes]:
        """File name -> content of every attachment that was uploaded (held in memory)."""
        base = self._submission_url(project_id, form_id, instance_id) + "/attachments"
        files: dict[str, bytes] = {}
        for attachment in self._call("GET", base).json():
            if attachment.get("exists"):
                name = attachment["name"]
                url = base + "/" + self.session.urlquote(name)
                files[name] = self._call("GET", url).content
        return files

    def delete_submission(self, project_id: int, form_id: str, instance_id: str) -> None:
        self._call("DELETE", self._submission_url(project_id, form_id, instance_id))

    def mark_failed(self, project_id: int, form_id: str, instance_id: str, reason: str) -> None:
        """Set review state 'hasIssues' with an explanatory comment."""
        self.client.submissions.review(
            instance_id=instance_id,
            review_state="hasIssues",
            form_id=form_id,
            project_id=project_id,
            comment=reason,
        )
