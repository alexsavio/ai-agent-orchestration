#!/usr/bin/env python3
"""agy PreToolUse hook: runs guard-bash.py on a run_command line or on the text
a manage_task send_input types into a running command.
A deny prints {"decision": "deny", "reason": ...}; a pass prints nothing: agy reads
"{}" as a deny. Errors fail open, except on a BypassSandbox run_command.
A BypassSandbox run_command that is not one simple listed command prints
{"decision": "force_ask", ...}; so does any error on that path.
"""

import datetime
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

GUARD = Path(__file__).resolve().parent / "guard-bash.py"
GUARD_TIMEOUT = 8  # seconds; the agy hook timeout is 10
ORCH_ROOT = Path(__file__).resolve().parents[1]
ORCH_TOOLS = ("orch-signal", "orch-signal-agy", "heavy-slot", "github-write")
# None: any arguments; a dict: the next word must be one of its keys.
# heavy-slot take: the command after -- must itself be listed.
BYPASS_LIST = {
    "orch-signal": None,
    "orch-signal-agy": None,
    "github-write": None,  # its gh arguments are checked against "gh"
    "heavy-slot": dict.fromkeys(("count", "list", "stop")),
    "herdr": {
        "pane": dict.fromkeys(
            ("get", "list", "read", "layout", "current", "id", "report-metadata")
        ),
        "workspace": dict.fromkeys(("get", "list", "report-metadata")),
        "tab": dict.fromkeys(("list",)),
        "agent": dict.fromkeys(("list", "get", "read", "wait")),
    },
    "git": dict.fromkeys(("add", "commit", "push")),
    "gh": {
        **dict.fromkeys(("pr", "issue", "api")),
        "run": dict.fromkeys(("list", "view", "watch")),
    },
}
UNQUOTED_STOPS = set(";&|<>()#{}")
HEAVY_SLOT_OPTIONS = ("--wait-max", "--note")
EXPANDING_CHARS = set("$*?[]~")
GH_READ_BOOLEAN_SHORTS = {
    ("pr", "view"): "c",
    ("pr", "list"): "d",
    ("pr", "diff"): "",
    ("pr", "checks"): "",
    ("issue", "view"): "c",
    ("issue", "list"): "",
    ("run", "view"): "v",
    ("run", "list"): "a",
}
FORCE_ASK_REASON = (
    "Outside the terminal sandbox, the guard asks for every command except one "
    "simple listed command: orch-signal, orch-signal-agy, github-write with listed "
    "gh arguments, heavy-slot (take only with a listed command after --), herdr "
    "read and report-metadata subcommands, git add|commit|push, gh pr|issue|api "
    "and gh run list|view|watch, with no redirect, pipe, chain, comment, brace, $ "
    "or backtick outside single quotes, backslash, second line, -c or -e. For gh, "
    "web flags and explicit URLs or repositories on other hosts also require approval. "
    "Approve this command only if you expect it."
)
GUARD_ERROR_REASON = (
    "The Bash guard could not read or check this command outside the terminal "
    "sandbox; approve it only if you expect it."
)


def log_failure(exc, command=None, kind="fail-open"):
    try:
        line = f"{datetime.datetime.now().astimezone().isoformat(timespec='seconds')} guard-bash-agy {kind}: {type(exc).__name__}: {exc}"
        if isinstance(command, str):
            line += f" command={command[:200]!r}"
        with (Path.home() / ".claude/hooks/guard-bash.log").open("a") as f:
            f.write(line.replace("\n", " ") + "\n")
    except Exception:
        pass


def simple_words(command):
    """Words of one simple command; None on an unquoted operator, brace or #, a $ or
    backtick outside single quotes, a backslash or a line break."""
    if any(c in command for c in "\n\r\\"):
        return None
    quote = None
    for c in command:
        if quote == "'":
            if c == "'":
                quote = None
        elif c in "`$":
            return None
        elif quote == '"':
            if c == '"':
                quote = None
        elif c in "'\"":
            quote = c
        elif c in UNQUOTED_STOPS:
            return None
    return shlex.split(command)


def program_name(word):
    if "/" not in word:
        return word
    name = word.rsplit("/", 1)[1]
    bins = (ORCH_ROOT, Path(os.path.expanduser("~")) / ".local/bin")
    if name not in ORCH_TOOLS or word not in (str(d / name) for d in bins):
        return None
    if os.path.realpath(word) == os.path.realpath(ORCH_ROOT / name):
        return name
    return None


def heavy_slot_child(words):
    """The command heavy-slot take runs; None for any other command or a take this parser rejects."""
    if len(words) < 2 or program_name(words[0]) != "heavy-slot" or words[1] != "take":
        return None
    args = words[2:]
    i = 1
    while i < len(args) and args[i] in HEAVY_SLOT_OPTIONS:
        i += 2
    if i >= len(args) or args[i] != "--" or not args[i + 1 :]:
        return None
    if any(c in word for word in args[:i] for c in EXPANDING_CHARS):
        return None
    return args[i + 1 :]


def github_write_args(args):
    """gh arguments behind github-write's --timeout, or None."""
    args = args[:]
    while args and args[0].startswith("-"):
        option = args.pop(0)
        if option == "--timeout" and args:
            value = args.pop(0)
        elif option.startswith("--timeout="):
            value = option.split("=", 1)[1]
        else:
            return None
        if not value.isdigit():
            return None
    return args


