#!/usr/bin/env python3
"""Bash policy hook. Parses shell words; never executes the input.
Broad-read config errors deny the read. Evaluation errors fail open by default; a RecursionError or MemoryError denies the command.
Not a shell interpreter: dynamic variables, aliases and arbitrary shell wrappers
are intentionally outside coverage. Git probes are read-only and time-bounded.
"""

import datetime
import fnmatch
import functools
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

STRICT_ERRORS = "--strict-errors" in sys.argv[1:]

PUSH_REASON = "Never push to main/master; open a PR (see .ai/git-workflow.md)."
ATTR_REASON = "No AI attribution in commits, PR titles or PR bodies (global + .ai/git-workflow.md); remove the trailer and retry."
GITHUB_WRITE_OPTION_REASON = "The GitHub write helper accepts only --timeout before gh arguments; remove the unknown wrapper option and retry."
FILE_TOO_LARGE_REASON = "Message/body file is too large to check safely; use a smaller file or remove the file input."
FILE_NONREGULAR_REASON = (
    "Message/body file is not a regular file; use a regular file input."
)
BIG_REPO_REASON = (
    "No git grep in a configured big repo. Use rg scoped to the directories you need."
)
BIG_REPO_BATCH_REASON = "No whole-tree cat-file batch read in a configured big repo. Use rg scoped to the directories you need."
SEARCH_ROOT_REASON = (
    "Do not search a whole-machine root. Search a named project directory, or use the "
    "known helpers: orch-signal and github-write are on PATH."
)
PI_REASON = "pi starts only through ~/.claude/coordinator/pi-start.sh <name> <pane> <worker|smart|provider/model-id from ORCH_PI_MODELS>; DeepSeek is off unless the repo opted in, and a live pi never switches model."
CODEX_REASON = "A raw codex start may not carry --dangerously-bypass-hook-trust, --dangerously-bypass-approvals-and-sandbox, --yolo, --full-auto, --approve-for-me, -a/--ask-for-approval, -s/--sandbox, --add-dir, -p/--profile, --disable hooks, -c/--config keys starting sandbox, approval, permissions, default_permissions, profiles or hooks, or a $ or backtick in its agent arguments; start a bypassed Codex worker with ~/.claude/coordinator/codex-start.sh <name> <pane> <worker|smart>."
CODEX_FLAGS = (
    "--dangerously-bypass-hook-trust",
    "--dangerously-bypass-approvals-and-sandbox",
    "--yolo",
    "--full-auto",
    "--approve-for-me",
    "--ask-for-approval",
    "--add-dir",
    "--sandbox",
    "--profile",
    "--disable=hook",
)
CODEX_SHORT = re.compile(r"-[sap]")
CODEX_KEY = (
    "sandbox",
    "approval",
    "default_permissions",
    "permissions",
    "profiles",
    "hooks",
)


def codex_key_widened(override):
    """True when a -c override sets a sandbox, approval or permissions key, also under profiles.<name>."""
    key = override.lstrip("= \t").split("=", 1)[0]
    return any(
        part.strip(" \t\"'").lower().startswith(CODEX_KEY) for part in key.split(".")
    )


def codex_widened(agent_args):
    """True when a codex start's own arguments bypass hook trust, approvals or the sandbox."""
    skip = False
    for index, arg in enumerate(agent_args):
        if skip:
            skip = False
            continue
        if arg in ("--cd", "-C", "--model", "-m"):
            skip = True
        elif arg == "--disable":
            if "hook" in "".join(agent_args[index + 1 : index + 2]).lower():
                return True
            skip = True
        elif arg.startswith(CODEX_FLAGS) or CODEX_SHORT.match(arg):
            return True
        elif arg in ("-c", "--config"):
            if codex_key_widened("".join(agent_args[index + 1 : index + 2])):
                return True
            skip = True
        elif arg.startswith("--config=") and codex_key_widened(arg[len("--config=") :]):
            return True
        elif (
            arg.startswith("-c")
            and not arg.startswith("--")
            and codex_key_widened(arg[2:])
        ):
            return True
    return False


MODEL_COMMAND = re.compile(r"\s*/(?:model|models|scoped-models|settings)\b", re.I)
BAD_ATTR = re.compile(
    r"co-authored-by:\s*(?:Claude|Codex|ChatGPT|OpenAI|Copilot|Gemini)|co-authored-by:[^\n]*(?:anthropic\.com|openai\.com|chatgpt\.com)|generated-by:\s*(?:Claude|Codex|ChatGPT|OpenAI|Copilot|Gemini)|Generated (?:with|using) (?:\[?(?:Claude Code|Codex|ChatGPT|OpenAI|Copilot|Gemini)\]?)|🤖\s*Generated|claude\.ai/code/session_",
    re.I,
)


def log_failure(exc, command, kind):
    try:
        line = f"{datetime.datetime.now().astimezone().isoformat(timespec='seconds')} guard-bash {kind}: {type(exc).__name__}: {exc}"
        if isinstance(command, str):
            line += f" command={command[:200]!r}"
        with (Path.home() / ".claude/hooks/guard-bash.log").open("a") as f:
            f.write(line.replace("\n", " ") + "\n")
    except Exception:
        pass


def report_scan_error(exc, raw):
    log_failure(exc, raw, "scan-error")
    if STRICT_ERRORS:
        raise RuntimeError("script scan failed") from exc


def git_read(cwd, opts, *args):
    try:
        p = subprocess.run(
            ["git", "-C", str(cwd), *opts, *args],
            capture_output=True,
            text=True,
            timeout=1,
        )
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def protected(ref):
    ref = ref.lstrip("+")
    if ref.startswith("refs/heads/"):
        ref = ref[len("refs/heads/") :]
    return ref in ("main", "master")


def protected_destination(ref):
    ref = ref.lstrip("+")
    if ref.startswith("refs/heads/"):
        ref = ref[len("refs/heads/") :]
    return protected(ref) or any(
        fnmatch.fnmatch(branch, ref) for branch in ("main", "master")
    )


# GitHub wikis have no pull requests; master is the only way in.
def is_wiki(remote, cwd, opts):
    url = (
        git_read(
            cwd,
            [
                value
                for i, value in enumerate(opts)
                if value != "-c" and (i == 0 or opts[i - 1] != "-c")
            ],
            "remote",
            "get-url",
            remote,
        )
        or remote
    )
    url = url.rstrip("/")
    if url.endswith(".git"):
        url = url[:-4]
    return url.endswith(".wiki")


