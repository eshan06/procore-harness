import json
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import format_datetime

import httpx
import pytest

from procore_harness.config import Settings, load_settings
from procore_harness.procore import (
    AuthError,
    ProcoreAPIError,
    ProcoreClient,
    RetriesExhaustedError,
    TokenProvider,
)

SECRET = "s3cr3t-value-do-not-leak"
TOKEN = "tok-abc-123"
API = "https://sandbox.procore.com"


def make_settings() -> Settings:
    return load_settings(
        {
            "PROCORE_CLIENT_ID": "client-id",
            "PROCORE_CLIENT_SECRET": SECRET,
            "PROCORE_COMPANY_ID": "42",
            "PROCORE_PROJECT_ID": "7",
            "PROCORE_API_BASE": API,
            "PROCORE_AUTH_BASE": "https://login-sandbox.procore.com",
        }
    )


class FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t


class Server:
    """A MockTransport handler that records requests and serves tokens plus API responses."""

    def __init__(
        self,
        api: Callable[[httpx.Request], httpx.Response] | None = None,
        expires_in: int = 5400,
    ) -> None:
        self.api = api or (lambda request: httpx.Response(200, json={"ok": True}))
        self.expires_in = expires_in
        self.token_requests: list[httpx.Request] = []
        self.api_requests: list[httpx.Request] = []
        self.issued = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            self.token_requests.append(request)
            self.issued += 1
            return httpx.Response(
                200,
                json={"access_token": f"{TOKEN}-{self.issued}", "expires_in": self.expires_in},
            )
        self.api_requests.append(request)
        return self.api(request)


class Rig:
    def __init__(
        self,
        server: Server,
        *,
        max_retries: int = 3,
        max_wait_seconds: float = 900.0,
        jitter: float = 0.0,
    ) -> None:
        self.server = server
        self.clock = FakeClock()
        self.sleeps: list[float] = []
        http = httpx.Client(transport=httpx.MockTransport(server))
        settings = make_settings()
        self.tokens = TokenProvider(settings, http, clock=self.clock)
        self.client = ProcoreClient(
            settings,
            http,
            self.tokens,
            sleep=self.sleeps.append,
            now=self.clock,
            jitter=lambda: jitter,
            max_retries=max_retries,
            max_wait_seconds=max_wait_seconds,
        )


def test_every_call_carries_bearer_and_company_headers() -> None:
    rig = Rig(Server())
    rig.client.get("/rest/v1.0/task_items", params={"project_id": 7})
    rig.client.post("/rest/v1.0/task_items", json={"a": 1})
    rig.client.patch("/rest/v1.0/task_items/9", data={"status": "closed"})
    methods = [r.method for r in rig.server.api_requests]
    assert methods == ["GET", "POST", "PATCH"]
    for request in rig.server.api_requests:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}-1"
        assert request.headers["Procore-Company-Id"] == "42"
        assert request.url.host == "sandbox.procore.com"


def test_token_request_shape_and_one_request_across_calls() -> None:
    rig = Rig(Server())
    for _ in range(5):
        rig.client.get("/rest/v1.0/me")
    assert len(rig.server.token_requests) == 1
    request = rig.server.token_requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://login-sandbox.procore.com/oauth/token"
    body = request.content.decode()
    assert "grant_type=client_credentials" in body
    assert "client_id=client-id" in body
    assert f"client_secret={SECRET}" in body


def test_token_refreshed_before_expiry_with_margin() -> None:
    rig = Rig(Server(expires_in=5400))
    rig.client.get("/rest/v1.0/me")
    rig.clock.t += 5400 - 301  # inside the 5,400 s lifetime, outside the 300 s margin
    rig.client.get("/rest/v1.0/me")
    assert len(rig.server.token_requests) == 1
    rig.clock.t += 2  # now within the margin, still before real expiry
    rig.client.get("/rest/v1.0/me")
    assert len(rig.server.token_requests) == 2
    assert rig.server.api_requests[-1].headers["Authorization"] == f"Bearer {TOKEN}-2"


def test_short_lived_token_refreshes_at_half_life() -> None:
    rig = Rig(Server(expires_in=100))
    rig.tokens.token()
    rig.clock.t += 49
    rig.tokens.token()
    assert rig.server.issued == 1
    rig.clock.t += 2
    rig.tokens.token()
    assert rig.server.issued == 2


