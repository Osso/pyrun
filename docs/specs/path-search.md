# Guarded recursive basename search

Pyrun accelerates the submitted Python search without requiring a different tool or different source.

## What it must do

- [x] Preserve the order of printed paths and the loop variables after the search.
- [x] A directory `continue` skips that entry only. Search below it, including below `node_modules`, `.git`, `target`, and `.cache`.
- [x] Keep pathlib's traversal and symlink behavior. Apply the directory guard even when a wanted name is also a guard name.
- [x] Leave custom path-like objects on their ordinary Python execution path.

## How it works

On POSIX CPython 3.13, `rglob('*')` caches each entry's path string. For a literal list or tuple of `Path` roots directly after `from pathlib import Path`, Pyrun recognizes the directory guard and the lowercase basename test. It reads the final component from the cached string instead of parsing all ancestors into path components. Neither `rglob` nor `is_dir` is replaced or reordered.

## Implementation inventory

- `pyrun/path_search.py`: recognize and optimize the two basename expressions.
- `pyrun/evaluation.py`: apply the optimization before statement compilation.

## Tests asserting this spec

- `tests/test_rglob_behavior.py`: compare observable output and final bindings with ordinary Python.

## Out of scope

Subtree pruning, external search binaries, and optimization of other patterns or Python versions.
