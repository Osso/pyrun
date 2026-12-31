# Evaluation globals

Pyrun supplies evaluation globals through `Session.build_globals()` in `pyrun/runtime.py`.

## What it must do

- [x] Expose `json` and the `datetime`, `timedelta`, and `timezone` classes without an explicit import. Explicit imports still work.
- [x] Expose `pathlib.Path` as `Path` and the `os`, `re`, `sys`, `time`, `collections`, `difflib`, `glob`, `hashlib`, `shutil` and `struct` modules without an explicit import.
- [x] Support JSON encoding and decoding across successive evaluations and separate sessions.
- [x] Preserve `ctx` between named evaluations. The `pi` import hook must see current globals without keeping temporary objects alive until cyclic garbage collection.
- [x] Reject direct process calls through the preloaded `os` as through an imported one.
- [x] End only the evaluation on `sys.exit()`: no code or 0 completes with no value, any other code is an error. The runner keeps serving requests.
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
- `tests/test_jsonl.py::JsonlProtocolTests.test_common_stdlib_names_are_preloaded`
- `tests/test_jsonl.py::JsonlProtocolTests.test_undefined_name_error_has_error_prefix_and_exception_type`: other modules such as `shutil` still require an import.
- `tests/test_jsonl.py::JsonlProtocolTests.test_sys_exit_returns_a_result_and_keeps_the_runner_alive`

## Known gaps (current cycle)

None.

## Out of scope

Preloaded imports beyond the names above, or changes to Python module behavior.
