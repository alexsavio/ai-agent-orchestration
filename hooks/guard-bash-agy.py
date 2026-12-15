#!/usr/bin/env python3
"""Check agy file tools and delegate shell commands to the shared Bash guard."""

import datetime
import json
import os
import re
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


PROTECTED_DIRS = {
    ".gemini",
    ".git",
    ".vscode",
    ".idea",
    ".husky",
    ".cargo",
    ".devcontainer",
    ".yarn",
    ".mvn",
}
PROTECTED_FILES = {
    ".gitconfig",
    ".gitmodules",
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".bash_aliases",
    ".bash_logout",
    ".zshrc",
    ".zprofile",
    ".zshenv",
    ".zlogin",
    ".zlogout",
    ".profile",
    ".envrc",
    ".npmrc",
    ".yarnrc",
    ".yarnrc.yml",
    ".pnp.cjs",
    ".pnp.loader.mjs",
    ".pnpmfile.cjs",
    "bunfig.toml",
    ".bunfig.toml",
    ".bazelrc",
    ".bazelversion",
    ".bazeliskrc",
    ".pre-commit-config.yaml",
    "lefthook.yml",
    "lefthook.yaml",
    ".lefthook.yml",
    ".lefthook.yaml",
    "gradle-wrapper.properties",
    "maven-wrapper.properties",
    ".devcontainer.json",
    ".ripgreprc",
    "pyrightconfig.json",
    ".mcp.json",
    ".claude.json",
}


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


def denied_path(paths, pattern, roots):
    if pattern.startswith("//"):
        base = Path("/")
        pattern = pattern[2:]
    elif pattern.startswith("~/"):
        base = Path.home()
        pattern = pattern[2:]
    elif pattern.startswith("/"):
        base = roots[0] if roots else Path.home() / ".claude"
        pattern = pattern[1:]
    elif roots:
        parts = Path(pattern).parts
        if len(parts) == 1 or (len(parts) == 2 and parts[1] == "**"):
            pattern = "**/" + pattern
        return any(matches_from(paths, root, pattern) for root in roots)
    else:
        # Relative user denies also cover files outside the workspace.
        segments = Path(pattern).parts
        return any(matches_path(path.parts[1:], ("**", *segments)) for path in paths)

    return matches_from(paths, base, pattern)


def matches_from(paths, base, pattern):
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


def local_settings_root(cwd):
    if os.name == "nt":
        return cwd
    directory = cwd.resolve()
    for root in (directory, *directory.parents):
        try:
            marker = (root / ".git").stat()
        except FileNotFoundError:
            continue
        if marker.st_uid != os.getuid():
            return cwd
        if (root / ".git").is_file():
            common = subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(root),
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                ],
                env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                stderr=subprocess.PIPE,
                text=True,
                timeout=3,
            )
            git_dir = Path(common.rstrip("\n"))
            if git_dir.name == ".git":
                root = git_dir.parent
        if root == Path.home().resolve():
            return cwd
        for entry in (root, root / ".git", root / ".claude"):
            try:
                if entry.stat().st_uid != os.getuid():
                    return cwd
            except FileNotFoundError:
                continue
        return root
    return cwd


def settings_deny(settings, paths, tools, roots=()):
    try:
        rules = json.loads(settings.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if settings.is_symlink():
            raise
        rules = {}
    deny = rules.get("permissions", {}).get("deny", [])
    if not isinstance(deny, list):
        raise ValueError("invalid permissions.deny")
    for rule in deny:
        tool, sep, rest = rule.partition("(")
        if tool not in tools:
            continue
        if sep and not rest.endswith(")"):
            raise ValueError("invalid file deny rule")
        pattern = rest[:-1]
        if not pattern or denied_path(paths, pattern, roots):
            return True
    return False


def protected_path(path, local_root, workspaces):
    depth = max(
        (len(root.parts) for root in workspaces if path.is_relative_to(root)),
        default=0,
    )
    parts = path.parts[depth:]
    if not parts:
        return False
    if parts[-1] in PROTECTED_FILES or PROTECTED_DIRS.intersection(parts):
        return True
    for i, part in enumerate(parts):
        if parts[i : i + 2] in (
            (".config", "git"),
            (".agents", "hooks.json"),
            (".agents", "plugins"),
        ):
            return True
        if part != ".claude":
            continue
        tail = parts[i + 1 :]
        if len(tail) >= 3 and tail[0] == "worktrees":
            continue
        if path.suffix == ".md" and len(tail) >= 3:
            if tail[0] in ("agent-memory", "agent-memory-local"):
                continue
            if tail[0] == "projects" and tail[2] == "memory":
                project = re.sub(r"[^a-zA-Z0-9]", "-", str(local_root))
                memory = Path.home() / ".claude/projects" / project / "memory"
                if any(path.is_relative_to(base) for base in folded_paths(memory)):
                    continue
        return True
    return False


def file_decision(data):
    call = data["toolCall"]
    value = path_arg(call["args"]["Path"])
    cwd = Path(working_directory(data, None))
    workspaces = data.get("workspacePaths", [])
    if not isinstance(workspaces, list):
        raise ValueError("invalid workspacePaths")
    roots = (cwd, *(Path(path_arg(root)) for root in workspaces))
    if not all(root.is_absolute() for root in roots):
        raise ValueError("invalid file working directory")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = cwd / path
    paths = folded_paths(path)

    local_root = local_settings_root(cwd)
    user = Path.home() / ".claude/settings.json"
    shared = cwd / ".claude/settings.json"
    local = local_root / ".claude/settings.local.json"
    writing = call["name"] != "read_file"
    if writing:
        reports = {
            home / ".claude/worker-reports" for home in folded_paths(Path.home())
        }
        anchors = {
            anchor
            for root in roots
            for anchor in folded_paths(root)
            if not protected_path(anchor, local_root, reports)
        }
        gemini = Path.home() / ".gemini"
        kit = Path(str(GUARD.resolve().parents[1]).casefold())
        protected_files = (
            user,
            shared,
            local,
            gemini / "config/hooks.json",
            gemini / "config/plugins/ai-agent-orchestration/hooks.json",
            gemini / "antigravity-cli/settings.json",
        )
        config = Path(str(gemini.resolve()).casefold())
        if (
            any(path.is_relative_to(base) for base in (config, kit) for path in paths)
            or any(
                protected_path(candidate, local_root, anchors) for candidate in paths
            )
            or any(paths & folded_paths(file) for file in protected_files)
        ):
            return {"decision": "deny", "reason": "This path is protected."}

    tools = {"Read", "Edit", "Write"} if writing else {"Read"}
    if (
        settings_deny(user, paths, tools)
        or settings_deny(shared, paths, tools, roots)
        or settings_deny(local, paths, tools, roots)
    ):
        return {"decision": "deny", "reason": "A Claude rule denies this file."}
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
        if data["toolCall"]["name"] in ("read_file", "write_file", "edit_file"):
            failure_reason = "The agy hook could not check file access."
            print(json.dumps(file_decision(data)))
            return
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
