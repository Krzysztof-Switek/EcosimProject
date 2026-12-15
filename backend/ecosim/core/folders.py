"""Where on the server each account's data may come from.

With ``ECOSIM_BROWSE_ROOT`` set (a server), model data lives under it:

    <root>/shared/            the administrators' data, seen by every account
    <root>/users/<username>/  one account's own data (uploaded in the app, ecosim/uploads/, or by WinSCP/rsync)

Administrators and superusers may browse and add from the whole root; a
tester only from its own folder. Without ``ECOSIM_BROWSE_ROOT`` (a personal
computer) nothing is limited. The CLI creates these folders when an account
is set (``ecosim auth set-user`` / ``ecosim auth folders``, also run by
deploy.sh), with the group bits WinSCP/rsync uploads need.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ecosim.core import auth

SHARED_FOLDER = "shared"
USERS_FOLDER = "users"
# Group-writable and setgid: files uploaded by a member of the service's group
# stay readable by the service (deploy/README.md).
_FOLDER_MODE = 0o2775


def data_root() -> Path | None:
    root = os.environ.get("ECOSIM_BROWSE_ROOT")
    return Path(root).resolve() if root else None


def user_folder(root: Path, username: str) -> Path:
    return root / USERS_FOLDER / username


def allowed_root() -> Path | None:
    """The folder this request's account may browse and add data from; None = anywhere."""
    root = data_root()
    if root is None:
        return None
    account = auth.current()
    if account is None or account.role in ("admin", "superuser"):
        return root
    return user_folder(root, account.username)


def is_allowed(path: Path) -> bool:
    root = allowed_root()
    if root is None:
        return True
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def is_container(path: Path) -> bool:
    """The data root itself or its ``shared``/``users`` folders: they only hold
    other folders, so they're never one model's data (a source or a region
    pack made from them would read everything on the server at once)."""
    root = data_root()
    if root is None:
        return False
    target = path.resolve()
    return target in (root, root / SHARED_FOLDER, root / USERS_FOLDER)


_LOCAL_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
# A server on Windows could hold its data under C:\ -- only checked elsewhere.
_SERVER_ON_WINDOWS = os.name == "nt"


def looks_like_local_path(text: str) -> bool:
    """A Windows drive or network path (C:\\..., \\\\host\\...) typed on a
    server, where it can only mean a folder on the user's own computer."""
    return data_root() is not None and not _SERVER_ON_WINDOWS and bool(_LOCAL_PATH.match(text.strip()))


LOCAL_PATH_MESSAGE = (
    "This server can't read folders on your computer. Upload the data to the server first, "
    "then choose it here."
)


def ensure_folders(accounts: list[auth.Account]) -> list[Path]:
    """Create the shared folder and every non-admin account's own folder
    (no-op without ECOSIM_BROWSE_ROOT); returns the ones created."""
    root = data_root()
    if root is None:
        return []
    wanted = [root / SHARED_FOLDER] + [user_folder(root, a.username) for a in accounts if a.role != "admin"]
    created = []
    for folder in wanted:
        if folder.is_dir():
            continue
        folder.mkdir(parents=True)
        for f in (folder.parent, folder):  # users/ too, when it was just made
            if f != root:
                os.chmod(f, _FOLDER_MODE)
        created.append(folder)
    return created
