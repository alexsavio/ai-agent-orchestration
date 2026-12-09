#!/usr/bin/env python3
"""Regression cases for CI selection and changed-file collection."""

import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "select_tests", Path(__file__).with_name("select-tests.py")
)
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)


class SelectionTests(unittest.TestCase):
    FULL = sorted(ci.HEAVY | {"all"})
    SHORT = ["macos-short"]

    def test_platform_sensitive_paths_select_short_macos(self):
        for path in [
            "install.sh",
            "lib/platform/macos.sh",
            "coordinator/service/macos/orch.coord-legacy-map.plist.template",
            "coordinator/watchers/service/macos/orch.coord-watcher-host.plist.template",
            "coordinator/watchers/watcher_platform.py",
            "coordinator/watchers/watcher_runtime.py",
            "lib/process_identity.py",
            "heavy-slot",
            "tests/heavy-slot.bats",
            "lib/github_poll.py",
            "coordinator/watchers/test_github_poll_sleep.py",
            "skills/review-prs/scripts/prs.py",
            "coordinator/watchers/test_prs_watch.py",
            "coordinator/watchers/test_runtime.py",
            "lib/sweep_run.py",
            "tests/sweep-run.bats",
            "orch-sweep",
            "get.sh",
            "tests/get.bats",
            "tests/pty_run.py",
            "hooks/orch-update-check.sh",
            "chrome/pr-tabs/host/pr_tabs_host.py",
            "chrome/pr-tabs/extension.id",
            "chrome/pr-tabs/extension/manifest.json",
            "chrome/pr-tabs/public/manifest.json",
            "statusline-command.sh",
            "tests/statusline.bats",
        ]:
            with self.subTest(path=path):
                self.assertEqual(ci.select([path])["macos_suites"], self.SHORT)

    def test_portable_only_paths_skip_macos(self):
        for path in [
            "chrome/pr-tabs/src/popup/App.vue",
            "chrome/pr-tabs/extension/src/App.tsx",
            "lib/sweep_record.py",
            "tests/sweep-record.bats",
            "hooks/guard-bash.py",
            "hooks/guard-bash-agy.py",
            "tests/guard-bash.test.py",
            "tests/guard-bash-agy.test.py",
            "tests/todo-panel.test.js",
            "coordinator/watchers/test_balance.py",
            "coordinator/watchers/fixtures/audit-pr.json",
            "coordinator/service/linux/orch.coord-legacy-map.timer.template",
            "chrome/pr-tabs/host/README.md",
        ]:
            with self.subTest(path=path):
                self.assertEqual(ci.select([path])["macos_suites"], [])

    def test_ubuntu_keeps_targeted_dependencies(self):
        for path, suites in {
            "chrome/pr-tabs/extension/src/App.tsx": ["pr-tabs"],
            "chrome/pr-tabs/host/pr_tabs_host.py": [
                "bats:chrome-host",
                "pr-tabs",
                "pr-tabs-host",
            ],
            "chrome/pr-tabs/extension/manifest.json": ["bats:chrome-host", "pr-tabs"],
            "chrome/pr-tabs/public/manifest.json": ["pr-tabs"],
            "coordinator/watchers/coord-hog-watch.sh": [
                "bats:install",
                "hog",
                "units",
                "watchers",
            ],
            "coordinator/watchers/fixtures/audit-pr.json": [
                "audit",
                "balance",
                "bats:install",
                "hog",
                "watchers",
                "workers",
            ],
            "lib/sweep_record.py": sorted(ci.SWEEP),
            "lib/sweep_run.py": ["bats:sweep-run"],
            "docs/sweep-script.md": ["bats:sweep-run"],
            "tests/install.bats": ["bats:install"],
            "hooks/guard-bash.py": [
                "bats:first-run",
                "bats:install",
                "bats:settings",
                "guard",
                "guard-agy",
            ],
            "hooks/guard-bash-agy.py": ["bats:first-run", "bats:install", "guard-agy"],
            "tests/guard-bash-agy.test.py": ["guard-agy"],
            "tests/todo-panel.test.js": ["todo-panel"],
            "coordinator/todo-panel.js": ["todo-panel", "watchers"],
            "coordinator/todo-panel.html": ["watchers"],
            "coordinator/todo-panel.py": ["watchers"],
            "lib/agy_settings.py": ["bats:gemini-start", "bats:install"],
            "coordinator/gemini-start.sh": ["bats:gemini-start"],
            "coordinator/settings-view.py": ["watchers"],
            "coordinator/update-view.py": ["watchers"],
            "coordinator/watchers/update_check.py": ["watchers"],
            "coordinator/watchers/agy_conversation.py": [
                "bats:close-worker",
                "bats:sweep-record",
                "bats:sweep-run",
                "watchers",
            ],
            "coordinator/watchers/close_worker.py": ["bats:close-worker", "watchers"],
            "coordinator/watchers/codex_subagents.py": ["watchers"],
            "coordinator/watchers/feed-actions.regex": ["watchers"],
            "coordinator/watchers/notify-inbox.py": ["watchers"],
            "orch-signal-agy": [
                "bats:gemini-start",
                "bats:install",
                "bats:orch-signal-agy",
            ],
            "skills/review-prs/scripts/dispatch.sh": ["bats:review-prs"],
            "tests/fixtures/sweep-agent.py": ["bats:sweep-run"],
        }.items():
            with self.subTest(path=path):
                self.assertEqual(ci.select([path])["ubuntu_suites"], suites)

    def test_unknown_and_shared_paths_select_full_ubuntu_and_short_macos(self):
        for path in [
            "new-component/file",
            "new-component/file.py",
            "tests/deleted.bats",
            "lib/orch_settings.py",
            ".github/workflows/validate.yml",
            ".github/actions/validate/action.yml",
            "scripts/ci/select-tests.py",
            "tests/run.sh",
            "tests/run-inner.sh",
            "tests/platform/linux.sh",
            "tests/platform/macos.sh",
            "tests/test_helper.bash",
            "tests/setup_suite.bash",
        ]:
            with self.subTest(path=path):
                self.assertEqual(
                    ci.select([path]),
                    {"ubuntu_suites": self.FULL, "macos_suites": self.SHORT},
                )

    def test_documentation_keeps_readers_on_ubuntu(self):
        for path in [
            "docs/settings.md",
            "skills/architect/SKILL.md",
            "docs/assets/pr-tabs-icon-sizes.png",
            "skills/review-prs/references/finding-classes.txt",
        ]:
            with self.subTest(path=path):
                self.assertEqual(
                    ci.select([path]),
                    {"ubuntu_suites": sorted(ci.DOC_READERS), "macos_suites": []},
                )

    def test_empty_diff(self):
        self.assertEqual(ci.select([]), {"ubuntu_suites": [], "macos_suites": []})

    def test_mixed_diff_preserves_dependencies(self):
        plan = ci.select(["lib/sweep_run.py", "coordinator/watchers/test_workers.py"])
        self.assertEqual(
            plan,
            {
                "ubuntu_suites": ["bats:sweep-run", "watchers", "workers"],
                "macos_suites": self.SHORT,
            },
        )

    def test_unknown_path_in_mixed_diff_takes_precedence(self):
        self.assertEqual(
            ci.select(["chrome/pr-tabs/src/core.ts", "docs/settings.md", "unknown.py"]),
            {"ubuntu_suites": self.FULL, "macos_suites": self.SHORT},
        )

    def test_shared_files_take_precedence_over_targeted_paths(self):
        for path in [
            "install.sh",
            "lib/orch_settings.py",
            "coordinator/watchers/coord-lib.sh",
            "tests/test_helper.bash",
            "tests/run-inner.sh",
            ".github/workflows/validate.yml",
            ".github/actions/validate/action.yml",
            "scripts/ci/select-tests.py",
        ]:
            with self.subTest(path=path):
                plan = ci.select(["tests/todo-panel.test.js", path])
                self.assertEqual(plan["ubuntu_suites"], self.FULL)

    def test_watcher_isolation_helper_selects_short_macos(self):
        self.assertEqual(
            ci.select(["coordinator/watchers/test_support.py"]),
            {"ubuntu_suites": ["watchers"], "macos_suites": self.SHORT},
        )

    def test_dispatch_runs_full_suites(self):
        self.assertEqual(
            ci.event_plan({}, "workflow_dispatch"),
            {"ubuntu_suites": self.FULL, "macos_suites": self.FULL},
        )

    def test_push_runs_full_suites_for_targeted_paths(self):
        with patch.object(
            ci, "changed_files", return_value=["lib/sweep_record.py"]
        ) as diff:
            plan = ci.event_plan({"before": "old-main", "after": "new-main"}, "push")
        diff.assert_not_called()
        self.assertEqual(plan, {"ubuntu_suites": self.FULL, "macos_suites": self.FULL})

    def test_pull_request_uses_merge_base(self):
        event = {"pull_request": {"base": {"sha": "base"}, "head": {"sha": "head"}}}
        with (
            patch.object(
                ci.subprocess, "check_output", return_value="ancestor\n"
            ) as git,
            patch.object(
                ci, "changed_files", return_value=["lib/sweep_run.py"]
            ) as diff,
        ):
            plan = ci.event_plan(event, "pull_request")
        self.assertEqual(git.call_args.args[0], ["git", "merge-base", "base", "head"])
        diff.assert_called_once_with("ancestor", "head")
        self.assertEqual(
            plan, {"ubuntu_suites": ["bats:sweep-run"], "macos_suites": self.SHORT}
        )

    def test_unavailable_pull_request_history_selects_short_macos(self):
        event = {"pull_request": {"base": {"sha": "missing"}, "head": {"sha": "head"}}}
        with patch.object(
            ci.subprocess,
            "check_output",
            side_effect=subprocess.CalledProcessError(1, "git"),
        ):
            plan = ci.event_plan(event, "pull_request")
        self.assertEqual(plan, {"ubuntu_suites": self.FULL, "macos_suites": self.SHORT})
        self.assertEqual(ci.event_plan({}, "pull_request"), plan)

    def test_changed_file_collection_keeps_deletions_and_both_rename_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args):
                return subprocess.check_output(
                    ["git", *args], cwd=root, text=True
                ).strip()

            git("init", "-q")
            git("config", "user.email", "ci@example.invalid")
            git("config", "user.name", "CI")
            (root / "before.py").write_text("source\n")
            (root / "deleted.sh").write_text("source\n")
            git("add", ".")
            git("commit", "-qm", "before")
            base = git("rev-parse", "HEAD")
            git("mv", "before.py", "after.py")
            git("rm", "deleted.sh")
            git("commit", "-qm", "after")
            with patch.object(ci, "ROOT", root):
                self.assertEqual(
                    set(ci.changed_files(base, "HEAD")),
                    {"before.py", "after.py", "deleted.sh"},
                )


if __name__ == "__main__":
    unittest.main()
