"""Bounded challenge protocol, origin confinement and borrowed-session tests."""

import asyncio
import threading
from hashlib import sha256
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientError, ClientSession
from yarl import URL

from custom_components.winbiap import api
from tests.test_api import fixture

BASE = "https://example.org/demo/"
LOGIN = BASE + "user/login.aspx"


class Response:
    def __init__(self, html="", url=LOGIN, status=200, location=None):
        self.html, self.url, self.status = html, URL(url), status
        self.headers = {"Location": location} if location else {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def raise_for_status(self):
        if self.status >= 400:
            raise ClientError("SYNTHETIC_PRIVATE_ERROR")

    async def text(self, **kwargs):
        return self.html


def session_for(*responses):
    return Mock(request=Mock(side_effect=responses), close=AsyncMock(), detach=Mock())


def client_for(session):
    return api.WinBiapClient(session, BASE, "SYNTHETIC_CARD", "SYNTHETIC_PASSWORD")


def test_challenge_recognition_and_nonce():
    assert api.parse_challenge(fixture("challenge.html")) == (
        "SYNTHETICSEED",
        "/demo/user/login.aspx",
    )
    nonce = api.solve_challenge("SYNTHETICSEED")
    assert sha256(f"SYNTHETICSEED{nonce}".encode()).hexdigest().startswith("0000")
    assert api.parse_challenge(fixture("login.html")) is None


@pytest.mark.parametrize("limit", [0, 1, -1, 2_000_001])
def test_work_limit(limit):
    with pytest.raises(api.WinBiapUnsupportedPage):
        api.solve_challenge("SYNTHETICSEED", limit)


@pytest.mark.parametrize("seed", ["", "x" * 129, "bad seed", "é"])
def test_invalid_seed(seed):
    with pytest.raises(api.WinBiapUnsupportedPage):
        api.solve_challenge(seed)


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/",
        "//evil.example/",
        "/\\evil.example/",
        "",
        "relative",
        "/%2f/evil.example/",
        "/demo/../evil",
        "/demo#fragment",
        "/a\npath",
    ],
)
def test_unsafe_next(target):
    html = fixture("challenge.html").replace("/demo/user/login.aspx", target)
    with pytest.raises(api.WinBiapUnsupportedPage, match="unsafe_challenge_next"):
        api.parse_challenge(html)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('action="/challenge"', 'action="https://evil.example/challenge"'),
        ('method="post"', 'method="get"'),
        ('name="next"', 'name="other"'),
        ('type="hidden"', 'type="text"'),
        ('"0000"', '"00000"'),
        ("SYNTHETICSEED", "x" * 129),
        ("sha256_K=", "other_K="),
    ],
)
def test_changed_challenge_rejected(before, after):
    with pytest.raises(api.WinBiapUnsupportedPage):
        api.parse_challenge(fixture("challenge.html").replace(before, after))


def test_challenge_before_login_and_worker_thread(monkeypatch):
    owner = threading.get_ident()
    original = api.solve_challenge

    def solve(seed):
        assert threading.get_ident() != owner
        return original(seed)

    monkeypatch.setattr(api, "solve_challenge", solve)
    session = session_for(
        Response(status=302, location="/challenge"),
        Response(fixture("challenge.html"), "https://example.org/challenge"),
        Response(status=303, location="/demo/user/login.aspx"),
        Response(fixture("login.html")),
        Response("Keine Ausleihen", BASE + "user/account.aspx"),
    )
    account = asyncio.run(client_for(session).async_get_account())
    assert account.loans == ()
    calls = session.request.call_args_list
    assert [c.args[0] for c in calls] == ["GET", "GET", "POST", "GET", "POST"]
    assert calls[2].args[1] == "https://example.org/challenge"
    assert set(calls[2].kwargs["data"]) == {"challenge", "next"}
    assert calls[4].kwargs["data"][api.LOGIN_NAME] == "SYNTHETIC_CARD"
    assert all(c.kwargs["allow_redirects"] is False for c in calls)
    session.close.assert_not_called()
    session.detach.assert_not_called()


