"""Panel login for the hosted demo: a signed session cookie, checked by nginx on every request.

    POST /login        {username, password} -> 204 + session cookie, or 401
    GET  /auth/check   204 if the cookie is valid, else 401 (nginx auth_request calls this)
    POST /logout       clears the cookie

nginx (deploy/nginx-card-agent.conf) asks /auth/check before passing any request to the UI
or the API, so the agent code never deals with login. Locally there is no nginx and nothing
is enforced. This guards the demo site; it is not the bank customer's login, which
X-Customer-Id stands in for.

The token is "<expiry>.<HMAC-SHA256(secret, expiry)>": stateless, so there is no session store.
"""

import hashlib
import hmac
import secrets
import time

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel, Field

from agent import config

COOKIE = "card_agent_session"
MAX_AGE = 12 * 3600  # seconds

# Without SESSION_SECRET a random one is used, so every restart signs everyone out.
_SECRET = config.SESSION_SECRET.encode() or secrets.token_bytes(32)

router = APIRouter()


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


def _sign(expires: int) -> str:
    return hmac.new(_SECRET, str(expires).encode(), hashlib.sha256).hexdigest()


def make_token(now: float | None = None) -> str:
    expires = int(now if now is not None else time.time()) + MAX_AGE
    return f"{expires}.{_sign(expires)}"


def is_valid(token: str | None, now: float | None = None) -> bool:
    try:
        expires, signature = token.split(".", 1)
        not_expired = int(expires) > (now if now is not None else time.time())
        return hmac.compare_digest(signature, _sign(int(expires))) and not_expired
    except (AttributeError, ValueError):  # no cookie, or not "<int>.<hex>"
        return False


@router.post("/login", status_code=204)
async def login(body: LoginIn, response: Response):
    if not config.PANEL_PASSWORD:
        raise HTTPException(503, "login is not configured (set PANEL_PASSWORD)")
    # Constant-time comparisons, and both are always evaluated.
    user_ok = hmac.compare_digest(body.username.encode(), config.PANEL_USER.encode())
    password_ok = hmac.compare_digest(body.password.encode(), config.PANEL_PASSWORD.encode())
    if not (user_ok and password_ok):
        raise HTTPException(401, "wrong username or password")
    response.set_cookie(COOKIE, make_token(), max_age=MAX_AGE, path="/",
                        httponly=True, secure=True, samesite="lax")


@router.get("/auth/check", status_code=204)
async def check(card_agent_session: str | None = Cookie(None)):
    if not is_valid(card_agent_session):
        raise HTTPException(401, "not signed in")


@router.post("/logout", status_code=204)
async def logout(response: Response):
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=True, samesite="lax")