def listed_gh_options(args):
    subcommand = tuple(args[:2])
    boolean_shorts = GH_READ_BOOLEAN_SHORTS.get(subcommand)
    for i, word in enumerate(args):
        _, scheme_sep, address = word.partition("://")
        if scheme_sep and (
            "://" in address or urlsplit("//" + address).hostname != "github.com"
        ):
            return False

        if word.startswith("--"):
            name, _, value = word.partition("=")
        elif word.startswith("-"):
            short = word[1:]
            if boolean_shorts is None:
                # For other subcommands, the guard cannot tell a bundle from an attached value.
                flags = short.split("=", 1)[0]
                if flags[:1] not in ("R", "w") and any(c in flags for c in "Rw"):
                    return False
            elif boolean_shorts:
                short = short.lstrip(boolean_shorts)
            if short.startswith("w") and subcommand == ("run", "list"):
                continue  # -w selects the workflow here.
            name = {"R": "--repo", "w": "--web"}.get(short[:1])
            value = short[1:].removeprefix("=")
        else:
            continue
        if name == "--web":
            return False
        if name == "--repo":
            if not value and i + 1 < len(args):
                value = args[i + 1]
            if value.startswith(
                (
                    "https://",
                    "http://",
                    "ssh://",
                    "git://",
                    "git+ssh://",
                    "git+https://",
                )
            ):
                continue
            if value.startswith("git@"):
                host = value.removeprefix("git@").partition(":")[0]
            elif value.count("/") >= 2:
                host = value.split("/", 1)[0]
            else:
                continue
            if host.lower() != "github.com":
                return False
    return True


def listed_words(words):
    if not words or any(w in ("-c", "-e") for w in words[1:]):
        return False
    program = program_name(words[0])
    if program == "gh" and not listed_gh_options(words[1:]):
        return False
    if program == "github-write":
        gh = github_write_args(words[1:])
        return gh is not None and listed_words(["gh", *gh])
    node = BYPASS_LIST.get(program, False)
    rest = iter(words[1:])
    while node is not None:
        if node is False:
            return False
        word = next(rest, None)
        if program == "heavy-slot" and word == "take":
            child = heavy_slot_child(words)
            return (
                child is not None
                and program_name(child[0]) != "heavy-slot"
                and listed_words(child)
            )
        node = node.get(word, False)
    return True


def guard(command, cwd):
    """guard-bash.py's deny reason for command, or None when it passes."""
    result = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(
            {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}
        ),
        capture_output=True,
        text=True,
        timeout=GUARD_TIMEOUT,
    )
    if result.returncode == 2:
        return result.stderr.strip()
    if result.returncode != 0:
        raise RuntimeError(f"exit {result.returncode}: {result.stderr.strip()}")
    return None


def shell_words(command):
    """Each word of command with its quotes removed, the offset where it ends, and
    whether it is the first word of a command."""
    text = command + " "
    words = []
    word = None
    first = True
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if c == quote:
            quote = None
        elif quote is None and c in "'\"":
            quote = c
            word = word or ""
        elif c == "\\" and quote != "'" and i + 1 < len(command):
            i += 1
            word = (word or "") + text[i]
        elif quote is None and (c.isspace() or c in ";&|<>()"):
            if word is not None:
                words.append((word, i, first))
                first = False
            word = None
            first = first or c in ";&|()\n"
        else:
            word = (word or "") + c
        i += 1
    return words


def bypass_reply(command, cwd, flag_ok):
    take = False
    for word, end, first in shell_words(command):
        if first:
            take = word.rsplit("/", 1)[-1] == "heavy-slot"
        elif take and word == "--":
            reason = guard(command[end:], cwd)
            if reason is not None:
                return {"decision": "deny", "reason": reason}
    if not flag_ok:
        raise ValueError("BypassSandbox is not a boolean")
    words = simple_words(command)
    if not listed_words(words):
        return {"decision": "force_ask", "reason": FORCE_ASK_REASON}
    return None


def main():
    command = None
    bypass = False
    try:
        data = json.loads(sys.stdin.read())
        call = data["toolCall"]
        run = call.get("name") == "run_command"
        bypass = run
        args = call["args"]
        flag_ok = True
        if run:
            flag = args.get("BypassSandbox")
            bypass = not (flag is None or flag is False)
            flag_ok = flag is None or isinstance(flag, bool)
            command = args["CommandLine"]
        elif call.get("name") == "manage_task" and args.get("Action") == "send_input":
            command = args["Input"]
        else:
            return 0
        cwd = data.get("cwd") or (data.get("workspacePaths") or [None])[0]
        if not isinstance(command, str) or not isinstance(cwd, str):
            raise ValueError("invalid hook input")
        reason = guard(command, cwd)
        reply = {"decision": "deny", "reason": reason} if reason is not None else None
        if reply is None and bypass:
            reply = bypass_reply(command, cwd, flag_ok)
        if reply is not None:
            print(json.dumps(reply))
    except Exception as exc:
        if bypass:
            log_failure(exc, command, "fail-closed")
            print(json.dumps({"decision": "force_ask", "reason": GUARD_ERROR_REASON}))
        else:
            log_failure(exc, command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