def repo_settings(root):
    """Repo settings of the checkout at root, from the shared settings reader; a Python without tomllib asks the shell loader."""
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo / "lib"))
    import orch_settings

    if orch_settings.tomllib is None:
        result = subprocess.run(
            [
                "/bin/bash",
                "-c",
                '. "$1"; orch_load_repo_config "$2"; printf "%s\\0" "$ORCH_BIG_REPO"',
                "orch-config",
                str(repo / "coordinator/watchers/coord-lib.sh"),
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        if "\0" not in result.stdout:
            raise OSError("ORCH repo settings loader did not complete")
        return {"ORCH_BIG_REPO": result.stdout.split("\0")[0]}
    try:
        return orch_settings.load_repo(root)
    except orch_settings.ConfigError as error:
        raise OSError(str(error)) from None


def is_big_repo(cwd, opts):
    identity_opts = [
        value
        for i, value in enumerate(opts)
        if value != "-c" and (i == 0 or opts[i - 1] != "-c")
    ]
    root = checkout_of_git_dir(cwd, identity_opts)
    return root is not None and repo_settings(root)["ORCH_BIG_REPO"] == "1"


def checkout_of_git_dir(cwd, opts):
    """The checkout the selected git directory belongs to, whatever --work-tree says; None for a bare repository."""
    git_dir, _, common = git_read(
        cwd,
        opts,
        "rev-parse",
        "--path-format=absolute",
        "--git-dir",
        "--git-common-dir",
    ).partition("\n")
    if not git_dir or not common:
        return None
    if Path(git_dir) != Path(common):
        try:
            return str(Path((Path(git_dir) / "gitdir").read_text().strip()).parent)
        except OSError:
            return None
    if Path(common).name == ".git":
        return str(Path(common).parent)
    worktree = git_read(
        cwd, [f"--git-dir={git_dir}"], "config", "--get", "core.worktree"
    )
    if worktree:
        return str((Path(git_dir) / worktree).resolve())
    if (
        git_read(
            cwd, [f"--git-dir={git_dir}"], "config", "--bool", "--get", "core.bare"
        )
        == "true"
    ):
        return None
    if any(
        value == "--work-tree" or value.startswith("--work-tree=") for value in opts
    ):
        raise OSError(f"{git_dir} names no checkout and --work-tree is not trusted")
    return git_read(cwd, opts, "rev-parse", "--show-toplevel") or None


def guard_push(args, cwd, opts, raw):
    if not args or args[0] != "push":
        return None
    operands = []
    remote = ""
    bulk = False
    skip = False
    for a in args[1:]:
        if skip:
            if skip == "repo":
                remote = a
            skip = False
            continue
        if a in ("--repo",):
            skip = "repo"
        elif a.startswith("--repo="):
            remote = a.split("=", 1)[1]
        elif a in ("-o", "--push-option", "--receive-pack", "--exec"):
            skip = True
        elif a.startswith("-") and a != "--":
            bulk = bulk or a in ("--all", "--mirror")
        elif a != "--":
            operands.append(a)
    # First positional argument is a remote; remaining arguments are refspecs.
    branch = ""
    if not remote and operands:
        remote = operands.pop(0)
    elif not remote:
        branch = git_read(cwd, opts, "symbolic-ref", "--quiet", "--short", "HEAD")
        remote = (
            git_read(cwd, opts, "config", "--get", f"branch.{branch}.pushRemote")
            or git_read(cwd, opts, "config", "--get", "remote.pushDefault")
            or git_read(cwd, opts, "config", "--get", f"branch.{branch}.remote")
            or "origin"
        )
    specs = operands
    if is_wiki(remote, cwd, opts):
        return None
    if bulk or any(spec.lstrip("+") == ":" for spec in specs):
        return PUSH_REASON
    if any(protected_destination(s.split(":", 1)[-1]) for s in specs):
        return PUSH_REASON
    if any(s in ("HEAD", "@") for s in specs):
        branch = branch or git_read(
            cwd, opts, "symbolic-ref", "--quiet", "--short", "HEAD"
        )
        if protected(branch):
            return PUSH_REASON
    if not specs:
        branch = branch or git_read(
            cwd, opts, "symbolic-ref", "--quiet", "--short", "HEAD"
        )
        upstream = git_read(cwd, opts, "rev-parse", "--abbrev-ref", "@{upstream}")
        merge_ref = git_read(cwd, opts, "config", "--get", f"branch.{branch}.merge")
        if (
            protected(branch)
            or protected(upstream.rsplit("/", 1)[-1])
            or protected_destination(merge_ref)
        ):
            return PUSH_REASON
        configured = git_read(
            cwd, opts, "config", "--get-all", f"remote.{remote}.push"
        ).splitlines()
        if any(
            spec.lstrip("+") == ":" or protected_destination(spec.split(":", 1)[-1])
            for spec in configured
        ):
            return PUSH_REASON
        if (
            not configured
            and git_read(cwd, opts, "config", "--get", "push.default") == "matching"
        ):
            return PUSH_REASON
    return None


def flag_values(args, flags):
    values = []
    for i, arg in enumerate(args):
        if arg in flags and i + 1 < len(args):
            values.append(args[i + 1])
        for flag in flags:
            if arg.startswith(flag + "="):
                values.append(arg[len(flag) + 1 :])
            elif (
                flag.startswith("-")
                and not flag.startswith("--")
                and arg.startswith(flag)
                and len(arg) > len(flag)
            ):
                values.append(arg[len(flag) :])
            elif len(flag) == 2 and arg.startswith("-") and flag[1] in arg[1:]:
                position = arg.index(flag[1], 1)
                if position == len(arg) - 1 and i + 1 < len(args):
                    values.append(args[i + 1])
                elif position < len(arg) - 1:
                    values.append(arg[position + 1 :])
    return values


def file_text(name, cwd):
    if name in ("-", "/dev/stdin", "/dev/fd/0"):
        return ""
    path = Path(os.path.expanduser(name))
    if not path.is_absolute():
        path = Path(cwd) / path
    try:
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode):
            return FILE_NONREGULAR_REASON
        with path.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            return FILE_TOO_LARGE_REASON
        return data.decode(errors="replace")
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def guard_attribution(args, cwd, opts, raw):
    if not args:
        return None
    raw = attribution_scan_text(raw, READING[0])
    text = []
    files = []
    if args[0] == "commit":
        if BAD_ATTR.search(raw):
            return ATTR_REASON
        text += flag_values(args, ("-m", "--message", "--trailer", "--guard-heredoc"))
        files += flag_values(args, ("-F", "--file"))
    elif len(args) >= 2 and args[:2] in (
        ["pr", "create"],
        ["pr", "edit"],
        ["pr", "merge"],
    ):
        if BAD_ATTR.search(raw):
            return ATTR_REASON
        text += flag_values(args, ("--title", "--body", "-t", "-b", "--guard-heredoc"))
        files += flag_values(args, ("--body-file", "-F"))
    elif args[0] == "api":
        # Match the pull-request resource itself, never /comments or /reviews.
        endpoint = next(
            (
                a
                for a in args[1:]
                if re.fullmatch(
                    r"/?repos/[^/]+/[^/]+/(?:pulls(?:/\d+)?|issues/\d+)/?(?:\?[^#]*)?",
                    a,
                )
            ),
            "",
        )
        fields = flag_values(args, ("-f", "-F", "--raw-field", "--field"))
        method = flag_values(args, ("-X", "--method"))
        graphql = api_endpoint(args[1:]) == "graphql"
        if (not endpoint and not graphql) or (
            method and method[-1].upper() not in ("POST", "PATCH", "PUT")
        ):
            return None
        graphql_update = graphql and "updatePullRequest" in raw
        if (endpoint or graphql_update) and BAD_ATTR.search(raw):
            return ATTR_REASON
        for field in fields:
            key, sep, value = field.partition("=")
            if sep and (key in ("body", "title") or graphql):
                if value.startswith("@"):
                    files.append(value[1:])
                else:
                    text.append(value)
        text += flag_values(args, ("--guard-heredoc",))
        files += flag_values(args, ("--input",))
    else:
        return None
    file_contents = [file_text(f, cwd) for f in files]
    for content in file_contents:
        if content == FILE_TOO_LARGE_REASON:
            return FILE_TOO_LARGE_REASON
        if content == FILE_NONREGULAR_REASON:
            return FILE_NONREGULAR_REASON
    text += file_contents
    if (
        args[0] == "api"
        and graphql
        and any("updatePullRequest" in content for content in text)
    ):
        graphql_update = True
    if args[0] == "api" and graphql and not graphql_update:
        return None
    if any(BAD_ATTR.search(t) for t in text):
        return ATTR_REASON
    return None


BROAD_KILL_REASON = "feedback_never_pkill_f + reference_macos_pkill_options_after_pattern: never use pkill or feed pgrep -f into kill; stop only your own PID with kill -TERM <pid> (or your slot pidfile)."
PROTECTED_PROCESS = re.compile(
    r"(?:vite|puma|rails|bin/dev|dev-instance|node|ruby|bundle|sidekiq|esbuild|foreman|overmind)",
    re.I,
)
SHELL_EXECUTABLES = {"sh", "bash", "zsh", "dash", "ksh", "eval"}
PS_PID_OPTIONS = {"-p", "--pid", "p", "-q", "--quick-pid"}
PS_FORMAT_OPTIONS = {"-o", "-O", "o", "O", "--format"}
PS_FLAG_OPTIONS = {
    "-f",
    "-F",
    "-l",
    "-j",
    "-w",
    "-ww",
    "w",
    "ww",
    "h",
    "-h",
    "--no-headers",
    "l",
    "j",
    "u",
    "v",
    "-c",
}


OPERATOR_CHARS = ";&|()<>\n"
MASK = {c: chr(0xF0000 + ord(c)) for c in OPERATOR_CHARS + "$` \t'\"\\"}
FD_MARK = chr(0xF00FF)
UNMASK = str.maketrans({**{v: k for k, v in MASK.items()}, FD_MARK: None})
REDIRECTION = re.compile(r"<|>|>>|<>|<<<|<<-?|<&|>&|>\||&>>?")
SHELL_OPERATOR = re.compile(
    r"<<<|&>>|;;&|&&|\|\||\|&|;;|;&|<<|<>|<&|>>|>\||>&|&>|[<>|&;()\n]"
)
BLOCK_OPENERS = {"while", "until", "for", "if", "case", "select", "{"}
BLOCK_CLOSERS = {"done", "fi", "esac", "}"}


HEREDOC_MARK = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_]\w*)\2")
COMMENT_BEFORE = frozenset(" \t\r\n;&|()<>`")


def heredoc_end(text, start, marker, strip):
    """Index just past the closing marker line of a heredoc whose body starts at `start`, or the end of the text."""
    index = start
    while index <= len(text):
        end = text.find("\n", index)
        end = len(text) if end < 0 else end
        line = text[index:end]
        if (line.lstrip("\t") if strip else line) == marker:
            return end
        index = end + 1
    return len(text)


def old_join(text):
    return re.sub(r"\\\n[ \t]*", "", text)


def join_lines(text):
    """Joins a backslash and the newline after it where the shell does (odd counts only, not in single quotes, $'...' or comments), but leaves the body of each heredoc that HEREDOC_MARK finds as written; a final backslash is dropped. Callers also check `old_join`."""
    if "\\" not in text:
        return text
    out, stack, pending, last, index = [], [""], [], "", 0
    while index < len(text):
        char, context = text[index], stack[-1]
        step = 1
        if context == "'":
            if char == "'":
                stack.pop()
        elif char == "\\":
            if index + 1 == len(text):
                index += 1
                continue
            step = 2
            if text[index + 1] == "\n" and context != "$'":
                index += 2
                continue
        elif context == "$'":
            if char == "'":
                stack.pop()
        elif context == '"':
            if char == '"':
                stack.pop()
            elif text.startswith("$(", index):
                stack.append("(")
                step = 2
        elif char in "'\"":
            stack.append(char)
        elif text.startswith("$'", index):
            stack.append("$'")
            step = 2
        elif text.startswith("$(", index):
            stack.append("(")
            step = 2
        elif char == "(" and context == "(":
            stack.append("(")
        elif char == ")" and context == "(":
            stack.pop()
        elif char == "#" and (not last or last in COMMENT_BEFORE):
            end = text.find("\n", index)
            step = (len(text) if end < 0 else end) - index
        elif text.startswith("<<<", index):
            step = 3
        elif text.startswith("<<", index):
            mark = HEREDOC_MARK.match(text, index)
            if mark:
                pending.append((mark[3], bool(mark[1])))
                step = mark.end() - index
        elif char == "\n" and pending:
            out.append(char)
            index += 1
            for marker, strip in pending:
                end = heredoc_end(text, index, marker, strip)
                out.append(text[index:end])
                index = end
            pending = []
            last = out[-1][-1:] or "\n"
            continue
        out.append(text[index : index + step])
        last = text[index + step - 1]
        index += step
    return "".join(out)


def mask_quoted(command, pairs=False):
    """Drops unquoted comments, marks redirection fd prefixes, keeps unquoted backtick bodies in one word, and masks quoted operators and single-quoted $ and backticks.
    With `pairs`, a backslash pair in double quotes stays unmasked, so shlex reads it as one backslash, as the shell does outside a `$(…)`."""
    out, quote, index = [], "", 0
    while index < len(command):
        char = command[index]
        word_start = not quote and (
            index == 0 or command[index - 1] in " \t\r" + OPERATOR_CHARS
        )
        if char == "#" and word_start:
            end = command.find("\n", index)
            index = len(command) if end < 0 else end
            continue
        fd = (
            re.match(r"(?:\d+|\{[A-Za-z_]\w*\})(?=[<>])", command[index:])
            if word_start
            else None
        )
        if fd:
            out += [FD_MARK, fd[0]]
            index += len(fd[0])
            continue
        if char == "`" and not quote:
            end = command.find("`", index + 1)
            end = len(command) if end < 0 else end
            out += (
                ["`"]
                + [MASK.get(c, c) for c in command[index + 1 : end]]
                + ["`" if end < len(command) else ""]
            )
            index = end + 1
            continue
        if (
            pairs
            and char == "\\"
            and quote == '"'
            and command[index + 1 : index + 2] == "\\"
        ):
            out.append(char * 2)
            index += 2
            continue
        if char == "\\" and quote != "'" and index + 1 < len(command):
            out += [char, MASK.get(command[index + 1], command[index + 1])]
            index += 2
            continue
        if char in "'\"" and quote in ("", char):
            quote = "" if quote else char
            out.append(char)
        elif (quote == "'" and char in MASK) or (
            quote == '"' and char in OPERATOR_CHARS
        ):
            out.append(MASK[char])
        else:
            out.append(char)
        index += 1
    return "".join(out)


def unmask(word):
    return word.translate(UNMASK)


READING = ["new"]
STREAM_BREAK = "\n\n"


def line_reading(reading):
    return old_join if reading == "old" else join_lines


def readings(text):
    """The readings a text needs: the shell's line joins; every pair joined when it has a backslash and a newline or ends in a backslash (else both joins leave it as it is); and, when it has a backslash pair and a double quote, the shell's line joins with a pair in double quotes read as one backslash. mask_quoted cannot tell a `$(…)` inside double quotes, so that last reading is an extra one."""
    yield "new"
    if "\\\n" in text or text.endswith("\\"):
        yield "old"
    if '"' in text and "\\\\" in text:
        yield "pairs"


def shell_tokens(command):
    return tokenize(command, READING[0])


@functools.lru_cache(maxsize=8)
def tokenize(command, reading):
    lex = shlex.shlex(
        mask_quoted(
            expand_heredocs(line_reading(reading)(command)), reading == "pairs"
        ),
        posix=True,
        punctuation_chars=OPERATOR_CHARS,
    )
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    tokens = tuple(part for token in lex for part in split_operators(token)) + (";",)
    if "&>" in tokens or "&>>" in tokens:
        # bash and zsh read `&>` as one redirect; dash reads `&` then `>`, so what follows the target runs as a command.
        tokens += (STREAM_BREAK,) + dash_reading(tokens)
    return tokens


def dash_reading(tokens):
    out, skip = [], False
    for index, token in enumerate(tokens):
        following = tokens[index + 1 : index + 2]
        if skip:
            skip = False
        elif token == "&>" and following in (("&",), ("|",)):
            out += ["&", ">" + following[0]]
            skip = True
        elif token in ("&>", "&>>"):
            out += ["&", token[1:]]
        else:
            out.append(token)
    return tuple(out)


