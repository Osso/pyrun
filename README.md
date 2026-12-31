# pyrun

`pyrun` is a Python-backed host automation runtime prototype inspired by
Hostrun. It exists to test whether a persistent Python runtime feels better than
Hostrun's embedded QuickJS model for host-side automation, structured command
execution, filesystem helpers, and reusable scratch state.

This is a local prototype only. It uses the Python standard library plus the
pinned PyYAML 6.0.3 runtime dependency and avoids `shell=True` for command
execution. PyYAML is third-party; it is not part of Python's standard library.
`tools.read_web` also requires the external `w3m` executable; the Python package
does not install it.

## Usage

`pyrun-jsonl` is a stdin JSONL server, not an interactive Python shell.

```sh
pyrun-jsonl --help
# Prints usage and exits 0.

pyrun-jsonl
# When run from an interactive terminal, prints usage to stderr and exits 0.
```

When standard input is piped or redirected, it remains the JSONL server. Run
code through the adapter:

```sh
printf '%s\n' \
  '{"session_id":"s","code":"ctx.count = 41"}' \
  '{"session_id":"s","code":"ctx.count += 1\nctx.count"}' |
  pyrun-jsonl

# Equivalent module invocation:
# ... | python -m pyrun.jsonl
```

### JSONL protocol

Each input line is one JSON object. `code` is required and must be a string.
`session_id` is optional and must be a string when present; omitted requests use
`default`.

```json
{"session_id":"optional-session", "code":"1 + 2"}
```

Each output line is either a completed evaluation:

```json
{"type":"completed","executed":"1 + 2","console":[],"value":3}
```

When using a pending-approval `SessionStore`, side-effect helpers return a
`needs_approval` result instead of executing:

```json
{"type":"needs_approval","executed":"fs.write('note.txt', 'hi')","console":[],"approval":{"id":"approval-1","tool":"fs.write","summary":"Write /tmp/note.txt","args":{"path":"/tmp/note.txt"}}}
```

The JSONL adapter constructs the default auto-approve store, matching the
`pyrun-mcp`/`hostrun-mcp` style: side effects execute unless library callers opt
into pending approval.

or an error shape for invalid requests or evaluation failures:

```json
{"type":"error","executed":"print('before failure')\n1 / 0","console":["before failure"],"error":"Error: ZeroDivisionError: division by zero"}
```

Set `stream_console` to `true` to receive ordered console events before the final
result. Standard output and standard error are line-buffered independently:
complete lines emit immediately, `flush()` emits pending partial text, and
evaluation completion or failure emits remaining partial text before the final
result. The final result retains the latest 300 console entries using the same
event boundaries and order as live streaming.

```json
{"session_id":"optional-session","code":"print('start')","stream_console":true}
{"type":"console","stream":"stdout","text":"start\n"}
{"type":"completed","executed":"print('start')","console":["start"],"value":null}
```

Protocol output is written through the JSONL adapter's original stdout stream;
evaluated Python stdout and stderr are captured only as console events and final
console history.

Invalid JSON, non-object requests, missing/non-string `code`, and non-string
`session_id` are reported as error objects. Runtime helper objects such as
command builders, command streams, command results, HTTP request/response
objects, bytes, and `hr(...)` wrappers are converted to JSON-compatible values.

### Pi bridge

When the host supports these bridge methods, `pi.agents.send_message(to_agent_id, body, *, to_session_id=None, to_host=None, thread_id=None, file_refs=None)` sends an agent message. `pi.messages.send(params)` does the same with the parameters of Pi's `send_agent_message` tool in a dictionary. `pi.agents.steer(agent_id, message, *, target_checkpoint="next_model_call", file_refs=None)` steers an agent. File references are lists of dictionaries with a `path` and an optional `label`. `pi.sessions.resume(params)` switches Pi to the session that `path`, `id` or `name` in the dictionary identifies. These methods return the host response and raise a Python exception on a bridge error. A bridge belongs to its evaluation: a `pi` object saved in `ctx` raises an error in a later one.

