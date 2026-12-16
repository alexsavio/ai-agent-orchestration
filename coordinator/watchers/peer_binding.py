"""Read and validate native Claude peer addresses."""

import json
import os
import re
import socket
import stat
from pathlib import Path

from status_file import unfenced_lines

PARKED_WORKSPACE = re.compile(r"Paused: parked workspace=([A-Za-z0-9_-]+)[ \t]*")


def parked_workspaces(status_dir):
    workspaces = set()
    for path in status_dir.glob("*.md"):
        try:
            lines = path.read_text().splitlines()
        except (OSError, ValueError):
            continue
        for line in unfenced_lines(lines):
            if match := PARKED_WORKSPACE.fullmatch(line):
                workspaces.add(match[1])
    return workspaces


def binding_data(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise ValueError("binding must be an owned regular mode-0600 file")
    value = json.loads(path.read_text())
    pid = int(value["pid"])
    if not value["session_id"] or not value["token"]:
        raise ValueError("missing identity/auth")
    socket_path = Path(value["socket"])
    if socket_path.name != f"{pid}.sock" or socket_path.parent not in (
        Path("/tmp/cc-socks"),
        Path(f"/tmp/cc-socks-{os.getuid()}"),
    ):
        raise ValueError("not a native peer address")
    return value


def owns_session(value):
    session = json.loads(
        (Path.home() / ".claude/sessions" / f"{int(value['pid'])}.json").read_text()
    )
    if not isinstance(session, dict):
        raise ValueError("session file is not an object")
    if (
        value["session_id"] != session.get("sessionId")
        or value["proc_start"] != session.get("procStart")
        or value["socket"] != session.get("messagingSocketPath")
    ):
        raise ValueError("session binding changed; owner must rebind")


def binding(path):
    value = binding_data(path)
    os.kill(int(value["pid"]), 0)
    owns_session(value)
    return Path(value["socket"]), value["token"]


def send_to_socket(path, token, message):
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("socket is not an owned socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(5)
        stream.connect(str(path))
        frames = [
            {"type": "auth", "token": token},
            {"type": "user", "message": {"role": "user", "content": message}},
        ]
        stream.sendall(
            ("\n".join(json.dumps(frame) for frame in frames) + "\n").encode()
        )
        stream.shutdown(socket.SHUT_WR)
