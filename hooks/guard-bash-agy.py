#!/usr/bin/env python3
"""agy PreToolUse hook: runs guard-bash.py on a run_command line or on the text
a manage_task send_input types into a running command.
A deny prints {"decision": "deny", "reason": ...}; a pass prints nothing: agy reads
"{}" as a deny. Errors fail open, except on a BypassSandbox run_command.
A BypassSandbox run_command that is not one simple listed command prints
{"decision": "force_ask", ...}; so does any error on that path. Recognized
destructive or deployment commands also require confirmation in the sandbox.
"""

import datetime
import json
import os
import re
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
    "heavy-slot": dict.fromkeys(("count", "list", "stop")),
    "herdr": {
        "pane": dict.fromkeys(
            ("get", "list", "read", "layout", "current", "id", "report-metadata")
        ),
        "workspace": dict.fromkeys(("get", "list", "report-metadata")),
        "tab": dict.fromkeys(("list",)),
        "agent": dict.fromkeys(("list", "get", "read", "wait")),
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
    "simple listed command: orch-signal, orch-signal-agy, selected GitHub reads "
    "and github-write pull request writes, heavy-slot (take only with a listed "
    "command after --), herdr reads and report-metadata, routine Git on the current "
    "branch, or a local Docker build or run, with no redirect, pipe, chain, comment, brace, $ "
    "or backtick outside single quotes, backslash, second line, -c or -e. For gh, "
    "web flags and explicit URLs or repositories on other hosts also require approval. "
    "Approve this command only if you expect it."
)
GUARD_ERROR_REASON = (
    "The Bash guard could not read or check this command outside the terminal "
    "sandbox; approve it only if you expect it."
)
SANDBOX_ASK_REASON = (
    "This destructive or deployment command requires approval even in the "
    "terminal sandbox. Approve it only if you expect it."
)
CWD_ASK_REASON = (
    "The command's working directory differs from the hook's scope or could "
    "not be verified. Approve it only if you expect it."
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
    """Words of one command without shell operators, comments, expansions or line breaks."""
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
        elif c in UNQUOTED_STOPS or c in EXPANDING_CHARS:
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


def inside_checkout(path, cwd):
    if not path or any(c in path for c in EXPANDING_CHARS):
        return False
    root = Path(cwd).resolve()
    return (root / path).resolve().is_relative_to(root)


def command_value(cwd, *args, raw=False):
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=not raw, timeout=2, check=False
    )
    if raw:
        return result.stdout if result.returncode == 0 else b""
    return result.stdout.strip() if result.returncode == 0 else ""


def bare_push_recursion_off(cwd):
    settings = command_value(
        cwd,
        "git",
        "config",
        "--null",
        "--get-regexp",
        r"^(push\.recursesubmodules|submodule\.recurse)$",
        raw=True,
    )
    if not settings:
        return True
    # Git uses the last value across both recursion keys.
    last_setting = settings.removesuffix(b"\0").rsplit(b"\0", 1)[-1]
    key = last_setting.partition(b"\n")[0].decode("ascii")
    return command_value(cwd, "git", "config", "--type=bool", "--get", key) == "false"


def listed_bare_push(cwd, branch):
    def config(key, option="--get"):
        return command_value(cwd, "git", "config", "--null", option, key, raw=True)

    if (
        config(f"branch.{branch}.remote") != b"origin\0"
        or config(f"branch.{branch}.merge", "--get-all")
        != os.fsencode(f"refs/heads/{branch}\0")
        or config("push.default") not in (b"", b"simple\0", b"current\0", b"upstream\0")
    ):
        return False
    upstream = command_value(
        cwd, "git", "rev-parse", "--verify", "--symbolic-full-name", "@{upstream}"
    )
    if (
        upstream != f"refs/remotes/origin/{branch}"
        or not command_value(
            cwd, "git", "rev-parse", "--verify", "refs/remotes/origin/HEAD^{commit}"
        )
        or not bare_push_recursion_off(cwd)
    ):
        return False
    push_remote = config(f"branch.{branch}.pushRemote") or config("remote.pushDefault")
    if push_remote not in (b"", b"origin\0") or config(
        "remote.origin.push", "--get-all"
    ):
        return False
    url = config("remote.origin.url", "--get-all")
    push_url = config("remote.origin.pushurl", "--get-all")
    if url == b"\0" or url.count(b"\0") != 1 or (push_url and push_url != url):
        return False
    fetch_url = command_value(cwd, "git", "remote", "get-url", "origin", raw=True)
    return bool(fetch_url) and fetch_url == command_value(
        cwd, "git", "remote", "get-url", "--push", "origin", raw=True
    )