def test_429_waits_until_reset_then_retries() -> None:
    calls = {"n": 0}

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"X-Rate-Limit-Reset": "1007"})
        return httpx.Response(200, json={"ok": True})

    rig = Rig(Server(api))
    response = rig.client.get("/rest/v1.0/me")
    assert response.status_code == 200
    assert rig.sleeps == [7.0]  # reset 1007 minus fake now 1000
    assert len(rig.server.api_requests) == 2


def test_429_with_past_reset_does_not_sleep_negative() -> None:
    calls = {"n": 0}

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"X-Rate-Limit-Reset": "900"})
        return httpx.Response(200, json={})

    rig = Rig(Server(api))
    rig.client.get("/rest/v1.0/me")
    assert rig.sleeps == [0.0]


def test_503_honors_retry_after_seconds() -> None:
    calls = {"n": 0}

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, headers={"Retry-After": "12"})
        return httpx.Response(200, json={})

    rig = Rig(Server(api))
    rig.client.post("/rest/v1.0/task_items", json={})
    assert rig.sleeps == [12.0]
    assert len(rig.server.api_requests) == 2


def test_503_honors_retry_after_http_date() -> None:
    when = format_datetime(datetime.fromtimestamp(1030, tz=UTC), usegmt=True)
    calls = {"n": 0}

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, headers={"Retry-After": when})
        return httpx.Response(200, json={})

    rig = Rig(Server(api))
    rig.client.get("/rest/v1.0/me")
    assert rig.sleeps == [30.0]


def test_jitter_is_added_to_server_instructed_waits() -> None:
    calls = {"n": 0}

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, headers={"Retry-After": "10"})
        return httpx.Response(200, json={})

    rig = Rig(Server(api), jitter=0.5)
    rig.client.get("/rest/v1.0/me")
    assert rig.sleeps == [10.5]


def test_missing_headers_fall_back_to_exponential_backoff() -> None:
    rig = Rig(Server(lambda r: httpx.Response(503)), max_retries=3)
    with pytest.raises(RetriesExhaustedError):
        rig.client.get("/rest/v1.0/me")
    assert rig.sleeps == [1.0, 2.0, 4.0]


def test_retry_cap_stops_and_raises() -> None:
    rig = Rig(
        Server(lambda r: httpx.Response(429, headers={"X-Rate-Limit-Reset": "1001"})),
        max_retries=2,
    )
    with pytest.raises(RetriesExhaustedError) as info:
        rig.client.get("/rest/v1.0/me")
    assert info.value.status_code == 429
    assert len(rig.server.api_requests) == 3  # first try plus two retries
    assert len(rig.sleeps) == 2


def test_wait_longer_than_limit_raises_without_sleeping() -> None:
    rig = Rig(
        Server(lambda r: httpx.Response(429, headers={"X-Rate-Limit-Reset": "9000"})),
        max_wait_seconds=60,
    )
    with pytest.raises(RetriesExhaustedError):
        rig.client.get("/rest/v1.0/me")
    assert rig.sleeps == []
    assert len(rig.server.api_requests) == 1


def test_retry_refreshes_an_expired_token() -> None:
    calls = {"n": 0}
    rig_holder: list[Rig] = []

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            rig_holder[0].clock.t += 6000  # the wait outlives the token
            return httpx.Response(503, headers={"Retry-After": "1"})
        return httpx.Response(200, json={})

    rig = Rig(Server(api))
    rig_holder.append(rig)
    rig.client.get("/rest/v1.0/me")
    assert [r.headers["Authorization"] for r in rig.server.api_requests] == [
        f"Bearer {TOKEN}-1",
        f"Bearer {TOKEN}-2",
    ]


def test_other_errors_raise_without_retry_or_secrets() -> None:
    rig = Rig(Server(lambda r: httpx.Response(403, json={"errors": "forbidden"})))
    with pytest.raises(ProcoreAPIError) as info:
        rig.client.get("/rest/v1.0/me")
    assert info.value.status_code == 403
    assert rig.sleeps == []
    assert len(rig.server.api_requests) == 1
    assert SECRET not in str(info.value)
    assert TOKEN not in str(info.value)


def test_no_delete_put_or_generic_request_surface() -> None:
    rig = Rig(Server())
    public = {name for name in dir(rig.client) if not name.startswith("_")}
    assert public == {"get", "post", "patch", "get_all"}
    for forbidden in ("delete", "put", "request", "send"):
        assert not hasattr(rig.client, forbidden)


