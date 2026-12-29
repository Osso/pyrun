"""Unified diff parsing/application and text replacement for tools.file."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

from .options import reject_unknown_options


@dataclass(frozen=True)
class FilePatch:
    path: str
    hunks: list[PatchHunk]
    is_new: bool = False


@dataclass(frozen=True)
class PatchHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]


def parse_patch_input(
    path_or_patch: str | os.PathLike[str], maybe_patch: str | None
) -> list[FilePatch]:
    if maybe_patch is not None:
        return [FilePatch(str(path_or_patch), parse_hunks(str(maybe_patch)))]
    return parse_file_patches(str(path_or_patch))


def parse_file_patches(patch_text: str) -> list[FilePatch]:
    lines = patch_text.splitlines(keepends=True)
    patches: list[FilePatch] = []
    index = 0
    while index < len(lines):
        if not lines[index].startswith("--- "):
            index += 1
            continue
        old_path = parse_diff_path(lines[index])
        index += 1
        if index >= len(lines) or not lines[index].startswith("+++ "):
            raise ValueError("patch expected +++ header after --- header")
        new_path = parse_diff_path(lines[index])
        path, is_new = choose_patch_target(old_path, new_path)
        index += 1
        hunk_lines: list[str] = []
        while index < len(lines) and not starts_file(lines, index):
            hunk_lines.append(lines[index])
            index += 1
        patches.append(FilePatch(path, parse_hunks("".join(hunk_lines)), is_new))
    if not patches:
        raise ValueError("patch requires unified diff headers or explicit path")
    return patches


def starts_file(lines: list[str], index: int) -> bool:
    """A removed line that starts with `-- ` also looks like the first line of a header."""
    header = [line[:3] for line in lines[index : index + 3]]
    return lines[index].startswith("diff --git ") or header == ["---", "+++", "@@ "]


def parse_diff_path(header: str) -> str:
    path = header[4:].strip().split("\t", 1)[0]
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


def choose_patch_target(old_path: str, new_path: str) -> tuple[str, bool]:
    if new_path == "/dev/null":
        raise ValueError("patch deletion is not supported")
    if old_path == "/dev/null":
        return new_path, True
    return new_path, False


def parse_hunks(patch_text: str) -> list[PatchHunk]:
    lines = patch_text.splitlines(keepends=True)
    hunks: list[PatchHunk] = []
    index = 0
    while index < len(lines):
        if not lines[index].startswith("@@"):
            if lines[index].strip():
                raise ValueError(
                    f"patch expected hunk header, got {lines[index].rstrip()}"
                )
            index += 1
            continue
        old_start, old_count, new_start, new_count = parse_hunk_header(lines[index])
        index += 1
        body: list[str] = []
        while index < len(lines) and not lines[index].startswith("@@"):
            if lines[index].startswith("\\ No newline"):
                body[-1] = body[-1].removesuffix("\n")
            else:
                body.append(lines[index])
            index += 1
        hunks.append(PatchHunk(old_start, old_count, new_start, new_count, body))
    if not hunks:
        raise ValueError("patch requires at least one hunk")
    return hunks


def parse_hunk_header(header: str) -> tuple[int, int, int, int]:
    match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", header)
    if not match:
        raise ValueError(f"invalid hunk header: {header.rstrip()}")
    old_start = int(match.group(1))
    old_count = int(match.group(2) or "1")
    new_start = int(match.group(3))
    new_count = int(match.group(4) or "1")
    return old_start, old_count, new_start, new_count


def apply_hunks(original: list[str], hunks: list[PatchHunk], path: str) -> list[str]:
    output: list[str] = []
    cursor = 0
    for hunk in hunks:
        # An empty old range names the line before the insertion.
        start = hunk.old_start - 1 if hunk.old_count else hunk.old_start
        if start < cursor:
            raise ValueError(f"patch hunk overlaps previous hunk in {path}")
        output.extend(original[cursor:start])
        cursor = apply_hunk_lines(original, output, hunk, start, path)
    output.extend(original[cursor:])
    return output


def apply_hunk_lines(
    original: list[str], output: list[str], hunk: PatchHunk, cursor: int, path: str
) -> int:
    for line in hunk.lines:
        marker = line[:1]
        text = line[1:]
        if marker == " ":
            cursor = copy_expected_line(original, output, cursor, text, path)
        elif marker == "-":
            cursor = remove_expected_line(original, cursor, text, path)
        elif marker == "+":
            output.append(text)
        else:
            raise ValueError(f"patch invalid hunk line in {path}: {line.rstrip()}")
    return cursor


def copy_expected_line(
    original: list[str], output: list[str], cursor: int, expected: str, path: str
) -> int:
    ensure_expected_line(original, cursor, expected, path)
    output.append(original[cursor])
    return cursor + 1


def remove_expected_line(
    original: list[str], cursor: int, expected: str, path: str
) -> int:
    ensure_expected_line(original, cursor, expected, path)
    return cursor + 1


def ensure_expected_line(
    original: list[str], cursor: int, expected: str, path: str
) -> None:
    if cursor >= len(original):
        raise ValueError(
            f"patch mismatch in {path}: expected {expected.rstrip()} at end of file"
        )
    actual = original[cursor]
    if actual != expected:
        raise ValueError(
            f"patch mismatch in {path}: expected {expected.rstrip()!r}, found {actual.rstrip()!r}"
        )


def normalize_replace_options(from_or_options: Any, to: str | None) -> dict[str, Any]:
    if isinstance(from_or_options, dict):
        options = dict(from_or_options)
        reject_unknown_options(
            "tools.file.replace", options, ("from", "to", "all", "occurrence")
        )
    else:
        options = {"from": from_or_options, "to": to}
    if options.get("from") is None or options.get("to") is None:
        raise ValueError("replace requires from and to text")
    return options


def replace_text(text: str, options: dict[str, Any]) -> tuple[str, int]:
    needle = str(options["from"])
    replacement = str(options["to"])
    matches = find_match_offsets(text, needle)
    if options.get("all"):
        return text.replace(needle, replacement), len(matches)
    if "occurrence" in options:
        return replace_occurrence(
            text, needle, replacement, matches, int(options["occurrence"])
        )
    if len(matches) != 1:
        raise ValueError(f"replace expected exactly one match, found {len(matches)}")
    return text.replace(needle, replacement, 1), 1


def find_match_offsets(text: str, needle: str) -> list[int]:
    if needle == "":
        raise ValueError("replace from text must not be empty")
    offsets: list[int] = []
    start = 0
    while True:
        index = text.find(needle, start)
        if index < 0:
            return offsets
        offsets.append(index)
        start = index + len(needle)


def replace_occurrence(
    text: str, needle: str, replacement: str, matches: list[int], occurrence: int
) -> tuple[str, int]:
    if occurrence < 1 or occurrence > len(matches):
        raise ValueError(f"replace occurrence {occurrence} not found")
    index = matches[occurrence - 1]
    return text[:index] + replacement + text[index + len(needle) :], 1