def listed_git(args, cwd):
    if not args:
        return False
    subcommand, *args = args
    if subcommand not in ("add", "commit", "push"):
        return False
    if subcommand == "add":
        if args and args[0] in ("-A", "--all", "-u", "--update"):
            args = args[1:]
        literal_paths = args[:1] == ["--"]
        if literal_paths:
            args = args[1:]
        return all(
            not a.startswith(":")
            and (literal_paths or not a.startswith("-"))
            and inside_checkout(a, cwd)
            for a in args
        )
    if subcommand == "commit":
        if args[:1] in (["-a"], ["--all"], ["--allow-empty"]):
            args = args[1:]
        if len(args) < 2 or args[0] not in ("-m", "--message"):
            return False
        paths = args[2:]
        return not paths or (
            paths[0] == "--"
            and all(
                not a.startswith(":") and inside_checkout(a, cwd) for a in paths[1:]
            )
        )
    bare = not args
    if not bare:
        if args[:1] in (["-u"], ["--set-upstream"]):
            args = args[1:]
        if len(args) != 2 or args[0] != "origin":
            return False
    branch = command_value(cwd, "git", "symbolic-ref", "--quiet", "HEAD").removeprefix(
        "refs/heads/"
    )
    default = command_value(
        cwd, "git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"
    )
    if (
        not branch
        or branch in ("main", "master")
        or not default.startswith("refs/remotes/origin/")
        or default == f"refs/remotes/origin/{branch}"
    ):
        return False
    if bare:
        if not listed_bare_push(cwd, branch):
            return False
    elif args[1] not in (
        branch,
        "HEAD",
        f"HEAD:{branch}",
        f"HEAD:refs/heads/{branch}",
        f"refs/heads/{branch}",
    ):
        return False
    return (
        command_value(
            cwd, "git", "config", "--type=bool", "--get", "remote.origin.mirror"
        )
        != "true"
        and (
            bare
            or command_value(cwd, "git", "config", "--get", "push.recurseSubmodules")
            in ("", "no", "check")
        )
        and command_value(
            cwd, "git", "config", "--type=bool", "--get", "push.followTags"
        )
        != "true"
    )


def listed_github_write(args, cwd):
    if args[:1] == ["api"]:
        if len(args) < 2 or not re.fullmatch(
            r"repos/[\w.-]+/[\w.-]+/pulls/[1-9]\d*/comments/[1-9]\d*/replies", args[1]
        ):
            return False
        tail = args[2:]
        if tail[:2] in (["-X", "POST"], ["--method", "POST"]):
            tail = tail[2:]
        return (
            len(tail) == 2
            and tail[0] in ("-f", "--raw-field")
            and tail[1].startswith("body=")
        )
    if args[:2] not in (["pr", "create"], ["pr", "comment"], ["pr", "edit"]):
        return False
    switches = {
        "--draft",
        "-d",
        "--fill",
        "-f",
        "--fill-first",
        "--fill-verbose",
        "--no-maintainer-edit",
        "--edit-last",
        "--create-if-none",
    }
    fields = {
        "--title",
        "-t",
        "--body",
        "-b",
        "--body-file",
        "-F",
        "--base",
        "-B",
        "--head",
        "-H",
        "--label",
        "-l",
        "--add-label",
        "--remove-label",
        "--repo",
        "-R",
        "--reviewer",
        "-r",
        "--assignee",
        "-a",
        "--milestone",
        "-m",
        "--project",
        "-p",
    }
    provided = set()
    remaining = iter(args[2:])
    for word in remaining:
        name, separator, value = word.partition("=")
        if name in switches:
            provided.add(name)
            continue
        if not word.startswith("-"):
            if not listed_gh_options([*args[:2], word]):
                return False
            continue
        if name not in fields:
            return False
        value = value if separator else next(remaining, None)
        if value is None:
            return False
        if name in ("-H", "--head") and not value:
            return False
        if name in ("-F", "--body-file") and not inside_checkout(value, cwd):
            return False
        if name in ("-R", "--repo") and (
            not value
            or value.startswith("-")
            or not listed_gh_options([*args[:2], name, value])
        ):
            return False
        provided.add(name)
    body = bool(provided & {"--body", "-b", "--body-file", "-F"})
    if args[1] == "create":
        # An explicit head tells gh to use the branch already on GitHub.
        return bool(provided & {"--head", "-H"}) and (
            bool(provided & {"--fill", "-f", "--fill-first", "--fill-verbose"})
            or body
            and bool(provided & {"--title", "-t"})
        )
    if args[1] == "comment":
        return body
    return bool(provided - {"--repo", "-R"})


