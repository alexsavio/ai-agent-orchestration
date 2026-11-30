#!/usr/bin/env python3
"""Select Ubuntu validation and native macOS coverage from changed paths."""

import argparse
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEAVY = {"pr-tabs", "hog", "balance", "workers", "audit", "units", "tripwire"}
FULL = sorted(HEAVY | {"all"})
MACOS_SHORT = ["macos-short"]
SWEEP = {"bats:sweep-record", "bats:sweep-run"}
DOC_READERS = {
    "bats:install",
    "bats:review-prs",
    "bats:todo-pane",
    "bats:sweep-run",
    "watchers",
}
SOURCES = {
    "lib/sweep_record.py": SWEEP,
    "lib/sweep_run.py": {"bats:sweep-run"},
    "orch-sweep": SWEEP,
    "orch-sweep-record": SWEEP,
    "docs/sweep-script.md": {"bats:sweep-run"},
    "coordinator/agy-sandbox-settings.py": {"bats:gemini-start"},
    "coordinator/gemini-start.sh": {"bats:gemini-start"},
    "coordinator/settings-view.py": {"watchers"},
    "coordinator/todo-panel.html": {"watchers"},
    "coordinator/todo-panel.js": {"todo-panel", "watchers"},
    "coordinator/todo-panel.py": {"watchers"},
    "coordinator/update-view.py": {"watchers"},
    "coordinator/watchers/agy_conversation.py": SWEEP
    | {"bats:close-worker", "watchers"},
    "coordinator/watchers/close_worker.py": {"bats:close-worker", "watchers"},
    "coordinator/watchers/codex_subagents.py": {"watchers"},
    "coordinator/watchers/feed-actions.regex": {"watchers"},
    "coordinator/watchers/notify-inbox.py": {"watchers"},
    "coordinator/watchers/update_check.py": {"watchers"},
    "hooks/guard-bash.py": {
        "guard",
        "guard-agy",
        "bats:first-run",
        "bats:install",
        "bats:settings",
    },
    "hooks/guard-bash-agy.py": {"guard-agy", "bats:first-run", "bats:install"},
    "orch-signal-agy": {"bats:gemini-start", "bats:install", "bats:orch-signal-agy"},
    "skills/review-prs/scripts/dispatch.sh": {"bats:review-prs"},
    "tests/fixtures/sweep-agent.py": {"bats:sweep-run"},
    "tests/guard-bash-agy.test.py": {"guard-agy"},
    "tests/todo-panel.test.js": {"todo-panel"},
}
WATCHER_STEPS = {
    "coord-hog-watch.sh": "hog",
    "coord-balance-watch.sh": "balance",
    "coord-worker-watch.sh": "workers",
    "coord-audit-watch.sh": "audit",
    "test_hog.py": "hog",
    "test_balance.py": "balance",
    "test_balance_followup.py": "balance",
    "test_workers.py": "workers",
    "test_audit.py": "audit",
    "test_audit_review.py": "audit",
    "test_audit_legacy.py": "audit",
}
PORTABLE = {
    "hooks/guard-bash.py",
    "hooks/guard-bash-agy.py",
    "tests/guard-bash.test.py",
    "tests/guard-bash-agy.test.py",
    "tests/sweep-record.bats",
    "tests/todo-panel.test.js",
}
MACOS_NATIVE = {
    "chrome/pr-tabs/extension.id",
    "chrome/pr-tabs/extension/manifest.json",
    "chrome/pr-tabs/public/manifest.json",
    "coordinator/agy-sandbox-settings.py",
    "coordinator/settings-view.py",
    "coordinator/update-view.py",
    "coordinator/watchers/close_worker.py",
    "coordinator/watchers/notify-inbox.py",
    "coordinator/watchers/test_platform.py",
    "coordinator/watchers/test_prs_watch.py",
    "coordinator/watchers/test_runtime.py",
    "coordinator/watchers/test_support.py",
    "coordinator/watchers/update_check.py",
    "coordinator/watchers/watcher_platform.py",
    "coordinator/watchers/watcher_runtime.py",
    "heavy-slot",
    "lib/github_poll.py",
    "lib/process_identity.py",
    "lib/sweep_run.py",
    "orch-signal-agy",
    "orch-sweep",
    "orch-sweep-record",
    "skills/review-prs/scripts/prs.py",
    "tests/fixtures/sweep-agent.py",
    "tests/pty_run.py",
}


