"""Ask the Pi server whether a command waits for an approval of the user."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

IO_TIMEOUT_SECONDS = 2.0


def process_start_time(pid: int) -> int:
    """Field 22 of /proc/PID/stat; the program name in field 2 can contain spaces and parentheses."""
    stat = Path(f"/proc/{pid}/stat").read_text()
    return int(stat.rpartition(")")[2].split()[19])


def is_approval_pending(pid: int) -> bool:
    """True when `pid` or a process below it waits for an answer. Without a Pi server nothing waits."""
    try:
        request = {"pendingBelow": pid, "startTime": process_start_time(pid)}
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(IO_TIMEOUT_SECONDS)
            connection.connect(f"\0pi-approve-{os.getuid()}")
            connection.sendall(json.dumps(request).encode() + b"\n")
            with connection.makefile("rb") as replies:
                reply = json.loads(replies.readline(4096))
    except (OSError, ValueError):
        return False
    return isinstance(reply, dict) and reply.get("status") == "pending"