def split_operators(token):
    """Splits a merged run of operator characters into bash operators, longest first."""
    if not token or any(c not in OPERATOR_CHARS for c in token):
        return [token]
    return SHELL_OPERATOR.findall(token)


def is_operator(token):
    return bool(token) and all(c in ";&|()\n" for c in token)


def shell_segments(command):
    segment = []
    for token in shell_tokens(command):
        if is_operator(token):
            if segment:
                yield [unmask(word) for word in segment]
            segment = []
        else:
            segment.append(token)


def flow_units(command):
    """Yields (separator before, masked segments, runs in this shell) for units joined by pipes, parentheses or compound commands."""
    unit, segment, depth, before, simple = [], [], 0, None, True
    for token in shell_tokens(command):
        if not is_operator(token):
            segment.append(token)
            continue
        substitution = bool(segment) and segment[-1].endswith("$")
        if segment:
            simple = simple and not (depth == 0 and segment[0] in BLOCK_OPENERS)
            depth += (segment[0] in BLOCK_OPENERS) - (
                segment[0] in BLOCK_CLOSERS and depth > 0
            )
            unit.append(segment)
            segment = []
        simple = simple and not (
            depth == 0 and ("|" in token or ("(" in token and not substitution))
        )
        depth = max(0, depth + token.count("(") - token.count(")"))
        separator = token.replace("(", "").replace(")", "")
        if depth == 0 and separator and separator not in ("|", "|&") and unit:
            yield before, unit, simple
            unit, before, simple = [], separator, True
        elif token == STREAM_BREAK:
            before = STREAM_BREAK


def word_substitutions(word):
    """Yields $(...) and backtick bodies that are not masked as literal text."""
    index = 0
    while index < len(word):
        if word[index] == "$" and word[index + 1 : index + 2] in ("(", MASK["("]):
            depth, end = 1, index + 2
            while end < len(word) and depth:
                depth += {"(": 1, MASK["("]: 1, ")": -1, MASK[")"]: -1}.get(
                    word[end], 0
                )
                end += 1
            yield unmask(word[index + 2 : end - 1 if not depth else end])
            index = end
        elif word[index] == "`":
            end = word.find("`", index + 1)
            end = len(word) if end < 0 else end
            yield unmask(word[index + 1 : end])
            index = end + 1
        else:
            index += 1


SHELL_OPTION_VALUES = {
    "-o",
    "+o",
    "-O",
    "+O",
    "--rcfile",
    "--init-file",
    "-rcfile",
    "-init-file",
}
SHELL_SINGLE_DASH_FLAGS = {
    "-login",
    "-noediting",
    "-noprofile",
    "-norc",
    "-posix",
    "-protected",
    "-restricted",
    "-verbose",
}


def shell_args(words):
    """Parses a shell's options; returns (-c mode, -s mode, -n syntax check only, operands)."""
    command_mode = stdin_mode = check_only = False
    ksh = os.path.basename(words[0]) == "ksh"
    letter_options = ksh or os.path.basename(words[0]) == "zsh"
    index = 1
    while index < len(words):
        word = words[index]
        # ksh93 does not take a word that starts with - or + as the -o value
        takes_value = not (
            ksh and index + 1 < len(words) and words[index + 1].startswith(("-", "+"))
        )
        if word == "--guard-heredoc":
            index += 2
        elif word in (("-o", "+o") if letter_options else SHELL_OPTION_VALUES):
            index += 1 + takes_value
        elif word == "--":
            index += 1
            break
        elif word in SHELL_SINGLE_DASH_FLAGS and not letter_options:
            index += 1
        elif re.fullmatch(r"[-+][A-Za-z]+", word):
            letters = word[1:]
            if letter_options:
                letters, o, name = letters.partition("o")
                values = bool(o and not name and takes_value)
            else:
                values = sum(c in "oO" for c in letters)
            command_mode = command_mode or "c" in letters
            stdin_mode = stdin_mode or "s" in letters
            check_only = check_only or (word[0] == "-" and "n" in letters)
            index += 1 + values
        elif word.startswith("--"):
            index += 1
        else:
            break
    operands = [
        word
        for i, word in enumerate(words[index:], index)
        if word != "--guard-heredoc" and words[i - 1] != "--guard-heredoc"
    ]
    return command_mode, stdin_mode, check_only, operands


class ScriptText(str):
    """Shell source with separate readings and truncation metadata; literal bytes stay intact."""

    def __new__(cls, readings, too_large=None):
        text = super().__new__(cls, readings[0])
        text.readings = tuple(map(str, readings))
        text.too_large = too_large or next(
            (
                item.too_large
                for item in readings
                if isinstance(item, cls) and item.too_large
            ),
            None,
        )
        return text


def text_readings(text):
    return text.readings if isinstance(text, ScriptText) else (text,)


def heredoc_bodies(words):
    return [
        words[i + 1] for i in range(len(words) - 1) if words[i] == "--guard-heredoc"
    ]


ECHO_OPTIONS = re.compile(r"-[neE]*$")
ESCAPE = re.compile(
    r"\\(0[0-7]{0,3}|[1-7][0-7]{0,2}|x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|.)",
    re.S,
)
ESCAPED = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n"}
ESCAPED |= {"r": "\r", "t": "\t", "v": "\v", "\\": "\\", '"': '"', "'": "'", "?": "?"}
PRINTF_CONVERSION = re.compile(
    r"%(\d+\$)?([-+ #0']*)([1-9]\d*|\*)?(\.\*|\.\d*)?[hlLjtz]*([a-zA-Z%])"
)
INTEGER = re.compile(r"\s*([-+]?)(0[xX][0-9a-fA-F]+|\d+)")
QUOTING = str.maketrans("", "", "\"'\\")
PRINTF_TOO_LARGE_REASON = "printf output run by a shell is too large to check safely; write it to a file with a smaller format or remove the pipe to a shell."
SCRIPT_TOO_LARGE_REASON = "script text run by a shell is more than 64 KB, too large to check safely; split the script or run a smaller file."
PANE_TOO_LARGE_REASON = "printf output typed into a pane is more than 64 KB, too large to check safely; send a smaller text."


def unescape(text, quotes=True):
    def escape(match):
        body = match[1]
        if body in ("'", '"', "?") and not quotes:
            return match[0]
        try:
            if body[0] in "01234567":
                return chr(int(body, 8) % 256).replace("\0", "")
            if body[0] in "xuU":
                return chr(int(body[1:], 16)).replace("\0", "")
        except ValueError:
            return ""
        return ESCAPED.get(body, "\\" + body)

    return ESCAPE.sub(escape, text)


def padding(flags, width, spec, value):
    """Width for a padded conversion, cut to one pad character: it keeps the word break and bounds the text."""
    if not width:
        return ""
    unpadded = len(("%" + flags + spec) % value)
    return str(min(int(width), unpadded + 1) if len(width) < 10 else unpadded + 1)


def printf_value(flags, width, precision, conversion, arg):
    flags = flags.replace("'", "")
    if conversion in "diuxXo":
        integer = INTEGER.match(arg)
        if integer:
            base = 16 if integer[2][1:2] in "xX" else 10
            number = int(integer[1] + integer[2], base)
        else:
            number = ord(arg[1]) if arg[:1] in "'\"" and len(arg) > 1 else 0
        spec = "d" if conversion in "iu" else conversion
        flags = flags.replace("0", "")
        return ("%" + flags + padding(flags, width, spec, number) + spec) % number
    value = {
        "b": lambda arg: unescape(arg, False),
        "q": shlex.quote,
        "c": lambda arg: arg[:1],
    }.get(conversion, str)(arg)
    spec = precision + "s"
    return ("%" + flags + padding(flags, width, spec, value) + spec) % value


def printf_text(format_, args, quotes=True):
    """Returns the text printf writes for a format and its arguments, and the arguments left over when a conversion is not modelled.
    Output past SCRIPT_SCAN_LIMIT is cut and carries truncation metadata."""
    out, used, modelled, size = [], 0, True, 0

    def append(text):
        nonlocal size
        out.append(text[: SCRIPT_SCAN_LIMIT - size])
        size += len(text)
        return size > SCRIPT_SCAN_LIMIT

    while True:
        start, position = used, 0
        for match in PRINTF_CONVERSION.finditer(format_):
            place, flags, width, precision, conversion = match.groups(default="")
            if "%" in format_[position : match.start()]:
                modelled = False
            if append(unescape(format_[position : match.start()], quotes)):
                return ScriptText(["".join(out)], PRINTF_TOO_LARGE_REASON), False
            position = match.end()
            if conversion == "%":
                if append("%"):
                    return ScriptText(["".join(out)], PRINTF_TOO_LARGE_REASON), False
                continue
            if place and len(place) < 10:
                used = max(int(place[:-1]) - 1, 0)
            elif place:
                modelled = False
            used += (width == "*") + (precision == ".*")
            arg = args[used] if used < len(args) else ""
            used += 1
            try:
                if "*" in width + precision or conversion not in "sbcdiuxXoq":
                    raise ValueError(conversion)
                value = printf_value(flags, width, precision, conversion, arg)
            except (ValueError, TypeError):
                modelled = False
                value = arg
            if append(value):
                return ScriptText(["".join(out)], PRINTF_TOO_LARGE_REASON), False
        if "%" in format_[position:]:
            modelled = False
        if append(unescape(format_[position:], quotes)):
            return ScriptText(["".join(out)], PRINTF_TOO_LARGE_REASON), False
        if used >= len(args) or used == start:
            return "".join(out), modelled


def echoed_text(words):
    """Returns the readings of the text echo or printf writes, one fixed slot each, so an append or cat pairs slot with slot.
    The readings are best-effort: they cover the common bash, zsh and sh readings, not every option of every shell.
    0 as written; 1 bash-like (echo follows the last e/E flag; printf reads \\" \\' \\?); 2 zsh-like (echo reads escapes; printf keeps
    \\" \\' \\?); 3 nothing read (echo) or each argument on a line (printf not modelled, else as written); 4 macOS sh (echo prints its option
    words and reads escapes; printf reads \\" \\' \\?); 5 arguments joined by spaces (printf not modelled, else as written).
    A text that does not parse falls back to fallback_stages, a word check that ignores quote characters and backslashes."""
    args = words[1:]
    texts = [" ".join(args).replace("\\n", "\n")]
    if os.path.basename(words[0]) == "printf":
        while args[:1] == ["--"] or args[:1] == ["-v"]:
            args = args[2:] if args[0] == "-v" else args[1:]
        if args:
            text, modelled = printf_text(args[0], args[1:])
            texts.append(text)
            if any(escape in args[0] for escape in ("\\'", '\\"', "\\?")):
                text, modelled = printf_text(args[0], args[1:], False)
            texts.append(text)
            texts.append(texts[0] if modelled else "\n".join(args[1:]))
            texts.append(texts[1])
            texts.append(texts[0] if modelled else " ".join(args[1:]))
    else:
        options = ""
        while args and ECHO_OPTIONS.match(args[0]):
            options += args[0]
            args = args[1:]
        plain, read = " ".join(args), unescape(" ".join(args), False)
        printed = unescape(" ".join(words[1:]), False)
        escape_flags = [flag for flag in options if flag in "eE"]
        texts += [read if escape_flags[-1:] == ["e"] else plain, read, plain, printed]
    return ScriptText(texts)