When a host enables the Pi bridge, `pi.models.set(provider, model_id, thinking_level=None)` switches the active Pi session to an authenticated model. It returns the selected model metadata and requested thinking level. `thinking_level` may be `off`, `minimal`, `low`, `medium`, `high`, or `xhigh`; Pi clamps it to model capabilities.

```python
pi.models.set("openai-codex", "gpt-5.6-terra", "medium")
```

`pi.models.scoped()` lists the current session's configured model scope.

Bridge calls are thread-safe: several threads in one evaluation may call `pi.*` at the same time, and each gets its own reply. Each `pi_request` line carries an `id`, and the host must echo that `id` in its reply.

### MCP stdio server

`pyrun` also exposes a minimal MCP stdio server:

```sh
python -m pyrun.mcp
# or, when installed from pyproject scripts:
pyrun-mcp
```

The server speaks the MCP stdio transport: one JSON-RPC message per line on
stdin/stdout. It supports `initialize`, `ping`, `tools/list`, and `tools/call`;
notifications (messages without `id`) are accepted and never answered. The single tool is `pyrun_eval`, which evaluates synchronous
Python in a persistent Pyrun session.

Tool input schema:

```json
{
  "type": "object",
  "properties": {
    "session_id": {"type": "string", "minLength": 1},
    "code": {"type": "string"}
  },
  "required": ["code"]
}
```

Successful `tools/call` responses include `content` with pretty-printed JSON and
`structuredContent.result` with the raw JSON-compatible Pyrun result. Unknown
tools and invalid params return `isError: true` tool results. The MCP stdio
server also uses an auto-approve `SessionStore`, so filesystem writes, commands,
HTTP requests, and temporary-file operations execute by default.

## Runtime API

Sessions are persistent and keyed by `session_id`. If omitted, the default
session is named `default`.

Library callers can choose approval behavior:

```python
from pyrun.runtime import SessionStore

auto = SessionStore()                  # default: side effects execute
also_auto = SessionStore.new_auto_approve()
pending = SessionStore.pending_approval()
# equivalent: SessionStore(auto_approve=False)
```

Pending mode allows read-only helpers and session-local state changes such as
`ctx` updates or `host.cd(...)`, but gates host side effects. Gated operations
raise internally and are caught by `SessionStore.evaluate`, which returns a
`needs_approval` result. Gated tools include `fs.write`, structured fs writers,
`fs.remove`, `tools.file.replace/patch` writes, command `.run()`/`.spawn()`, HTTP
request execution, `tools.read_web`, HTTP downloads, and temporary file/directory
create, write, and cleanup operations.