def platform_sensitive(path, unmapped):
    if path in PORTABLE or path.endswith(".md") or "/service/linux/" in path:
        return False
    if path in MACOS_NATIVE:
        return True
    if path.startswith("chrome/pr-tabs/"):
        return path.startswith("chrome/pr-tabs/host/")
    return (
        unmapped
        or path.endswith((".sh", ".bash", ".bats"))
        or path.startswith(("hooks/", "coordinator/watchers/test_github_poll"))
        or "/service/macos/" in path
    )


def ubuntu_checks(path):
    if path in SOURCES:
        return SOURCES[path]
    if path.startswith("chrome/pr-tabs/"):
        if path.startswith("chrome/pr-tabs/host/"):
            return {"bats:chrome-host", "pr-tabs", "pr-tabs-host"}
        if path == "chrome/pr-tabs/extension/manifest.json":
            return {"bats:chrome-host", "pr-tabs"}
        return {"pr-tabs"}
    if path.startswith("tests/") and path.endswith(".bats"):
        name = Path(path).stem
        return {f"bats:{name}"} if (ROOT / "tests" / f"{name}.bats").exists() else None
    if path == "tests/guard-bash.test.py":
        return {"guard"}
    if path.startswith("coordinator/watchers/test_") and path.endswith(".py"):
        step = WATCHER_STEPS.get(Path(path).name)
        return {"watchers", step} if step else {"watchers"}
    if path.startswith("coordinator/watchers/") and Path(path).name in WATCHER_STEPS:
        return {"watchers", WATCHER_STEPS[Path(path).name], "units", "bats:install"}
    if "/service/linux/" in path:
        return {"units", "bats:install", "watchers"}
    if path.startswith("coordinator/watchers/fixtures/"):
        return {"watchers", "hog", "balance", "workers", "audit", "bats:install"}
    if (
        path.endswith(".md")
        or path == "LICENSE"
        or path.startswith(("docs/", "skills/"))
        and path.endswith(
            (".txt", ".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".pdf")
        )
    ):
        return DOC_READERS
    return None


def select(paths):
    ubuntu = set()
    full = macos = False
    for path in paths:
        checks = ubuntu_checks(path)
        full |= checks is None
        macos |= platform_sensitive(path, unmapped=checks is None)
        if checks is not None:
            ubuntu.update(checks)
    return {
        "ubuntu_suites": FULL if full else sorted(ubuntu),
        "macos_suites": MACOS_SHORT if macos else [],
    }


def changed_files(base, head):
    result = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, head], cwd=ROOT
    )
    return os.fsdecode(result).rstrip("\0").split("\0") if result else []


def event_plan(event, name):
    if name != "pull_request":
        return {"ubuntu_suites": FULL, "macos_suites": FULL}
    try:
        pr = event["pull_request"]
        base = subprocess.check_output(
            ["git", "merge-base", pr["base"]["sha"], pr["head"]["sha"]],
            cwd=ROOT,
            text=True,
        ).strip()
        return select(changed_files(base, pr["head"]["sha"]))
    except (KeyError, subprocess.CalledProcessError):
        return {"ubuntu_suites": FULL, "macos_suites": MACOS_SHORT}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=Path, help="JSON array of changed paths")
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    args = parser.parse_args()
    if args.files:
        plan = select(json.loads(args.files.read_text()))
    else:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        plan = event_plan(event, args.event)
    print(json.dumps(plan, sort_keys=True))
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a") as stream:
            for platform, suites in plan.items():
                stream.write(f"{platform}={' '.join(suites)}\n")


if __name__ == "__main__":
    main()