def shell_programs(words):
    """Returns the code a shell runs: its -c program, else its stdin heredoc unless a script file is named; for ksh, also an operand it cannot open as a file."""
    name = os.path.basename(words[0]) if words else ""
    if name == "eval":
        return [" ".join(words[1:])]
    if name not in SHELL_EXECUTABLES:
        return []
    heredocs = heredoc_bodies(words)
    command_mode, stdin_mode, _, operands = shell_args(words)
    if command_mode or (name == "ksh" and operands and not stdin_mode):
        return operands[:1]
    return heredocs if stdin_mode or not operands else []


def unit_stages(unit, depth=0):
    """Stages of a unit plus its substitutions, and the kill stages of programs run by shells inside it."""
    stages = []
    for segment in unit:
        cleaned, stdin = split_redirections(segment)
        words, wrapped = unwrap([unmask(word) for word in cleaned])
        wrapped = [wrapper for wrapper in wrapped if not (stdin and wrapper == "xargs")]
        stages.append((words, wrapped))
        if depth >= 3:
            continue
        for text in [body for word in segment for body in word_substitutions(word)]:
            stages += text_stages(text, depth + 1)
        for text in shell_programs(words):
            stages += [
                (nested, ["xargs"])
                for nested, nested_wrapped in text_stages(text, depth + 1)
                if broad_kill_stage(nested, nested_wrapped + wrapped)
            ]
    return stages


def text_stages(text, depth):
    try:
        return [
            stage
            for _, unit, _ in flow_units(text)
            for stage in unit_stages(unit, depth)
        ]
    except ValueError:
        return fallback_stages(text)


def shell_program_kills(stages, depth):
    return depth < 3 and any(
        broad_kill_text(text, depth + 1)
        for words, _ in stages
        for text in shell_programs(words)
    )


def fallback_stages(text):
    """Words of a text that does not parse, split at shell operators with quote characters and backslashes dropped, so p"k"ill and p\\kill read as pkill."""
    return [
        unwrap(part.translate(QUOTING).split())
        for part in re.split(r"[;&|()\n`]|\$\(", text)
    ]


def ps_lists_processes(args):
    limited = False
    index = 0
    while index < len(args):
        arg = args[index]
        name = arg.split("=", 1)[0]
        if name in PS_PID_OPTIONS or (
            arg.startswith(("-p", "-q")) and not arg.startswith("--")
        ):
            limited = True
            index += 2 if arg in PS_PID_OPTIONS else 1
        elif name in PS_FORMAT_OPTIONS:
            index += 2 if arg in PS_FORMAT_OPTIONS else 1
        elif arg in PS_FLAG_OPTIONS:
            index += 1
        else:
            return True
    return not limited


def broad_kill_stage(words, wrapped):
    if not words or os.path.basename(words[0]) != "kill":
        return False
    targets = words[1:]
    if targets[:1] in (["-s"], ["-n"]):
        targets = targets[2:]
    elif targets[:1] and targets[0].startswith("-"):
        targets = targets[1:]
    targets = [target for target in targets if target != "--"]
    return "xargs" in wrapped or any(not target.isdigit() for target in targets)


def kills_every_process(words):
    """True for a kill whose pid operands include -1, which signals every process the user owns."""
    if not words or os.path.basename(words[0]) != "kill":
        return False
    targets = words[1:]
    if targets[:1] in (["-s"], ["-n"]):
        targets = targets[2:]
    elif targets[:1] and targets[0].startswith("-"):
        targets = targets[1:]
    return "-1" in targets


def listing_kind(words):
    name = os.path.basename(words[0]) if words else ""
    options = words[1 : words.index("--")] if "--" in words else words[1:]
    short = [
        arg[1:] for arg in options if arg.startswith("-") and not arg.startswith("--")
    ]
    if name == "pgrep":
        if any(
            arg == "--pidfile" or arg.startswith("--pidfile=") for arg in options
        ) or any("F" in flags for flags in short):
            return None
        return (
            "broad"
            if "--full" in options or any("f" in flags for flags in short)
            else "named"
        )
    if name == "ps" and ps_lists_processes(words[1:]):
        return "named"
    return None


def feeds_kill(stages):
    kinds = {listing_kind(words) for words, _ in stages}
    named = any(
        PROTECTED_PROCESS.search(word.replace("[", "").replace("]", ""))
        for words, _ in stages
        for word in words
    )
    return "broad" in kinds or ("named" in kinds and named)


def assignments(unit):
    """Returns {name: value} for leading assignment words."""
    values = {}
    for segment in unit:
        for word in (
            segment[1:]
            if segment[0] in ("export", "local", "declare", "readonly")
            else segment
        ):
            match = re.match(r"([A-Za-z_]\w*)=(.*)", unmask(word), re.S)
            if not match:
                break
            values[match[1]] = match[2]
    return values


def references(tainted, words):
    return bool(tainted) and any(
        re.search(r"\$\{?(?:" + "|".join(sorted(tainted)) + r")\b", word)
        for word in words
    )


def broad_kill_text(raw, depth=0):
    try:
        units = [
            (before, unit, simple, unit_stages(unit, depth))
            for before, unit, simple in flow_units(raw)
        ]
    except ValueError:
        units = [(None, [], False, fallback_stages(raw))]
    tainted = set()
    for before, unit, simple, stages in units:
        if before == STREAM_BREAK:
            tainted = set()
        kills = [words for words, wrapped in stages if broad_kill_stage(words, wrapped)]
        feeding = feeds_kill(stages)
        if (
            any(kills_every_process(words) for words, _ in stages)
            or (
                kills
                and (
                    feeding
                    or references(
                        tainted, [word for words in kills for word in words[1:]]
                    )
                )
            )
            or shell_program_kills(
                [(unmask_words(segment), False) for segment in unit], depth
            )
        ):
            return True
        values = assignments(unit)
        if feeding:
            tainted |= set(values)
        elif (
            simple
            and before not in ("&&", "||")
            and all(re.match(r"[A-Za-z_]\w*=", unmask(word)) for word in unit[0])
        ):
            tainted -= {
                name
                for name, value in values.items()
                if not references(tainted, [value])
            }
    return False


def unmask_words(segment):
    return unwrap(without_redirections(segment))[0]


def guard_broad_kill(raw):
    return BROAD_KILL_REASON if broad_kill_text(raw) else None


SCRIPT_SCAN_LIMIT = 64 * 1024
SCRIPT_SCAN_BUDGET = 512 * 1024


def joined(texts):
    """Joins readings slot by slot; a text without a slot gives its first reading."""
    parts = [text_readings(text) for text in texts]
    return ScriptText(
        [
            "\n".join(part[i] if i < len(part) else part[0] for part in parts)
            for i in range(max(map(len, parts)))
        ],
        SCRIPT_TOO_LARGE_REASON
        if any(isinstance(text, ScriptText) and text.too_large for text in texts)
        else None,
    )


def capped(text):
    """Caps each reading and records truncation separately from shell source."""
    pieces = text_readings(text)
    return ScriptText(
        [piece[:SCRIPT_SCAN_LIMIT] for piece in pieces],
        SCRIPT_TOO_LARGE_REASON
        if any(len(piece) > SCRIPT_SCAN_LIMIT for piece in pieces)
        else getattr(text, "too_large", None),
    )


SCRIPT_SCAN_SECONDS = 5
SCRIPT_HEREDOC_LIMIT = 64
SCRIPT_SHELLS = SHELL_EXECUTABLES - {"eval"}
WRITE_OPERATORS = {">", ">>", ">|", "&>", "&>>"}
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")


def script_operand(words):
    """Returns the script file a shell, source or direct command word runs, else None."""
    name = os.path.basename(words[0])
    if name in ("source", "."):
        args = words[2:] if words[1:2] == ["--"] else words[1:]
        return args[0] if args else None
    if name not in SCRIPT_SHELLS:
        return words[0]
    command_mode, stdin_mode, check_only, operands = shell_args(words)
    if command_mode or stdin_mode or check_only or not operands:
        return None
    return operands[0]


def script_text(path):
    """Reads the first SCRIPT_SCAN_LIMIT bytes of a regular text file; None when unreadable."""
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as handle:
            data = handle.read(SCRIPT_SCAN_LIMIT)
    except OSError:
        return None
    return None if b"\0" in data else data.decode("utf-8", "replace")


def runs_as_shell(code):
    """True when a directly run file has no shebang or one that names a shell."""
    first = code.split("\n", 1)[0]
    if not first.startswith("#!"):
        return True
    return any(os.path.basename(word) in SCRIPT_SHELLS for word in first[2:].split())


def expand_literal(path, env):
    """Expands ~, variables the command assigned plain literals and the hook's own environment; other variables stay as written."""

    def value(match):
        name = match[1] or match[2]
        found = env[name] if name in env else os.environ.get(name)
        return match[0] if found is None else found

    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", value, os.path.expanduser(path))


def run_key(path, where, env):
    return os.path.normpath(
        os.path.join(where, expand_literal(path, {"PWD": where, **env}))
    )


def file_operands(args):
    """File operands of tee or cat; options end at --, - or the first other word, as BSD getopt reads them."""
    for index, arg in enumerate(args):
        if arg == "--":
            return args[index + 1 :]
        if arg == "-" or not arg.startswith("-"):
            return args[index:]
    return []


def written_text(words, redirects):
    """Returns (text, file targets) for a command that writes text to files, else (None, [])."""
    name = os.path.basename(words[0])
    if name not in ("cat", "tee", "echo", "printf"):
        return None, []
    heredocs = heredoc_bodies(words)
    args = [
        word
        for i, word in enumerate(words[1:], 1)
        if word != "--guard-heredoc" and words[i - 1] != "--guard-heredoc"
    ]
    targets = [
        (target, op.endswith(">>")) for op, target in redirects if op in WRITE_OPERATORS
    ]
    if name == "tee":
        files = file_operands(args)
        options = args[: len(args) - len(files)]
        append = any(re.fullmatch(r"-[a-z]*a[a-z]*|--append", arg) for arg in options)
        targets += [(file, append) for file in files]
    if heredocs:
        return "\n".join(heredocs), targets
    if name in ("echo", "printf"):
        return echoed_text(words), targets
    return None, []


def command_entries(text, cwd):
    redirects, stream = [], [0]
    return [
        (words, where, pipeline, list(redirects), stream[0])
        for words, where, pipeline in commands(text, cwd, redirects, stream)
    ]


def written_or_disk_text(key, written):
    return written[key] if key in written else script_text(key) or ""


def stdin_program(words, where, pipeline, redirects, env, written):
    """The code a shell without a script operand reads from a here-string, a file or the pipe before it."""
    for op, target in redirects:
        if op == "<<<":
            return target
        if op == "<":
            return written_or_disk_text(run_key(target, where, env), written)
    if len(pipeline) < 2:
        return None
    before = unwrap(list(pipeline[-2]))[0]
    if not before:
        return None
    heredocs = heredoc_bodies(before)
    name = os.path.basename(before[0])
    if heredocs:
        return "\n".join(heredocs)
    if name in ("echo", "printf"):
        return echoed_text(before)
    if name == "cat":
        parts, size = [], 0
        for arg in [a for a in file_operands(before[1:]) if a != "-"]:
            key = run_key(arg, where, env)
            if size < SCRIPT_SCAN_LIMIT:
                parts.append(written_or_disk_text(key, written))
                size += max(map(len, text_readings(parts[-1]))) + 1
        return capped(joined(parts or [""]))
    return None


