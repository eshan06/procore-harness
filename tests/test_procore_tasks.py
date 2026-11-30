import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fake_world import ENV

from procore_harness.config import load_settings
from procore_harness.procore import (
    ProcoreAPIError,
    ProcoreClient,
    TaskItem,
    TaskItems,
    TaskParseError,
    TokenProvider,
)
from procore_harness.procore.tasks import close_form_files

FIXTURES = Path(__file__).parent / "fixtures" / "procore" / "tasks"
FIXTURE_ROOT = Path(__file__).parent / "fixtures"
PROJECT_ID = "7"
TOKEN = "tok-test"
BASE_PATH = "/rest/v1.0/task_items"


def fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


class Rig:
    def __init__(self, api: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        handle = api or fake_procore
        self.requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/oauth/token":
                return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 5400})
            self.requests.append(request)
            return handle(request)

        settings = load_settings(
            {
                "PROCORE_CLIENT_ID": "client-id",
                "PROCORE_CLIENT_SECRET": "client-secret",
                "PROCORE_COMPANY_ID": "42",
                "PROCORE_PROJECT_ID": PROJECT_ID,
                "PROCORE_API_BASE": "https://sandbox.procore.com",
                "PROCORE_AUTH_BASE": "https://login-sandbox.procore.com",
            }
        )
        http = httpx.Client(transport=httpx.MockTransport(handler))
        client = ProcoreClient(settings, http, TokenProvider(settings, http))
        self.tasks = TaskItems(client, PROJECT_ID)

    @property
    def request(self) -> httpx.Request:
        assert len(self.requests) == 1
        return self.requests[0]


VALID_STATUSES = {"initiated", "in_progress", "ready_for_review", "closed", "void"}


def fake_procore(request: httpx.Request) -> httpx.Response:
    """The shared fake Procore every Task test goes through by default.

    It mimics the live sandbox: a create without a valid status answers 422, even though the
    reference marks status optional, so any create path that omits it fails here.
    """
    path = request.url.path
    if request.method == "GET" and path == BASE_PATH:
        return httpx.Response(200, json=fixture("list_normal.json"))
    if request.method == "GET":
        return httpx.Response(200, json=fixture("show.json"))
    if request.method == "POST" and path == BASE_PATH:
        status = json.loads(request.content).get("task_item", {}).get("status")
        if status not in VALID_STATUSES:
            message = f" not in {sorted(VALID_STATUSES)}"
            return httpx.Response(422, json={"errors": {"status": [message]}})
        return httpx.Response(201, json=fixture("create_response.json"))
    if request.method == "PATCH":
        if "task_item[status]" not in multipart_parts(request):
            # The live sandbox rejects task_item sent as one JSON-string form part.
            return httpx.Response(400, json={"errors": "Task item must be an object"})
        return httpx.Response(200, json=fixture("close_response.json"))
    return httpx.Response(405, json={"message": "unexpected request"})