def test_normal_login_unchanged():
    session = session_for(
        Response(fixture("login.html")),
        Response(fixture("account_table.html"), BASE + "user/account.aspx"),
    )
    assert len(asyncio.run(client_for(session).async_get_account()).loans) == 2
    assert session.request.call_count == 2


@pytest.mark.parametrize("status", [302, 303, 307, 308])
def test_cross_origin_redirect_never_followed(status):
    session = session_for(Response(status=status, location="https://evil.example/"))
    with pytest.raises(api.WinBiapUnsupportedPage, match="cross_origin"):
        asyncio.run(client_for(session).async_login())
    assert session.request.call_count == 1


def test_challenge_must_yield_login_form():
    session = session_for(Response(fixture("challenge.html")), Response("other"))
    with pytest.raises(api.WinBiapUnsupportedPage, match="challenge_not_completed"):
        asyncio.run(client_for(session).async_login())
    assert session.request.call_count == 2


@pytest.mark.parametrize("failure", [TimeoutError(), ClientError("PRIVATE")])
def test_network_errors_are_categorical(failure):
    session = session_for(failure, failure, failure)
    with pytest.raises(api.WinBiapCannotConnect, match=r"^request_failed$"):
        asyncio.run(client_for(session).async_login())
    session.close.assert_not_called()
    session.detach.assert_not_called()


def test_redirect_loop_is_bounded():
    session = session_for(*(Response(status=302, location=LOGIN) for _ in range(6)))
    with pytest.raises(api.WinBiapUnsupportedPage, match="redirect_limit"):
        asyncio.run(client_for(session).async_login())
    assert session.request.call_count == 6


def test_borrowed_real_session_lifetime():
    async def run():
        async with ClientSession() as session:
            client = client_for(session)
            assert not hasattr(client, "async_close")
            del client
            assert not session.closed
        assert session.closed

    asyncio.run(run())


def test_work_limit_counts_hashes(monkeypatch):
    hashing = Mock(return_value=Mock(digest=Mock(return_value=b"\xff" * 32)))
    monkeypatch.setattr(api, "sha256", hashing)
    with pytest.raises(api.WinBiapUnsupportedPage, match="challenge_work_limit"):
        api.solve_challenge("SYNTHETICSEED", 7)
    assert hashing.call_count == 7


def test_challenge_rejects_names_without_real_form():
    html = f"{api.LOGIN_NAME} {api.LOGIN_PASSWORD} __VIEWSTATE"
    session = session_for(Response(fixture("challenge.html")), Response(html))
    with pytest.raises(api.WinBiapUnsupportedPage, match="challenge_not_completed"):
        asyncio.run(client_for(session).async_login())


def test_logs_never_include_exception_or_credentials(caplog):
    session = session_for(ClientError("SYNTHETIC_PRIVATE_EXCEPTION"))
    with caplog.at_level("DEBUG"), pytest.raises(api.WinBiapCannotConnect):
        asyncio.run(client_for(session).async_login())
    assert "SYNTHETIC" not in caplog.text


def test_browser_verification_is_classified_before_sending_credentials():
    session = session_for(
        Response('<iframe id="capjs-frame" src="/challenge?frame=1"></iframe>')
    )
    with pytest.raises(
        api.WinBiapUnsupportedPage, match="browser_verification_required"
    ):
        asyncio.run(client_for(session).async_login())
    assert session.request.call_count == 1
    assert session.request.call_args.args[0] == "GET"


def test_http_account_session_reused_and_expired_session_reauthenticates():
    async def run():
        account_url = BASE + "user/account.aspx"
        session = session_for(
            Response(fixture("login.html")),
            Response(fixture("account_table.html"), account_url),
            Response(fixture("account_table.html"), account_url),
            Response(fixture("login.html")),
            Response(fixture("login.html")),
            Response(fixture("account_table.html"), account_url),
        )
        client = client_for(session)
        for _ in range(3):
            assert len((await client.async_get_account()).loans) == 2
        assert [c.args[0] for c in session.request.call_args_list] == [
            "GET",
            "POST",
            "GET",
            "GET",
            "GET",
            "POST",
        ]

    asyncio.run(run())


