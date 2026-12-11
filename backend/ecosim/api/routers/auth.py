"""Sign in / out (core/auth.py)."""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ecosim.core import auth

router = APIRouter(prefix="/auth", tags=["auth"])


def client_address(request: Request) -> str:
    """The client's address -- behind a reverse proxy (``ECOSIM_TRUST_PROXY=1``)
    the one the proxy saw, the last entry it appended to X-Forwarded-For."""
    if os.environ.get("ECOSIM_TRUST_PROXY") == "1":
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _https(request: Request) -> bool:
    if os.environ.get("ECOSIM_TRUST_PROXY") == "1" and request.headers.get("x-forwarded-proto") == "https":
        return True
    return request.url.scheme == "https"


def current_account(request: Request) -> auth.Account | None:
    return auth.session_account(request.cookies.get(auth.COOKIE_NAME), auth.load_config())


def _status(account: auth.Account | None) -> dict:
    return {"enabled": True, "user": account.username if account else None,
            "role": account.role if account else None,
            "must_change_password": bool(account and account.must_change)}


@router.get("/status")
def status(request: Request) -> dict:
    """``enabled``: the app needs signing in; ``user``/``role``: who is signed in."""
    if not auth.enabled():
        return {"enabled": False, "user": None, "role": None, "must_change_password": False}
    return _status(current_account(request))


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict:
    cfg = auth.load_config()
    if cfg is None or not cfg.accounts:
        raise HTTPException(status_code=503, detail="Signing in isn't set up on this server yet "
                                                    "(administrator: run `ecosim auth set-user`).")
    client = client_address(request)
    if auth.too_many_failures(client):
        raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in 15 minutes.")
    account = auth.check_login(cfg, body.username, body.password)
    if account is None:
        auth.note_failure(client)
        raise HTTPException(status_code=401, detail="Wrong user name or password.")
    auth.clear_failures(client)
    _set_session(response, request, cfg, account)
    return _status(account)


def _set_session(response: Response, request: Request, cfg: auth.AuthConfig, account: auth.Account) -> None:
    response.set_cookie(
        auth.COOKIE_NAME, auth.make_session(cfg, account), max_age=auth.SESSION_SECONDS,
        httponly=True, samesite="strict", secure=_https(request), path="/",
    )


class PasswordIn(BaseModel):
    current_password: str
    new_password: str


@router.post("/password")
def change_password(body: PasswordIn, request: Request, response: Response) -> dict:
    """The signed-in user's own password (also the way out of a temporary one).
    Wrong current passwords count towards the same limit as failed sign-ins."""
    account = current_account(request)
    if account is None:
        raise HTTPException(status_code=401, detail="Sign in first.")
    client = client_address(request)
    if auth.too_many_failures(client):
        raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in 15 minutes.")
    try:
        updated = auth.change_password(account.username, body.current_password, body.new_password)
    except PermissionError as exc:
        auth.note_failure(client)
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _set_session(response, request, auth.load_config(), updated)  # the old session ended with the old password
    return _status(updated)


@router.post("/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return {"enabled": auth.enabled(), "user": None, "role": None, "must_change_password": False}
