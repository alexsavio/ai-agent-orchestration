#!/usr/bin/env python3
"""Delegate agy shell commands to the shared Bash guard."""

import datetime
import json
import subprocess
import sys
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


def string_arg(value):
    if not isinstance(value, str):
        raise ValueError("invalid string argument")
    stripped = value.strip()
    if stripped.startswith('"') and stripped.endswith('"'):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return value


def path_arg(value):
    path = string_arg(value)
    stripped = path.strip()
    if (
        not stripped
        or path != stripped
        or (stripped.startswith("'") and stripped.endswith("'"))
        or any(char in path for char in '"\0\r\n')
        or urlsplit(path).scheme
    ):
        raise ValueError("invalid path argument")
    return path


def working_directory(data, requested):
    if requested is not None:
        requested = path_arg(requested)
        if Path(requested).is_absolute():
            return requested

    cwd = data.get("cwd")
    if cwd is None:
        workspaces = data.get("workspacePaths", [])
        if not isinstance(workspaces, list):
            raise ValueError("invalid workspacePaths")
        cwd = workspaces[0] if workspaces else None
    cwd = path_arg(cwd)
    return str(Path(cwd) / requested) if requested is not None else cwd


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
        action = string_arg(args["Action"])
        if not action.strip() or '"' in action:
            raise ValueError("invalid task action")
        if action != "send_input":
            return None
        command = args["Input"]
        requested_cwd = None
    else:
        return None

    command = string_arg(command)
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
        payload = bash_input(data)
        if payload is None:
            return
        failure_reason = GUARD_ERROR
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(GUARD), "--strict-errors"],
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
