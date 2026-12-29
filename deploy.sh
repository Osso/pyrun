#!/usr/bin/env sh
# Install pyrun as a uv tool. An installed one is updated in place: `uv tool install --force`
# removes it before the build, and running Pi sessions then find no pyrun-jsonl for seconds.
set -eu
cd "$(dirname "$0")"
python=$(uv tool dir)/pyrun/bin/python
if [ -x "$python" ]; then
    uv pip install --python "$python" --reinstall-package pyrun .
else
    uv tool install .
fi
