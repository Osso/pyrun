"""Execute independent file membership tests with ripgrep, in walk order."""

import ast
import locale
import os
import stat
import subprocess
from collections.abc import Iterator

from .search_pattern import match_search

RG = "/usr/bin/rg"


def accelerate_literal_search(module: ast.Module, namespace: dict) -> None:
    match = match_search(module)
    if match is None or locale.getencoding() != "UTF-8" or not os.access(RG, os.X_OK):
        return
    index, base, terms, hits, suffixes, depth, size = match
    loop = module.body[index]
    # Bind the kernel only for this evaluation, not in the public helper set.
    namespace["<literal search>"] = search_files
    call = ast.Call(
        ast.Name("<literal search>", ast.Load()),
        [
            ast.Name(base, ast.Load()),
            ast.Name(terms, ast.Load()),
            ast.Constant(suffixes),
            ast.Constant(depth),
            ast.Constant(size),
        ],
        [],
    )
    assignment = ast.Assign([ast.Name(hits, ast.Store())], call)
    module.body[index] = ast.fix_missing_locations(ast.copy_location(assignment, loop))


def file_batches(
    base: str, suffixes: tuple[str, ...], depth: int | None, size: int | None
) -> Iterator[list[bytes]]:
    # Reserve space for argv pointers and the pattern. Pass filenames as bytes:
    # paths can contain newlines and need not be valid UTF-8.
    limit = os.sysconf("SC_ARG_MAX") - 131072
    batch = []
    used = 0
    for root, dirs, files in os.walk(base):
        relative = os.path.relpath(root, base)
        if depth is not None and relative != "." and relative.count(os.sep) == depth:
            dirs.clear()
        for name in files:
            if not name.endswith(suffixes):
                continue
            path = os.path.join(root, name)
            try:
                info = os.stat(path)
            except OSError:
                # The recognized source skips errors from getsize and open.
                continue
            if size is not None and info.st_size > size:
                continue
            if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
                continue
            raw = os.fsencode(os.path.join(relative, name))
            if batch and used + len(raw) + 9 > limit:
                yield batch
                batch = []
                used = 0
            batch.append(raw)
            used += len(raw) + 9
    if batch:
        yield batch


def search_files(
    base: str,
    terms: list[str],
    suffixes: tuple[str, ...],
    depth: int | None,
    size: int | None,
) -> dict[str, list[str]]:
    hits = {term: [] for term in terms}
    for batch in file_batches(base, suffixes, depth, size):
        for term, paths in hits.items():
            # One pattern per invocation lets rg stop at the first hit per file.
            result = subprocess.run(
                [
                    RG,
                    "--no-config",
                    "--encoding",
                    "none",
                    "-Fal0",
                    "-e",
                    term,
                    "--",
                    *batch,
                ],
                cwd=base,
                env={},
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
            )
            if result.returncode == 1:
                continue
            result.check_returncode()
            matched = set(result.stdout.split(b"\0"))
            paths.extend(
                os.fsdecode(path).removeprefix("./")
                for path in batch
                if path in matched
            )
    return hits