def test_get_retry_and_post_never_retried(monkeypatch):
    monkeypatch.setattr(api.asyncio, "sleep", AsyncMock())
    session = session_for(TimeoutError(), Response("ok"))
    assert asyncio.run(client_for(session)._request("GET", LOGIN))[0] == "ok"
    assert session.request.call_count == 2
    session = session_for(TimeoutError())
    with pytest.raises(api.WinBiapCannotConnect):
        asyncio.run(client_for(session)._request("POST", LOGIN, data={}))
    assert session.request.call_count == 1


def test_long_retry_after_is_forwarded_without_hammering():
    response = Response(status=429)
    response.headers["Retry-After"] = "1200"
    session = session_for(response)
    with pytest.raises(api.WinBiapCannotConnect) as caught:
        asyncio.run(client_for(session)._request("GET", LOGIN))
    assert caught.value.retry_after == 1200
    assert caught.value.category == "rate_limited"
    assert session.request.call_count == 1


def test_account_redirect_after_login_recovers_once():
    account_url = BASE + "user/account.aspx"
    landing = '<a href="account.aspx">Ausleihen</a>'
    session = session_for(
        Response(fixture("login.html")),
        Response(landing, BASE + "user/home.aspx"),
        Response(fixture("login.html")),
        Response(fixture("login.html")),
        Response(fixture("account_table.html"), account_url),
    )
    assert len(asyncio.run(client_for(session).async_get_account()).loans) == 2
    assert sum(c.args[0] == "POST" for c in session.request.call_args_list) == 2


def test_repeated_account_redirect_is_retryable_not_auth_failure():
    landing = '<a href="account.aspx">Ausleihen</a>'
    responses = [
        Response(fixture("login.html")),
        Response(landing, BASE + "user/home.aspx"),
        Response(fixture("login.html")),
    ]
    session = session_for(*(responses + responses))
    with pytest.raises(api.WinBiapCannotConnect) as caught:
        asyncio.run(client_for(session).async_get_account())
    assert caught.value.category == "session_expired"
    assert sum(c.args[0] == "POST" for c in session.request.call_args_list) == 2


@pytest.mark.parametrize(
    "error,expected",
    [
        ("", api.WinBiapCannotConnect),
        ("<span>Passwort ist falsch.</span>", api.WinBiapInvalidAuth),
    ],
)
def test_login_form_alone_is_not_invalid_credentials(error, expected):
    session = session_for(
        Response(fixture("login.html")), Response(fixture("login.html") + error)
    )
    with pytest.raises(expected):
        asyncio.run(client_for(session).async_login())


@pytest.mark.parametrize("status", [400, 401, 403])
def test_rejected_saved_http_session_is_cleared_then_login_once(status):
    account_url = BASE + "user/account.aspx"
    session = session_for(
        Response(status=status, url=account_url),
        Response(fixture("login.html")),
        Response(fixture("account_table.html"), account_url),
        Response(fixture("account_table.html"), account_url),
    )
    client = client_for(session)
    client._account_url = account_url

    async def run():
        assert len((await client.async_get_account()).loans) == 2
        assert len((await client.async_get_account()).loans) == 2

    asyncio.run(run())
    session.cookie_jar.clear.assert_called_once()
    assert [c.args[0] for c in session.request.call_args_list] == [
        "GET",
        "GET",
        "POST",
        "GET",
    ]


def test_fresh_login_http_rejection_is_bounded():
    session = session_for(Response(status=400), Response(status=400))
    client = client_for(session)
    client._account_url = BASE + "user/account.aspx"
    with pytest.raises(api.WinBiapCannotConnect) as err:
        asyncio.run(client.async_get_account())
    assert err.value.http_status == 400
    session.cookie_jar.clear.assert_called_once()
    assert session.request.call_count == 2


@pytest.mark.parametrize("status", [429, 503])
def test_server_failure_does_not_reset_saved_session(status):
    response = Response(status=status)
    response.headers["Retry-After"] = "1200"
    session = session_for(response)
    client = client_for(session)
    client._account_url = BASE + "user/account.aspx"
    with pytest.raises(api.WinBiapCannotConnect) as err:
        asyncio.run(client.async_get_account())
    assert err.value.http_status == status and err.value.retry_after == 1200
    session.cookie_jar.clear.assert_not_called()
    assert session.request.call_count == 1