def test_only_get_post_patch_ever_reach_the_wire() -> None:
    rig = Rig(Server(lambda r: httpx.Response(200, json=[])))
    rig.client.get("/a")
    rig.client.post("/a", json={})
    rig.client.patch("/a", json={})
    rig.client.get_all("/a")
    assert {r.method for r in rig.server.api_requests} <= {"GET", "POST", "PATCH"}


def test_path_must_be_relative_to_the_sandbox_base() -> None:
    rig = Rig(Server())
    for bad in ("https://evil.example/x", "rest/v1.0/me", "@evil.example/x"):
        with pytest.raises(ValueError):
            rig.client.get(bad)
    assert rig.server.api_requests == []


def test_patch_sends_only_the_given_body() -> None:
    rig = Rig(Server())
    rig.client.patch("/rest/v1.0/task_items/9", json={"status": "closed"})
    assert json.loads(rig.server.api_requests[0].content) == {"status": "closed"}


def paged(pages: list[list[int]], *, with_link: bool, with_total: bool) -> Server:
    total = sum(len(p) for p in pages)

    def api(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        headers: dict[str, str] = {}
        if with_total:
            headers["Total"] = str(total)
            headers["Per-Page"] = str(request.url.params.get("per_page"))
        if with_link and page < len(pages):
            next_url = request.url.copy_with(
                params={**dict(request.url.params), "page": str(page + 1)}
            )
            headers["Link"] = f'<{next_url}>; rel="next"'
        elif with_link:
            headers["Link"] = f'<{request.url}>; rel="first"'
        return httpx.Response(200, json=pages[page - 1], headers=headers)

    return Server(api)


def test_pagination_follows_link_header_across_pages() -> None:
    server = paged([[1, 2], [3, 4], [5]], with_link=True, with_total=True)
    rig = Rig(server)
    assert rig.client.get_all("/rest/v1.0/task_items", params={"project_id": 7}, per_page=2) == [
        1,
        2,
        3,
        4,
        5,
    ]
    assert len(server.api_requests) == 3
    assert all(r.url.params["project_id"] == "7" for r in server.api_requests)
    assert all(r.headers["Procore-Company-Id"] == "42" for r in server.api_requests)


def test_pagination_falls_back_to_total_and_per_page_without_link() -> None:
    server = paged([[1, 2], [3, 4], [5]], with_link=False, with_total=True)
    rig = Rig(server)
    assert rig.client.get_all("/rest/v1.0/task_items", per_page=2) == [1, 2, 3, 4, 5]
    assert [r.url.params["page"] for r in server.api_requests] == ["1", "2", "3"]


def test_pagination_single_page_without_headers() -> None:
    server = paged([[1, 2]], with_link=False, with_total=False)
    rig = Rig(server)
    assert rig.client.get_all("/rest/v1.0/task_items") == [1, 2]
    assert len(server.api_requests) == 1


def test_pagination_refuses_a_link_that_leaves_the_api_base() -> None:
    def api(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=[1], headers={"Link": '<https://evil.example/x?page=2>; rel="next"'}
        )

    rig = Rig(Server(api))
    with pytest.raises(ProcoreAPIError):
        rig.client.get_all("/rest/v1.0/task_items")
    assert [r.url.host for r in rig.server.api_requests] == ["sandbox.procore.com"]


def test_pagination_stops_at_max_pages() -> None:
    def api(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        link = f'<{API}/rest/v1.0/x?page={page + 1}>; rel="next"'
        return httpx.Response(200, json=[page], headers={"Link": link})

    rig = Rig(Server(api))
    with pytest.raises(ProcoreAPIError):
        rig.client.get_all("/rest/v1.0/x", max_pages=3)
    assert len(rig.server.api_requests) == 3


def test_pagination_rejects_a_non_list_body() -> None:
    rig = Rig(Server(lambda r: httpx.Response(200, json={"not": "a list"})))
    with pytest.raises(ProcoreAPIError):
        rig.client.get_all("/rest/v1.0/me")


def failing_token_client(response: httpx.Response) -> TokenProvider:
    http = httpx.Client(transport=httpx.MockTransport(lambda request: response))
    return TokenProvider(make_settings(), http, clock=FakeClock())


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": "invalid_client", "echo": SECRET}),
        httpx.Response(500, text=f"boom {SECRET}"),
        httpx.Response(200, text=f"not json {SECRET}"),
        httpx.Response(200, json={"expires_in": 5400}),
        httpx.Response(200, json={"access_token": TOKEN}),
        httpx.Response(200, json={"access_token": TOKEN, "expires_in": 0}),
        httpx.Response(200, json={"access_token": 5, "expires_in": 5400}),
    ],
)
def test_token_failures_raise_a_clear_error_without_secrets(response: httpx.Response) -> None:
    provider = failing_token_client(response)
    with pytest.raises(AuthError) as info:
        provider.token()
    assert SECRET not in str(info.value)
    assert TOKEN not in str(info.value)