def runs(entries, disabled, pane=True):
    """Yields (label, code, cwd, file) for each piece of code the commands run: inline shell text, shell stdin, script files and, with `pane`, herdr pane text.
    Each &> stream is another shell's reading of the whole command, so each starts with its own variables and files."""
    env, written, current = {}, {}, 0
    for words, where, pipeline, redirects, stream in entries:
        if stream != current:
            env, written, current = {}, {}, stream
        words = list(words)
        if words[0] == "builtin":
            words = words[1:]
        if words and words[0] in ("export", "local", "declare", "typeset", "readonly"):
            words = [word for word in words[1:] if not word.startswith("-")]
        if words and all(ASSIGNMENT.match(word) for word in words):
            for word in words:
                name, _, value = word.partition("=")
                env[name] = None if re.search(r"[$`]", value) else value
            continue
        words, _ = unwrap(words)
        if not words:
            continue
        name = os.path.basename(words[0])
        text, targets = written_text(words, redirects)
        for target, append in targets:
            key = run_key(target, where, env)
            before = written_or_disk_text(key, written) if append else ""
            written[key] = capped(joined([before, text])) if before else text
        if "guard_inline_shell" not in disabled:
            pair, rest = herdr_subcommand(words[1:]) if name == "herdr" else (None, [])
            if pane and pair in (("pane", "run"), ("pane", "send-text")):
                yield "pane text", herdr_text(rest), where, None
            for text in shell_programs(words):
                yield "an inline shell program", text, where, None
            if name in SCRIPT_SHELLS and not shell_programs(words):
                command_mode, stdin_mode, _, operands = shell_args(words)
                if not command_mode and (stdin_mode or not operands):
                    code = stdin_program(
                        words,
                        where,
                        pipeline,
                        redirects,
                        env,
                        {} if "guard_written_script" in disabled else written,
                    )
                    if code:
                        yield "the stdin of a shell", code, where, None
        path = script_operand(words)
        direct = name not in SCRIPT_SHELLS | {"source", "."}
        key = (
            run_key(path, where, env) if path and (not direct or "/" in path) else None
        )
        if not key:
            continue
        if key in written:
            code = None if "guard_written_script" in disabled else written[key]
        else:
            code = None if "guard_disk_script" in disabled else script_text(key)
        if code is not None and (not direct or runs_as_shell(code)):
            yield f"script {path}", code, where, key


def kill_words(entries, text):
    return any(
        words
        and os.path.basename(words[0]) in ("pkill", "killall")
        and evaluate_words(words, where, text, (), pipeline)
        for words, where, pipeline in (
            (unwrap(list(entry[0]))[0], entry[1], entry[2]) for entry in entries
        )
    )


def bounded(code, join=old_join):
    """Joins line continuations with `join`, then cuts code at a heredoc marker over 256 characters or after SCRIPT_HEREDOC_LIMIT `<<`; the heredoc matcher is quadratic on unterminated ones."""
    code = join(code)
    long_marker = re.search(r"<<-?[ \t]*['\"]?\w{257}", code)
    if long_marker:
        code = code[: long_marker.start()]
    index = -1
    for _ in range(SCRIPT_HEREDOC_LIMIT + 1):
        index = code.find("<<", index + 1)
        if index < 0:
            return code
    return code[:index]


class ScanBudget(Exception):
    pass


class TooLarge(Exception):
    pass


def code_kills(code, cwd, disabled, depth, state, joined=False):
    """True when code a shell runs kills broadly, directly or through code it runs in turn."""
    if isinstance(code, ScriptText):
        if code.too_large:
            raise TooLarge(code.too_large)
        seen = state["seen"]
        try:
            for piece in dict.fromkeys(code.readings):
                state["seen"] = seen.copy()
                if code_kills(piece, cwd, disabled, depth, state):
                    return True
            return False
        finally:
            state["seen"] = seen
    if not joined:
        previous = READING[0]
        try:
            for reading in readings(code):
                text = line_reading(reading)(code)
                READING[0] = reading
                if code_kills(text, cwd, disabled, depth, state, True):
                    return True
        finally:
            READING[0] = previous
        return False
    code = bounded(code, lambda text: text)
    if READING[0] == "new":
        state["left"] -= len(code)
    if state["left"] < 0:
        raise ScanBudget(f"more than {SCRIPT_SCAN_BUDGET} characters of code to scan")
    if time.monotonic() >= state["deadline"]:
        raise ScanBudget(f"more than {SCRIPT_SCAN_SECONDS} seconds to scan")
    if broad_kill_text(code):
        return True
    try:
        entries = command_entries(code, cwd)
    except ValueError:
        entries = [
            (words, cwd, [], [], 0) for words, _ in fallback_stages(code) if words
        ]
        return kill_words(entries, code)
    if kill_words(entries, code):
        return True
    if depth >= 3:
        return False
    for _, inner, where, key in runs(entries, disabled):
        if key:
            visit = (key, depth, where, text_readings(inner))
            if visit in state["seen"]:
                continue
            state["seen"].add(visit)
        if code_kills(inner, where, disabled, depth + 1, state):
            return True
    return False


def guard_script_kill(raw, cwd, disabled):
    """Denies a broad kill in code a command runs: inline shell text, shell stdin, a script it writes or a script on disk.
    An exhausted budget denies unscanned shell code; RecursionError and MemoryError propagate; other scan errors are logged."""
    try:
        entries = command_entries(raw, cwd)
    except ValueError:
        return None
    except (RecursionError, MemoryError):
        raise
    except Exception as exc:
        report_scan_error(exc, raw)
        return None
    state = {
        "left": SCRIPT_SCAN_BUDGET,
        "seen": set(),
        "deadline": time.monotonic() + SCRIPT_SCAN_SECONDS,
    }
    try:
        # guard_pi gives pane text in the command itself the same check as the command itself.
        for label, code, where, _ in runs(entries, disabled, pane=False):
            if code_kills(code, where, disabled, 1, state):
                return f"{BROAD_KILL_REASON} Found inside {label}."
    except TooLarge as exc:
        return str(exc)
    except ScanBudget as exc:
        log_failure(exc, raw, "scan-budget")
        return "script scan budget exhausted with shell code left unchecked; split the command into smaller scripts."
    except (RecursionError, MemoryError):
        raise
    except Exception as exc:
        report_scan_error(exc, raw)
    return None


def guard_script_search_roots(raw, cwd, disabled):
    """Checks inline shell programs such as bash -c without rereading script input.
    A program is checked once per run for each text, folder, rule set and pane depth; line readings and &> streams often repeat it."""
    if "guard_search_roots" in disabled:
        return None
    try:
        entries = command_entries(raw, cwd)
    except (ValueError, OSError):
        return None
    nested = (
        *disabled,
        "guard_inline_shell",
        "guard_disk_script",
        "guard_written_script",
    )
    for words, where, *_ in entries:
        words, _ = unwrap(list(words))
        for code in shell_programs(words):
            key = (code, where, nested, PANE_NEST[0])
            if key not in CHECKED_PROGRAMS:
                CHECKED_PROGRAMS[key] = evaluate(code, where, disabled=nested)
            if CHECKED_PROGRAMS[key] == SEARCH_ROOT_REASON:
                return SEARCH_ROOT_REASON
    return None


def guard_memory(args, cwd, opts, raw):
    if not args:
        return None
    if args[0] in ("fetch", "pull") and any(
        a == "--unshallow" or a.startswith(("--depth", "--deepen", "--shallow-"))
        for a in args[1:]
    ):
        gitdir = git_read(cwd, opts, "rev-parse", "--absolute-git-dir")
        common = git_read(cwd, opts, "rev-parse", "--git-common-dir")
        commonpath = (
            Path(cwd) / common
            if common and not Path(common).is_absolute()
            else Path(common or cwd)
        )
        if gitdir and (
            Path(gitdir).resolve() != commonpath.resolve()
            or (commonpath / "worktrees").is_dir()
        ):
            return "feedback_never_depth_fetch_in_shared_repo: do not change shared shallow history; git init a separate scratch repository for depth-limited fetches."
    if args[0] == "stash" and (len(args) == 1 or args[1] not in ("list", "show")):
        gitdir = git_read(cwd, opts, "rev-parse", "--absolute-git-dir")
        common = git_read(cwd, opts, "rev-parse", "--git-common-dir")
        commonpath = (
            Path(cwd) / common
            if common and not Path(common).is_absolute()
            else Path(common or cwd)
        )
        if gitdir and (
            Path(gitdir).resolve() != commonpath.resolve()
            or (commonpath / "worktrees").is_dir()
        ):
            return "feedback_never_stash_in_a_worktree: stash is shared; edit the specific file and restore it with git checkout -- <path>."
    if args[0] == "pkill":
        return BROAD_KILL_REASON
    broad_name = re.compile(
        r"(?i)(?:vite|vit\W|puma|rails|bin/dev|dev-instance|node|ruby|bundle|sidekiq|esbuild|foreman|overmind)"
    )
    if args[0] == "killall" and (
        any(
            a.startswith("-") and not a.startswith("--") and "m" in a[1:]
            for a in args[1:]
        )
        or any(broad_name.search(a) for a in args[1:] if not a.startswith("-"))
    ):
        return "feedback_never_broad_pkill_dev_instance: no broad dev-server process-name kills; use kill on your own PID or slot pidfile."
    return None


def guard_big_repo_reads(args, cwd, opts, raw, pipeline=()):
    if not args or args[0] not in ("grep", "cat-file"):
        return None
    config_error = None
    try:
        if not is_big_repo(cwd, opts):
            return None
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        detail = (getattr(error, "stderr", None) or str(error)).strip()
        detail = detail[len("ERROR: ") :] if detail.startswith("ERROR: ") else detail
        config_error = f"Cannot load the repo settings ({detail}); broad Git reads are denied. Fix the file, or use scoped rg."
    if args[0] == "grep":
        return config_error or BIG_REPO_REASON
    if args[0] == "cat-file" and any(
        a == "--batch-all-objects" or a.startswith("--batch-all-objects=")
        for a in args[1:]
    ):
        return config_error or BIG_REPO_BATCH_REASON
    if args[0] == "cat-file" and any(
        a == mode or a.startswith(mode + "=")
        for a in args[1:]
        for mode in ("--batch", "--batch-check")
    ):

        def recursive_tree(words):
            return "ls-tree" in words and any(
                arg.startswith("-") and not arg.startswith("--") and "r" in arg[1:]
                for arg in words[words.index("ls-tree") + 1 :]
            )

        def all_history(words):
            return "rev-list" in words and any(
                arg == "--objects" or arg.startswith("--objects=") for arg in words
            )

        def tracked_files(words):
            return "ls-files" in words

        process_substitution = re.search(
            r"<\s*<\s*\(\s*git\s+(?:rev-list\s+[^)]*--objects|ls-files|ls-tree\s+[^)]*(?:-[A-Za-z]*r|--recursive))",
            raw,
        )
        if process_substitution or any(
            recursive_tree(words) or all_history(words) or tracked_files(words)
            for words in pipeline[:-1]
        ):
            return config_error or BIG_REPO_BATCH_REASON
    return None


def forbidden_search_root(word, cwd):
    """Whether one literal search root is broad enough to traverse the machine."""
    if word in ("/", "~", "~/", "$HOME", "${HOME}", "/tmp", "/private/tmp"):
        return True
    return word == str(Path.home()) or (
        not word and str(cwd) in {"/", str(Path.home()), "/tmp", "/private/tmp"}
    )