def listed_gh_read(args):
    return (
        tuple(args[:2]) in GH_READ_BOOLEAN_SHORTS
        or args[:2] == ["run", "watch"]
        or args[:1] == ["api"]
        and len(args) == 2
        and not args[1].startswith("-")
    ) and listed_gh_options(args)


def listed_docker(args, cwd):
    buildx = args[:2] == ["buildx", "build"]
    if buildx:
        args = args[1:]
    if args[:1] == ["build"]:
        args = args[1:]
        if (
            len(args) >= 3
            and args[0] in ("-t", "--tag")
            and not args[1].startswith("-")
        ):
            args = args[2:]
        if (
            len(args) != 1
            or args[0].startswith("-")
            or ":" in args[0]
            or not inside_checkout(args[0], cwd)
            or not (Path(cwd) / args[0]).is_dir()
        ):
            return False
        if os.environ.get("BUILDX_BUILDER") or buildx and has_builder_override():
            return False
    elif args[:1] == ["run"]:
        args = args[1:]
        if args[:1] == ["--rm"]:
            args = args[1:]
        if not args or args[0].startswith("-"):
            return False
    else:
        return False
    host = os.environ.get("DOCKER_HOST")
    if not host or os.environ.get("DOCKER_CONTEXT"):
        host = command_value(
            cwd,
            "docker",
            "context",
            "inspect",
            "--format",
            "{{.Endpoints.docker.Host}}",
        )
    return host.startswith("unix://")


def has_builder_override():
    docker_config = Path(os.environ.get("DOCKER_CONFIG") or Path.home() / ".docker")
    buildx_config = Path(os.environ.get("BUILDX_CONFIG") or docker_config / "buildx")
    current = buildx_config / "current"
    # Buildx also keeps per-context defaults when switching between contexts.
    return bool(
        (current.exists() and json.loads(current.read_text()).get("Name"))
        or next((buildx_config / "defaults").glob("*"), None)
    )


def listed_words(words, cwd):
    if not words or any(w in ("-c", "-e") for w in words[1:]):
        return False
    program = program_name(words[0])
    if program == "git":
        return listed_git(words[1:], cwd)
    if program == "docker":
        return listed_docker(words[1:], cwd)
    if program == "gh":
        return listed_gh_read(words[1:])
    if program == "github-write":
        gh = github_write_args(words[1:])
        return gh is not None and (listed_gh_read(gh) or listed_github_write(gh, cwd))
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
                and listed_words(child, cwd)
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


def shell_words(command, skip_comments=False):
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
        if skip_comments and quote is None and word is None and c == "#":
            i = text.find("\n", i)
            if i < 0:
                break
            continue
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


def git_subcommand_args(args):
    value_options = (
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--config-env",
        "--attr-source",
    )
    flag_options = (
        "-p",
        "-P",
        "--paginate",
        "--no-pager",
        "--bare",
        "--no-replace-objects",
        "--no-lazy-fetch",
        "--no-optional-locks",
        "--no-advice",
        "--literal-pathspecs",
        "--glob-pathspecs",
        "--noglob-pathspecs",
        "--icase-pathspecs",
    )
    index = 0
    while index < len(args):
        option = args[index]
        name, separator, _ = option.partition("=")
        if option in value_options:
            index += 2
        elif (
            option in flag_options
            or separator
            and name in (*value_options, "--exec-path")
            or option.startswith(("-C", "-c"))
        ):
            index += 1
        else:
            break
    return args[index:]


