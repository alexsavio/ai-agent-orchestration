#!/usr/bin/env python3
"""Check the evidence required before a pull request is marked ready or merged."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_poll  # noqa: E402
import orch_settings  # noqa: E402
import sweep_record  # noqa: E402

CHECKS = ("independent review", "finalize sweep", "pr-defend")
FIELDS = "url,headRefOid,baseRefOid,baseRefName,author,reviews,comments"
KINDS = {"claude", "codex", "agy", "cursor", "pi"}
SELF_APPROVAL = "Verdict: APPROVE"
AGY_PANE_PREFIX = "agy-pane-"
PI_SESSION_PREFIX = "pi-session-"
GateError = sweep_record.GateError


def pr_parts(url):
    match = sweep_record.GATE_PR_URL.fullmatch(url)
    if not match or any(part in {".", ".."} for part in match[1].split("/")):
        raise GateError(f"expected a GitHub pull request URL, got {url!r}")
    return match[1].lower(), str(int(match[2]))


def snapshot(selector, repo=None, *, deadline=None, fields=FIELDS):
    argv = ["gh", "pr", "view", "--json", fields]
    if repo:
        argv.extend(("--repo", repo))
    if selector:
        argv.extend(("--", selector))
    try:
        timeout = sweep_record.github_timeout(deadline)
        result = github_poll.run(
            argv,
            lambda env, pass_fds: github_poll.capture(
                github_poll.supervised(argv, env),
                env=env,
                pass_fds=pass_fds,
                timeout=timeout,
            ),
            timeout=timeout,
        )
        if result.returncode:
            diagnostic = result.stderr.strip().splitlines()
            raise GateError(diagnostic[-1] if diagnostic else "gh pr view failed")
        pr = json.loads(result.stdout)
        pr_parts(pr["url"])
        if not sweep_record.SHA.fullmatch(pr["headRefOid"]):
            raise GateError("GitHub returned an invalid head SHA")
        if selector and sweep_record.GATE_PR_URL.fullmatch(selector):
            if pr_parts(selector) != pr_parts(pr["url"]):
                raise GateError("GitHub returned a different pull request")
        return pr
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        raise GateError(f"cannot read pull request: {error}") from error


def record_dir(url, head):
    if not sweep_record.SHA.fullmatch(head):
        raise GateError(f"expected a full commit SHA, got {head!r}")
    repo, number = pr_parts(url)
    return Path.home() / ".claude" / "coordinator" / "gates" / repo / number / head


def is_identity(identity):
    return (
        isinstance(identity, dict)
        and isinstance(identity.get("kind"), str)
        and identity["kind"] in KINDS
        and isinstance(identity.get("session"), str)
        and sweep_record.TOKEN.fullmatch(identity["session"])
    )


def worker_identity(timeout=10):
    pane = os.environ.get("HERDR_PANE_ID")
    if not pane:
        raise GateError("HERDR_PANE_ID is missing")
    try:
        done = subprocess.run(
            ["herdr", "agent", "get", pane],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
        agent = json.loads(done.stdout)["result"]["agent"]
        kind = agent.get("agent")
        if kind == "agy" and agent.get("pane_id") != pane:
            raise ValueError("Herdr returned a different Gemini pane")
        if kind == "pi":
            if agent.get("pane_id") != pane:
                raise ValueError("Herdr returned a different pi pane")
            if agent["agent_session"].get("kind") != "path":
                raise ValueError("pi reported no session path")
            path = agent["agent_session"]["value"]
            if not isinstance(path, str) or not os.path.isabs(path):
                raise ValueError("invalid pi session path")
            value = PI_SESSION_PREFIX + hashlib.sha256(path.encode()).hexdigest()
        elif kind == "agy" and agent.get("agent_session") is None:
            value = AGY_PANE_PREFIX + hashlib.sha256(pane.encode()).hexdigest()
        else:
            value = agent["agent_session"]["value"]
        if not isinstance(value, str) or not sweep_record.TOKEN.fullmatch(value):
            raise ValueError("invalid worker session id")
        return {"kind": kind, "session": value}
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        raise GateError(f"cannot identify the Herdr session: {error}") from error


def read_record(path, head):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return data if is_identity(data) and data.get("head") == head else None


def write_record(path, head, identity, **fields):
    if not is_identity(identity):
        raise GateError(
            "the writing session must be Claude, Codex, Gemini, Cursor or pi"
        )
    record = {**identity, **fields, "head": head}
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent
        ) as handle:
            json.dump(record, handle)
            handle.flush()
            try:
                os.link(handle.name, path)
            except FileExistsError:
                if read_record(path, head) != record:
                    raise GateError(f"{path} already records another session") from None
    except OSError as error:
        raise GateError(f"cannot save {path}: {error}") from error
    return path


def record_review(url, head, node, identity, event):
    if not isinstance(node, str) or not sweep_record.TOKEN.fullmatch(node):
        raise GateError("GitHub did not return a valid review node ID")
    return write_record(
        record_dir(url, head) / "reviews" / f"{node}.json",
        head,
        identity,
        event=event,
    )


def read_authors(path, head):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError as error:
        raise GateError(f"invalid author record at {path}") from error
    if isinstance(record, dict) and record.get("head") == head:
        authors = record.get("authors")
        if authors is None and is_identity(record):
            return [{"kind": record["kind"], "session": record["session"]}]
        if isinstance(authors, list) and authors and all(map(is_identity, authors)):
            return authors
    raise GateError(f"invalid author record at {path}")


def record_author(path, head, identity):
    if not is_identity(identity):
        raise GateError(
            "the writing session must be Claude, Codex, Gemini, Cursor or pi"
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            authors = read_authors(path, head)
            if identity not in authors:
                github_poll.write_state(
                    path, {"head": head, "authors": [*authors, identity]}
                )
    except OSError as error:
        raise GateError(f"cannot save {path}: {error}") from error
    return path


def independent(reviewer, author):
    if reviewer["session"] == author["session"]:
        return False
    if reviewer["kind"] == author["kind"] == "agy":
        return reviewer["session"].startswith(AGY_PANE_PREFIX) == author[
            "session"
        ].startswith(AGY_PANE_PREFIX)
    return True


def is_approval(review):
    state = review.get("state")
    return state == "APPROVED" or (
        state == "COMMENTED"
        and bool(re.match(rf"{SELF_APPROVAL}(?:\r?\n|$)", review.get("body") or ""))
    )


def approval(pr, records, author, own_login, deadline):
    head = pr["headRefOid"]
    try:
        authors = read_authors(records / "author.json", head)
        if not authors:
            if author and own_login is None:
                own_login = sweep_record.configured_author_login(deadline=deadline)
            if not (author and own_login and author != own_login):
                return None, "no author session record for the head"
    except GateError as error:
        return None, str(error)
    for review in reversed(pr["reviews"]):
        node = review.get("id", "")
        if not isinstance(node, str) or not sweep_record.TOKEN.fullmatch(node):
            continue
        if (review.get("commit") or {}).get("oid") != head:
            continue
        reviewer = read_record(records / "reviews" / f"{node}.json", head)
        if not reviewer or not all(independent(reviewer, author) for author in authors):
            continue
        if reviewer.get("event") == review.get("state") and is_approval(review):
            return review, None
    return None, "no independent recorded approval on this head"


def sweep_problem(pr, review, author, own_login, deadline):
    repo, _ = pr_parts(pr["url"])
    base = pr["baseRefOid"]
    comments = [
        {
            "id": int(match[1]),
            "user": comment.get("author"),
            "body": comment.get("body"),
        }
        for comment in pr["comments"]
        if (match := re.search(r"#issuecomment-(\d+)$", comment.get("url") or ""))
    ]
    trusted = sweep_record.trusted_sweep_logins(
        author, own_login, sweep_record.actor_login((review or {}).get("author"))
    )
    head = pr["headRefOid"]
    return sweep_record.gate_evidence(
        pr["url"],
        head,
        pr["baseRefName"],
        lambda: sweep_record.github_merge_base(repo, base, head, deadline=deadline),
        trusted,
        comments,
        (review or {}).get("body"),
    )


def print_failure(error, stream):
    for label in CHECKS:
        print(f"FAIL {label} - {sweep_record.one_line(str(error))}", file=stream)


def check(
    selector, *, repo=None, allow_opt_out=False, deadline=None, stream=sys.stdout
):
    """Print all checks and return the pinned PR only when the gate passes."""
    if deadline is None:
        deadline = time.monotonic() + sweep_record.GH_TIMEOUT
    try:
        pr = snapshot(selector, repo, deadline=deadline)
        pr_repo, _ = pr_parts(pr["url"])
        config = sweep_record.committed_settings(
            pr_repo, pr["baseRefOid"], remote=True, deadline=deadline
        )
        if allow_opt_out and config.get("review.acceptance_gate") is False:
            return pr
        head = pr["headRefOid"]
        records = record_dir(pr["url"], head)
        author = sweep_record.actor_login(pr.get("author"))
        finalize = sweep_record.finalize_enabled(config)
        own_login = None
        try:
            if finalize:
                own_login = sweep_record.configured_author_login(deadline=deadline)
            review, review_issue = approval(pr, records, author, own_login, deadline)
        except GateError as error:
            review, review_issue = None, str(error)
        sweep_issue = None
        if finalize:
            if own_login is None:
                sweep_issue = "not checked because the configured GitHub login could not be resolved"
            else:
                try:
                    sweep_issue = sweep_problem(pr, review, author, own_login, deadline)
                except GateError as error:
                    sweep_issue = str(error)
        defense = read_record(records / "defend.json", head)
    except (
        GateError,
        OSError,
        orch_settings.ConfigError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        print_failure(error, stream)
        return None
    items = (
        (review_issue, f"recorded approval on {head}"),
        (
            sweep_issue,
            f"verified on {head}" if finalize else "disabled by the live base settings",
        ),
        (
            None if defense else "no pr-defend record for the head",
            f"recorded on {head}",
        ),
    )
    for label, (issue, success) in zip(CHECKS, items):
        print(
            f"{'FAIL' if issue else 'PASS'} {label} - {sweep_record.one_line(issue or success)}",
            file=stream,
        )
    return None if any(issue for issue, _ in items) else pr


def main(argv):
    parser = argparse.ArgumentParser(prog="orch-gate", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("check", "record-author", "record-defend"):
        sub = commands.add_parser(command, allow_abbrev=False)
        sub.add_argument("pr_url")
        if command != "check":
            sub.add_argument("--head", required=True)
    args = parser.parse_args(argv)
    if args.command == "check":
        try:
            pr_parts(args.pr_url)
        except GateError as error:
            print_failure(error, sys.stdout)
            return 1
        return 0 if check(args.pr_url) else 1
    try:
        path = record_dir(args.pr_url, args.head)
        identity = worker_identity()
        if args.command == "record-author":
            pr = snapshot(args.pr_url, fields="url,headRefOid")
            if pr["headRefOid"] != args.head:
                raise GateError(f"the live PR head is {pr['headRefOid']}")
            path = record_author(path / "author.json", args.head, identity)
        else:
            path = write_record(path / "defend.json", args.head, identity)
        print(path)
        return 0
    except GateError as error:
        print(f"ERROR {sweep_record.one_line(str(error))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