def search_operands(executable, args):
    """The positional search roots for the supported search programs."""
    if executable == "find":
        roots = []
        skip_debug = False
        for arg in args:
            if skip_debug:
                skip_debug = False
                continue
            if not roots and arg in ("-H", "-L", "-P", "--"):
                continue
            if not roots and re.fullmatch(r"-O\d*", arg):
                continue
            if not roots and arg == "-D":
                skip_debug = True
                continue
            if arg.startswith("-"):
                break
            roots.append(arg)
        return roots
    value_options = {
        "fd": {
            "-e",
            "-E",
            "-g",
            "-t",
            "--extension",
            "--exclude",
            "--glob",
            "--type",
            "--max-depth",
            "--min-depth",
            "--size",
            "--changed-within",
            "--changed-before",
            "--owner",
            "--exec",
        },
        "rg": {
            "-e",
            "-f",
            "-g",
            "-t",
            "-T",
            "-m",
            "-A",
            "-B",
            "-C",
            "-j",
            "--regexp",
            "--file",
            "--glob",
            "--iglob",
            "--type",
            "--type-not",
            "--max-count",
            "--after-context",
            "--before-context",
            "--context",
            "--threads",
            "--max-filesize",
            "--pre",
            "--pre-glob",
            "--replace",
        },
    }
    operands = []
    after_options = False
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == "--":
            after_options = True
        elif arg in value_options[executable]:
            skip = True
        elif after_options or not arg.startswith("-"):
            operands.append(arg)
    if executable == "fd":
        return operands[1:]
    if executable == "rg":
        return operands if "--files" in args else operands[1:]
    return []


def guard_search_roots(executable, args, cwd):
    roots = search_operands(executable, args)
    if any(forbidden_search_root(root, cwd) for root in roots):
        return SEARCH_ROOT_REASON
    if not roots and forbidden_search_root("", cwd):
        return SEARCH_ROOT_REASON
    return None


def expand_heredocs(command):
    # Handle common direct heredocs and $(cat <<EOF ... EOF) message forms.
    pattern = re.compile(
        r"(?<!<)<<(-?)[ \t]*(['\"]?)([A-Za-z_][\w]*)\2[^\n]*\n(.*?)\n[\t]*\3(?=\s|$)",
        re.S,
    )

    def replace(m):
        body = m[4]
        if m[1]:
            body = "\n".join(line.lstrip("\t") for line in body.splitlines())
        return "--guard-heredoc " + shlex.quote(body)

    # Preserve quoted substitution as a single -m/--body value.
    sub = re.compile(r'"?\$\(cat[ \t]+' + pattern.pattern + r'[ \t\n]*\)"?', re.S)
    command = sub.sub(lambda m: shlex.quote(m[4]), command)
    return pattern.sub(replace, command)


def split_redirections(words):
    """Removes redirections from masked words; returns (words, whether stdin is redirected)."""
    cleaned, stdin, index = [], False, 0
    while index < len(words):
        if REDIRECTION.fullmatch(words[index]):
            fd = (
                cleaned.pop()[1:] if cleaned and cleaned[-1].startswith(FD_MARK) else ""
            )
            stdin = stdin or (words[index].startswith("<") and fd in ("", "0"))
            index += 2
            continue
        cleaned.append(words[index])
        index += 1
    return cleaned, stdin


def without_redirections(words):
    return [unmask(word) for word in split_redirections(words)[0]]


def redirections(words):
    return [
        (words[i], unmask(words[i + 1]))
        for i in range(len(words) - 1)
        if REDIRECTION.fullmatch(words[i])
    ]


PIPE_STAGE_LIMIT = 512
PIPE_REASON = f"Command has a pipe of more than {PIPE_STAGE_LIMIT} stages; split it into smaller commands."
COMMAND_WORD_LIMIT = 2**18
COMMAND_WORD_REASON = f"Command has more than {COMMAND_WORD_LIMIT} words to check, counting each command once per folder it may run in; split it into smaller commands."


class PipeTooLong(BaseException):
    """A BaseException, so no `except Exception` on the way to the outermost evaluate can turn it into an allow."""


class TooManyWords(BaseException):
    """command_entries keeps every entry commands() yields, once per folder a command may run in, so memory grows with commands times folders.
    A BaseException for the same reason as PipeTooLong."""


class PipeView(Sequence):
    """The first `length` stages of a pipe list that commands() only appends to: it reads as a copy made at the yield, without the copy."""

    __slots__ = ("stages", "length")

    def __init__(self, stages, length):
        self.stages = stages
        self.length = length

    def __len__(self):
        return self.length

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self.stages[i] for i in range(self.length)[index]]
        return self.stages[range(self.length)[index]]


def commands(command, cwd, redirects=None, stream=None):
    """Yields (words, cwd, pipeline), pipeline being a PipeView of the pipe so far; redirects, when given, holds the segment's redirections at each yield, and stream the &> stream (0 or 1).
    Each command, one of redirections only too, is a pipe stage and counts 1 + its words, redirections included, once per folder it may run in, over both &> streams."""
    segment = []
    pipeline = []
    pipe_stages = 0
    stack = []
    currents = {str(cwd)}
    control_before = None
    previous_status = None
    dash_stream = False
    counted = 0
    for token in shell_tokens(command):
        if token == STREAM_BREAK:
            dash_stream = True
            if stream is not None:
                stream[0] = 1
            segment, pipeline, pipe_stages, stack = [], [], 0, []
            currents, control_before, previous_status = {str(cwd)}, None, None
            continue
        if is_operator(token):
            found = redirections(segment) if redirects is not None else []
            raw_words = len(segment)
            segment = without_redirections(segment)
            if raw_words:
                pipe_stages += 1
                if pipe_stages > PIPE_STAGE_LIMIT:
                    raise PipeTooLong(f"more than {PIPE_STAGE_LIMIT} stages in a pipe")
                counted += (1 + raw_words) * len(currents)
                if counted > COMMAND_WORD_LIMIT:
                    raise TooManyWords(
                        f"more than {COMMAND_WORD_LIMIT} words, counted per folder"
                    )
            if segment:
                pipeline.append(segment[:])
                stages = PipeView(pipeline, len(pipeline))
                for current in currents:
                    if redirects is not None:
                        redirects[:] = found
                    yield segment[:], current, stages
                cd_args = segment[1:]
                while segment[0] == "cd" and cd_args[:1] in (["--"], ["-L"], ["-P"]):
                    cd_args = cd_args[1:]
                if (
                    segment[0] == "cd"
                    and not (dash_stream and token == "&")
                    and len(cd_args) == 1
                    and "$" not in cd_args[0]
                ):
                    candidates = {
                        os.path.abspath(
                            os.path.join(current, os.path.expanduser(cd_args[0]))
                        )
                        for current in currents
                    }
                    candidates = {
                        candidate
                        for candidate in candidates
                        if os.path.isdir(candidate)
                    }
                    skipped = (control_before == "&&" and previous_status is False) or (
                        control_before == "||" and previous_status is True
                    )
                    conditional = control_before in ("&&", "||")
                    if (
                        candidates
                        and not skipped
                        and (not conditional or previous_status is not None)
                    ):
                        currents = candidates
                    elif candidates and not skipped:
                        currents |= candidates
                previous_status = (
                    True
                    if segment == ["true"]
                    else False
                    if segment == ["false"]
                    else None
                )
                segment = []
            if token != "|":
                pipeline, pipe_stages = [], 0
            control_before = token if token in ("&&", "||") else None
            for c in token:
                if c == "(":
                    stack.append(currents.copy())
                elif c == ")" and stack:
                    currents = stack.pop()
        else:
            segment.append(token)


WRAPPER_OPTIONS = {
    "env": {
        "-i": 0,
        "--ignore-environment": 0,
        "-0": 0,
        "--null": 0,
        "-u": 1,
        "--unset": 1,
        "-C": 1,
        "--chdir": 1,
        "-S": 1,
        "--split-string": 1,
        "-P": 1,
        "-a": 1,
        "--argv0": 1,
        "--env0-from": 1,
        "-v": 0,
        "--debug": 0,
        "--default-signal": "optional",
        "--ignore-signal": "optional",
        "--block-signal": "optional",
        "--list-signal-handling": 0,
        "--help": 0,
        "--version": 0,
    },
    "command": {"-p": 0, "-v": 0, "-V": 0},
    "exec": {"-a": 1, "-c": 0, "-l": 0},
    "time": {
        "-a": 0,
        "--append": 0,
        "-f": 1,
        "--format": 1,
        "-o": 1,
        "--output": 1,
        "-p": 0,
        "--portability": 0,
        "-v": 0,
        "--verbose": 0,
        "-q": 0,
        "--quiet": 0,
        "-l": 0,
        "-h": 0,
        "-V": 0,
        "--help": 0,
        "--version": 0,
    },
    "timeout": {
        "-k": 1,
        "--kill-after": 1,
        "-s": 1,
        "--signal": 1,
        "-f": 0,
        "--foreground": 0,
        "-p": 0,
        "--preserve-status": 0,
        "-v": 0,
        "--verbose": 0,
        "--help": 0,
        "--version": 0,
    },
    "nice": {"-n": 1, "--adjustment": 1, "--help": 0, "--version": 0},
    "nohup": {"--help": 0, "--version": 0},
    "sudo": {
        "-u": 1,
        "--user": 1,
        "-g": 1,
        "--group": 1,
        "-C": 1,
        "--close-from": 1,
        "-D": 1,
        "--chdir": 1,
        "-R": 1,
        "--chroot": 1,
        "-h": 1,
        "--host": 1,
        "-p": 1,
        "--prompt": 1,
        "-r": 1,
        "--role": 1,
        "-t": 1,
        "--type": 1,
        "-T": 1,
        "--command-timeout": 1,
        "-U": 1,
        "--other-user": 1,
        "-A": 0,
        "--askpass": 0,
        "-B": 0,
        "--bell": 0,
        "-b": 0,
        "--background": 0,
        "-E": 0,
        "--preserve-env": 0,
        "-H": 0,
        "--set-home": 0,
        "-i": 0,
        "--login": 0,
        "-K": 0,
        "--remove-timestamp": 0,
        "-k": 0,
        "--reset-timestamp": 0,
        "-n": 0,
        "--non-interactive": 0,
        "-P": 0,
        "--preserve-groups": 0,
        "-S": 0,
        "--stdin": 0,
        "-s": 0,
        "--shell": 0,
        "-e": 0,
        "--edit": 0,
        "-l": 0,
        "--list": 0,
        "-N": 0,
        "--no-update": 0,
        "-V": 0,
        "-v": 0,
        "--validate": 0,
    },
    "xargs": {
        "-0": 0,
        "--null": 0,
        "-a": 1,
        "--arg-file": 1,
        "-d": 1,
        "--delimiter": 1,
        "-E": 1,
        "--eof": 1,
        "-e": "optional",
        "-I": 1,
        "--replace": 1,
        "-J": 1,
        "-i": "optional",
        "-L": 1,
        "--max-lines": 1,
        "-l": "optional",
        "-n": 1,
        "--max-args": 1,
        "-P": 1,
        "--max-procs": 1,
        "-p": 0,
        "--interactive": 0,
        "-r": 0,
        "--no-run-if-empty": 0,
        "-R": 1,
        "-S": 1,
        "-o": 0,
        "--open-tty": 0,
        "-s": 1,
        "--max-chars": 1,
        "-t": 0,
        "--verbose": 0,
        "-x": 0,
        "--exit": 0,
        "--process-slot-var": 1,
        "--show-limits": 0,
        "--help": 0,
        "--version": 0,
    },
}