def test_token_failure_reports_the_oauth_error_code() -> None:
    provider = failing_token_client(httpx.Response(401, json={"error": "invalid_client"}))
    with pytest.raises(AuthError, match=r"HTTP 401 \(error: invalid_client\)"):
        provider.token()


def test_token_transport_error_is_wrapped_without_leaking() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect {SECRET}")

    http = httpx.Client(transport=httpx.MockTransport(boom))
    provider = TokenProvider(make_settings(), http, clock=FakeClock())
    with pytest.raises(AuthError) as info:
        provider.token()
    assert SECRET not in str(info.value)
    assert info.value.__cause__ is None


def test_repr_never_shows_secrets_or_tokens() -> None:
    rig = Rig(Server())
    rig.client.get("/rest/v1.0/me")
    for obj in (rig.tokens, rig.client):
        text = repr(obj)
        assert SECRET not in text
        assert TOKEN not in text


# --- review fixes -------------------------------------------------------------------------------


def test_a_redirect_is_never_followed_even_by_a_client_that_follows_redirects() -> None:
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 5400})
        if request.url.host == "sandbox.procore.com":
            return httpx.Response(302, headers={"Location": "https://api.procore.com/rest/v1.0/me"})
        return httpx.Response(200, json={})

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    settings = make_settings()
    client = ProcoreClient(settings, http, TokenProvider(settings, http, clock=FakeClock()))
    with pytest.raises(ProcoreAPIError) as info:
        client.get("/rest/v1.0/me")
    assert info.value.status_code == 302
    assert hosts == ["login-sandbox.procore.com", "sandbox.procore.com"]


def test_a_redirected_write_is_never_followed_either() -> None:
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 5400})
        return httpx.Response(307, headers={"Location": "https://api.procore.com/rest/v1.0/x"})

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    settings = make_settings()
    client = ProcoreClient(settings, http, TokenProvider(settings, http, clock=FakeClock()))
    with pytest.raises(ProcoreAPIError) as info:
        client.post("/rest/v1.0/task_items", json={"task_item": {"title": "x"}})
    assert info.value.status_code == 307
    assert "api.procore.com" not in hosts


def test_the_token_request_never_follows_a_redirect() -> None:
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "login-sandbox.procore.com":
            return httpx.Response(
                307, headers={"Location": "https://login.procore.com/oauth/token"}
            )
        return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 5400})

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    with pytest.raises(AuthError, match="HTTP 307"):
        TokenProvider(make_settings(), http, clock=FakeClock()).token()
    assert hosts == ["login-sandbox.procore.com"]


def test_error_bodies_are_capped_at_300_characters() -> None:
    rig = Rig(Server(lambda r: httpx.Response(500, text="x" * 1000 + "TAIL")))
    with pytest.raises(ProcoreAPIError) as info:
        rig.client.get("/rest/v1.0/me")
    assert "x" * 300 in str(info.value)
    assert "x" * 301 not in str(info.value) and "TAIL" not in str(info.value)


def test_an_oauth_error_field_that_is_not_a_plain_code_is_not_echoed() -> None:
    echoed = f"invalid client {SECRET}"
    provider = failing_token_client(httpx.Response(401, json={"error": echoed}))
    with pytest.raises(AuthError) as info:
        provider.token()
    assert SECRET not in str(info.value)
    assert str(info.value) == "Token request was rejected with HTTP 401."


def test_a_rate_limit_wait_is_announced_before_sleeping() -> None:
    calls = {"n": 0}
    order: list[str] = []

    def api(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"X-Rate-Limit-Reset": "1007"})
        return httpx.Response(200, json={"ok": True})

    server = Server(api)
    http = httpx.Client(transport=httpx.MockTransport(server))
    settings = make_settings()
    client = ProcoreClient(
        settings,
        http,
        TokenProvider(settings, http, clock=FakeClock()),
        sleep=lambda seconds: order.append(f"sleep {seconds:.0f}"),
        now=FakeClock(),
        jitter=lambda: 0.0,
        notify=lambda message: order.append(message),
    )
    client.get("/rest/v1.0/me")
    assert order == [
        "Procore asked us to slow down (HTTP 429); waiting 7s before retry 1 of 3.",
        "sleep 7",
    ]
