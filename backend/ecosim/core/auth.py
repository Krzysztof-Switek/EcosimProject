"""Sign-in for a shared server: accounts set from the CLI, three roles.

Off unless set up: on a personal computer (no ``auth.json`` in the profile)
the app opens without signing in, as before. ``ecosim auth set-user <name>
--role admin|superuser|tester`` writes ``<profile>/auth.json`` -- per account the name,
role and password as a scrypt hash (never the password itself), plus a random
secret that signs session cookies; from then on every API call except
``/auth/*`` and ``/health`` needs a valid session. On a server set
``ECOSIM_REQUIRE_AUTH=1`` so that a missing ``auth.json`` locks the app
instead of leaving it open.

Roles and data (each account works in its own profile, core/workspace.py):

- ``admin``: the shared data everyone sees (adds/removes it, reference-area
  packs, ``admin_only``); browses the whole data folder.
- ``superuser``: own data, from any account's folder (browses the whole data
  folder); uses the shared data, can't change it.
- ``tester``: own data from its own folder (``core/folders.py``); uses the
  shared data, can't change it.

The account of the request in hand: ``current()`` (``acting_as``, set by the
API's session middleware).

Session: an HMAC-signed cookie (``ecosim_session``: user, a fingerprint of
their password hash, expiry), HttpOnly, SameSite=Strict, Secure behind HTTPS.
A new password or a removed account ends that account's sessions. An account
set with a temporary password (``must_change``) can only change it
(``change_password``) until it does. Failed
sign-ins are limited per client address (``_MAX_FAILURES`` in
``_FAILURE_WINDOW_S``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from ecosim.core.workspace import SHARED_PROFILE_ID, profile_dir, profile_for, use_profile

COOKIE_NAME = "ecosim_session"
SESSION_SECONDS = 12 * 3600
ROLES = ("admin", "superuser", "tester")
# Also a folder name (core/folders.py) and part of a profile id.
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
_MAX_FAILURES = 5
_FAILURE_WINDOW_S = 15 * 60
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}


@dataclass(frozen=True)
class Account:
    username: str
    password_hash: str
    role: str
    must_change: bool = False  # temporary password: change it before anything else


@dataclass(frozen=True)
class AuthConfig:
    secret: str
    accounts: tuple[Account, ...]

    def account(self, username: str) -> Account | None:
        return next((a for a in self.accounts if a.username == username), None)


def auth_path() -> Path:
    return profile_dir(SHARED_PROFILE_ID) / "auth.json"  # one set of accounts, whoever asks


def required() -> bool:
    return os.environ.get("ECOSIM_REQUIRE_AUTH", "").lower() in ("1", "true", "yes")


def load_config() -> AuthConfig | None:
    path = auth_path()
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    accounts = tuple(Account(a["username"], a["password_hash"], a["role"], bool(a.get("must_change")))
                     for a in data.get("accounts", []))
    return AuthConfig(data["secret"], accounts)


def enabled() -> bool:
    """Whether API calls need a session (auth set up, or required by the server)."""
    return required() or auth_path().exists()


def admin_only(method: str, path: str) -> bool:
    """Calls that change what the app runs on for everyone. (Changing a shared
    data source is refused in api/routers/sources.py, which knows whose it is.)"""
    if path == "/admin/reload":
        return True
    return path.startswith("/regions/packs") and method != "GET"


_account: ContextVar[Account | None] = ContextVar("ecosim_account", default=None)


def current() -> Account | None:
    """The signed-in account of this request; None when signing in is off."""
    return _account.get()


@contextmanager
def acting_as(account: Account) -> Iterator[None]:
    """This account, in its own profile, for the enclosed code."""
    token = _account.set(account)
    try:
        with use_profile(profile_for(account.username, account.role)):
            yield
    finally:
        _account.reset(token)


# --------------------------------------------------------------------------- passwords


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, maxmem=2**26, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(
        **_SCRYPT, salt=base64.b64encode(salt).decode(), digest=base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=2**26, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


# --------------------------------------------------------------------------- accounts


def _write(secret: str, accounts: list[Account]) -> None:
    path = auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"secret": secret, "accounts": [
        {"username": a.username, "password_hash": a.password_hash, "role": a.role,
         **({"must_change": True} if a.must_change else {})} for a in accounts]}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


MIN_PASSWORD = 10


def set_user(username: str, password: str, role: str, *, must_change: bool = False) -> None:
    """Add an account, or set an existing one's password and role (which
    ends its sessions). ``must_change``: a temporary password, to be changed
    at the next sign-in."""
    username = username.strip()
    if not _USERNAME.fullmatch(username):
        raise ValueError("User name: up to 32 letters, digits, '.', '_' or '-' (no spaces, no Polish letters).")
    if role not in ROLES:
        raise ValueError(f"Role must be one of: {', '.join(ROLES)}.")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use a password of at least {MIN_PASSWORD} characters.")
    cfg = load_config()
    accounts = [a for a in (cfg.accounts if cfg else ()) if a.username != username]
    if role != "admin" and not any(a.role == "admin" for a in accounts):
        raise ValueError("Set up an administrator first (--role admin).")
    accounts.append(Account(username, hash_password(password), role, must_change))
    _write(cfg.secret if cfg else secrets.token_hex(32), accounts)


def generate_password() -> str:
    """A random temporary password, easy to type: 4 groups of 4 (no 0/O/1/l/I)."""
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))


def change_password(username: str, current_password: str, new_password: str) -> Account:
    """The signed-in user's own change: needs the current password; clears
    ``must_change``. Returns the updated account (its old sessions end)."""
    cfg = load_config()
    account = cfg.account(username) if cfg else None
    if account is None or not verify_password(current_password, account.password_hash):
        raise PermissionError("The current password is wrong.")
    if len(new_password) < MIN_PASSWORD:
        raise ValueError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if new_password == current_password:
        raise ValueError("Choose a password different from the current one.")
    updated = Account(username, hash_password(new_password), account.role, False)
    _write(cfg.secret, [updated if a.username == username else a for a in cfg.accounts])
    return updated


def remove_user(username: str) -> bool:
    cfg = load_config()
    if cfg is None or cfg.account(username) is None:
        return False
    rest = [a for a in cfg.accounts if a.username != username]
    if rest and not any(a.role == "admin" for a in rest):
        raise ValueError("That is the last administrator -- add another one first.")
    _write(cfg.secret, rest)
    return True


def disable() -> bool:
    path = auth_path()
    if not path.exists():
        return False
    path.unlink()
    return True


# --------------------------------------------------------------------------- sessions


def _sign(payload: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


def _fingerprint(account: Account) -> str:
    return hashlib.sha256(account.password_hash.encode()).hexdigest()[:16]


def make_session(cfg: AuthConfig, account: Account, *, now: float | None = None) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(
        {"u": account.username, "v": _fingerprint(account),
         "exp": int((now or time.time()) + SESSION_SECONDS)}).encode())
    return f"{payload.decode()}.{_sign(payload, cfg.secret)}"


def session_account(token: str | None, cfg: AuthConfig | None, *, now: float | None = None) -> Account | None:
    """The signed-in account, or None: no/forged/expired token, an account
    since removed, or one whose password changed after signing in."""
    if not token or cfg is None or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload.encode(), cfg.secret)):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload.encode()))
    except ValueError:
        return None
    account = cfg.account(data.get("u", ""))
    if account is None or data.get("exp", 0) < (now or time.time()) or data.get("v") != _fingerprint(account):
        return None
    return account


_DUMMY_HASH = hash_password(secrets.token_hex(8))


def check_login(cfg: AuthConfig, username: str, password: str) -> Account | None:
    account = cfg.account(username.strip())
    # Hash even for an unknown name, so the answer takes as long either way.
    ok = verify_password(password, account.password_hash if account else _DUMMY_HASH)
    return account if ok and account else None


# --------------------------------------------------------------------------- sign-in attempts


_failures: dict[str, list[float]] = {}
_failures_lock = threading.Lock()


def too_many_failures(client: str) -> bool:
    cutoff = time.time() - _FAILURE_WINDOW_S
    with _failures_lock:
        recent = [t for t in _failures.get(client, []) if t > cutoff]
        _failures[client] = recent
        return len(recent) >= _MAX_FAILURES


def note_failure(client: str) -> None:
    with _failures_lock:
        _failures.setdefault(client, []).append(time.time())


def clear_failures(client: str) -> None:
    with _failures_lock:
        _failures.pop(client, None)
