"""Panel login: the cookie nginx checks before anything reaches the UI or the API."""

import httpx
import pytest

from agent import config
from api import auth, main


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "PANEL_USER", "panel")
    monkeypatch.setattr(config, "PANEL_PASSWORD", "correct horse")
    # https base URL: the cookie is Secure, so httpx only sends it back over https.
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://test")


async def test_login_sets_a_cookie_that_passes_the_check(client):
    async with client as c:
        assert (await c.get("/auth/check")).status_code == 401
        r = await c.post("/login", json={"username": "panel", "password": "correct horse"})
        assert r.status_code == 204
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
        assert (await c.get("/auth/check")).status_code == 204


async def test_wrong_password_or_user_is_refused_without_a_cookie(client):
    async with client as c:
        for creds in ({"username": "panel", "password": "wrong"}, {"username": "admin", "password": "correct horse"}):
            r = await c.post("/login", json=creds)
            assert r.status_code == 401 and "set-cookie" not in r.headers


async def test_logout_ends_the_session(client):
    async with client as c:
        await c.post("/login", json={"username": "panel", "password": "correct horse"})
        assert (await c.post("/logout")).status_code == 204
        assert (await c.get("/auth/check")).status_code == 401


async def test_login_is_closed_when_no_password_is_configured(client, monkeypatch):
    monkeypatch.setattr(config, "PANEL_PASSWORD", "")
    async with client as c:
        r = await c.post("/login", json={"username": "panel", "password": ""})
    assert r.status_code == 503


def test_token_rejects_tampering_expiry_and_garbage():
    token = auth.make_token(now=1_000)
    expires, signature = token.split(".")
    assert auth.is_valid(token, now=1_000)
    assert not auth.is_valid(token, now=1_000 + auth.MAX_AGE + 1)              # expired
    assert not auth.is_valid(f"{int(expires) + 999}.{signature}", now=1_000)   # expiry pushed out
    for bad in (None, "", "abc", "123.", ".deadbeef", "x.y"):
        assert not auth.is_valid(bad, now=1_000)
