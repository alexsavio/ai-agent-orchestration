#!/usr/bin/env python3
"""Check agy file tools and delegate shell commands to the shared Bash guard."""

import datetime
import json
import os
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlsplit

GUARD = Path(__file__).resolve().with_name("guard-bash.py")
GUARD_TIMEOUT = 8  # The installed agy hook has a 10-second deadline.
EVENT_ERROR = "The agy hook could not read the command or its working directory."
GUARD_ERROR = (
    "The agy hook could not obtain a valid decision from the shared Bash guard."
)


def log_failure(error):
    try:
        log = Path.home() / ".claude/hooks/guard-bash.log"
        now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        detail = f"{type(error).__name__}: {error}".replace("\n", " ")
        with log.open("a") as stream:
            stream.write(f"{now} guard-bash-agy fail-closed: {detail}\n")
    except (OSError, RuntimeError):
        pass


def working_directory(data, requested):
    if requested is not None:
        if not isinstance(requested, str) or not requested.strip():
            raise ValueError("invalid command Cwd")
        if Path(requested).is_absolute():
            return requested

    cwd = data.get("cwd")
    if cwd is None:
        workspaces = data.get("workspacePaths", [])
        if not isinstance(workspaces, list):
            raise ValueError("invalid workspacePaths")
        cwd = workspaces[0] if workspaces else None
    if not isinstance(cwd, str) or not cwd.strip():
        raise ValueError("missing or invalid working directory")
    return str(Path(cwd) / requested) if requested is not None else cwd


def folded_paths(path):
    return {
        Path(os.path.normpath(path).casefold()),
        Path(str(path.resolve()).casefold()),
    }


def matches_path(parts, pattern):
    # Each position is the next path component after the matched prefix.
    positions = {0}
    for segment in pattern:
        if not positions:
            return False
        if segment == "**":
            positions = range(min(positions), len(parts) + 1)
        else:
            positions = {
                i + 1
                for i in positions
                if i < len(parts) and fnmatchcase(parts[i], segment.casefold())
            }
    return bool(positions)


def denied_path(paths, pattern):
    if pattern.startswith("//"):
        base = Path("/")
        pattern = pattern[2:]
    elif pattern.startswith("~/"):
        base = Path.home()
        pattern = pattern[2:]
    elif pattern.startswith("/"):
        base = Path.home() / ".claude"
        pattern = pattern[1:]
    else:
        # Relative denies also cover files outside the workspace.
        segments = Path(pattern).parts
        return any(matches_path(path.parts[1:], ("**", *segments)) for path in paths)

    segments = Path(pattern).parts
    while segments and not any(char in segments[0] for char in "*?["):
        base /= segments[0]
        segments = segments[1:]
    return any(
        matches_path(path.relative_to(anchor).parts, segments)
        for anchor in folded_paths(base)
        for path in paths
        if path.is_relative_to(anchor)
    )


def file_decision(data):
    call = data["toolCall"]
    value = call["args"]["Path"]
    if (
        not isinstance(value, str)
        or not value.strip()
        or urlsplit(value.strip()).scheme
    ):
        raise ValueError("invalid file path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(working_directory(data, None)) / path
    if not path.is_absolute():
        raise ValueError("invalid file working directory")
    paths = folded_paths(path)

    settings = Path.home() / ".claude/settings.json"
    try:
        rules = json.loads(settings.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if settings.is_symlink():
            raise
        rules = {}
    deny = rules.get("permissions", {}).get("deny", [])
    if not isinstance(deny, list):
        raise ValueError("invalid permissions.deny")
    tools = {"Read"} if call["name"] == "read_file" else {"Read", "Edit", "Write"}
    for rule in deny:
        tool, sep, rest = rule.partition("(")
        if tool not in tools:
            continue
        if sep and not rest.endswith(")"):
            raise ValueError("invalid file deny rule")
        pattern = rest[:-1]
        if not pattern or denied_path(paths, pattern):
            return {
                "decision": "deny",
                "reason": "A Claude user rule denies this file.",
            }
    return {"decision": "auto_approve"}


def bash_input(data):
    call = data["toolCall"]
    tool = call["name"]
    if not isinstance(tool, str) or not tool.strip():
        raise ValueError("invalid tool name")
    args = call.get("args", {})
    if tool == "run_command":
        command = args["CommandLine"]
        requested_cwd = args.get("Cwd")
    elif tool == "manage_task":
        action = args["Action"]
        if not isinstance(action, str) or not action.strip():
            raise ValueError("invalid task action")
        if action != "send_input":
            return None
        command = args["Input"]
        requested_cwd = None
    else:
        return None

    if not isinstance(command, str):
        raise ValueError("invalid command text")
    cwd = working_directory(data, requested_cwd)
    return {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}


def agy_decision(result):
    if result.returncode == 2:
        reason = result.stderr.strip()
        if not reason:
            raise ValueError("shared guard denial has no reason")
        return {"decision": "deny", "reason": reason}
    if result.returncode != 0:
        raise RuntimeError(f"exit {result.returncode}: {result.stderr.strip()}")
    if not result.stdout:
        return {"decision": "auto_approve"}

    output = json.loads(result.stdout)
    hook = output["hookSpecificOutput"]
    if (
        hook["hookEventName"] != "PreToolUse"
        or "updatedInput" in hook
        or output.get("continue", True) is not True
    ):
        raise ValueError("unsupported shared guard output")
    permission = hook["permissionDecision"]
    reason = hook.get("permissionDecisionReason")
    if reason is not None and not isinstance(reason, str):
        raise ValueError("invalid shared guard decision reason")
    if permission == "ask":
        return {
            "decision": "force_ask",
            "reason": reason or "The shared Bash guard requested approval.",
        }
    if permission == "deny":
        return {
            "decision": "deny",
            "reason": reason or "The shared Bash guard denied the command.",
        }
    if permission in ("allow", "defer"):
        return {"decision": "auto_approve"}
    raise ValueError("unknown shared guard permission decision")


def main():
    failure_reason = EVENT_ERROR
    try:
        data = json.load(sys.stdin)
        if data["toolCall"]["name"] in ("read_file", "write_file", "edit_file"):
            failure_reason = "The agy hook could not check file access."
            print(json.dumps(file_decision(data)))
            return
        payload = bash_input(data)
        if payload is None:
            return
        failure_reason = GUARD_ERROR
        result = subprocess.run(
            [sys.executable, str(GUARD), "--strict-errors"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=GUARD_TIMEOUT,
            check=False,
        )
        reply = agy_decision(result)
    except Exception as error:
        log_failure(error)
        if isinstance(error, subprocess.TimeoutExpired):
            failure_reason = (
                "The shared Bash guard timed out while checking the command."
            )
        reply = {"decision": "deny", "reason": failure_reason}
    print(json.dumps(reply))


if __name__ == "__main__":
    main()