def unwrap_wrapper_options(words, wrapper):
    options = WRAPPER_OPTIONS[wrapper]
    while words and words[0].startswith("-"):
        option = words.pop(0)
        if option == "--":
            break
        name, equals, attached = option.partition("=")
        arity = options.get(name)
        if arity is None and not option.startswith("--"):
            for index in range(1, len(option)):
                short_arity = options.get("-" + option[index])
                if short_arity in (1, "optional"):
                    if any(
                        options.get("-" + letter) is None for letter in option[1:index]
                    ):
                        return [option, *words]
                    name = "-" + option[index]
                    arity = short_arity
                    attached = option[index + 1 :]
                    break
        if arity is None:
            continue
        if arity == 1:
            value = (
                attached if (equals or attached) else (words.pop(0) if words else "")
            )
            if wrapper == "env" and name in ("-S", "--split-string"):
                try:
                    words = shlex.split(value) + words
                except ValueError:
                    pass
    return words


def command_lookup(args):
    """True when the options of `command` are only -p, -v and -V with -v or -V among them: it prints where names are and runs nothing."""
    lookup = False
    for word in args:
        if re.fullmatch(r"-[pvV]+", word):
            lookup = lookup or bool(re.search("[vV]", word))
        else:
            return lookup and (word == "--" or not word.startswith("-"))
    return lookup


LOOKUP_REDIRECTION = re.compile(
    r"&>>?[ \t]*/dev/null(?=[ \t]*(?:$|\n|;|&&|\|\|))|>>?[ \t]*/dev/null(?=[\s;&|]|$)|>&[12](?=[\s;&|]|$)"
)
LOOKUP_SEGMENT = re.compile(
    r"(?:(?:if|elif|then|else|!)(?:[ \t]+|$))*"
    r"(?:fi|(?:command(?:[ \t]+-p+)*[ \t]+-p*[vV][pvV]*|echo|true|false|exit)"
    r"(?:[ \t]+[A-Za-z0-9_.+/:,%@-]+)*)?"
)


def quiet_lookup(command):
    """The raw command is only plain lookups, `echo`, `true`, `false`, `exit` and `if`, with redirects only to /dev/null or a standard descriptor (`&>` only at command end): nothing in it can read the output, redefine `command` or hide a second command."""
    rest = LOOKUP_REDIRECTION.sub(" ", command)
    return all(
        LOOKUP_SEGMENT.fullmatch(part.strip(" \t"))
        for part in re.split(r"\n|;|&&|\|\|", rest)
    )


def unwrap(words, lookup_ok=False):
    wrapped = []
    while words and words[0] in (
        "then",
        "do",
        "else",
        "elif",
        "if",
        "while",
        "until",
        "!",
        "{",
        "}",
    ):
        words = words[1:]
    while words and re.match(r"^[A-Za-z_][\w]*=", words[0]):
        words = words[1:]
    while words and os.path.basename(words[0]) in WRAPPER_OPTIONS:
        wrapper = os.path.basename(words.pop(0))
        if lookup_ok and not wrapped and command_lookup(words):
            return [], [wrapper]
        wrapped.append(wrapper)
        words = unwrap_wrapper_options(words, wrapper)
        if wrapper == "timeout" and words:
            words.pop(0)
        while words and re.match(r"^[A-Za-z_][\w]*=", words[0]):
            words.pop(0)
    return words, wrapped


def unwrap_gh(args):
    args = args[:]
    while args and args[0].startswith("-"):
        option = args.pop(0)
        if option in ("--repo", "-R", "--hostname") and args:
            args.pop(0)
    return args


GITHUB_WRITE_INVALID = object()
PYTHON_FLAGS = set("bBdEhiIOqsSuvV")
PYTHON_VALUE_FLAGS = {"W", "X"}


def github_write_gh_args(words):
    """The gh arguments wrapped by github-write or a github_write.py script run."""
    if not words:
        return None
    if os.path.basename(words[0]) in ("github-write", "github_write.py"):
        return words[1:]
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", os.path.basename(words[0])):
        return None
    args = words[1:]
    index = 0
    while index < len(args):
        option = args[index]
        if option == "--":
            index += 1
            if index < len(args) and os.path.basename(args[index]) == "github_write.py":
                return args[index + 1 :]
            return None
        if option in ("-m", "-c") or option.startswith(("-m", "-c")):
            return None
        if option == "--check-hash-based-pycs":
            index += 2
            continue
        if option.startswith("--"):
            if any(
                os.path.basename(arg) == "github_write.py" for arg in args[index + 1 :]
            ):
                return GITHUB_WRITE_INVALID
            return None
        if option.startswith("-"):
            letters = option[1:]
            unknown = False
            while letters:
                flag, letters = letters[0], letters[1:]
                if flag in ("m", "c"):
                    return None
                if flag in PYTHON_VALUE_FLAGS:
                    if not letters:
                        index += 1
                    break
                if flag not in PYTHON_FLAGS:
                    unknown = True
                    break
            if unknown:
                if any(
                    os.path.basename(arg) == "github_write.py"
                    for arg in args[index + 1 :]
                ):
                    return GITHUB_WRITE_INVALID
                return None
            index += 1
            continue
        if os.path.basename(option) == "github_write.py":
            return args[index + 1 :]
        return None
    return None


def unwrap_github_write(args):
    args = args[:]
    while args and args[0].startswith("-"):
        option = args.pop(0)
        if option == "--timeout" and args:
            args.pop(0)
        elif option.startswith("--timeout="):
            continue
        else:
            return None
    return args


GH_API_VALUE_OPTIONS = {
    "-X",
    "--method",
    "-H",
    "--header",
    "-f",
    "--raw-field",
    "-F",
    "--field",
    "--input",
    "-q",
    "--jq",
    "-t",
    "--template",
    "--hostname",
    "-p",
    "--preview",
    "--cache",
}


def api_endpoint(args):
    index = 0
    while index < len(args):
        if args[index] in GH_API_VALUE_OPTIONS:
            index += 2
        elif args[index].startswith("-"):
            index += 1
        else:
            return args[index]
    return ""


def comment_segment(words):
    words, _ = unwrap(words[:])
    if (wrapped := github_write_gh_args(words)) is GITHUB_WRITE_INVALID:
        return False
    if wrapped:
        if (wrapped := unwrap_github_write(wrapped)) is None:
            return False
        words = ["gh", *wrapped]
    if not words or os.path.basename(words[0]) != "gh":
        return False
    args = unwrap_gh(words[1:])
    if args[:2] in (["pr", "comment"], ["pr", "review"], ["issue", "comment"]):
        return True
    if args[:1] == ["api"]:
        if api_endpoint(args[1:]) == "graphql":
            return not any("updatePullRequest" in arg for arg in args)
        return bool(
            re.fullmatch(
                r"/?repos/[^/]+/[^/]+/(?:pulls|issues)/(?:\d+/)?(?:comments|reviews)(?:/\d+(?:/[a-z_]+)?)?/?",
                api_endpoint(args[1:]).split("?", 1)[0],
            )
        )
    return False


@functools.lru_cache(maxsize=8)
def attribution_scan_text(command, reading):
    return "\n".join(
        " ".join(segment)
        for segment in shell_segments(command)
        if not comment_segment(segment)
    )


def raw_fallback(command):
    if not isinstance(command, str):
        return None
    if re.search(r"\bgit\b[^;&|\n]*\bpush\b[^;&|\n]*\b(?:main|master)\b", command):
        return PUSH_REASON
    if BAD_ATTR.search(command) and re.search(
        r"\b(?:git\s+commit|gh\s+(?:\S+\s+)*(?:pr\s+(?:create|edit|merge)|api))\b",
        command,
    ):
        return ATTR_REASON
    return None


PANE_NEST = [0]
PANE_SEEN = set()
PANE_TEXTS = {}
PANE_NEST_LIMIT = 3
PANE_NEST_REASON = (
    "Pane text nests pane commands more than 3 levels deep; send it in smaller steps."
)
HERDR_PAIRS = (
    ("agent", "start"),
    ("agent", "prompt"),
    ("pane", "run"),
    ("pane", "send-text"),
)
CURSOR_REASON = "Cursor starts only through ~/.claude/coordinator/cursor-start.sh <name> <pane> <worker|smart>; the provider and model come from settings."
AGY_REASON = "agy (Gemini) starts only through ~/.claude/coordinator/gemini-start.sh <name> <pane> <worker|smart> <report-dir>; the model comes from settings, and a raw agy start or an agy bypass flag is denied."
AGY_INFO_ARGS = {"--version", "--help", "-h", "help", "models"}
AGY_BYPASS_FLAGS = (
    "--dangerously-skip-permissions",
    "--remote-agent",
    "--remote-control",
)
AGY_PROMPT = re.compile(r"\s*agy(?:\s|$)")
PI_INFO_FLAGS = {"--list-models", "--help", "-h", "--version", "-v"}


def pi_info(args):
    """True when pi exits at once on an informational flag: the flag is its first argument, so it is no prompt text or option value."""
    return bool(args) and args[0] in PI_INFO_FLAGS


def herdr_subcommand(args):
    """The (group, verb) pair of a herdr call and the arguments after it."""
    index = 0
    while (
        index < len(args)
        and args[index] != "--"
        and args[index].startswith(("-", "$", "`"))
    ):
        if args[index] in (
            "--machine",
            "--remote",
            "--remote-keybindings",
            "--session",
            "--socket",
        ):
            index += 2
        else:
            index += 1
    pair = tuple(args[index : index + 2])
    if pair in HERDR_PAIRS:
        return pair, args[index + 2 :]
    return None, []


def herdr_text(rest):
    """The text of a herdr pane run, send-text or agent prompt: the words after the target and an optional `--`."""
    return " ".join(rest[1:][1 if rest[1:2] == ["--"] else 0 :])


def herdr_start_name(args):
    args = iter(args)
    for arg in args:
        if arg == "--":
            break
        if arg in ("--kind", "--pane", "--timeout"):
            next(args, None)
        elif not arg.startswith("-"):
            return arg
    return ""


def pi_kind(args):
    """The --kind values of a herdr agent start, trimmed and lowercased as herdr reads them."""
    kinds = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--kind"] + [
        a[len("--kind=") :] for a in args if a.startswith("--kind=")
    ]
    return [kind.strip().lower() for kind in kinds]


