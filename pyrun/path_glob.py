"""Glob matching whose ``**`` does not enter linked directories."""

from __future__ import annotations

import glob
import os
from collections.abc import Iterator


def glob_paths(pattern: str, root: str | os.PathLike[str]) -> set[str]:
    """Match like ``glob.glob(recursive=True)``, which can loop through links."""
    parts = pattern.split("/")
    if "**" not in parts:
        return set(glob.glob(pattern, root_dir=root))
    index = parts.index("**")
    prefix = "/".join([*parts[:index], ""])
    rest = parts[index + 1 :]
    bases = glob_paths(prefix, root) if prefix.strip("/") else {prefix}
    bases = {base for base in bases if not is_wildcard_link(root, parts[:index], base)}
    matches: set[str] = set()
    for base in bases:
        for directory, names in walk_visible(os.path.join(root, base), base):
            if any(rest):
                found = glob_paths("/".join(rest), os.path.join(root, directory))
                matches.update(directory + match for match in found)
            elif rest:
                matches.add(directory)
            else:
                matches.update(directory + name for name in names)
                matches.add(base)
    return matches - {""}


def is_wildcard_link(
    root: str | os.PathLike[str], parts: list[str], base: str
) -> bool:
    """Whether a wildcard of ``parts`` matched a link in ``base``."""
    names = base.split("/")
    return any(
        any(char in part for char in "*?[")
        and os.path.islink(os.path.join(root, "/".join(names[: index + 1])))
        for index, part in enumerate(parts)
    )


def walk_visible(top: str, base: str) -> Iterator[tuple[str, list[str]]]:
    for current, dirs, files in os.walk(top):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        relative = os.path.relpath(current, top)
        directory = base if relative == "." else f"{base}{relative}/"
        yield directory, dirs + [name for name in files if not name.startswith(".")]