In auto-approved UTF-8 sessions, Pyrun can use `/usr/bin/rg` for a supported
[literal `os.walk` search](docs/specs/path-search.md#literal-oswalk-handoff-search).
Unsupported forms run directly in Python. The public `rg` helpers are unchanged.

```python
ctx.count = 1
ctx.count += 1
ctx.count
```

Available globals ([contract](docs/specs/evaluation-globals.md)):

Evaluations may also use `from pi import *` to import these helper namespaces,
including `cli`, without changing the optional `pi` bridge object.
A helper raises `ValueError` for an unknown name in its options dictionary.

- Preloaded: `json`, `datetime`, `timedelta`, `timezone`, and `re` (including `re.subn`). Imports still work.
- `Path` (`pathlib.Path`), `os`, `sys`, `time`, `collections`, `difflib`, `glob`, `hashlib`, `shutil`, `struct`: also available without an import.
- `ctx`: persistent dict-like object with attribute access.
- `host.cwd()`, `host.cd(path)`.
- `fs.read(path)`, `fs.write(path, content)`, `fs.exists(path)`,
  `fs.remove(path)`, `fs.glob(pattern)` (`**` matches all directory levels, without entering linked directories).
- `fs.read_json(path)` parses JSON. `fs.write_json(path, value, indent=2)` writes JSON plus a trailing newline.
- `fs.write_json_lines(path, values)` / `fs.write_jsonl(path, values)`: writes
  one JSON value per line.
- `fs.write_csv(path, rows)` / `fs.write_tsv(path, rows)`: writes list rows or
  dict rows. Dict headers are the ordered union of keys across all rows.
- `fs.open(path, format=None)`: reads text and parses by explicit format or file
  extension for `json`, `jsonl`, `csv`, `tsv`, `txt`/`text`, and `toml` when
  stdlib `tomllib` is available. It does not parse YAML; evaluation code can
  import the deployed PyYAML dependency with `import yaml`. Unsupported formats
  raise `ValueError`.
- `tools.file.replace(path, from_or_options, to=None)`: exact text replacement.
  By default it requires exactly one match. Options dict supports `from`, `to`,
  `all`, and `occurrence`.
- `tools.file.patch(path_or_patch, maybe_patch=None)`: applies unified diff
  hunks. With one argument, parses `---`/`+++` file headers, normalizes `a/`
  and `b/` prefixes, and creates new files from `/dev/null`; an existing destination is an error. With two
  arguments, the first is the explicit target path and the second may start
  directly with `@@` hunks. Context and removal lines must match exactly;
  deletion patches are rejected.
- `tmp.file(prefix='tmp', suffix='')` and `tmp.dir(prefix='tmp')`: temporary
  handles with `cleanup()`. File handles also support `write`, `write_json`,
  `write_json_lines` / `write_jsonl`, `write_csv`, and `write_tsv`.
- `http.request(method, url, options=None)` plus `http.get/post/put/patch/delete/head`.
  Options support `headers`, raw `body`, `json`, `form`, and `timeout` in
  seconds (no limit by default). Builders expose
  `run()`, `text()`, `json()`, `bytes()`, and `to_file(path)`. Relative
  `to_file` paths resolve against the session cwd.
- `http.session(options=None)`: returns a client with optional `base_url` and
  shared default `headers`. Client methods match global HTTP helpers. Relative
  URLs join against `base_url`; per-request headers override or extend session
  headers.
- `tools.read_web(url, options=None)`: uses external `w3m` to read static
  `http://` or `https://` pages as bounded text with numbered link references
  such as `[1] label` and `[1] URL` lines. Defaults are `width=120`,
  `timeout=30`, and `max_chars=100000`. The returned object exposes `url`,
  `text`, and `truncated` through attribute access. Only `width`, `timeout`, and
  `max_chars` are accepted; caller headers, JavaScript, authentication,
  Chromium fallback, and other protocols are not supported. `tools.read_web`
  requests helper approval before it runs; auto-approve sessions execute it,
  while pending mode returns `needs_approval`. It requests identity-encoded
  responses and treats invalid URLs/options, missing `w3m`, timeouts, non-zero
  exits, and zero-exit navigation diagnostics with no page text as evaluation
  errors.
- `fd.find(pattern='.', options=None)`: pure-Python file discovery under
  `options.root` or the session cwd. Returns paths relative to the session cwd
  unless `absolute_path` is true. Options: `root`, `type` (`file` or
  `directory`), `extension`, `max_depth`, `absolute_path`, `glob`, `hidden`,
  `exclude`, and accepted no-op `ignored`. Hidden paths are skipped by default.
  `fd.files(root='.', options=None)` and `fd.dirs(root='.', options=None)` are
  convenience filters.
- `rg.search(pattern, paths=None, options=None)`: pure-Python text search over
  files or directories. Returns a result with `stdout`, `stderr`, `exit_code`,
  `text()`, `lines()`, and `json()`. `rg(pattern, ...)` is an alias for
  `rg.search`. Options: `fixed`, `ignore_case`, `files_with_matches`,
  `max_count`, `glob`, `context`, `hidden`, and `json`. `context` adds surrounding
  lines to search output. `rg.files(...)` returns matching
  file paths. `rg.matches(...)` returns dictionaries with `path`, `line_number`,
  `line`, and `submatches` (`text`, `start`, `end`). Text files are decoded with
  replacement for invalid bytes.
- `sqlite.query(database, sql, options=None)`: runs SQL with stdlib `sqlite3`.
  Relative database paths resolve against the session cwd. Queries returning
  rows produce a list of dict rows. Non-row statements return
  `{'rows_affected': n}`. `options.json=False` is accepted for parity planning,
  but this prototype still returns rows/dicts rather than formatted CLI text.
- `kubectl.get(resource, options=None)`: returns a `kubectl get` command builder.
  Options include `name`, `namespace`, `all_namespaces`, `selector`, and
  `output` (default `json`).
- `tools.sudo(command_builder)`: wraps a command builder with `authsudo`,
  preserving argv, stdin, cwd, environment overrides, and environment inheritance.
- `tools.powershell(script, options=None)`: returns a `pwsh`/PowerShell builder
  using `-NoProfile -EncodedCommand` with UTF-16LE base64. Use
  `{'executable': 'powershell'}` or another executable to override `pwsh`.
- `tools.ssh(options=None)`: returns an SSH helper with `run(command_builder)`
  and `cli(command_builder_or_string)`. It builds argv-style `ssh` commands,
  optionally via `sshpass -e` for `password_mode='plain'`; it does not execute
  unless the returned builder is run.
- `tools.browser`: command-builder wrappers around `browser-cli`: `open(url)`,
  `get(name)`, `snapshot(options=None)`, `exceptions(options=None)`, and
  `console(options=None)`.
- `tools.git.status(options=None)`: executes `git status --short --branch` and
  returns text. `cwd` or `repo` selects the repository.
- `tools.git.build_commit(options)` builds a safe `git commit --file -` command
  using stdin for the message; `tools.git.commit(options)` executes it. Options
  require `subject` (or `message`) and support `body`, `body_lines`, `paths`/`files`/`path`/
  `file`, `cwd`/`repo`, `amend`, `no_edit`, `allow_empty`, `no_verify`,
  `signoff`, and `all`. Literal newlines in `subject` are rejected.
- `tools.github.pr_view`/`run_view`/`create_pr` return `gh` command builders;
  camelCase aliases are also available for those methods.
- `tools.tmux`: returns tmux command builders for `command(...)`, `open(name)`,
  `close(target)`, `send(target, keys)`, `capture(target)`, and a lightweight
  `run(target, command)` shape containing send/capture builders.
- `text`: string helper namespace. Includes `lines(value, start=None, end=None)`
  with 1-based inclusive ranges, `range(value, start, end=None)` as an alias
  for `lines`, `line_count`, `word_count`, `head`, `tail`,
  `split_row`, `split_words`, `trim`/`trimmed`, `replace_text`, `json`,
  `json_lines`/`jsonl`, `lower`, `upper`, `chars`, `bytes_count`/`byte_count`,
  `byte_array`, and `csv`/`tsv` for parsing delimited text or formatting rows.
- `seq`: list/sequence helper namespace. Includes text filters
  (`containing`, `not_containing`, `starts_with`, `ends_with`, `matching`,
  `not_matching`, `glob`, `not_glob`), collection helpers (`first`, `last`,
  `take`/`head`, `tail`, `join_text`, `unique`, `compact`, `default`, `wrap`,
  `enumerate`, `is_empty`, `is_not_empty`), predicates and aggregates
  (`any`, `all`, `sum`, `avg`, `min`, `max`, `round`, `lengths`), transforms
  (`lower`, `upper`, `sorted`, `reversed`), projection helpers (`get`,
  `pluck`/`values_of`, `select`, `reject`, `where`), and serializers
  (`to_csv`, `to_tsv`, `to_json_lines`).
- `obj`: dict/object helper namespace. Includes dotted-path `get`, `select`,
  `reject`, `rename`, `insert`, `update`, `merge`, `columns`, `values`,
  `entries`, and `items`.
- `hr(value)`: small wrapper factory dispatching to `text`, `seq`, or `obj` by
  value type, for fluent calls like `hr('a\nb').lines()`,
  `hr(rows).where({'kind': 'fruit'}).select('name')`, or
  `hr({'a': 1}).select('a')`. Python cannot safely patch builtins the way
  Hostrun patches JavaScript prototypes, so these helpers are explicit globals
  instead. Wrapper values are unwrapped during JSONL result conversion.
- `run.<program>(*args)`: preferred helper for routine command execution. It uses
  argv-style execution with no shell parsing, forwards output, and
  returns the integer exit code. Commands have no default timeout.
  Visible console output is capped to the last 300 lines by default. The output is
  not kept: use `cli` with `.capture()` or `.output(path)` when you need it later. Command names are resolved dynamically via
  attribute access, so `dir(run)` may be empty even when `run.niri(...)` or
  another command works.
- `cli.<program>(*args)`: configurable command-builder helper. Use chain methods
  such as `.cwd(path)`, `.input(source)`, `.output(path)`, `.env(NAME="value")`
  (also `.env("NAME", "value")` or `.env({...})`), and
  `.timeout(seconds)`. `.run()` forwards stdout/stderr and returns the integer exit code. Commands have no default
  timeout; `.timeout(seconds)` sets one and `.timeout(None)` removes it. On POSIX,
  timeout cleanup terminates the command process group, including descendants
  holding inherited output pipes. Add `.capture()`
  before `.run()` to suppress forwarding and return the full `CommandResult`.
  Piping, spawning, redirects, and inspection helpers remain available. Returning
  a builder from JSONL/session evaluation serializes it as `{program, args, cwd,
  env, stdin}`, with `timeout` plus optional `output` and `stdin_from` fields.
  `cwd` and `output` are resolved paths; `stdin_from` contains the serialized
  input source.

Command results expose:

- `stdout`
- `stderr`
- `exit_code`
- `text()`
- `lines()`
- `json()`

Use `run` first for routine command execution:

```python
exit_code = run.ls('-la')
run.python3('-c', 'print(123)')
```

You can also call `run.command(...)` or the alias `run.cmd(...)` to pass an argv-style
list. `run` helpers execute immediately and intentionally do not accept context kwargs
such as `cwd=` or `timeout=`. The `cli` command builders likewise take positional
command arguments only; use chain methods when you need builder context.
For example:

```python
run.command(['python3', '-c', 'print(123)'])
run.cmd(['git', 'status'])
```

Do not rerun a command just to recover output hidden by the 300-line display cap.
Write the output of a command that can print more to a file:

```python
cli.pytest('-q').combined_to_file('/tmp/pytest.out').run()
```

Use plain `.run()` to show output; `.capture()` is for output that the script uses.

Use `cli` when you need command-builder features. Output forwards by default:

```python
cli.python3('-c', 'print(open("x").read())').cwd('/tmp').run()
cli.command('python3', '-c', 'print(open("x").read())').cwd('/tmp').run()
cli.python3('-c', 'print(open("x").read())').in_('/tmp').run()  # legacy alias
cli.python3('-c', 'import os; print(os.environ["NAME"])').env('NAME', 'value').run()
cli.python3('-c', 'import os; print(os.environ)').env_clear().env('NAME', 'value').run()
cli.python3('-c', 'import sys; print(sys.stdin.read())').input('hello').run()
cli.python3('-c', 'import sys; sys.stdout.write(sys.stdin.read().upper())').input('hello').output('out.txt').run()
cli.python3('-c', 'print(123)').timeout(5).run()
cli.python3('-c', 'print(123)').timeout(None).run()  # no timeout

result = cli.python3('-c', 'print(123)').capture().run()
result.stdout
result.exit_code

producer = cli.python3('-c', 'print("hello")')
consumer = cli.python3('-c', 'import sys; print(sys.stdin.read().upper())')
consumer.input(producer).run()
consumer.stdin_from(producer).run()  # legacy alias
producer.pipe_to(consumer).text()  # pipe_to already returns a captured result

stderr_producer = cli.python3('-c', 'import sys; print("warning", file=sys.stderr)')
consumer.stdin_from(stderr_producer.stderr_stream()).run()
```

`env(name, value)` and `env(dict)` add or override environment variables.
Commands inherit `os.environ` by default. Use `env_inherit(False)` or
`env_clear()` to run with only explicit overrides, or an empty environment when
no overrides are set. Commands without an explicit stdin source receive EOF;
they never inherit Pyrun's JSONL/MCP protocol input stream. Use
`.stdin_text(...)` or another stdin helper when input is required.

`input(source, stream='stdout')` accepts another `CommandBuilder`, a
`CommandStream` from `.stream()`, `.stdout_stream()`, or `.stderr_stream()`, an
existing `CommandResult`, or plain `str`/`bytes`. Builder and stream sources run
when the downstream command runs. `stdin_from(...)` remains as a legacy alias.
Upstream non-zero exits do not raise by default; the downstream
`CommandResult.upstream_results` tuple records upstream
`stdout`, `stderr`, and `exit_code` evidence. `.output(path).run()` truncates the
resolved path before process output begins and writes stdout bytes unchanged as
they arrive. The stdout goes only to the file; stderr still shows. Forwarded and captured text normalizes newlines and replaces invalid
byte sequences with `�`. A stdout piped into another command, `bytes` input and
`stdin_file` pass bytes unchanged.
`.tee(path)`, `.stderr_to_file(path)` and `.combined_to_file(path)` require `.run()` and write their files when the command ends.
A script that does not start such a command ends with an error.
`.output(path).spawn()` gives the child the stdout file directly. `.wait()` reads the file back.
Use `.wait()` in this call to let a spawned command finish. Pi can move long calls to the background.
At script end the runner names and stops each remaining spawned process group, even with file redirects.
It sends `SIGTERM`, then `SIGKILL` after a short grace period. Sessions made with `tools.tmux` stay alive.

`.run()` keeps at most 64 Mi characters of each stream in memory. Beyond that,
the stream goes to `/var/tmp/pyrun-<stream>-*.log`, and the returned
text is the first 64 Mi characters plus a
`[pyrun: stdout truncated to ... characters; full stdout: <path>]` line.
The spill file keeps at most 1 Gi characters; pyrun drains the rest without
keeping it, and the line then reads `first <n> characters of stdout: <path>`.
A failed spill write raises the `OSError` after the command exits. Each
`pyrun-jsonl` start and each new spill delete your unlocked spill files older
than 1 hour, and the oldest ones while all together are larger than
2 GiB. The end of an evaluation deletes its spill files whose path is not in the
result.

### tmux-backed command sessions

Use `cli.command(...).tmux(name).spawn()` to run a command in a named tmux
session:

```python
handle = cli.command("python3", "-c", "print('ready')").tmux("worker").spawn()
```

Pyrun reuses an existing named session, keeps it alive after commands finish,
and queues commands submitted to the same session sequentially. `handle.read()`
can return incrementally captured output before completion; `wait()` returns the
final `CommandResult`, while `poll()`, `kill()`, `text()`, `lines()`, and `json()`
provide process/result helpers. This requires the `tmux` executable. Output is
captured from the terminal pane as combined stdout/stderr, and composed stdin
via `.input()`/`.stdin_from()` is unsupported for tmux commands.

## Hostrun Feature Parity

| Hostrun feature area | Pyrun status | Notes and caveats |
| --- | --- | --- |
| Persistent sessions | Implemented | `SessionStore` keeps sessions keyed by `session_id`; omitted IDs use `default`. |
| `ctx` scratch state | Implemented | Persistent dict-like object with attribute access. Python objects stay live in-process. |
| Host cwd and `cd` | Implemented | `host.cwd()` and `host.cd(path)` persist per session; relative helpers resolve against that cwd. |
| Filesystem helpers | Partial | Read/write/exists/remove/glob/open plus JSON, JSONL, CSV, TSV, and TOML-read support. Evaluations can import pinned PyYAML 6.0.3 as `yaml`; `fs.open` does not parse YAML. |
| `tools.file.replace` / `patch` | Implemented | Exact replacement and unified-diff hunk application are present; deletion patches are rejected. |
| Temporary files/directories | Implemented | `tmp.file()` and `tmp.dir()` create cleanup-capable handles; pending approval gates create/write/cleanup side effects. |
| Command execution / builder | Partial | `run.<program>` is the preferred immediate-execution API. `cli.<program>` returns advanced builders with chainable `.cwd()`, `.input()`, `.output()`, `.env()`, `.timeout()`, capture helpers, redirects, and JSON/text/line helpers. Hostrun stream-selector syntax is not mirrored. |
| Spawn and pipeline helpers | Partial | `.spawn()` returns process handles; tmux-backed handles reuse persistent named sessions and queue sequentially, but capture terminal-combined output and reject composed stdin. Pipeline helpers are capture-then-feed composition, not OS pipe FD streaming. |
| HTTP and sessions | Partial | Stdlib `urllib` request builders, response helpers, `to_file`, base URL, and shared headers exist. No retry, cookie jar, TLS option, or streaming support yet. |
| `tools.read_web` | Partial | Uses external `w3m` for static HTTP/HTTPS text extraction with numbered link references. Requests identity-encoded responses and rejects non-zero exits or zero-exit navigation diagnostics when no page text exists. Requires `w3m`; no JavaScript, authenticated Chromium, fallback, or caller headers. |
| `rg`, `fd`, and `sqlite` wrappers | Partial | Pure-Python subsets cover common search/discovery/query flows; they are not full CLI-compatible facades. |
| `kubectl` wrapper | Implemented | Builds `kubectl get` argv with namespace, selector, all-namespaces, name, and output options. |
| Tool wrappers | Partial | Thin builders exist for sudo/authsudo, PowerShell, SSH, browser-cli, git, GitHub, and tmux. They do not install/probe tools and most return builders until `.run()`/`.text()`/`.json()`. |
| Structured helpers | Partial | `text`, `seq`, `obj`, and `hr(...)` cover common shaping operations. Python cannot patch builtins like Hostrun patches JS prototypes. |
| JSONL adapter | Implemented | One JSON request per line, persistent sessions, validation errors, JSON-compatible helper serialization, default auto-approve. |
| MCP stdio server | Implemented | Newline-delimited `initialize`, `ping`, `tools/list`, and `tools/call` with `pyrun_eval`. Default auto-approve. Registered in Claude Code as `pyrun` (replaces `hostrun`). |
| Approval mode | Partial | Library callers can choose pending approval; helper-mediated side effects return `needs_approval`. There is no approval resume protocol in JSONL/MCP yet. |
| Sandboxing | Not implemented | Approval gating is not sandboxing. Arbitrary Python executes in-process unless an external sandbox/restriction is supplied. |
| Docs and caveats | Partial | This prototype documents implemented slices and known gaps, but Hostrun remains the fuller reference surface. |

## Sandbox and Approval Caveats

Pyrun separates approval gating from sandboxing:

- **Approval gating** is a helper-level policy. In pending mode, Pyrun helpers
  such as `fs.write`, command `.run()`/`.spawn()`, HTTP execution, downloads,
  temporary-file operations, and `tools.file.replace`/`patch` writes return a
  `needs_approval` result instead of performing the side effect.
- **Sandboxing** would be an OS/runtime boundary that prevents arbitrary user
  code from reaching the host directly. Pyrun does not provide that boundary.

Current stance:

- The Python runtime evaluates arbitrary Python in-process in auto-approve mode.
- Pending approval prevents helper-mediated side effects, but it is not a
  security boundary. If arbitrary code can import stdlib or bundled dependency
  modules, or access objects that expose `os`, `subprocess`, file descriptors, or
  network APIs, it
  can bypass helper approval unless the caller also restricts or sandboxes the
  execution environment.
- The JSONL adapter and MCP stdio server default to auto-approve to match the
  spawned `hostrun-mcp` style where the outer harness owns tool-call approval.
  Library callers can still use `SessionStore.pending_approval()` when they need
  helper-level intent collection.
- Pyrun cannot safely sandbox arbitrary Python with the standard library and
  bundled dependencies.

Future sandbox options, none implemented yet:

- run evaluations in a subprocess and destroy/recreate it after limits or denial;
- restrict filesystem and process visibility with namespaces/seccomp/cgroups;
- launch the subprocess under an external sandbox such as `bwrap`;
- expose only explicit host capabilities across the process boundary and keep
  arbitrary code away from host filesystem, process, and network authority.

## Differences from Hostrun

- Runtime language is Python instead of QuickJS JavaScript.
- Approval gating exists for runtime helper side effects, but it is not a
  sandbox. Python code itself still executes in-process and is not isolated;
  malicious code can use Python stdlib APIs directly unless the caller provides
  an external sandbox.
- Helpers are simple Python objects and namespaces, not JS proxies or patched
  builtins. Use `text.lines(value)` or `hr(value).lines()` instead of JS-style
  prototype methods on every string/list/object.
- Statement evaluation returns the final trailing expression when present.
- Print output is captured as `console` lines in completed results.
- HTTP uses stdlib `urllib.request`; no retry, cookie jar, or streaming support
  exists yet. `tools.read_web` is a separate `w3m`-backed static-page reader with
  fixed browser-style defaults and no JavaScript/authenticated Chromium path.
- Filesystem helpers cover the first structured-data slice only. Evaluations
  can import pinned PyYAML 6.0.3 as `yaml`; `fs.open` does not parse YAML.
- `fd`, `rg`, and `sqlite` are pure-Python parity wrappers, not subprocess
  facades. They intentionally cover a small Hostrun-like subset and do not
  implement full `fd`, ripgrep, or sqlite CLI behavior.
- Tool command wrappers are thin argv builders around local CLIs. They do not
  install or probe external tools, and most wrappers do not execute until callers
  explicitly call `.run()`, `.text()`, `.json()`, etc. `tools.git.status()` and
  `tools.git.commit()` are the exceptions because they are execution helpers.
- Command pipeline helpers are capture-then-feed composition, not OS pipe file
  descriptor streaming. The full upstream output is captured before the
  downstream command starts.

## Examples

```python
fs.write_json('data.json', {'ok': True})
fs.open('data.json')

fs.write_csv('items.csv', [{'name': 'apple'}, {'name': 'pear', 'count': 2}])
fs.open('items.csv')

tools.file.replace('note.txt', {'from': 'old', 'to': 'new', 'occurrence': 1})
tools.file.patch('note.txt', '@@ -1 +1 @@\n-old\n+new\n')
tools.file.patch('''--- a/note.txt
+++ b/note.txt
@@ -1 +1 @@
-old
+new
''')

f = tmp.file(prefix='pyrun-', suffix='.jsonl')
f.write_jsonl([{'id': 1}, {'id': 2}])
fs.open(str(f))
f.cleanup()

http.get('http://127.0.0.1:8000/status').text()
http.post('http://127.0.0.1:8000/items', {'json': {'name': 'apple'}}).json()
client = http.session({'base_url': 'http://127.0.0.1:8000', 'headers': {'X-App': 'pyrun'}})
client.get('/status', {'headers': {'X-Trace': '1'}}).json()

page = tools.read_web('https://example.com/article')
page.url
page.text
page.truncated
short_page = tools.read_web(
    'https://example.com/article',
    {'width': 100, 'timeout': 10, 'max_chars': 20_000},
)

fd.find('*.py', {'root': 'src', 'glob': True, 'extension': 'py'})
fd.files('src')
fd.dirs('.', {'hidden': True})

rg.search('TODO', ['src'], {'ignore_case': True}).lines()
rg.files('TODO', ['src'])
rg.matches('TODO', ['src'], {'fixed': True})

sqlite.query('scratch.db', 'CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)')
sqlite.query('scratch.db', "INSERT INTO items (name) VALUES ('apple')")
sqlite.query('scratch.db', 'SELECT id, name FROM items')

kubectl.get('pods', {'namespace': 'prod'})
tools.browser.open('https://example.test')
tools.sudo(cli.systemctl('restart', 'example.service'))
tools.powershell('Write-Output hello')
remote = tools.ssh({'host': 'server.test', 'user': 'alice', 'port': 2222})
remote.run(cli.echo('hello'))
tools.github.pr_view(12, {'json': ['number', 'title']})
tools.tmux.open('scratch')

text.lines('a\nb\nc', 2, 3)
text.range('a\nb\nc', 2)
text.json_lines('{"a":1}\n{"a":2}\n')
seq.where([{'kind': 'fruit'}, {'kind': 'veg'}], {'kind': 'fruit'})
seq.select([{'name': 'apple', 'count': 2}], 'name')
obj.rename({'name': 'apple'}, {'name': 'label'})
hr([{'count': 2}, {'count': 3}]).where(lambda row: row['count'] > 2).select('count')
```

## Tests

```sh
python -m unittest
```

The test runner uses the standard-library `unittest` module; tests also
require declared runtime dependencies such as PyYAML 6.0.3.