def guard_pi(executable, args, where=".", disabled=()):
    """Enforce launcher, name and model restrictions on agent starts."""
    if executable == "agy":
        if any(
            re.sub(r"^-+", "--", a.split("=", 1)[0]) in AGY_BYPASS_FLAGS for a in args
        ):
            return AGY_REASON
        return None if args[:1] and args[0] in AGY_INFO_ARGS else AGY_REASON
    if executable in ("cursor-agent", "agent"):
        return None if pi_info(args) else CURSOR_REASON
    if executable == "cursor":
        if args[:1] != ["agent"]:
            return None
        return None if pi_info(args[1:]) else CURSOR_REASON
    if executable == "herdr":
        pair, rest = herdr_subcommand(args)
        text = herdr_text(rest)
        if pair == ("agent", "start"):
            if "architect" in herdr_start_name(rest).lower():
                return (
                    "Herdr agent names cannot contain 'architect'; choose a job name."
                )
            kinds = pi_kind(rest)
            if "cursor" in kinds:
                return CURSOR_REASON
            if "agy" in kinds or "gemini" in kinds:
                return AGY_REASON
            agent_args = rest[rest.index("--") + 1 :] if "--" in rest else []
            if "codex" in kinds and (
                codex_widened(agent_args)
                or any(re.search(r"[$`]", a) for a in agent_args)
            ):
                return CODEX_REASON
            agent_args = [
                a
                for i, a in enumerate(agent_args)
                if agent_args[i - 1 : i] not in (["--cd"], ["-C"])
                and not a.startswith("--cd=")
            ]
            if (
                "pi" in kinds
                or any(re.search(r"[$`]", kind) for kind in kinds)
                or any("deepseek" in word.lower() for word in kinds + agent_args)
            ):
                return PI_REASON
        elif pair in (("pane", "run"), ("pane", "send-text")):
            if MODEL_COMMAND.match(text):
                return PI_REASON
            if PANE_NEST[0] >= PANE_NEST_LIMIT:
                return PANE_NEST_REASON
            # Each folder and reading parses its own copy of the pane text; one shared copy keeps PANE_SEEN small.
            text = PANE_TEXTS.setdefault(text, text)
            visit = (text, where, tuple(disabled), READING[0], PANE_NEST[0])
            if visit in PANE_SEEN:
                return None
            PANE_NEST[0] += 1
            try:
                reason = evaluate(text, where, disabled) or guard_pi_text(
                    text, where, disabled, 0, strict=True
                )
            finally:
                PANE_NEST[0] -= 1
            if not reason:
                PANE_SEEN.add(visit)
            return reason
        elif pair == ("agent", "prompt"):
            if MODEL_COMMAND.match(text):
                return PI_REASON
            if AGY_PROMPT.match(text):
                return AGY_REASON
    elif not pi_info(args):
        names_model = any(
            a in ("--provider", "--model") or a.startswith(("--provider=", "--model="))
            for a in args
        )
        if any("deepseek" in a.lower() for a in args) or not names_model:
            return PI_REASON
    return None


def pi_candidates(words, wrapped):
    """Agent calls of a stage, including herdr and pi behind unparsed wrapper options."""
    found = [words] + (
        [
            words[i:]
            for i, word in enumerate(words)
            if i and os.path.basename(word) in ("herdr", "pi")
        ]
        if wrapped
        else []
    )
    return [
        candidate
        for candidate in found
        if candidate
        and os.path.basename(candidate[0])
        in ("herdr", "pi", "cursor", "cursor-agent", "agent", "agy")
    ]


def guard_pi_text(text, where, disabled, depth, direct=True, strict=False):
    """guard_pi on the stages of a text and, from the masked words, on its $(...) and backtick bodies and on shell -c programs.
    Strict mode (text typed into a pane) also denies every pi run that is not an info flag."""
    if depth >= 3 or "guard_pi" in disabled:
        return None
    if strict and text.lstrip().startswith(("$(", "`")):
        body = next(word_substitutions(text), "")
        for stage in shell_segments(body):
            words, _ = unwrap(stage)
            if words and os.path.basename(words[0]) in ("echo", "printf"):
                echoed = echoed_text(words)
                if echoed.too_large:
                    return PANE_TOO_LARGE_REASON
                for reading in dict.fromkeys(text_readings(echoed)):
                    reason = guard_pi_text(
                        reading, where, disabled, depth + 1, strict=True
                    )
                    if reason:
                        return reason
    try:
        units = [segment for _, unit, _ in flow_units(text) for segment in unit]
    except ValueError:
        return None
    for segment in units:
        cleaned, _ = split_redirections(segment)
        words, wrapped = unwrap([unmask(word) for word in cleaned])
        if direct:
            for candidate in pi_candidates(words, wrapped):
                reason = guard_pi(
                    os.path.basename(candidate[0]), candidate[1:], where, disabled
                )
                if reason or (
                    strict
                    and os.path.basename(candidate[0]) == "pi"
                    and not pi_info(candidate[1:])
                ):
                    return reason or PI_REASON
        for nested in [
            body for word in segment for body in word_substitutions(word)
        ] + shell_programs(words):
            reason = guard_pi_text(nested, where, disabled, depth + 1, strict=strict)
            if reason:
                return reason
    return None


GUARDED_EXECUTABLES = {
    "herdr",
    "pi",
    "agy",
    "git",
    "gh",
    "pkill",
    "pgrep",
    "killall",
    "ps",
    "grep",
    "awk",
    "xargs",
    "rg",
    "find",
    "fd",
}


SHELL_KEYWORDS = {"then", "do", "else", "elif", "{", "}", "!"}
PLAIN_PROGRAMS = {"grep", "echo", "printf", "ps", "pgrep"}


def argument_word(words, index, keyword):
    """True when a later `agy` or `pi` word is an argument of a program that does not run its arguments (`timeout 30 grep -rn agy hooks/`), not a command: no shell keyword stands before it. `keyword` is the index of the first shell keyword after the first word, or len(words)."""
    return (
        index < keyword
        and os.path.basename(words[index]) in ("agy", "pi")
        and os.path.basename(words[0]) in PLAIN_PROGRAMS
    )


def evaluate_words(words, where, command, disabled, pipeline):
    executable = os.path.basename(words[0])
    args = words[1:]
    opts = []
    if executable == "git":
        while args and args[0].startswith("-"):
            option = args.pop(0)
            if option in ("-C", "-c", "--git-dir", "--work-tree") and args:
                value = args.pop(0)
                if option == "-C":
                    where = os.path.realpath(
                        os.path.join(where, os.path.expanduser(value))
                    )
                else:
                    opts += [option, value]
            elif option.startswith("-C") and len(option) > 2:
                where = os.path.realpath(os.path.join(where, option[2:]))
            elif option.startswith(("--git-dir=", "--work-tree=")):
                opts.append(option)
            elif option in ("--no-pager", "--bare", "--literal-pathspecs"):
                if option == "--bare":
                    opts.append(option)
            else:
                continue
        guards = (guard_push, guard_attribution, guard_memory, guard_big_repo_reads)
    elif executable == "gh":
        args = unwrap_gh(args)
        guards = (guard_attribution,)
    elif (wrapped_args := github_write_gh_args(words)) is GITHUB_WRITE_INVALID:
        return GITHUB_WRITE_OPTION_REASON
    elif wrapped_args:
        if (wrapped_args := unwrap_github_write(wrapped_args)) is None:
            return GITHUB_WRITE_OPTION_REASON
        args = unwrap_gh(wrapped_args)
        guards = (guard_attribution,)
    elif executable in ("herdr", "pi", "cursor", "cursor-agent", "agent", "agy"):
        return (
            None
            if "guard_pi" in disabled
            else guard_pi(executable, args, where, disabled)
        )
    elif executable in ("pkill", "pgrep", "killall", "ps", "grep", "awk", "xargs"):
        args = [executable, *args]
        guards = (guard_memory,)
    elif executable in ("rg", "find", "fd"):
        guards = (guard_search_roots,)
    else:
        return None
    for guard in guards:
        if guard.__name__ not in disabled:
            reason = (
                guard(args, where, opts, command, pipeline)
                if guard is guard_big_repo_reads
                else guard(executable, args, where)
                if guard is guard_search_roots
                else guard(args, where, opts, command)
            )
            if reason:
                return reason
    return None


EVALUATE_SECONDS = 5
EVALUATE_DEADLINE = [None]
CHECKED_PROGRAMS = {}
DEADLINE_REASON = f"Command takes more than {EVALUATE_SECONDS} seconds to check; split it into smaller commands."


class EvaluateDeadline(BaseException):
    """A BaseException, so no `except Exception` between a nested check and the outermost evaluate can turn it into an allow."""


def evaluate(command, cwd, disabled=()):
    """Checks the command. The outermost call denies when a nested check starts more than EVALUATE_SECONDS after it, when a pipe passes PIPE_STAGE_LIMIT stages, or when one commands() call counts more than COMMAND_WORD_LIMIT words."""
    if EVALUATE_DEADLINE[0] is not None:
        if time.monotonic() >= EVALUATE_DEADLINE[0]:
            raise EvaluateDeadline(f"more than {EVALUATE_SECONDS} seconds to check")
        return evaluate_readings(command, cwd, disabled)
    EVALUATE_DEADLINE[0] = time.monotonic() + EVALUATE_SECONDS
    CHECKED_PROGRAMS.clear()
    try:
        return evaluate_readings(command, cwd, disabled)
    except EvaluateDeadline as exc:
        log_failure(exc, command, "deadline")
        return DEADLINE_REASON
    except PipeTooLong as exc:
        log_failure(exc, command, "pipe-stages")
        return PIPE_REASON
    except TooManyWords as exc:
        log_failure(exc, command, "command-words")
        return COMMAND_WORD_REASON
    finally:
        EVALUATE_DEADLINE[0] = None


def evaluate_readings(command, cwd, disabled):
    """Checks the command under each of its `readings`; any reading that denies denies."""
    if command.strip() == "agy -p /usage --output-format json":
        return None
    previous = READING[0]
    if not PANE_NEST[0]:
        PANE_SEEN.clear()
        PANE_TEXTS.clear()
    try:
        for reading in readings(command):
            normalized = line_reading(reading)(command)
            READING[0] = reading
            reason = evaluate_reading(command, normalized, cwd, disabled)
            if reason:
                return reason
    finally:
        READING[0] = previous
    return None


def evaluate_reading(command, normalized_command, cwd, disabled):
    try:
        if "guard_memory" not in disabled and "guard_broad_kill" not in disabled:
            reason = guard_broad_kill(normalized_command) or guard_script_kill(
                normalized_command, cwd, disabled
            )
            if reason:
                return reason
        lookup_ok = quiet_lookup(command)
        for words, where, pipeline in commands(normalized_command, cwd):
            # Familiar wrappers may have incomplete option parsing. Inspect every later
            # guarded executable too, so a leftover option value cannot hide a command.
            # A later agy or pi word that is an argument of grep, echo, printf, ps or
            # pgrep is skipped.
            words, wrapped = unwrap(words, lookup_ok)
            if not words:
                continue
            candidates = [words]
            if wrapped:
                keyword = next(
                    (i for i, w in enumerate(words) if i and w in SHELL_KEYWORDS),
                    len(words),
                )
                candidates += [
                    words[index:]
                    for index, word in enumerate(words)
                    if os.path.basename(word) in GUARDED_EXECUTABLES
                    and not argument_word(words, index, keyword)
                ]
            for candidate in candidates:
                reason = evaluate_words(
                    candidate, where, normalized_command, disabled, pipeline
                )
                if reason:
                    return reason
        reason = guard_script_search_roots(normalized_command, cwd, disabled)
        if reason:
            return reason
        return guard_pi_text(normalized_command, cwd, disabled, 0, direct=False)
    except ValueError:
        return raw_fallback(normalized_command)


RECURSION_REASON = (
    "Command text nests too deeply to check; split it into smaller commands."
)
MEMORY_REASON = (
    "Command needs too much memory to check; split it into smaller commands."
)


def main():
    command = None
    try:
        data = json.load(sys.stdin)
        if data.get("tool_name", "Bash") != "Bash":
            return 0
        command = data["tool_input"]["command"]
        cwd = data["cwd"]
        if not isinstance(command, str) or not isinstance(cwd, str):
            raise ValueError("invalid hook input")
        reason = evaluate(command, cwd)
    except RecursionError as exc:
        log_failure(exc, command, "fail-closed")
        print(RECURSION_REASON, file=sys.stderr)
        return 2
    except MemoryError as exc:
        log_failure(exc, command, "fail-closed")
        print(MEMORY_REASON, file=sys.stderr)
        return 2
    except Exception as exc:
        log_failure(exc, command, "fail-closed" if STRICT_ERRORS else "fail-open")
        return 1 if STRICT_ERRORS else 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except MemoryError:
        os._exit(2)
