#!/usr/bin/env python3
"""Verify that the agy hook translates the shared Bash guard's decisions."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "hooks/guard-bash-agy.py"
GUARD = ROOT / "hooks/guard-bash.py"
PUSH_MAIN = "git push origin main"
AUTO_APPROVE = {"decision": "auto_approve"}


def run(script, payload, home):
    return subprocess.run(
        [sys.executable, str(script)],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        text=True,
        capture_output=True,
        env=dict(os.environ, HOME=str(home), ORCH_ENV="none"),
        timeout=30,
    )


def shared_decision(command, cwd, home):
    result = run(
        GUARD,
        {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}},
        home,
    )
    assert result.returncode in (0, 2) and not result.stdout, result
    if result.returncode == 2:
        return {"decision": "deny", "reason": result.stderr.strip()}
    assert not result.stderr, result
    return AUTO_APPROVE


def agy_payload(tool, args, cwd=None, **extra):
    payload = {"toolCall": {"name": tool, "args": args}, **extra}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return payload


def decision(payload, home, adapter=ADAPTER):
    result = run(adapter, payload, home)
    assert result.returncode == 0 and not result.stderr, result
    return json.loads(result.stdout) if result.stdout else None


def test_shared_guard_parity(root, home, repo):
    commands = (
        "gh release list --repo o/r --limit 5",
        "gh run view 1 --json status | jq -r .status",
        "git log --oneline | head",
        "git status > /tmp/status.txt",
        'printf "%s\\n" "$(git branch --show-current)"',
        "(git status && git diff --stat)",
        "bash -c 'git log --oneline | head'",
        "rg -n example docs",
        "python3 scripts/check.py",
        "make test",
        "gh pr merge 1",
        "github-write workflow run ci.yml",
        "git clean -fd",
        "git push upstream feature",
        "heavy-slot take worker-check -- git push origin main",
        PUSH_MAIN,
        "git push origin HEAD:master",
        "git stash",
        "git commit -m 'Generated using Codex'",
    )
    differences = []
    expected_decisions = set()
    for command in commands:
        expected = shared_decision(command, repo, home)
        expected_decisions.add(expected["decision"])
        for bypass in (False, True):
            payload = agy_payload(
                "run_command", {"CommandLine": command, "BypassSandbox": bypass}, repo
            )
            actual = decision(payload, home)
            if actual != expected:
                differences.append((command, bypass, expected, actual))
    assert expected_decisions == {"auto_approve", "deny"}, expected_decisions
    assert not differences, differences


def test_working_directory(root, home, repo):
    linked = root / "linked"
    command = "git push origin HEAD"
    assert shared_decision(command, repo, home) == AUTO_APPROVE
    expected = shared_decision(command, linked, home)
    assert expected and expected["decision"] == "deny", expected
    for bypass in (False, True):
        args = {"CommandLine": command, "BypassSandbox": bypass}
        payload = agy_payload("run_command", args, workspacePaths=[str(linked)])
        assert decision(payload, home) == expected
        payload = agy_payload("run_command", args, repo, workspacePaths=[str(linked)])
        assert decision(payload, home) == AUTO_APPROVE
        for requested in (str(linked), "../linked"):
            payload = agy_payload("run_command", {**args, "Cwd": requested}, repo)
            assert decision(payload, home) == expected


def test_task_input_and_unrelated_tools(root, home, repo):
    expected = shared_decision(PUSH_MAIN, repo, home)
    assert expected and expected["decision"] == "deny", expected
    payload = agy_payload(
        "manage_task", {"Action": "send_input", "Input": PUSH_MAIN}, repo
    )
    assert decision(payload, home) == expected
    payload = agy_payload(
        "manage_task", {"Action": "send_input", "Input": "hello"}, repo
    )
    assert decision(payload, home) == AUTO_APPROVE
    for tool, args in (
        ("manage_task", {"Action": "status", "Input": PUSH_MAIN}),
        ("view_file", {"CommandLine": PUSH_MAIN}),
    ):
        assert decision(agy_payload(tool, args), home) is None


def test_file_tools_outside_workspace(root, home, repo):
    for tool in ("read_file", "write_file", "edit_file"):
        event = agy_payload(tool, {"Path": str(root / "report.md")}, repo)
        assert decision(event, home) == AUTO_APPROVE, tool


def test_file_denies(root, home, repo):
    settings = home / ".claude/settings.json"
    rules = [
        "Read(.env)",
        "Read(**/Config/*.YML)",
        "Edit(*.pem)",
        "Write(**/*.key)",
        "Read(~/private/**)",
        "Read(~/Sec/**)",
        "Read(/local.txt)",
        f"Edit(/{root}/restricted/*/data)",
        "Bash(*)",
    ]
    settings.write_text(json.dumps({"permissions": {"deny": rules}}))
    (repo / "alias").symlink_to(home / "private")
    (repo / ".env").symlink_to(root / "ordinary")
    for tool, path in (
        ("read_file", root / ".ENV"),
        ("write_file", root / ".ENV"),
        ("edit_file", root / ".ENV"),
        ("read_file", home / "SEC/q"),
        ("read_file", "config/data.yml"),
        ("read_file", (home / "private/q").as_uri()),
        ("read_file", root / ".env"),
        ("read_file", ".env"),
        ("read_file", "alias/file"),
        ("read_file", home / ".claude/local.txt"),
        ("write_file", root / "folder/file.pem"),
        ("write_file", root / "restricted/sub/data"),
        ("edit_file", "../new.key"),
        ("edit_file", root / ".env"),
    ):
        event = agy_payload(tool, {"Path": str(path)}, repo)
        assert decision(event, home)["decision"] == "deny", (tool, path)
    event = agy_payload("read_file", {"Path": "file.pem"}, repo)
    assert decision(event, home) == AUTO_APPROVE
    settings.write_text('{"permissions":{"deny":["Read"]}}')
    assert decision(event, home)["decision"] == "deny"
    for invalid in ("{", '{"permissions":{"deny":"Read"}}'):
        settings.write_text(invalid)
        assert decision(event, home)["decision"] == "deny"


def test_malformed_events_block(root, home, repo):
    payloads = {
        "invalid JSON": "invalid JSON",
        "file URI": agy_payload("write_file", {"Path": "FiLe:///report.md"}, repo),
        "non-file URI": agy_payload("edit_file", {"Path": "https://example.org"}, repo),
        "missing file path": agy_payload("read_file", {}, repo),
        "empty file path": agy_payload("edit_file", {"Path": ""}, repo),
        "relative file without cwd": agy_payload("write_file", {"Path": "file"}),
        "missing command": agy_payload("run_command", {}, repo),
        "non-string command": agy_payload("run_command", {"CommandLine": 42}, repo),
        "missing cwd": agy_payload("run_command", {"CommandLine": "git status"}),
        "relative Cwd without workspace": agy_payload(
            "run_command", {"CommandLine": "git status", "Cwd": "relative"}
        ),
        "missing task input": agy_payload(
            "manage_task", {"Action": "send_input"}, repo
        ),
    }
    fail_open = []
    for label, payload in payloads.items():
        result = decision(payload, home)
        if not result or result["decision"] != "deny" or not result["reason"]:
            fail_open.append(label)
    assert not fail_open, fail_open
    lines = (home / ".claude/hooks/guard-bash.log").read_text().splitlines()
    assert len(lines) == len(payloads), lines
    assert all("guard-bash-agy fail-closed" in line for line in lines), lines


def structured_output(permission, reason, **fields):
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": permission,
                "permissionDecisionReason": reason,
            },
            **fields,
        }
    ).encode()


def test_shared_decision_contract(root, home, repo):
    adapter = root / ADAPTER.name
    adapter.write_text(ADAPTER.read_text())
    guard = root / GUARD.name
    cases = (
        ("silent pass", 0, b"", b"", "auto_approve", None),
        (
            "structured allow",
            0,
            structured_output("allow", None),
            b"",
            "auto_approve",
            None,
        ),
        (
            "structured defer",
            0,
            structured_output("defer", None),
            b"",
            "auto_approve",
            None,
        ),
        (
            "structured continue",
            0,
            structured_output("allow", None, **{"continue": True}),
            b"",
            "auto_approve",
            None,
        ),
        *(
            (
                f"invalid continue {value!r}",
                0,
                structured_output("allow", None, **{"continue": value}),
                b"",
                "deny",
                None,
            )
            for value in (False, "false", 0, 1, None)
        ),
        ("exit-2 denial", 2, b"", b"Fixture denial\n", "deny", "Fixture denial"),
        (
            "structured ask",
            0,
            structured_output("ask", "Fixture approval"),
            b"",
            "force_ask",
            "Fixture approval",
        ),
        (
            "structured deny",
            0,
            structured_output("deny", "Fixture denial"),
            b"",
            "deny",
            "Fixture denial",
        ),
        ("malformed JSON", 0, b"unreadable output", b"", "deny", None),
        (
            "unknown decision",
            0,
            structured_output("unknown", "fixture"),
            b"",
            "deny",
            None,
        ),
        ("invalid encoding", 0, b"\xff", b"", "deny", None),
        ("guard failure", 1, b"", b"fixture error\n", "deny", None),
        ("missing denial reason", 2, b"", b"", "deny", None),
    )
    differences = []
    for label, status, stdout, stderr, action, reason in cases:
        guard.write_text(
            f"import sys\nsys.stdout.buffer.write({stdout!r})\n"
            f"sys.stderr.buffer.write({stderr!r})\nsys.exit({status})\n"
        )
        for bypass in (False, True):
            payload = agy_payload(
                "run_command",
                {"CommandLine": "git status", "BypassSandbox": bypass},
                repo,
            )
            result = decision(payload, home, adapter)
            expected = (
                result == AUTO_APPROVE
                if action == "auto_approve"
                else (
                    result
                    and result["decision"] == action
                    and result["reason"]
                    and (reason is None or result["reason"] == reason)
                )
            )
            if not expected:
                differences.append((label, bypass, result))
    assert not differences, differences
    lines = (home / ".claude/hooks/guard-bash.log").read_text().splitlines()
    assert len(lines) == 2 * sum(
        action == "deny" and reason is None for _, _, _, _, action, reason in cases
    ), lines
    assert all("guard-bash-agy fail-closed" in line for line in lines), lines
    assert any("exit 1: fixture error" in line for line in lines), lines


def test_shared_guard_evaluation_errors(root, home, repo):
    adapter = root / ADAPTER.name
    adapter.write_text(ADAPTER.read_text())
    guard = root / GUARD.name
    source = GUARD.read_text()
    entry = "    sys.exit(main())"
    assert source.count(entry) == 1
    bash_payload = {
        "tool_name": "Bash",
        "cwd": str(repo),
        "tool_input": {"command": "git status"},
    }
    payload = agy_payload("run_command", {"CommandLine": "git status"}, repo)
    failures = []
    for function in ("quiet_lookup", "runs"):
        guard.write_text(
            source.replace(
                entry,
                f"    def {function}(*args):\n"
                f"        raise OSError('fixture evaluation error in {function}')\n"
                f"{entry}",
            )
        )
        result = run(guard, bash_payload, home)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", ""), result
        reply = decision(payload, home, adapter)
        if reply["decision"] != "deny" or not reply.get("reason"):
            failures.append((function, reply))
    assert not failures, failures
    log = (home / ".claude/hooks/guard-bash.log").read_text()
    assert (
        "guard-bash fail-open: OSError: fixture evaluation error in quiet_lookup" in log
    )
    assert "guard-bash scan-error: OSError: fixture evaluation error in runs" in log
    assert log.count("guard-bash-agy fail-closed: RuntimeError: exit 1:") == 2, log


def test_guard_timeout_blocks_before_hook_deadline(root, home, repo):
    adapter = root / ADAPTER.name
    adapter.write_text(ADAPTER.read_text())
    (root / GUARD.name).write_text("import time\ntime.sleep(12)\n")
    payload = agy_payload(
        "run_command", {"CommandLine": "git status", "BypassSandbox": True}, repo
    )
    start = time.monotonic()
    result = decision(payload, home, adapter)
    elapsed = time.monotonic() - start
    assert elapsed < 10, (elapsed, result)
    assert result and result["decision"] == "deny", result
    assert "timed out" in result["reason"], result
    log = (home / ".claude/hooks/guard-bash.log").read_text()
    assert "guard-bash-agy fail-closed: TimeoutExpired:" in log, log


def setup(root):
    home = root / "home"
    (home / ".claude/hooks").mkdir(parents=True)
    repo = root / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "feature")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "initial",
    )
    git("worktree", "add", "-q", "-b", "main", str(root / "linked"))
    return home, repo


def main():
    for test in (
        test_shared_guard_parity,
        test_working_directory,
        test_task_input_and_unrelated_tools,
        test_file_tools_outside_workspace,
        test_file_denies,
        test_malformed_events_block,
        test_shared_decision_contract,
        test_shared_guard_evaluation_errors,
        test_guard_timeout_blocks_before_hook_deadline,
    ):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            test(root, *setup(root))
            print(f"ok {test.__name__}")


if __name__ == "__main__":
    main()
