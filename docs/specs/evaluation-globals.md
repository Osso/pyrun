# Evaluation globals

Pyrun supplies evaluation globals through `Session.build_globals()` in `pyrun/runtime.py`.

## What it must do

- [x] Expose the standard-library `json` module without an explicit import.
- [x] Support JSON encoding and decoding across successive evaluations and separate sessions.
- [x] Preserve `ctx` between named evaluations. The `pi` import hook must see current globals without keeping temporary objects alive until cyclic garbage collection.
- [x] Leave other import requirements unchanged.

## How it works

- [Runtime API](../../README.md#runtime-api)

## Implementation inventory

- `pyrun/runtime.py`: default evaluation namespace.
- `pyrun/jsonl.py`: JSONL request evaluation.

## Tests asserting this spec

- `tests/test_runtime.py::RuntimeTests.test_named_evaluation_releases_temporary_globals_without_collection`
- `tests/test_runtime.py::RuntimeTests.test_pi_imports_see_current_evaluation_globals`
- `tests/test_jsonl.py::JsonlProtocolTests.test_json_is_preloaded_for_each_evaluation`
- `tests/test_jsonl.py::JsonlProtocolTests.test_undefined_name_error_has_error_prefix`: `Path` still requires an import.

## Known gaps (current cycle)

None.

## Out of scope

Other preloaded imports or changes to Python module behavior.
