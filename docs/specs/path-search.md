# Python path search acceleration

Pyrun can accelerate two submitted Python search patterns: a guarded `Path.rglob('*')` basename search and a literal text search with `os.walk`. Neither changes Python syntax or the public `rg` namespace.

## What it must do

### Guarded basename search

- [x] Preserve the order of printed paths and the loop variables after the search.
- [x] A directory `continue` skips that entry only. Search below it, including below `node_modules`, `.git`, `target`, and `.cache`.
- [x] Keep pathlib's traversal and symlink behavior. Apply the directory guard even when a wanted name is also a guard name.
- [x] Leave custom path-like objects on their ordinary Python execution path.

### Literal `os.walk` handoff search

- [x] Use `/usr/bin/rg` only for the recognized search in auto-approved sessions with a UTF-8 locale and an executable `/usr/bin/rg`. Run the submitted Python loop directly if any of these conditions do not hold or the source does not match the supported shape.
- [x] Recognize an `os.walk` loop over a literal base path that filters filenames with `endswith` and a literal suffix or tuple of suffixes. The loop can include either or both of these nonnegative integer limits: a relative-directory separator count, as in `os.path.relpath(root, base).count(os.sep)`, and a file size in bytes, as in `os.path.getsize(path)`. A count or size equal to its limit is allowed.
- [x] Recognize `open(path, errors='replace').read()` with read errors skipped and case-sensitive substring checks for a literal list or tuple of distinct, nonempty, single-line ASCII strings without NUL bytes (at most 100,000 bytes each). Recognize the append `hits[term].append(os.path.relpath(path, base))`. If later code reads the walk's temporary variables, run the loop directly in Python.
- [x] For stable, readable regular files, preserve the insertion order of the term keys and the `os.walk` encounter order of relative paths in each hit list. Do not apply ripgrep's ignore or hidden-file filters to the files selected by the walk.

## How it works

On POSIX CPython 3.13, `rglob('*')` caches each entry's path string. For a literal list or tuple of `Path` roots directly after `from pathlib import Path`, Pyrun recognizes the directory guard and the lowercase basename test. It reads the final component from the cached string instead of parsing all ancestors into path components. Neither `rglob` nor `is_dir` is replaced or reordered.

## Implementation inventory

- `pyrun/path_search.py`: recognize and optimize the two basename expressions.
- `pyrun/search_pattern.py`: recognize the supported literal `os.walk` source pattern.
- `pyrun/literal_search.py`: call `/usr/bin/rg` on files selected by the walk and return hits in walk order.
- `pyrun/evaluation.py`: apply the optimizations before statement compilation.
- `pyrun/runtime.py`: enable literal search acceleration only in auto-approved sessions.

## Tests asserting this spec

- `tests/test_search_acceleration.py`: compare literal search output, limits, order and unsupported loops against Python.
- `tests/test_rglob_behavior.py`: compare observable output and final bindings with ordinary Python.

## Out of scope

The guarded basename optimization does not prune subtrees, run external search binaries, or extend to other Python versions. The literal search optimization covers only stable regular files; it does not provide an atomic view if files change during the walk or search. Other literal search shapes use direct Python.
