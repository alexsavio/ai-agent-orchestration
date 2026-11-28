"""Read and validate native Claude peer addresses."""

import json
import os
import stat
from pathlib import Path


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
