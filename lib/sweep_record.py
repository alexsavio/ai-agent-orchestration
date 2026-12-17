#!/usr/bin/env python3
"""Checks the record /finalize-sweep writes at the end of its validate step."""

import argparse
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orch_settings

from coordinator.watchers import agy_conversation

SHA = re.compile(r"[0-9a-f]{40}")
TOKEN = re.compile(r"[A-Za-z0-9_-]+")
CODEX_PATH = re.compile(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")
VALIDATOR_MARKER = "finalize-sweep validator"
SWEEP_MARKER = "finalize-sweep sweep agent"
COUNTS = ("slices", "sweep_agents", "validators", "findings")
FIELDS = ("head", "base", "clean", "mode", *COUNTS, "validator_ids", "verdicts")
VERDICTS = (
    "CONFIRMED_NEW",
    "CONFIRMED_REGRESSED",
    "DISPUTED_DROP",
    "RESPECT_DROP",
    "ALREADY_FIXED",
    "ALLOWED_PLANNED",
    "PREEXISTING",
    "FALSE",
    "NOT_WORTH_IT",
)
KEEP = ("CONFIRMED_NEW", "CONFIRMED_REGRESSED", "DISPUTED_DROP")
FINDING_KEYS = ("file", "line", "category", "summary")
SLICE_LINES = 400
MAX_SLICES = 50
RECORD_LIMIT = 4 * 1024 * 1024
SCRIPT_FIELDS = (
    "version",
    "run_nonce",
    "pr",
    "runtime",
    "model",
    "kind",
    "tree",
    "plan",
    "pr_text",
    "sweep_agent_ids",
    "items",
    "dropped",
    "open_fix",
    "deviation",
)
PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
EMPTY_HASH = hashlib.sha256(b"").hexdigest()
CLEAN_TREE = {
    "status": EMPTY_HASH,
    "diff": EMPTY_HASH,
    "cached": EMPTY_HASH,
    "untracked": {},
    "untracked_hash": hashlib.sha256(b"{}").hexdigest(),
}
GIT = shutil.which("git")
if not GIT:
    raise RuntimeError("git is not on PATH")
GIT = str(Path(GIT).resolve())
GIT_HOOKS = tempfile.TemporaryDirectory(prefix="orch-sweep-record-git-hooks-")
GIT_ENV = {
    key: value
    for key, value in os.environ.items()
    if key != "GIT_CONFIG_COUNT"
    and not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
}
GIT_ENV.update(
    {
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_ATTR_SOURCE": "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
)
GIT_CONFIG = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={GIT_HOOKS.name}",
    "-c",
    "core.attributesFile=/dev/null",
)


def git_config():
    """Disable every configured filter, including those named by tracked attributes."""
    done = subprocess.run(
        [
            GIT,
            *GIT_CONFIG,
            "config",
            "--null",
            "--name-only",
            "--get-regexp",
            r"^filter\..*\.(clean|process|required)$",
        ],
        capture_output=True,
        env=GIT_ENV,
        timeout=30,
    )
    if done.returncode not in (0, 1):
        raise OSError("cannot enumerate Git filters safely")
    overrides = []
    for key in done.stdout.decode().split("\0"):
        if key:
            overrides.extend(
                ("-c", f"{key}={'false' if key.endswith('.required') else ''}")
            )
    return (*GIT_CONFIG, *overrides)


def plan_problem(slices, paths=None):
    """Why a slice plan breaks the slicing rules, else None; with paths, every one must appear exactly once."""
    if not isinstance(slices, list) or not slices:
        return "the plan has no slices"
    seen = []
    for chunk in slices:
        files = chunk.get("files") if isinstance(chunk, dict) else None
        if (
            not isinstance(files, list)
            or not files
            or not all(
                isinstance(f, dict) and isinstance(f.get("path"), str) for f in files
            )
        ):
            return "a slice has no file list"
        lines = [f.get("lines") for f in files]
        if any(
            n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 0)
            for n in lines
        ):
            return f"slice {chunk.get('name')}: a line count is not a non-negative integer or null"
        binary = [n is None for n in lines]
        if any(binary) and (not all(binary) or chunk.get("name") != "binary"):
            return (
                f"slice {chunk.get('name')}: binary files go only in the binary slice"
            )
        if chunk.get("name") == "binary" and not all(binary):
            return "the binary slice holds a text file"
        size = sum(n or 0 for n in lines)
        total = chunk.get("lines")
        if isinstance(total, bool) or not isinstance(total, int) or total != size:
            return f"slice {chunk.get('name')}: lines is {chunk.get('lines')}, its files add up to {size}"
        if size > SLICE_LINES and len(files) > 1:
            return f"slice {chunk.get('name')}: {size} lines in {len(files)} files; only a single file may pass {SLICE_LINES}"
        seen += [f["path"] for f in files]
    twice = sorted({p for p in seen if seen.count(p) > 1})
    if twice:
        return f"{twice[0]} is in more than one slice"
    if paths is not None:
        missing = sorted(set(paths) - set(seen))
        if missing:
            return f"{missing[0]} is in no slice"
        extra = sorted(set(seen) - set(paths))
        if extra:
            return f"{extra[0]} is not a changed file"
    return None


def finding_keys(findings):
    return {tuple(f[key] for key in FINDING_KEYS) for f in findings}


def is_open_fix(finding):
    return finding["class"] == "fix" and "dispute" not in finding


