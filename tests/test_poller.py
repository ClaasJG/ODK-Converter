from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from odk_converter.poller import Callback, NewSubmission, Poller

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

Row = dict[str, Any]  # an OData submission row (JSON)


def row(iid: str, minutes_ago: int = 5, present: int = 0, expected: int = 0) -> Row:
    return {
        "__id": iid,
        "name": f"value of {iid}",
        "__system": {
            "submissionDate": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            "formVersion": "2026120301",
            "attachmentsPresent": present,
            "attachmentsExpected": expected,
        },
    }


def fixed_now() -> datetime:
    return NOW


class FakeApi:
    def __init__(self, forms: dict[str, list[Row]]) -> None:
        self.forms = forms  # form_id -> rows (oldest first, as Central returns them)
        self.deleted: list[tuple[str, str]] = []
        self.failed: list[tuple[str, str, str]] = []
        self.broken_forms: set[str] = set()
        self.list_forms_error: Exception | None = None
        self.mark_failed_errors = 0  # how many mark_failed calls fail before one works

    def list_forms(self, project_id: int) -> dict[str, str]:
        if self.list_forms_error is not None:
            raise self.list_forms_error
        return {form_id: f"Title of {form_id}" for form_id in self.forms}

    def pending_submissions(self, project_id: int, form_id: str) -> list[Row]:
        if form_id in self.broken_forms:
            raise RuntimeError("Central unreachable")
        gone = {i for f, i in self.deleted if f == form_id} | {
            i for f, i, _ in self.failed if f == form_id
        }
        return [r for r in self.forms[form_id] if r["__id"] not in gone]

    def delete_submission(self, project_id: int, form_id: str, instance_id: str) -> None:
        self.deleted.append((form_id, instance_id))

    def mark_failed(self, project_id: int, form_id: str, instance_id: str, reason: str) -> None:
        if self.mark_failed_errors > 0:
            self.mark_failed_errors -= 1
            raise RuntimeError("Central down")
        self.failed.append((form_id, instance_id, reason))


def make(
    api: FakeApi,
    callback: Callback,
    *,
    max_attempts: int = 5,
    attachment_wait: timedelta = timedelta(hours=24),
) -> Poller:
    return Poller(
        api, 7, callback,
        max_attempts=max_attempts, attachment_wait=attachment_wait, clock=fixed_now,
    )


def test_processes_oldest_first_and_deletes() -> None:
    api = FakeApi({"f": [row("a", 30), row("b", 20)], "g": [row("c", 10)]})
    seen: list[NewSubmission] = []
    make(api, seen.append).poll_once()
    assert [(s.form_id, s.instance_id) for s in seen] == [("f", "a"), ("f", "b"), ("g", "c")]
    assert api.deleted == [("f", "a"), ("f", "b"), ("g", "c")]
    s = seen[0]
    assert s.project_id == 7
    assert s.form_version == "2026120301"
    assert s.submitted_at == NOW - timedelta(minutes=30)
    assert s.data["name"] == "value of a"


def test_nothing_twice_after_deletion() -> None:
    api = FakeApi({"f": [row("a")]})
    seen: list[NewSubmission] = []
    poller = make(api, seen.append)
    poller.poll_once()
    poller.poll_once()
    assert len(seen) == 1


def test_failure_is_retried_then_marked() -> None:
    api = FakeApi({"f": [row("bad"), row("good")]})
    calls: list[str] = []

    def callback(sub: NewSubmission) -> None:
        calls.append(sub.instance_id)
        if sub.instance_id == "bad":
            raise ValueError("template missing")

    poller = make(api, callback, max_attempts=3)
    for _ in range(3):
        poller.poll_once()
    assert calls.count("bad") == 3
    assert calls.count("good") == 1  # not blocked by the failing one
    assert ("f", "bad") not in api.deleted
    assert len(api.failed) == 1
    form_id, iid, reason = api.failed[0]
    assert (form_id, iid) == ("f", "bad")
    assert "ValueError: template missing" in reason
    poller.poll_once()  # marked 'hasIssues' -> no longer pending
    assert calls.count("bad") == 3


def test_marking_failed_is_retried_without_calling_callback_again() -> None:
    api = FakeApi({"f": [row("bad")]})
    api.mark_failed_errors = 1
    calls: list[str] = []

    def callback(sub: NewSubmission) -> None:
        calls.append(sub.instance_id)
        raise ValueError("boom")

    poller = make(api, callback, max_attempts=1)
    poller.poll_once()  # callback fails, marking fails
    poller.poll_once()  # only marking is retried
    assert calls == ["bad"]
    assert len(api.failed) == 1
    assert "ValueError: boom" in api.failed[0][2]


def test_waits_for_attachments_without_blocking_others() -> None:
    incomplete = row("photo", minutes_ago=5, present=0, expected=1)
    api = FakeApi({"f": [incomplete, row("plain", 1)]})
    seen: list[NewSubmission] = []
    poller = make(api, seen.append)
    poller.poll_once()
    assert [s.instance_id for s in seen] == ["plain"]
    incomplete["__system"]["attachmentsPresent"] = 1  # upload finished
    poller.poll_once()
    assert [s.instance_id for s in seen] == ["plain", "photo"]


def test_incomplete_attachments_handed_over_after_wait() -> None:
    api = FakeApi({"f": [row("stuck", minutes_ago=25 * 60, present=0, expected=2)]})
    seen: list[NewSubmission] = []
    make(api, seen.append, attachment_wait=timedelta(hours=24)).poll_once()
    assert [s.instance_id for s in seen] == ["stuck"]


def test_error_on_one_form_does_not_stop_others(caplog: pytest.LogCaptureFixture) -> None:
    api = FakeApi({"broken": [row("x")], "ok": [row("y")]})
    api.broken_forms.add("broken")
    seen: list[NewSubmission] = []
    make(api, seen.append).poll_once()
    assert [s.instance_id for s in seen] == ["y"]
    assert "could not fetch submissions of form 'broken'" in caplog.text


def test_error_listing_forms_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    api = FakeApi({})
    api.list_forms_error = RuntimeError("down")

    def never_called(sub: NewSubmission) -> None:
        pytest.fail(f"callback must not run, got {sub.instance_id}")

    make(api, never_called).poll_once()
    assert "could not list the forms" in caplog.text
