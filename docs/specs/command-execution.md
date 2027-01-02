# Command execution

Pyrun exposes immediate `run.*` commands and configurable `cli.*` command builders from `pyrun/commands.py`.

## What it must do

- [x] `cli.*.run()` forwards stdout and stderr and returns the integer exit code.
- [ ] Forward that output while the command runs. Today it arrives when the command ends.
- [x] `cli.*.capture().run()` suppresses forwarded output and returns a `CommandResult`.
- [x] `.tee(path)`, `.stderr_to_file(path)`, `.stderr_tee(path)`, `.combined_to_file(path)` and `.combined_tee(path)` only configure, as `.output(path)` does. `.run()` starts the command once and returns the exit code, or the `CommandResult` after `.capture()`. The files are written when the command ends; without capture, a stream without a file still shows. A script that leaves such a command unstarted ends with the error `not started: cli.x(...).tee('path'); add .run()`, also after `sys.exit(0)`; a script with another error gets this text added. Tests: `tests/test_runtime.py`, `test_file_method_starts_once_and_only_with_run`, `test_run_shows_only_the_stream_without_a_file`.
- [x] Commands have no default timeout; `.timeout(seconds)` sets one and `.timeout(None)` removes it. On POSIX, timeout cleanup terminates the command process group, including descendants that hold inherited output pipes.
- [x] The time during which a command waits for an approval of the user does not count for its timeout. At the limit, the runner asks the Pi server (`@pi-approve-<uid>`, `pendingBelow`) each second; after the answer the command gets the full limit again. Without a Pi server the timeout applies as usual.
- [x] The output of a finished command stays in memory only while the script holds its `CommandResult`.
- [x] Builder configuration such as `.cwd()`, `.env()`, `.input()`, `.output()`, and `.timeout()` composes with explicit capture; `.output(path).run()` writes stdout bytes unchanged while the command runs. The text view normalizes newlines and replaces invalid byte sequences with `�`. `.pipe_to()`, `.input(builder)`, `bytes` input and `.stdin_file()` pass stdout or file bytes unchanged to the next command.
- [x] Capture mode is visible when a configured builder is serialized.
- [x] Explicit stdin is fed concurrently with stdout/stderr draining. An explicit timeout covers input delivery, process completion, and output draining, including inherited pipes held by same-process-group descendants on POSIX after the direct child exits. If a process that left the group still holds a pipe, the timeout error follows one second after the kill. A failed wait fails again. Piping a truncated stderr is an error.
- [x] `.spawn()` drains unredirected stdout and stderr and feeds stdin from the start. `.output(path)` gives the child the stdout file directly. `.wait()` reads stdout back from a regular file.
- [x] At script end, the console names remaining spawned commands and their PIDs. The runner sends `SIGTERM` to their process groups and sends `SIGKILL` to groups that remain after a short grace period. Tmux sessions stay alive. Tests: `test_spawn_group_ends_with_the_call`, `test_command_builder_output_applies_to_spawn_wait`.
- [x] SIGTERM to the runner, as Pi sends for a cancelled call, first kills every command it started that still runs, then ends the runner. Tmux commands keep running. Test: `tests/test_jsonl.py::JsonlProtocolTests.test_sigterm_stops_commands_started_in_their_own_sessions`.

## How it works

- [Runtime command documentation](../../README.md)

## Implementation inventory

- `pyrun/commands.py` — command builders, execution and forwarding.
- `pyrun/command_io.py` — pipe pumping, stream capture, and spill-to-file.

## Tests asserting this spec

- `tests/test_runtime.py`
- `tests/test_runtime_helpers.py`

## Known gaps (current cycle)

None.

## Out of scope

- Changing `spawn()` and process-handle result shape or normal completion semantics.
- Adding shell-string command execution.