def finding_problem(finding):
    """Why one kept or dropped finding has a missing or mistyped field, else None."""
    if not isinstance(finding, dict):
        return "a finding is not an object"
    name = finding.get("id")
    for field in ("id", "file", "category", "summary"):
        if not isinstance(finding.get(field), str) or not finding[field]:
            return f"finding {name}: {field} must be a non-empty string"
    line = finding.get("line")
    if isinstance(line, bool) or not isinstance(line, int) or line < 0:
        return f"finding {name}: line must be a non-negative integer"
    if finding.get("class") not in ("fix", "nit"):
        return f"finding {name}: class must be fix or nit"
    if finding.get("verdict") not in VERDICTS:
        return f"finding {name}: verdict {finding.get('verdict')!r} is not a validator verdict"
    if "dispute" in finding and (
        not isinstance(finding["dispute"], str)
        or not re.fullmatch(r"[0-9]+/[^:\n]+", finding["dispute"])
    ):
        return f"finding {name}: dispute must name a sweep comment and finding"
    if "reason" in finding and not isinstance(finding["reason"], str):
        return f"finding {name}: reason must be a string"
    return None


def script_problem(record):
    """Why a record written by orch-sweep fails the checks of its own fields, else None."""
    missing = [field for field in SCRIPT_FIELDS if field not in record]
    if missing:
        return f"missing field {missing[0]}"
    if record["version"] != 1 or isinstance(record["version"], bool):
        return "version must be 1"
    if not isinstance(record["run_nonce"], str) or not re.fullmatch(
        r"[0-9a-f]{32}", record["run_nonce"]
    ):
        return "run_nonce must be a 32-character hex nonce"
    if record["deviation"] is not None:
        return "deviation must be null"
    if not isinstance(record["pr"], str) or not PR_URL.fullmatch(record["pr"]):
        return "pr must be a GitHub pull request URL"
    if record["mode"] != "agents":
        return "an orch-sweep record runs in agents mode"
    if record["runtime"] not in ("codex", "claude", "agy"):
        return "runtime must be codex, claude or agy"
    if not isinstance(record["model"], str) or not record["model"]:
        return "model must name the agents' model"
    if record["kind"] != "full":
        return "kind must be full"
    if record["pr_text"] != 1 or isinstance(record["pr_text"], bool):
        return "pr_text must be 1; every orch-sweep run checks the PR title and body"
    expected = 2 * record["slices"] + record["pr_text"]
    if record["sweep_agents"] != expected:
        return f"{record['sweep_agents']} sweep_agents; {record['slices']} slices and pr_text {record['pr_text']} start {expected}"
    ids = record["sweep_agent_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
        return "sweep_agent_ids must be a list of non-empty strings"
    if len(set(ids)) != len(ids) or len(ids) != record["sweep_agents"]:
        return f"{len(set(ids))} distinct sweep_agent_ids for {record['sweep_agents']} sweep agents"
    shared = sorted(set(ids) & set(record["validator_ids"]))
    if shared:
        return f"validator id {shared[0]} is also a sweep agent id"
    tree = record["tree"]
    if (
        not isinstance(tree, dict)
        or tree.get("head") != record["head"]
        or any(tree.get(k) != v for k, v in CLEAN_TREE.items())
    ):
        return "tree must hold the five tree values of a clean tree at head"
    why = plan_problem(record["plan"])
    if why:
        return f"plan: {why}"
    if len(record["plan"]) != record["slices"]:
        return f"plan has {len(record['plan'])} slices, slices is {record['slices']}"
    items, dropped = record["items"], record["dropped"]
    if not isinstance(items, list) or not isinstance(dropped, list):
        return "items and dropped must be lists of findings"
    seen = set()
    for finding in items + dropped:
        why = finding_problem(finding)
        if why:
            return why
        if finding["id"] in seen:
            return f"finding id {finding['id']} appears twice"
        seen.add(finding["id"])
    if any(i["verdict"] not in KEEP for i in items):
        return "an item has a verdict that drops it"
    kept = sum(record["verdicts"].get(v, 0) for v in KEEP)
    if len(items) != kept:
        return f"{len(items)} items for {kept} kept verdicts"
    if any(i["verdict"] in KEEP for i in dropped):
        return "a dropped finding has a verdict that keeps it"
    if len(items) + len(dropped) != record["findings"]:
        return f"{len(items)} items and {len(dropped)} dropped for {record['findings']} findings"
    for verdict in VERDICTS:
        held = sum(1 for i in items + dropped if i["verdict"] == verdict)
        said = record["verdicts"].get(verdict, 0)
        if held != said:
            return f"the findings hold {verdict} {held}, verdicts says {said}"
    fixes = sum(map(is_open_fix, items))
    open_fix = record["open_fix"]
    if isinstance(open_fix, bool) or not isinstance(open_fix, int) or open_fix < 0:
        return "open_fix must be a non-negative integer"
    if open_fix != fixes:
        return f"open_fix is {record['open_fix']}, the items hold {fixes} fix findings"
    return None


def problem(path, head, base=None):
    """(why, record): why the record fails the checks that need no git, else (None, record)."""
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except FileNotFoundError:
        return f"{path}: no sweep record", None
    except OSError as error:
        return f"{path}: cannot read: {error}", None
    except ValueError as error:
        return f"{path}: not valid JSON: {error}", None
    if not isinstance(record, dict):
        return f"{path}: the record must be a JSON object", None
    rich = record.get("tool") == "orch-sweep"
    required = FIELDS if rich else ("head", "base", "findings", "validator_ids")
    missing = [field for field in required if field not in record]
    if missing:
        return f"{path}: missing field {missing[0]}", None
    for name, sha in (("head", record["head"]), ("base", record["base"])):
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            return f"{path}: {name} {sha!r} is not a full 40-character SHA", None
    for name, sha in (("--head", head), ("--base", base)):
        if sha is not None and not SHA.fullmatch(sha):
            return f"{name} {sha!r} is not a full 40-character SHA", None
    if not rich:
        findings, ids = record["findings"], record["validator_ids"]
        if isinstance(findings, bool) or not isinstance(findings, int) or findings < 0:
            return f"{path}: findings must be a non-negative integer", None
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return f"{path}: validator_ids must be a list of strings", None
        if findings > 0 and not ids:
            return f"{path}: {findings} findings and no validator id", None
        if base and record["base"] != base:
            return f"{path}: base {record['base']}, expected {base}", None
        return None, record
    if record["clean"] is not True:
        return (
            f"{path}: clean must be true; the sweep needs a committed head and a clean tree",
            None,
        )
    for field in COUNTS:
        value = record[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return f"{path}: {field} must be a non-negative integer", None
    if record["head"] == record["base"]:
        return f"{path}: head equals base; the sweep covered an empty diff", None
    if record["slices"] < 1:
        return f"{path}: slices must be at least 1", None
    if record["sweep_agents"] < 1:
        return f"{path}: sweep_agents must be at least 1", None
    if record["sweep_agents"] < 2 * record["slices"]:
        return (
            f"{path}: {record['sweep_agents']} sweep_agents for {record['slices']} slices; each slice starts two",
            None,
        )
    if base and record["base"] != base:
        return f"{path}: base is {record['base']}, expected {base}", None
    verdicts = record["verdicts"]
    if not isinstance(verdicts, dict) or any(
        isinstance(n, bool) or not isinstance(n, int) or n < 0
        for n in verdicts.values()
    ):
        return f"{path}: verdicts must map each verdict to a count", None
    unknown = [key for key in verdicts if key not in VERDICTS]
    if unknown:
        return f"{path}: unknown verdict {unknown[0]}", None
    ids = record["validator_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
        return f"{path}: validator_ids must be a list of non-empty strings", None
    if len(set(ids)) != len(ids):
        return f"{path}: validator_ids repeat an id", None
    if len(ids) != record["validators"]:
        return (
            f"{path}: {len(ids)} validator_ids for {record['validators']} validators",
            None,
        )
    if record["findings"] > 0 and record["validators"] < 1:
        return f"{path}: {record['findings']} findings and no validator started", None
    if sum(verdicts.values()) != record["findings"]:
        return (
            f"{path}: verdicts add up to {sum(verdicts.values())}, findings is {record['findings']}",
            None,
        )
    if rich:
        why = script_problem(record)
        if why:
            return f"{path}: {why}", None
    return None, record


def git(*args):
    """Stdout of a git command in the current repo, else None."""
    try:
        if args and args[0] == "diff":
            args = ("diff", "--no-ext-diff", "--no-textconv", *args[1:])
        done = subprocess.run(
            [GIT, *git_config(), *args],
            capture_output=True,
            env=GIT_ENV,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def since(path, swept, base, head):
    """(why, commits): why the record's commits do not fit head, else the log of the commits after the swept one."""
    for sha in (swept, base, head):
        if git("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}") is None:
            return f"{path}: git cannot resolve {sha}", ""
    if swept == base:
        return f"{path}: head equals base; the sweep covered an empty diff", ""
    if git("merge-base", "--is-ancestor", base, swept) is None:
        return f"{path}: base {base} is not an ancestor of the swept {swept}", ""
    if git("merge-base", "--is-ancestor", swept, head) is None:
        return (
            f"{path}: swept {swept}, which is not an ancestor of the PR head {head}",
            "",
        )
    commits = git("log", "--oneline", f"{swept}..{head}")
    if commits is None:
        return f"{path}: git log {swept}..{head} failed", ""
    return None, commits


def one_line(text):
    """The text with control characters escaped, so a diagnostic stays one line."""
    return re.sub(r"[\x00-\x1f\x7f]", lambda m: repr(m.group())[1:-1], text)


def claude_transcript(session, agent_id):
    root = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    pattern = os.path.join(
        glob.escape(root),
        "projects",
        "*",
        session,
        "subagents",
        f"agent-{agent_id}.jsonl",
    )
    return next(iter(glob.glob(pattern)), None)


def claude_session_transcript(agent_id):
    """A persisted standalone Claude validator session, keyed by its session id."""
    root = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    pattern = os.path.join(glob.escape(root), "projects", "*", f"{agent_id}.jsonl")
    return next(iter(glob.glob(pattern)), None)


def codex_transcripts(session, agent_id):
    if not CODEX_PATH.fullmatch(agent_id):
        return []
    root = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    matches = []
    for candidate in glob.glob(
        os.path.join(glob.escape(root), "sessions", "**", "rollout-*.jsonl"),
        recursive=True,
    ):
        try:
            with open(candidate, encoding="utf-8") as handle:
                spawn = json.loads(handle.readline())["payload"]["source"]["subagent"][
                    "thread_spawn"
                ]
            if (
                spawn.get("parent_thread_id") == session
                and spawn.get("agent_path") == agent_id
            ):
                matches.append(candidate)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return matches


def codex_session_transcripts(agent_id):
    """Persistent standalone Codex sessions written by orch-sweep agents."""
    root = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    matches = []
    for candidate in glob.glob(
        os.path.join(glob.escape(root), "sessions", "**", "rollout-*.jsonl"),
        recursive=True,
    ):
        try:
            with open(candidate, encoding="utf-8") as handle:
                meta = json.loads(handle.readline())["payload"]
            if meta.get("id") == agent_id:
                matches.append(candidate)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return matches


AGY_META_TAG = re.compile(r"\s*\n<([A-Z][A-Z0-9_]*)>")
AGY_SUBAGENT_HEADER = re.compile(
    r"\A(?:The following is a <SYSTEM_MESSAGE>[^\n]*\n\n)?"
    r"<SYSTEM_MESSAGE>\n\[Message\] timestamp=\S+ sender=([A-Za-z0-9_-]+) "
    r"priority=\S+ content="
)


def agy_session_transcript(agent_id):
    """The messages of the agy conversation with this id."""
    return agy_conversation.transcript(agent_id, agy_store())


def agy_store():
    return os.environ.get("AGY_CONVERSATIONS_DIR") or agy_conversation.STORE


def agy_home():
    return os.environ.get("AGY_HOME") or os.path.expanduser("~/.gemini/antigravity-cli")


def agy_brain_transcript(agent_id):
    """The full JSONL transcript of an agy conversation under AGY_HOME/brain."""
    if not TOKEN.fullmatch(agent_id):
        return None
    current = Path(agy_home())
    for part in (
        "brain",
        agent_id,
        ".system_generated",
        "logs",
        "transcript_full.jsonl",
    ):
        current = current / part
        if current.is_symlink():
            return None
    return str(current) if current.exists() else None


def agy_trailing_metadata(tail):
    """Whether tail consists solely of agy's trailing <TAG>...</TAG> metadata blocks."""
    tail = tail.rstrip()
    pos = 0
    while pos < len(tail):
        match = AGY_META_TAG.match(tail, pos)
        if not match:
            return False
        close = f"</{match.group(1)}>"
        end = tail.find(close, match.end())
        if end == -1:
            return False
        pos = end + len(close)
    return True


def agy_user_request(text):
    """The request inside agy's <USER_REQUEST> envelope, or "" when it is malformed.

    Text without the wrapper is returned unchanged.
    """
    if not isinstance(text, str):
        return ""
    if not text.startswith("<USER_REQUEST>"):
        return text
    opening = "<USER_REQUEST>\n"
    body, close, tail = text.partition("\n</USER_REQUEST>")
    if body.startswith(opening) and close and agy_trailing_metadata(tail):
        return body[len(opening) :]
    return ""


def agy_subagent_message(text):
    """Return (sender, body) from an agy subagent's initial SYSTEM_MESSAGE."""
    if not isinstance(text, str) or not text.endswith("\n</SYSTEM_MESSAGE>"):
        return None, None
    match = AGY_SUBAGENT_HEADER.match(text)
    if not match:
        return None, None
    body = text[match.end() : -len("\n</SYSTEM_MESSAGE>")]
    if "\n[Message] timestamp=" in body or "\n</SYSTEM_MESSAGE>" in body:
        return None, None
    return match.group(1), body


def agy_manual_brief(path, swept, session, agent_id, found, kind):
    """Why an agy brain transcript fails the manual validator brief check, else None."""
    with open(found, encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("transcript row is not a JSON object")
    first = next(
        (r for r in rows if r.get("type") in ("USER_INPUT", "SYSTEM_MESSAGE")),
        {},
    )
    if first.get("type") == "SYSTEM_MESSAGE" and first.get("source") == "SYSTEM":
        sender, text = agy_subagent_message(first.get("content"))
        if sender == session and VALIDATOR_MARKER in text and swept in text:
            return None
        return (
            f"{path}: {kind} {agent_id} brief must include {VALIDATOR_MARKER} "
            f"and name {swept} from session {session}"
        )
    if first.get("type") == "USER_INPUT":
        text = agy_user_request(first.get("content"))
        if (
            VALIDATOR_MARKER in text
            and swept in text
            and re.search(rf"(?m)^session: {re.escape(session)}$", text)
        ):
            return None
    return (
        f"{path}: {kind} {agent_id} brief must include {VALIDATOR_MARKER} "
        f"and name {swept} and the line session: {session}"
    )


def message_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


def initial_user_message(messages):
    for message in messages:
        if message.get("role") != "user":
            continue
        metadata = message.get("internal_chat_message_metadata_passthrough") or {}
        kinds = metadata.get("content_item_kinds", [])
        if kinds and all(
            k in {"agents_md.instructions", "environments.environment_context"}
            for k in kinds
        ):
            continue
        return message_text(message.get("content"))
    return ""


def assistant_answer(messages, family):
    final = next(
        (
            m
            for m in reversed(messages)
            if m.get("role") == "assistant" and m.get("phase") in (None, "final_answer")
        ),
        {},
    )
    if family == "Claude":
        for message in reversed(messages):
            if message.get("role") != "assistant":
                continue
            content = message.get("content", [])
            if not isinstance(content, list):
                continue
            for block in reversed(content):
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_use"
                    and block.get("name") == "StructuredOutput"
                ):
                    return block["input"]
    elif family == "Agy":
        for message in reversed(messages):
            if message.get("role") != "assistant":
                continue
            tool_calls = message.get("tool_calls")
            if not isinstance(tool_calls, list):
                continue
            for call in reversed(tool_calls):
                if (
                    isinstance(call, dict)
                    and call.get("name") == "finish"
                    and isinstance(call.get("args"), dict)
                ):
                    return call["args"]
    return json.loads(message_text(final.get("content")))


def standalone_evidence(found, family, swept, session, record, verified, kind):
    with open(found, encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    messages = []
    for row in rows:
        if family == "Codex" and row.get("type") == "response_item":
            message = row.get("payload", {})
            if message.get("type") == "message":
                messages.append(message)
        elif family == "Claude" and row.get("type") in ("user", "assistant"):
            if row.get("sessionId") != record["_agent_id"]:
                return "transcript session id does not match agent id"
            messages.append(row.get("message", {}))
        elif family == "Agy":
            row_type = row.get("type")
            if row_type == "USER_INPUT":
                messages.append(
                    {"role": "user", "content": agy_user_request(row.get("content"))}
                )
            elif row_type == "SYSTEM_MESSAGE":
                messages.append({"role": "user", "content": row.get("content")})
            elif row_type == "PLANNER_RESPONSE":
                messages.append(
                    {
                        "role": "assistant",
                        "content": row.get("content", ""),
                        "tool_calls": row.get("tool_calls"),
                    }
                )
    brief = initial_user_message(messages)
    header = brief.splitlines()[:3]
    expected = {
        "worker_session": session,
        "head": swept,
        "nonce": record["run_nonce"],
        "base": record["base"],
        "pr": record["pr"],
    }
    marker = VALIDATOR_MARKER if kind == "validator" else SWEEP_MARKER
    if (
        len(header) != 3
        or header[1] != f"{marker} {swept}"
        or not header[2].startswith("Sweep binding: ")
    ):
        return f"initial user message must bind {kind} marker, head, worker session and run nonce"
    bound = json.loads(header[2].removeprefix("Sweep binding: "))
    if kind == "sweep agent":
        count = bound.pop("sweep_agents", None)
        index = bound.pop("sweep_index", None)
        if (
            type(count) is not int
            or count != record["sweep_agents"]
            or type(index) is not int
            or not 0 <= index < count
            or index in verified["jobs"]
        ):
            return "sweep job manifest does not cover the recorded jobs exactly once"
    if bound != expected:
        return f"initial user message must bind {kind} marker, head, base, PR, worker session and run nonce"
    answer = assistant_answer(messages, family)
    if kind == "sweep agent":
        if not isinstance(answer.get("findings"), list):
            return "transcript has no completed sweep findings answer"
        if answer["findings"] and not record["findings"]:
            return "sweep transcript has findings but record claims none"
        keys = finding_keys(answer["findings"])
        verified["findings"].update(keys)
        verified["jobs"].add(index)
        return None
    given = answer.get("verdicts")
    if not isinstance(given, list) or not given:
        return "transcript has no validator verdicts"
    findings = json.loads(brief.rsplit("\n--- Findings ---\n", 1)[-1])
    if not isinstance(findings, list):
        return "initial user message has no findings payload"
    described = {f["id"]: f for f in findings}
    if len(described) != len(findings):
        return "initial user message repeats a finding id"
    entries = {f["id"]: f for f in record["items"] + record["dropped"]}
    local = set()
    for verdict in given:
        name = verdict.get("id")
        if name in local or name in verified or name not in entries:
            return "transcript verdict ids do not match record findings"
        if name not in described or any(
            described[name].get(k) != entries[name].get(k) for k in FINDING_KEYS
        ):
            return f"record finding {name} differs from the initial validator brief"
        if any(
            verdict.get(k) != entries[name].get(k)
            for k in ("verdict", "class", "reason")
        ):
            return f"record verdict, class or reason for {name} differs from transcript"
        local.add(name)
    if local != set(described):
        return "transcript verdict ids do not cover its initial findings"
    verified.update(local)
    return None


def transcript_problem(
    path, swept, session, agent_id, record=None, verified=None, kind="validator"
):
    if not TOKEN.fullmatch(agent_id) and not CODEX_PATH.fullmatch(agent_id):
        return f"{path}: {kind} id {agent_id!r} is not a plain id"
    candidates = []
    if record is not None:
        runtime = record["runtime"]
        if runtime == "claude":
            found = claude_session_transcript(agent_id)
            if found:
                candidates.append(("Claude", found, True))
        elif runtime == "codex":
            candidates.extend(
                ("Codex", found, True) for found in codex_session_transcripts(agent_id)
            )
        elif runtime == "agy":
            found = agy_brain_transcript(agent_id)
            if found:
                candidates.append(("Agy", found, True))
    else:
        if TOKEN.fullmatch(agent_id):
            found = claude_transcript(session, agent_id)
            if found:
                candidates.append(("Claude", found, False))
        candidates.extend(
            ("Codex", found, False) for found in codex_transcripts(session, agent_id)
        )
        brain_found = agy_brain_transcript(agent_id)
        if brain_found:
            candidates.append(("AgyBrain", brain_found, False))
        try:
            found = agy_session_transcript(agent_id)
        except ValueError as error:
            found = None
            try:
                database = agy_conversation.database(agent_id, agy_store())
            except ValueError:
                database = None
            if database and database.exists() and not brain_found:
                return f"{path}: {kind} {agent_id} transcript cannot read: {error}"
        if found:
            candidates.append(("Agy", found, False))
    if not candidates:
        families = "Claude or Codex subagent transcript or agy conversation"
        if record is not None:
            families = {
                "claude": "Claude subagent transcript",
                "codex": "Codex subagent transcript",
                "agy": "agy brain transcript",
            }[record["runtime"]]
        return f"{path}: {kind} {agent_id} is no supported {families} of session {session}; Pi and Cursor validators are unsupported"
    committed = git("show", "-s", "--format=%ct", swept)
    if committed is None:
        return f"{path}: git cannot read the commit time of {swept}"
    newest_problem, newest_mtime = None, float("-inf")
    for family, found, persisted in candidates:
        try:
            mtime = os.path.getmtime(
                agy_conversation.database(agent_id, agy_store())
                if family == "Agy" and not persisted
                else found
            )
            if mtime < int(committed):
                issue = f"{path}: {kind} {agent_id} was written before commit {swept}"
            elif family == "Codex" and not persisted and CODEX_PATH.fullmatch(agent_id):
                issue = (
                    None
                    if agent_id.startswith(
                        f"/root/finalize_sweep_validator_{swept[:12]}"
                    )
                    else f"{path}: Codex {kind} {agent_id} must start with /root/finalize_sweep_validator_{swept[:12]}"
                )
            elif persisted:
                reason = standalone_evidence(
                    found,
                    family,
                    swept,
                    session,
                    dict(record, _agent_id=agent_id),
                    verified,
                    kind,
                )
                issue = f"{path}: {kind} {agent_id}: {reason}" if reason else None
            elif family == "AgyBrain":
                issue = agy_manual_brief(path, swept, session, agent_id, found, kind)
            else:
                if family == "Agy":
                    first = next(
                        (
                            message["content"]
                            for message in found
                            if message["role"] in ("user", "system")
                        ),
                        "",
                    )
                else:
                    with open(found, encoding="utf-8") as handle:
                        first = next(
                            (
                                json.loads(line).get("message", {}).get("content", "")
                                for line in handle
                                if json.loads(line).get("type") == "user"
                            ),
                            "",
                        )
                text = (
                    "".join(
                        block.get("text", "")
                        for block in first
                        if isinstance(block, dict)
                    )
                    if isinstance(first, list)
                    else first
                )
                required = f"{VALIDATOR_MARKER} and name {swept}"
                if family == "Agy":
                    required += f" and the line session: {session}"
                issue = (
                    None
                    if isinstance(text, str)
                    and VALIDATOR_MARKER in text
                    and swept in text
                    and (
                        family != "Agy"
                        or re.search(rf"(?m)^session: {re.escape(session)}$", text)
                    )
                    else f"{path}: {kind} {agent_id} brief must include {required}"
                )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
        ) as error:
            issue = f"{path}: {kind} {agent_id} transcript cannot read: {error}"
            mtime = float("-inf")
        if issue is None:
            return None
        if mtime >= newest_mtime:
            newest_problem, newest_mtime = issue, mtime
    return newest_problem


MARKER = "<!-- orch-sweep v1 -->"
GATE_PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
GH_TIMEOUT = 45


def gate_git(*args, ancestor=False):
    try:
        done = subprocess.run(
            [GIT, *git_config(), *args],
            capture_output=True,
            env=GIT_ENV,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise GateError(f"git {' '.join(args)}: {error}") from error
    if ancestor and done.returncode == 1:
        return False
    if done.returncode:
        raise GateError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def gate_since(base, head):
    for commit in (base, head):
        gate_git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if gate_git("merge-base", "--is-ancestor", base, head, ancestor=True) is False:
        return f"base {base} is not an ancestor of the swept {head}"
    gate_git("log", "--oneline", f"{head}..{head}")
    return None


def inflate(packed):
    """The text of a base64 zlib stream; None unless it is complete and within RECORD_LIMIT bytes."""
    stream = zlib.decompressobj()
    data = stream.decompress(base64.b64decode(packed, validate=True), RECORD_LIMIT + 1)
    if len(data) > RECORD_LIMIT or not stream.eof or stream.unused_data:
        return None
    return data.decode()


def comment_record(body):
    """The orch-sweep record in a sweep comment, else None."""
    if MARKER not in body:
        return None
    block = re.search(r"<!-- orch-sweep-record\n(.*?)\n-->", body, re.S)
    packed = None
    if not block:
        packed = re.search(r"<!-- orch-sweep-record-z\n(.*?)\n-->", body, re.S)
        if not packed:
            block = re.search(r"```json\n(.*?)\n```", body, re.S)
    try:
        if packed:
            text = inflate(packed.group(1))
        else:
            text = block.group(1) if block else None
        record = None if text is None else json.loads(text)
    except (ValueError, RecursionError, zlib.error):
        return None
    if not isinstance(record, dict) or record.get("tool") != "orch-sweep":
        return None
    return record


class GateError(Exception):
    """A gate that cannot read GitHub, Git or its settings."""


def github_timeout(deadline):
    timeout = (
        GH_TIMEOUT if deadline is None else min(GH_TIMEOUT, deadline - time.monotonic())
    )
    if timeout <= 0:
        raise GateError("GitHub gate deadline exceeded")
    return timeout


def gh_json(*args, deadline=None):
    timeout = github_timeout(deadline)
    try:
        done = subprocess.run(
            ["gh", *args], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise GateError(f"gh {' '.join(args)} timed out after {timeout:.3g}s") from None
    except OSError as error:
        raise GateError(f"cannot run gh: {error}") from error
    if done.returncode:
        tail = done.stderr.strip().splitlines()[-1:] or [""]
        raise GateError(f"gh {' '.join(args)} failed: {tail[0]}")
    try:
        return json.loads(done.stdout)
    except ValueError as error:
        raise GateError(f"gh {' '.join(args)}: not JSON: {error}") from error


def github_login(deadline=None):
    user = gh_json("api", "user", deadline=deadline)
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not login:
        raise GateError("cannot read the authenticated GitHub login")
    return login.casefold()


def configured_author_login(*, viewer=None, deadline=None):
    try:
        login = orch_settings.resolved_global(
            orch_settings.config_path(os.environ), os.environ
        )["ORCH_PR_AUTHOR"]
    except orch_settings.ConfigError as error:
        raise GateError(str(error)) from error
    return (viewer or github_login(deadline)) if login == "@me" else login.casefold()


def actor_login(actor):
    return ((actor or {}).get("login") or "").casefold()


def trusted_sweep_logins(author, own_login, reviewer):
    if own_login and author != own_login:
        return {own_login}
    return {author, reviewer} - {""}


def record_problem(record, head):
    """Why a published record fails schema validation, else None."""
    with tempfile.TemporaryDirectory(prefix="orch-gate-") as scratch:
        path = Path(scratch, "record.json")
        path.write_text(json.dumps(record))
        why, _ = problem(str(path), head)
    if why:
        return (
            f"the {record.get('kind')} sweep record of {head}: {why.split(': ', 1)[1]}"
        )
    if record["slices"] > MAX_SLICES:
        return f"{record['slices']} slices pass the limit of {MAX_SLICES}"
    return None


def base_settings_text(base, filename):
    listed = gate_git("ls-tree", "--name-only", base, "--", filename)
    return gate_git("show", f"{base}:{filename}") if listed.strip() else ""


def github_settings_text(repo, base, filename, deadline):
    tree = gh_json("api", f"repos/{repo}/git/trees/{base}", deadline=deadline)["tree"]
    for entry in tree:
        if entry["path"] == filename:
            blob = gh_json(
                "api", f"repos/{repo}/git/blobs/{entry['sha']}", deadline=deadline
            )
            return base64.b64decode(blob["content"]).decode()
    return ""


def committed_settings(repo, base, *, remote=False, deadline=None):
    if not isinstance(base, str) or not SHA.fullmatch(base):
        raise GateError("the PR response has no valid base.sha")
    filename = orch_settings.REPO_FILE
    label = f"{repo}@{base}:{filename}"
    try:
        text = (
            github_settings_text(repo, base, filename, deadline)
            if remote
            else base_settings_text(base, filename)
        )
        return {
            setting.key: value
            for setting, value in orch_settings.validate(
                orch_settings.parse(text, label), label, "repo"
            ).items()
        }
    except (OSError, ValueError) as error:
        raise GateError(f"cannot read committed settings: {error}") from error


def finalize_enabled(config):
    setting = orch_settings.BY_KEY[orch_settings.FINALIZE_SETTING]
    return bool(config.get(setting.key, setting.default))


def pr_merge_base(base, head):
    if not isinstance(base, str) or not SHA.fullmatch(base):
        raise GateError("the PR response has no valid base.sha")
    if gate_git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}") is None:
        raise GateError(f"git cannot resolve live base {base}; fetch the base branch")
    found = gate_git("merge-base", base, head)
    if not found:
        raise GateError(
            f"git cannot find the merge base of live base {base} and {head}"
        )
    return found.strip()


def github_merge_base(repo, base, head, *, deadline):
    comparison = gh_json(
        "api", f"repos/{repo}/compare/{base}...{head}?per_page=1", deadline=deadline
    )
    return comparison["merge_base_commit"]["sha"]


def review_disputes(body):
    """Scoped disputes in visible prose, excluding comments, quotations and fenced examples."""
    body = re.sub(r"<!--.*?(?:-->|$)", "", body or "", flags=re.S)
    disputes, fence, quoted = set(), None, False
    for line in body.splitlines():
        listed = re.match(r"^\s*(?:[-+*]|[0-9]+[.)])\s+", line)
        line = re.sub(r"^\s*(?:[-+*]|[0-9]+[.)])\s+", "", line).lstrip()
        if not line:
            quoted = False
        if line.startswith(">"):
            if not fence:
                quoted = True
            continue
        if not fence and quoted:
            if not listed and not re.match(r"^(?:#{1,6}\s|`{3,}|~{3,})", line):
                continue
            quoted = False
        marker = re.match(r"(`{3,}|~{3,})(.*)$", line)
        if fence:
            if (
                marker
                and marker[1][0] == fence[0]
                and len(marker[1]) >= len(fence)
                and not marker[2].strip()
            ):
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        match = re.fullmatch(r"Sweep dispute ([0-9]+)/([^:\n]+):[ \t]+(.+)", line)
        if match:
            reason = re.sub(r"<[^>]*>", "", match[3]).strip(" \t*_`~")
            reason = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", reason)
            if any(char.isalnum() for char in reason):
                disputes.add((int(match[1]), match[2].strip()))
    return disputes


class OpenFix(str):
    """A valid reusable record whose remaining fixes need reviewer assessment."""


def gate_evidence(
    url,
    head,
    base_ref,
    merge_base,
    trusted,
    comments,
    review_body,
    record_info=None,
    *,
    check_ancestry=False,
):
    latest = None
    for comment in comments:
        if actor_login(comment.get("user")) not in trusted:
            continue
        record = comment_record(comment.get("body") or "")
        if (
            record
            and record.get("pr") == url
            and record.get("head") == head
            and record.get("kind") == "full"
        ):
            latest = (record, comment.get("id"))
    if not latest:
        return (
            f"no full orch-sweep comment by a trusted login for the exact head {head}"
        )
    record, cid = latest
    why = record_problem(record, head)
    if why:
        return why
    if check_ancestry:
        why = gate_since(record["base"], head)
        if why:
            return why
    merge_base = merge_base()
    if record["base"] != merge_base:
        return f"the PR base changed since the full sweep: it swept from {record['base']}, and {base_ref} gives {merge_base}; run orch-sweep run"
    if record_info is not None:
        record_info["comment_id"] = cid
    if record["open_fix"] and callable(review_body):
        review_body = review_body()
    disputes = review_disputes(review_body if isinstance(review_body, str) else None)
    undisputed = [
        f"{cid}/{item['id']}"
        for item in record["items"]
        if is_open_fix(item) and (cid, item["id"]) not in disputes
    ]
    if undisputed:
        return OpenFix(
            f"the full sweep of {head} has {len(undisputed)} open fix findings; disputes parsed: {len(disputes)}; undisputed: {', '.join(undisputed)}"
        )
    return None


def gate(url, head, review_body=None, record_info=None):
    """Why the PR may not be approved, else None; raises GateError on a failed read.

    record_info, when supplied, receives the sweep status for CLI output.
    """
    match = GATE_PR_URL.fullmatch(url)
    if not match:
        return f"--pr {url!r} is not a GitHub pull request URL"
    if not SHA.fullmatch(head):
        return f"--head {head!r} is not a full 40-character SHA"
    repo, number = match.group(1), int(match.group(2))
    pr = gh_json("api", f"repos/{repo}/pulls/{number}")
    live = (pr.get("head") or {}).get("sha")
    if live != head:
        return f"the PR head is {live}, not {head}"
    base = pr.get("base") or {}
    if not finalize_enabled(committed_settings(repo, base.get("sha"))):
        if record_info is not None:
            record_info["disabled"] = True
        return None
    merge_base = pr_merge_base(base.get("sha"), head)
    me = github_login()
    own_login = configured_author_login(viewer=me)
    trusted = trusted_sweep_logins(actor_login(pr.get("user")), own_login, me)
    pages = gh_json(
        "api", "--paginate", "--slurp", f"repos/{repo}/issues/{number}/comments"
    )

    def latest_review_body():
        reviews = gh_json(
            "api", "--paginate", "--slurp", f"repos/{repo}/pulls/{number}/reviews"
        )
        own = [
            r
            for page in reviews
            for r in page
            if actor_login(r.get("user")) == me
            and r.get("commit_id") == head
            and r.get("submitted_at")
        ]
        return max(own, key=lambda r: r["submitted_at"]).get("body") if own else ""

    return gate_evidence(
        url,
        head,
        base.get("ref"),
        lambda: merge_base,
        trusted,
        (c for page in pages for c in page),
        latest_review_body if review_body is None else review_body,
        record_info,
        check_ancestry=True,
    )


class Parser(argparse.ArgumentParser):
    """Reports usage errors as one escaped ERROR line and exit 1; subparsers share the class."""

    def error(self, message):
        print(f"ERROR: {one_line(message)}", file=sys.stderr)
        sys.exit(1)


def main(argv):
    parser = Parser(prog="sweep_record.py")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("--record", required=True)
    check.add_argument("--head", required=True)
    check.add_argument("--base")
    check.add_argument("--exact", action="store_true")
    check.add_argument("--session")
    check.add_argument("--no-transcripts", action="store_true")
    approve = commands.add_parser("gate")
    approve.add_argument("--pr", required=True)
    approve.add_argument("--head", required=True)
    args = parser.parse_args(argv[1:])
    if args.command == "gate":
        record_info = {}
        try:
            found = gate(args.pr, args.head, record_info=record_info)
        except GateError as error:
            print(
                f"ERROR: cannot check the gate: {one_line(str(error))}", file=sys.stderr
            )
            return 2
        if record_info.get("comment_id"):
            print(f"RECORD_COMMENT {record_info['comment_id']}", flush=True)
        if record_info.get("disabled"):
            print("SWEEP_DISABLED")
        if found:
            if isinstance(found, OpenFix):
                print("RECORD_REUSABLE", flush=True)
            print(f"ERROR: {one_line(found)}", file=sys.stderr)
            return 1
        print(f"OK: the sweep of {args.head} allows APPROVE")
        return 0
    found, record = problem(args.record, args.head, args.base)
    commits = ""
    if not found and args.exact and record["head"] != args.head:
        found = f"{args.record}: swept {record['head']}, not the exact head {args.head}"
    if not found:
        swept = record["head"]
        found, commits = since(args.record, swept, record["base"], args.head)
    script = record if record and record.get("tool") == "orch-sweep" else None
    attestation = (
        args.no_transcripts
        or not record
        or (script is None and record["findings"] == 0 and not record["validator_ids"])
    )
    if not found and not attestation:
        if not args.session or not TOKEN.fullmatch(args.session):
            found = f"{args.record}: --session <worker session id> is required"
        verified = set()
        for agent_id in record["validator_ids"]:
            found = found or transcript_problem(
                args.record, record["head"], args.session, agent_id, script, verified
            )
        if not found and script is not None and len(verified) != record["findings"]:
            found = f"{args.record}: transcript verdict ids do not cover every record finding"
        if script is not None:
            sources = {"findings": set(), "jobs": set()}
            for agent_id in script["sweep_agent_ids"]:
                found = found or transcript_problem(
                    args.record,
                    record["head"],
                    args.session,
                    agent_id,
                    script,
                    sources,
                    kind="sweep agent",
                )
            if not found and (
                len(sources["findings"]) != record["findings"]
                or sources["findings"]
                != finding_keys(script["items"] + script["dropped"])
            ):
                found = f"{args.record}: sweep transcript findings do not match record findings"
    if found:
        print(f"ERROR: {one_line(found)}", file=sys.stderr)
        return 1
    note = (
        "; attestation only"
        if args.no_transcripts and (script is not None or record["findings"])
        else ""
    )
    if commits:
        print(one_line(f"OK: {args.record} swept {swept}{note}; commits since:"))
        print(commits, end="")
    else:
        print(one_line(f"OK: {args.record} covers {args.head}{note}"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