def reply(status: int, name: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(status, json=fixture(name))


def assert_common_headers(request: httpx.Request) -> None:
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Procore-Company-Id"] == "42"
    assert request.url.host == "sandbox.procore.com"


def multipart_parts(request: httpx.Request) -> dict[str, tuple[str, str]]:
    """Map each form field name to its (Content-Disposition header, value)."""
    content_type = request.headers["Content-Type"]
    match = re.fullmatch(r"multipart/form-data; boundary=(\S+)", content_type)
    assert match, content_type
    delimiter = b"--" + match.group(1).encode()
    parts: dict[str, tuple[str, str]] = {}
    for raw in request.content.split(delimiter)[1:-1]:
        head, _, value = raw.strip(b"\r\n").partition(b"\r\n\r\n")
        disposition = next(
            line for line in head.decode().split("\r\n") if line.startswith("Content-Disposition")
        )
        name = re.search(r'name="([^"]+)"', disposition)
        assert name
        parts[name.group(1)] = (disposition, value.decode())
    return parts


def test_find_sends_get_with_project_id_in_query_and_parses_items() -> None:
    rig = Rig()
    items = rig.tasks.find()
    request = rig.request
    assert request.method == "GET"
    assert request.url.path == BASE_PATH
    assert dict(request.url.params) == {"project_id": PROJECT_ID, "page": "1", "per_page": "100"}
    assert request.content == b""
    assert_common_headers(request)
    assert items[0] == TaskItem(
        id=901,
        title="Check scaffold tags",
        status="initiated",
        number="T-1",
        due_date="2026-02-01T17:00:00Z",
        assignee_name="Pat Assignee",
    )
    assert [t.status for t in items] == ["initiated", "in_progress", "closed"]
    assert items[1].assignee_name is None


def test_find_sends_documented_filters_and_paging() -> None:
    rig = Rig()
    rig.tasks.find(query="[procore-harness live abc]", status=["initiated", "closed"], ids=[1, 2])
    rig.tasks.find(page=3, per_page=10)
    first, second = rig.requests
    params = first.url.params
    assert params["project_id"] == PROJECT_ID
    assert params["filters[query]"] == "[procore-harness live abc]"
    assert params["filters[status]"] == "initiated,closed"
    assert params["filters[id]"] == "1,2"
    assert dict(second.url.params) == {"project_id": PROJECT_ID, "page": "3", "per_page": "10"}


def test_show_sends_get_with_project_id_in_query() -> None:
    rig = Rig()
    task = rig.tasks.show(901)
    request = rig.request
    assert request.method == "GET"
    assert request.url.path == f"{BASE_PATH}/901"
    assert dict(request.url.params) == {"project_id": PROJECT_ID}
    assert_common_headers(request)
    assert task.id == 901
    assert task.title == "Check scaffold tags"


def test_open_posts_json_with_title_and_initial_status() -> None:
    rig = Rig()
    task = rig.tasks.open("[procore-harness live fixture0] Example task")
    request = rig.request
    assert request.method == "POST"
    assert request.url.path == BASE_PATH
    assert dict(request.url.params) == {"project_id": PROJECT_ID}
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {
        "task_item": {
            "title": "[procore-harness live fixture0] Example task",
            "status": "initiated",
        }
    }
    assert_common_headers(request)
    assert task.id == 904
    assert task.status == "initiated"


def test_a_create_without_a_valid_status_gets_422_from_the_fake() -> None:
    response = httpx.Client(transport=httpx.MockTransport(fake_procore)).post(
        "https://sandbox.procore.com" + BASE_PATH, json={"task_item": {"title": "no status"}}
    )
    assert response.status_code == 422
    assert "status" in response.json()["errors"]


def test_open_rejects_a_blank_title_before_any_request() -> None:
    rig = Rig()
    with pytest.raises(ValueError):
        rig.tasks.open("   ")
    assert rig.requests == []


def test_close_patches_multipart_with_only_the_status() -> None:
    rig = Rig()
    task = rig.tasks.close(904)
    request = rig.request
    assert request.method == "PATCH"
    assert request.url.path == f"{BASE_PATH}/904"
    assert dict(request.url.params) == {"project_id": PROJECT_ID}
    assert_common_headers(request)
    parts = multipart_parts(request)
    assert request.headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert list(parts) == ["task_item[status]"]
    disposition, value = parts["task_item[status]"]
    assert "filename" not in disposition  # a plain form field, not a file upload
    assert value == "closed"
    assert task.status == "closed"


def test_close_form_files_is_one_bracketed_status_field() -> None:
    assert close_form_files() == {"task_item[status]": (None, "closed")}


def test_the_fake_rejects_task_item_sent_as_a_json_string_part() -> None:
    client = httpx.Client(transport=httpx.MockTransport(fake_procore))
    url = "https://sandbox.procore.com" + BASE_PATH + "/904"
    rejected = client.patch(url, files={"task_item": (None, '{"status":"closed"}')})
    assert rejected.status_code == 400
    assert rejected.json() == {"errors": "Task item must be an object"}
    accepted = client.patch(url, files={"task_item[status]": (None, "closed")})
    assert accepted.status_code == 200


def test_api_errors_propagate_with_status() -> None:
    rig = Rig(lambda request: httpx.Response(403, json={"message": "Forbidden"}))
    with pytest.raises(ProcoreAPIError) as excinfo:
        rig.tasks.close(904)
    assert excinfo.value.status_code == 403


@pytest.mark.parametrize(
    "body",
    [{"id": 1}, [1, 2], {"id": "1", "title": "t", "status": "closed"}, {"id": 1, "title": "t"}],
)
def test_malformed_task_bodies_raise_parse_error(body: object) -> None:
    rig = Rig(lambda request: httpx.Response(200, json=body))
    with pytest.raises(TaskParseError):
        rig.tasks.show(1)


def test_find_rejects_a_non_list_body() -> None:
    rig = Rig(lambda request: httpx.Response(200, json={"id": 1}))
    with pytest.raises(TaskParseError):
        rig.tasks.find()


def test_fixtures_only_use_example_com_emails() -> None:
    email = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+)")
    files = sorted(FIXTURE_ROOT.rglob("*.json"))
    assert files, "expected fixture files"
    for path in files:
        for domain in email.findall(path.read_text()):
            assert domain.lower() == "example.com", f"{path.name} has a non-example.com email"


# --- review fixes: find_page says whether more matches exist ------------------------------------


def _paged_items(n: int) -> list[dict[str, Any]]:
    return [{"id": i, "title": f"T{i}", "status": "initiated"} for i in range(1, n + 1)]


def _tasks_with(response: httpx.Response) -> TaskItems:
    settings = load_settings(ENV)
    http = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(200, json={"access_token": "t", "expires_in": 5400})
                if request.url.path == "/oauth/token"
                else response
            )
        )
    )
    return TaskItems(ProcoreClient(settings, http, TokenProvider(settings, http)), "7")


def test_find_page_uses_the_total_header() -> None:
    more = _tasks_with(httpx.Response(200, json=_paged_items(2), headers={"Total": "5"}))
    page = more.find_page(per_page=2)
    assert (page.has_more, page.total, len(page.tickets)) == (True, 5, 2)
    exact = _tasks_with(httpx.Response(200, json=_paged_items(2), headers={"Total": "2"}))
    assert exact.find_page(per_page=2).has_more is False
    last = _tasks_with(httpx.Response(200, json=_paged_items(1), headers={"Total": "5"}))
    assert last.find_page(page=3, per_page=2).has_more is False


def test_find_page_uses_the_link_header() -> None:
    link = '<https://sandbox.procore.com/rest/v1.0/task_items?page=2>; rel="next"'
    page = _tasks_with(httpx.Response(200, json=_paged_items(2), headers={"Link": link})).find_page(
        per_page=2
    )
    assert page.has_more is True and page.total is None


def test_find_page_without_headers_treats_a_full_page_as_possibly_cut_off() -> None:
    assert _tasks_with(httpx.Response(200, json=_paged_items(2))).find_page(per_page=2).has_more
    assert not _tasks_with(httpx.Response(200, json=_paged_items(1))).find_page(per_page=2).has_more


def test_find_still_returns_just_the_tickets() -> None:
    found = _tasks_with(httpx.Response(200, json=_paged_items(2))).find(per_page=2)
    assert [t.id for t in found] == [1, 2]
