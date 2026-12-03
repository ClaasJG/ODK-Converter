from urllib.parse import parse_qs, urlparse

import pytest
import responses
from pyodk.errors import PyODKError
from responses import Call

from odk_converter.central import CentralApi, CentralError

URL = "https://central.test"
API = f"{URL}/v1"
PROJECTS = [
    {"id": 1, "name": "Converter test", "createdAt": "2026-12-01T00:00:00.000Z"},
    {"id": 2, "name": "Twin", "createdAt": "2026-12-01T00:00:00.000Z"},
    {"id": 3, "name": "Twin", "createdAt": "2026-12-01T00:00:00.000Z"},
]


@pytest.fixture
def api() -> CentralApi:
    return CentralApi.connect(URL, "converter@example.org", "secret")


def url_of(call: Call) -> str:
    return call.request.url or ""


def calls(method: str, path: str) -> list[Call]:
    return [
        c
        for c in responses.calls
        if c.request.method == method and url_of(c).split("?")[0] == f"{API}/{path}"
    ]


@responses.activate
def test_logs_in_once_for_many_requests(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.get(f"{API}/projects", json=PROJECTS)
    for _ in range(3):
        assert api.resolve_project("Converter test") == 1
    assert len(calls("POST", "sessions")) == 1
    assert all(c.request.headers["Authorization"] == "Bearer t1" for c in calls("GET", "projects"))


@responses.activate
def test_relogin_after_401(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.post(f"{API}/sessions", json={"token": "t2"})
    responses.get(f"{API}/projects", status=401, json={"code": 401.2})
    responses.get(f"{API}/projects", json=PROJECTS)
    assert api.resolve_project("Converter test") == 1
    assert len(calls("POST", "sessions")) == 2
    gets = calls("GET", "projects")
    assert [c.request.headers["Authorization"] for c in gets] == ["Bearer t1", "Bearer t2"]
    # the new session is reused afterwards
    assert api.resolve_project("Converter test") == 1
    assert len(calls("POST", "sessions")) == 2


@responses.activate
def test_second_401_raises_without_looping(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.post(f"{API}/sessions", json={"token": "t2"})
    responses.get(f"{API}/projects", status=401, json={"code": 401.2})
    with pytest.raises(PyODKError):
        api.resolve_project("Converter test")
    assert len(calls("POST", "sessions")) == 2
    assert len(calls("GET", "projects")) == 2


@responses.activate
def test_failing_login_raises(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", status=401, json={"code": 401.2})
    with pytest.raises(PyODKError):
        api.login()
    assert len(calls("POST", "sessions")) == 1


@responses.activate
@pytest.mark.parametrize("name", ["Missing", "Twin"])
def test_resolve_project_needs_exactly_one_match(api: CentralApi, name: str) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.get(f"{API}/projects", json=PROJECTS)
    with pytest.raises(CentralError):
        api.resolve_project(name)


@responses.activate
def test_list_forms_only_published(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    base = {"projectId": 1, "version": "1", "hash": "h", "state": "open",
            "createdAt": "2026-12-01T00:00:00.000Z", "name": None, "enketoId": None,
            "keyId": None, "updatedAt": None}
    responses.get(f"{API}/projects/1/forms", json=[
        base | {"xmlFormId": "published", "publishedAt": "2026-12-01T00:00:00.000Z"},
        base | {"xmlFormId": "titled", "publishedAt": "2026-12-01T00:00:00.000Z",
                "name": "Mein Formular"},
        base | {"xmlFormId": "draft_only", "publishedAt": None},
    ])
    assert api.list_forms(1) == {"published": "published", "titled": "Mein Formular"}


@responses.activate
def test_pending_submissions_query_and_paging(api: CentralApi) -> None:
    api.page_size = 2
    responses.post(f"{API}/sessions", json={"token": "t1"})
    path = "projects/1/forms/my%20form.svc/Submissions"
    responses.get(f"{API}/{path}", json={"value": [{"__id": "a"}, {"__id": "b"}]})
    responses.get(f"{API}/{path}", json={"value": [{"__id": "c"}]})
    rows = api.pending_submissions(1, "my form")
    assert [r["__id"] for r in rows] == ["a", "b", "c"]
    queries = [parse_qs(urlparse(url_of(c)).query) for c in calls("GET", path)]
    assert [q["$skip"] for q in queries] == [["0"], ["2"]]
    q = queries[0]
    assert q["$expand"] == ["*"]
    assert q["$filter"] == ["__system/reviewState ne 'hasIssues'"]
    assert q["$orderby"] == ["__system/submissionDate asc"]
    assert q["$top"] == ["2"]


@responses.activate
def test_delete_and_logout(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.delete(f"{API}/projects/1/forms/f/submissions/uuid%3Aabc", json={"success": True})
    responses.delete(f"{API}/sessions/current", json={"success": True})
    api.delete_submission(1, "f", "uuid:abc")
    api.logout()
    assert len(calls("DELETE", "sessions/current")) == 1
    assert "Authorization" not in api.session.headers


@responses.activate
def test_download_attachments(api: CentralApi) -> None:
    base = f"{API}/projects/1/forms/f/submissions/uuid%3Aabc/attachments"
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.get(base, json=[
        {"name": "photo 1.jpg", "exists": True},
        {"name": "never-uploaded.png", "exists": False},
    ])
    responses.get(f"{base}/photo%201.jpg", body=b"\xff\xd8jpeg")
    assert api.download_attachments(1, "f", "uuid:abc") == {"photo 1.jpg": b"\xff\xd8jpeg"}


@responses.activate
def test_failed_request_raises_central_error(api: CentralApi) -> None:
    responses.post(f"{API}/sessions", json={"token": "t1"})
    responses.get(f"{API}/projects/1/forms/gone.svc/Submissions", status=404,
                  json={"message": "Could not find the resource you were looking for."})
    with pytest.raises(CentralError, match="HTTP 404"):
        api.pending_submissions(1, "gone")
