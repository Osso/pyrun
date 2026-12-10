"""Session-relative path resolution and fs write approval."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .runtime import (
        Session,
    )


def approve_fs_write(session: Session, path: Path) -> None:
    session.require_approval("fs.write", f"Write {path}", {"path": str(path)})


def resolve_session_path(session: Session, path: str | os.PathLike[str]) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = session.cwd / candidate
    return candidate.resolve()


@contextlib.contextmanager
def session_local_os_cwd(session: Session):
    original_chdir = os.chdir
    original_getcwd = os.getcwd

    def chdir(path: str | os.PathLike[str]) -> None:
        resolved = resolve_session_path(session, path)
        if not resolved.is_dir():
            raise NotADirectoryError(str(resolved))
        session.cwd = resolved

    def getcwd() -> str:
        return str(session.cwd)

    os.chdir = chdir
    os.getcwd = getcwd
    try:
        yield
    finally:
        os.chdir = original_chdir
        os.getcwd = original_getcwd


def format_path(path: Path, cwd: Path, absolute: bool) -> str:
    resolved = path.resolve()
    if absolute:
        return str(resolved)
    try:
        return resolved.relative_to(cwd).as_posix()
    except ValueError:
        return str(resolved)

