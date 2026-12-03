import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from pyrun import SessionStore


GUARD_NAMES = (".git", "node_modules", "target", ".cache")


def search_code(bases, names=None):
    predicate = repr(names if names is not None else ["pi-desktop", "pi_desktop"])
    return f"""from pathlib import Path
for base in {bases}:
    for p in base.rglob('*'):
        if p.is_dir() and p.name in {{'.git','node_modules','target','.cache'}}:
            continue
        if p.name.lower() in {predicate}:
            print(p)
"""


def path_bases(*paths):
    return "[" + ", ".join(f"Path({str(path)!r})" for path in paths) + "]"


class RglobBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def directory(self, relative):
        path = self.root / relative
        path.mkdir(parents=True, exist_ok=True)
        return path

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def compare_with_python(self, code, trailing=None):
        namespace = {}
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            exec(code, namespace)
            expected_value = eval(trailing, namespace) if trailing else None

        source = code + trailing if trailing else code
        result = SessionStore().evaluate(source)

        self.assertEqual(result["type"], "completed", result)
        # Compare sequences, not sets: filesystem order need not be sorted.
        self.assertEqual(result["console"], stdout.getvalue().splitlines())
        self.assertEqual(result["value"], expected_value)
        return result

    def test_exact_search_across_bases_preserves_order_and_loop_bindings(self):
        first = self.directory("z-first")
        second = self.directory("a-second")
        last = self.directory("last")
        matches = [
            self.directory("z-first/pi-desktop"),
            self.file("z-first/PI_DESKTOP"),
            self.directory("a-second/nested/Pi-Desktop"),
            self.file("a-second/nested/pi_desktop"),
        ]
        for name in GUARD_NAMES:
            matches.append(self.directory(f"z-first/{name}/nested/pi-desktop"))
            matches.append(self.file(f"a-second/{name}/pi_desktop"))
        self.directory("z-first/pi-desktop-old")
        self.file("a-second/pi_desktop.txt")
        skipped_last = self.directory("last/.cache")
        code = search_code(path_bases(first, second, last))

        for trailing in (None, "[str(base), str(p)]"):
            with self.subTest(trailing=trailing):
                result = self.compare_with_python(code, trailing)
                self.assertCountEqual(result["console"], [str(p) for p in matches])
                if trailing:
                    self.assertEqual(result["value"], [str(last), str(skipped_last)])

    def test_guard_and_match_names_overlap_for_directory_and_file(self):
        base = self.directory("base")
        skipped_dirs = []
        matches = []
        for name in GUARD_NAMES:
            skipped_dirs.append(self.directory(f"base/directories/{name}"))
            matches.append(self.file(f"base/files/{name}"))
            matches.append(self.directory(f"base/directories/{name}/pi-desktop"))
        code = search_code(path_bases(base), ["pi-desktop", *GUARD_NAMES])

        result = self.compare_with_python(code, "[str(base), str(p)]")

        self.assertCountEqual(result["console"], [str(p) for p in matches])
        for path in skipped_dirs:
            self.assertNotIn(str(path), result["console"])

    def test_symlink_matches_and_traversal(self):
        base = self.directory("base")
        real_dir = self.directory("outside/pi-desktop")
        self.directory("outside/pi-desktop/child/pi_desktop")
        real_file = self.file("outside/file")
        dir_link = base / "pi-desktop"
        file_link = base / "pi_desktop"
        dangling_link = base / "PI-DESKTOP"
        guard_link = base / "node_modules"
        dir_link.symlink_to(real_dir, target_is_directory=True)
        file_link.symlink_to(real_file)
        dangling_link.symlink_to(self.root / "absent")
        guard_link.symlink_to(real_dir, target_is_directory=True)
        nested = self.directory("base/.git/pi_desktop")

        result = self.compare_with_python(
            search_code(path_bases(base)), "[str(base), str(p), p.is_symlink()]"
        )

        self.assertCountEqual(
            result["console"],
            [str(path) for path in (dir_link, file_link, dangling_link, nested)],
        )

    def test_near_miss_with_custom_rglob_object_preserves_python_behavior(self):
        setup = """events = []
class Entry:
    def __init__(self, name, directory):
        self._name = name
        self.directory = directory

    @property
    def name(self):
        events.append(['name', self._name])
        return self._name

    def is_dir(self):
        events.append(['is_dir', self._name])
        return self.directory

    def __str__(self):
        return 'entry:' + self._name

class Base:
    def rglob(self, pattern):
        events.append(['rglob', pattern])
        yield Entry('.git', True)
        yield Entry('PI-DESKTOP', False)
        yield Entry('pi_desktop', True)
        yield Entry('target', True)
"""
        code = setup + search_code("[Base()]")
        result = self.compare_with_python(code, "[str(p), events]")

        self.assertEqual(result["console"], ["entry:PI-DESKTOP", "entry:pi_desktop"])
        self.assertEqual(result["value"][0], "entry:target")
        self.assertEqual(
            result["value"][1],
            [
                ["rglob", "*"],
                ["is_dir", ".git"],
                ["name", ".git"],
                ["is_dir", "PI-DESKTOP"],
                ["name", "PI-DESKTOP"],
                ["is_dir", "pi_desktop"],
                ["name", "pi_desktop"],
                ["name", "pi_desktop"],
                ["is_dir", "target"],
                ["name", "target"],
            ],
        )
