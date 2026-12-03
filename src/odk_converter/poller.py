"""Poll ODK Central and hand every new submission to a callback.

Every submission still in Central counts as unprocessed.
After the callback succeeded, the submission is deleted, so the
callback should be idempotent: a crash between callback and delete processes it again.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class NewSubmission:
    project_id: int
    form_id: str
    form_title: str  # used for the template and output folders
    instance_id: str
    submitted_at: datetime | None
    form_version: str | None
    data: dict[str, Any]  # the OData row, repeats expanded


Callback = Callable[[NewSubmission], None]


class Api(Protocol):
    def list_forms(self, project_id: int) -> dict[str, str]: ...
    def pending_submissions(self, project_id: int, form_id: str) -> list[dict[str, Any]]: ...
    def delete_submission(self, project_id: int, form_id: str, instance_id: str) -> None: ...
    def mark_failed(
        self, project_id: int, form_id: str, instance_id: str, reason: str
    ) -> None: ...


def utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class Poller:
    def __init__(
        self,
        api: Api,
        project_id: int,
        callback: Callback,
        *,
        poll_interval: timedelta = timedelta(seconds=60),
        max_attempts: int = 5,
        attachment_wait: timedelta = timedelta(hours=24),
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.api = api
        self.project_id = project_id
        self.callback = callback
        self.poll_interval = poll_interval
        self.max_attempts = max_attempts
        self.attachment_wait = attachment_wait
        self.clock = clock
        # (form_id, instance_id) -> (failed attempts, last error); in memory only
        self._failures: dict[tuple[str, str], tuple[int, str]] = {}

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.poll_once()
            stop.wait(self.poll_interval.total_seconds())

    def poll_once(self) -> None:
        try:
            forms = self.api.list_forms(self.project_id)
        except Exception:
            log.exception("could not list the forms of project %s", self.project_id)
            return
        for form_id, title in forms.items():
            try:
                rows = self.api.pending_submissions(self.project_id, form_id)
            except Exception:
                log.exception("could not fetch submissions of form %r", form_id)
                continue
            for row in rows:
                self._handle(form_id, title, row)
            self._forget_missing(form_id, {row.get("__id") for row in rows})

    def _handle(self, form_id: str, title: str, row: dict[str, Any]) -> None:
        system = row.get("__system") or {}
        sub = NewSubmission(
            project_id=self.project_id,
            form_id=form_id,
            form_title=title,
            instance_id=row["__id"],
            submitted_at=_parse_time(system.get("submissionDate")),
            form_version=system.get("formVersion"),
            data=row,
        )
        key = (form_id, sub.instance_id)
        attempts, last_error = self._failures.get(key, (0, ""))
        if attempts >= self.max_attempts:  # marking it as failed did not work last time
            self._give_up(sub, last_error)
            return
        if not self._attachments_ready(sub, system):
            return

        try:
            self.callback(sub)
        except Exception as e:
            attempts += 1
            last_error = f"{type(e).__name__}: {e}"
            self._failures[key] = (attempts, last_error)
            log.exception(
                "processing %s/%s failed (attempt %d of %d)",
                form_id, sub.instance_id, attempts, self.max_attempts,
            )
            if attempts >= self.max_attempts:
                self._give_up(sub, last_error)
            return

        self._failures.pop(key, None)
        try:
            self.api.delete_submission(self.project_id, form_id, sub.instance_id)
        except Exception:
            log.exception(
                "processed %s/%s but could not delete it; it will be processed again",
                form_id, sub.instance_id,
            )
        else:
            log.info("processed and deleted %s/%s", form_id, sub.instance_id)

    def _attachments_ready(self, sub: NewSubmission, system: dict[str, Any]) -> bool:
        present = system.get("attachmentsPresent") or 0
        expected = system.get("attachmentsExpected") or 0
        if present >= expected:
            return True
        age = self.clock() - sub.submitted_at if sub.submitted_at else None
        if age is not None and age >= self.attachment_wait:
            log.warning(
                "%s/%s still has only %d of %d attachments after %s, processing it anyway",
                sub.form_id, sub.instance_id, present, expected, age,
            )
            return True
        log.debug(
            "%s/%s waits for attachments (%d of %d)",
            sub.form_id, sub.instance_id, present, expected,
        )
        return False

    def _give_up(self, sub: NewSubmission, error: str) -> None:
        reason = (
            f"odk-converter gave up after {self.max_attempts} failed attempts. "
            f"Last error: {error}"
        )[:2000]
        try:
            self.api.mark_failed(self.project_id, sub.form_id, sub.instance_id, reason)
        except Exception:
            log.exception("could not mark %s/%s as failed", sub.form_id, sub.instance_id)
            return
        self._failures.pop((sub.form_id, sub.instance_id), None)
        log.error("gave up on %s/%s, marked 'hasIssues' in Central", sub.form_id, sub.instance_id)

    def _forget_missing(self, form_id: str, seen: set[Any]) -> None:
        """Drop failure counters of submissions that are gone (e.g. deleted by hand)."""
        for key in [k for k in self._failures if k[0] == form_id and k[1] not in seen]:
            del self._failures[key]