def needs_confirmation(command):
    """Ask before direct destructive or deployment commands, even in the sandbox."""
    words = []
    stages = []
    for word, _, first in shell_words(command, skip_comments=True):
        if first:
            words = []
            stages.append(words)
        words.append(word)
    for stage in stages:
        while stage:
            program, *args = stage
            name = Path(program).name
            if "=" in program and not program.startswith("="):
                stage = args
            elif name in ("mise", "heavy-slot", "bundle") and "--" in args:
                stage = args[args.index("--") + 1 :]
            elif name in ("bundle", "mise") and args[:1] == ["exec"]:
                stage = args[1:]
            elif name in ("bash", "sh", "zsh") and args and not args[0].startswith("-"):
                stage = args
            else:
                break
        if not stage:
            continue
        if name == "git":
            args = git_subcommand_args(args)
        if (
            name == "git"
            and (
                args[:1] == ["clean"]
                or args[:1] == ["reset"]
                and "--hard" in args
                or args[:1] == ["push"]
                and any(
                    a in ("-f", "--force", "--force-if-includes")
                    or a.startswith(("+", "--force-with-lease"))
                    for a in args[1:]
                )
            )
            or name in ("gh", "github-write")
            and listed_merge(name, args)
            or name == "kamal"
            and "deploy" in args
            or name in ("mise", "npm", "yarn")
            and deploy_task(args)
            or "deploy" in re.split(r"[-_.:]", name)
        ):
            return True
    return False


def deploy_task(args):
    if args[:1] == ["run"]:
        args = args[1:]
    if not args:
        return False
    task = args[0]
    first, *rest = task.split(":")
    if first in ("deploy", "release", "kamal") or first.startswith("deploy-"):
        return True
    return "deploy" in re.split(r"[-_.:]", task) and (not rest or rest[-1] != "test")


def listed_merge(program, args):
    if program == "github-write":
        args = github_write_args(args) or []
    return args[:2] == ["pr", "merge"]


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
    if not listed_words(words, cwd):
        return {"decision": "force_ask", "reason": FORCE_ASK_REASON}
    return None


def real_directory(value):
    if not isinstance(value, str) or not os.path.isabs(value):
        return None
    try:
        directory = Path(value).resolve(strict=True)
        return directory if directory.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        return None


def same_checkout_scope(cwd, root):
    if root is None or not cwd.is_relative_to(root):
        return False
    while cwd != root:
        try:
            (cwd / ".git").lstat()
        except FileNotFoundError:
            cwd = cwd.parent
        except OSError:
            return False
        else:
            return False
    return True


def command_directory(data, requested):
    hook_cwd = data.get("cwd")
    workspaces = data.get("workspacePaths") or []
    if requested is None:
        return hook_cwd or (workspaces[0] if workspaces else None), False

    cwd = real_directory(requested)
    if cwd is None:
        return None, True
    matches_hook = (
        same_checkout_scope(cwd, real_directory(hook_cwd))
        if hook_cwd
        else bool(workspaces)
    )
    matches_workspace = not workspaces or (
        isinstance(workspaces, list)
        and any(
            root is not None
            and (
                cwd.is_relative_to(root) if hook_cwd else same_checkout_scope(cwd, root)
            )
            for root in map(real_directory, workspaces)
        )
    )
    return str(cwd), not (matches_hook and matches_workspace)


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
        cwd, ask_cwd = command_directory(data, args.get("Cwd") if run else None)
        if ask_cwd and cwd is None:
            print(json.dumps({"decision": "force_ask", "reason": CWD_ASK_REASON}))
            return 0
        if not isinstance(command, str) or not isinstance(cwd, str):
            raise ValueError("invalid hook input")
        reason = guard(command, cwd)
        reply = {"decision": "deny", "reason": reason} if reason is not None else None
        if reply is None and bypass:
            reply = bypass_reply(command, cwd, flag_ok)
        if reply is None and ask_cwd:
            reply = {"decision": "force_ask", "reason": CWD_ASK_REASON}
        if reply is None and run and needs_confirmation(command):
            reply = {"decision": "force_ask", "reason": SANDBOX_ASK_REASON}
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
