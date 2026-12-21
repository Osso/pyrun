import contextlib
import io
import re
import tempfile
import unittest
import warnings
from pathlib import Path

from pyrun import SessionStore
from pyrun.evaluation import evaluate_python

TERMS = ("0x140596430", "cleanroom-27", "27f", "enableSourceLocationLookup")
SUFFIXES = (".md", ".txt", ".json", ".log", ".yaml", ".csv")
REPORT = """\
for term in terms:
    print('==', term, len(hits[term]))
    for h in hits[term][:40]:
        print(' ', h)
"""


def search_source(base, *, terms=TERMS, suffixes=SUFFIXES, depth=3, size=5_000_000):
    depth_guard = (
        ""
        if depth is None
        else f"    rel = os.path.relpath(root, base)\n"
        f"    if rel.count(os.sep) > {depth}: continue\n"
    )
    size_guard = (
        ""
        if size is None
        else f"            if os.path.getsize(p) > {size}: continue\n"
    )
    return f"""\
import os, re
base = {str(base)!r}
terms = {list(terms)!r}
hits = {{t: [] for t in terms}}
for root, dirs, files in os.walk(base):
{depth_guard}    for f in files:
        if not f.endswith({suffixes!r}): continue
        p = os.path.join(root, f)
        try:
{size_guard}            t = open(p, errors='replace').read()
        except Exception: continue
        for term in terms:
            if term in t:
                hits[term].append(os.path.relpath(p, base))
"""


class SearchAccelerationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.base = self.parent / "search"
        self.base.mkdir()

    def file(self, name, content):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def compare_with_python(self, source, trailing=None):
        namespace = {}
        stdout = io.StringIO()
        with warnings.catch_warnings():
            # Keep the unclosed open(...).read() from the submitted code.
            warnings.filterwarnings("ignore", "unclosed file", ResourceWarning)
            with contextlib.redirect_stdout(stdout):
                # Direct evaluation has no permission to launch ripgrep.
                expected = evaluate_python(source + (trailing or ""), namespace)
            result = SessionStore().evaluate(source + (trailing or ""))

        self.assertEqual(result["type"], "completed", result)
        self.assertEqual(result["console"], stdout.getvalue().splitlines())
        self.assertEqual(result["value"], expected)
        return result

    def test_report_limit_does_not_truncate_hits(self):
        names = [f"note-{i:02}.md" for i in range(41, -1, -1)]
        for name in names:
            self.file(name, TERMS[0].encode())
        self.file("multi.txt", " ".join(TERMS).encode())
        self.file("not-included.bin", TERMS[0].encode())
        source = search_source(self.base) + REPORT

        result = self.compare_with_python(source, "hits")
        self.assertCountEqual(result["value"][TERMS[0]], [*names, "multi.txt"])
        self.assertEqual(
            result["console"][:42],
            [
                f"== {TERMS[0]} 43",
                *(f"  {name}" for name in result["value"][TERMS[0]][:40]),
                f"== {TERMS[1]} 1",
            ],
        )
        self.compare_with_python(source)

    def test_renamed_search_preserves_final_bindings_and_namespace(self):
        self.file("note.txt", b"27f")
        names = {
            "base": "folder",
            "terms": "needles",
            "hits": "matches",
            "root": "current",
            "dirs": "subdirs",
            "files": "entries",
            "rel": "relative",
            "f": "name",
            "p": "filename",
            "t": "contents",
            "term": "needle",
        }
        placeholder = "__search_root__"
        renamed = re.sub(
            r"\b(?:" + "|".join(names) + r")\b",
            lambda match: names[match[0]],
            search_source(placeholder, terms=("27f",)),
        )
        source = "before = set(globals())\n" + renamed.replace(
            repr(placeholder), repr(str(self.base))
        )
        result = self.compare_with_python(
            source,
            "[matches, str(current), relative, subdirs, entries, name, filename, "
            "contents, needle, sorted(globals().keys() - before - {'os', 're'})]",
        )
        self.assertEqual(result["value"][0], {"27f": ["note.txt"]})

    def test_optional_size_and_depth_guards_independently(self):
        limit = 5_000_000
        self.file("at-size.txt", b"27f" + b"x" * (limit - 3))
        self.file("over-size.txt", b"27f" + b"x" * (limit - 2))
        at_depth = "a/b/c/d/at-depth.txt"  # Three separators in the relative root.
        over_depth = "a/b/c/d/e/over-depth.txt"
        self.file(at_depth, b"27f")
        self.file(over_depth, b"27f")

        for size in (limit, None):
            for depth in (3, None):
                with self.subTest(size=size, depth=depth):
                    source = search_source(
                        self.base, terms=("27f",), size=size, depth=depth
                    )
                    result = self.compare_with_python(source, "hits")
                    expected = ["at-size.txt", at_depth]
                    if size is None:
                        expected.append("over-size.txt")
                    if depth is None:
                        expected.append(over_depth)
                    self.assertCountEqual(result["value"]["27f"], expected)

    def test_literal_matches_in_hidden_binary_and_special_paths(self):
        self.file(".hidden/.note.md", b"0x140596430")
        self.file(".ignore", b"*.log\n")
        self.file("ignored.log", b"0x140596430")
        self.file("binary.json", b"\x00cleanroom-27 27f\x00")
        self.file("invalid.csv", b"\xffenableSourceLocationLookup\xfe")
        self.file("-leading.txt", b"-needle first\r\nsecond\n27f+")
        self.file("-", b"-needle 27ffff")
        self.file("line\nbreak.yaml", b"cleanroom-27")
        outside = self.parent / "outside"
        outside.mkdir()
        target = outside / "target.txt"
        target.write_bytes(b"enableSourceLocationLookup")
        (self.base / "file-link.txt").symlink_to(target)
        (self.base / "dir-link").symlink_to(outside, target_is_directory=True)
        (self.base / "broken.txt").symlink_to(outside / "missing.txt")

        for terms, expected in (
            (
                TERMS,
                [
                    [".hidden/.note.md", "ignored.log"],
                    ["binary.json", "line\nbreak.yaml"],
                    ["binary.json", "-leading.txt", "-"],
                    ["invalid.csv", "file-link.txt"],
                ],
            ),
            (
                ("-needle", "first\nsecond", "27f+", "7f"),
                [
                    ["-leading.txt", "-"],
                    ["-leading.txt"],
                    ["-leading.txt"],
                    ["binary.json", "-leading.txt", "-"],
                ],
            ),
        ):
            with self.subTest(terms=terms):
                source = search_source(
                    self.base, terms=terms, suffixes=(*SUFFIXES, "-")
                )
                result = self.compare_with_python(source + REPORT, "hits")
                for term, paths in zip(terms, expected, strict=True):
                    self.assertCountEqual(result["value"][term], paths)

    def test_shadowed_open_preserves_side_effects_and_read_errors(self):
        self.file("virtual.txt", b"no match on disk")
        self.file("blocked.txt", b"27f")
        setup = """\
from io import StringIO
events = []
def open(path, *, errors):
    name = os.path.basename(path)
    events.append([name, errors])
    if name == 'blocked.txt':
        raise OSError('unreadable')
    return StringIO('27f')
"""
        source = setup + search_source(self.base, terms=("27f",))
        result = self.compare_with_python(source, "[hits, events]")
        hits, events = result["value"]
        self.assertEqual(hits, {"27f": ["virtual.txt"]})
        self.assertCountEqual(
            events, [["virtual.txt", "replace"], ["blocked.txt", "replace"]]
        )
