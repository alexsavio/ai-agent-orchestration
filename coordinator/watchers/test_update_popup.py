import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import Mock, patch

from test_support import IsolatedTestCase

import doctor_tab
import question_remind
import todo_popup
import update_check
import update_popup
import watchers
from reminder_picker import SGR

WATCHERS = Path(__file__).resolve().parent
Size = namedtuple("Size", "columns lines")
ESC = "\x1b"
ENTER = "\r"

INSTALL_STUB = """#!/bin/sh
printf 'installed\\n' >>"$STUB_LOG"
"""


def load_update_view():
    spec = importlib.util.spec_from_file_location(
        "update_view", WATCHERS.parent / "update-view.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UpdatePopupTest(IsolatedTestCase):
    def setUp(self):
        self.view = load_update_view()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.origin = self.root / "origin"
        self.clone = self.root / "clone"
        self.stub_log = self.root / "stub.log"
        self.state_dir = self.root / "popup-state"
        self.plugin_state = self.root / "plugin-state"
        self.plugin_state.mkdir()
        self.xdg_state = self.root / "xdg-state"
        self.config = self.root / "orchestration.toml"
        self.config.write_text(f'[install]\nrepo_path = "{self.clone}"\n')
        git_env = {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "STUB_LOG": str(self.stub_log),
        }
        patcher = patch.dict(os.environ, git_env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (
            "DIR",
            "WORK_TREE",
            "COMMON_DIR",
            "INDEX_FILE",
            "OBJECT_DIRECTORY",
        ):
            os.environ.pop(f"GIT_{name}", None)
        self.origin.mkdir()
        self.git(self.origin, "init", "-q", "-b", "main")
        stub = self.origin / "install.sh"
        stub.write_text(INSTALL_STUB)
        stub.chmod(0o755)
        self.git(self.origin, "add", "install.sh")
        self.commit("initial")
        self.git(self.root, "clone", "-q", str(self.origin), str(self.clone))
        self.env = {
            "HOME": str(self.home),
            "ORCH_CONFIG": str(self.config),
            "ORCH_UPDATE_POPUP_DIR": str(self.state_dir),
            "HERDR_ENV": "1",
            "HERDR_SOCKET_PATH": str(self.root / "herdr.sock"),
            "HERDR_PLUGIN_STATE_DIR": str(self.plugin_state),
            "XDG_STATE_HOME": str(self.xdg_state),
            "HERDR_BIN_PATH": os.environ["HERDR_BIN_PATH"],
            "PATH": os.environ["PATH"],
        }
        self.size = Size(100, 32)

    def git(self, folder, *args):
        return subprocess.run(
            ["git", "-C", str(folder), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, *subjects, path="lib/test-fixture.py"):
        file = self.origin / path
        file.parent.mkdir(parents=True, exist_ok=True)
        sha = ""
        for subject in subjects:
            file.write_text(subject + "\n")
            self.git(self.origin, "add", "--", path)
            self.git(self.origin, "commit", "-q", "-m", subject)
            sha = self.git(self.origin, "rev-parse", "HEAD")
        return sha

    def make_app(self, advisor=None, clock=time.time):
        self.out = io.StringIO()
        app = self.view.App(
            self.env,
            self.out,
            lambda: self.size,
            advisor=advisor if advisor is not None else {"models": [], "tools": []},
            clock=clock,
        )
        self.addCleanup(app.close)
        if app.doctor_thread:
            app.doctor_thread.join(30)
        if app.updates.thread:
            app.updates.thread.join(30)
        app.tick()
        return app

    def keys(self, app, *seq):
        for item in seq:
            app.feed(item)
            app.lone_escape()

    def frame(self):
        return SGR.sub("", self.out.getvalue().split("\033[2J")[-1])

    def test_repo_only_commits_do_not_open_the_popup(self):
        now = 1_700_000_000.0
        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(update_popup, "doctor_advice", return_value={}) as doctor,
            patch.object(update_popup, "open_if_free") as opener,
        ):
            for path in (
                ".github/workflows/check.yml",
                "docs/guide.md",
                "README.md",
                "CHANGELOG.md",
                "tests/install.bats",
                "coordinator/watchers/test_example.py",
                "scripts/ci/setup.sh",
            ):
                with self.subTest(path=path):
                    self.commit(path, path=path)
                    update_popup.watch_pass(self.env, now=now)
                    doctor.assert_not_called()
                    opener.assert_not_called()
                    now += update_popup.CHECK_INTERVAL_S
            with patch.object(update_check, "installed_changes") as classify:
                update_popup.watch_pass(self.env, now=now)
                classify.assert_not_called()
        self.assertIn(update_check.CURRENT, self.make_app().updates.lines)

    def test_mixed_range_counts_only_installed_changes_and_keeps_the_offer_identity(
        self,
    ):
        self.commit("docs only", path="docs/guide.md")
        self.commit("settings change", path="lib/orch_settings.py")
        self.commit("tests only", path="tests/install.bats")
        skill = self.commit("skill instructions", path="skills/sample/SKILL.md")
        self.commit("CI only", path=".github/workflows/check.yml")

        app = self.make_app()
        self.assertEqual(app.updates.update_sha, skill)
        self.assertEqual(
            app.updates.lines,
            [
                "New version: 2 new changes",
                "",
                "- skill instructions",
                "- settings change",
            ],
        )

    def test_merging_docs_does_not_count_as_an_installed_change(self):
        self.git(self.origin, "switch", "-q", "-c", "docs")
        self.commit("docs only", path="docs/guide.md")
        self.git(self.origin, "switch", "-q", "main")
        feature = self.commit("feature")
        self.git(self.origin, "merge", "-qm", "merge docs", "docs")

        info = update_check.inspect_clone(self.clone)
        self.assertEqual(info["update_sha"], feature)
        self.assertEqual(info["count"], 1)
        self.assertEqual(info["subjects"], ["feature"])

    def test_merging_docs_synced_with_installed_main_does_not_offer_an_update(self):
        self.git(self.origin, "branch", "docs")
        self.commit("installed feature")
        self.git(self.clone, "pull", "-q", "--ff-only")
        self.git(self.origin, "switch", "-q", "docs")
        self.commit("docs only", path="docs/guide.md")
        self.git(self.origin, "merge", "--no-ff", "-qm", "sync main into docs", "main")
        self.git(self.origin, "switch", "-q", "main")
        self.git(self.origin, "merge", "--no-ff", "-qm", "merge docs", "docs")

        self.assertFalse(update_check.inspect_clone(self.clone)["offer"])

    def test_signed_commit_is_listed_when_git_shows_signatures(self):
        key = self.root / "git-signing"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True,
        )
        self.git(self.origin, "config", "gpg.format", "ssh")
        self.git(self.origin, "config", "user.signingKey", str(key))
        self.git(self.origin, "config", "commit.gpgSign", "true")
        self.commit("signed change")
        self.git(self.clone, "fetch", "-q", "origin")
        signers = self.root / "allowed-signers"
        signers.write_text("t@example.invalid " + key.with_suffix(".pub").read_text())
        self.git(self.clone, "config", "gpg.format", "ssh")
        self.git(self.clone, "config", "gpg.ssh.allowedSignersFile", str(signers))
        self.git(self.clone, "config", "log.showSignature", "true")

        self.assertIn("- signed change", self.make_app().updates.lines)

    def test_chrome_only_commit_requires_the_installed_launcher(self):
        self.commit("chrome change", path="chrome/pr-tabs/extension/manifest.json")
        self.commit("chrome tests", path="chrome/pr-tabs/test/example.test.ts")
        now = 1_700_000_000.0
        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(update_popup, "doctor_advice", return_value={}),
            patch.object(
                update_popup, "open_if_free", return_value=update_popup.OPENED
            ) as opener,
        ):
            update_popup.watch_pass(self.env, now=now)
            opener.assert_not_called()
            self.assertIn(update_check.CURRENT, self.make_app().updates.lines)

            launcher = self.home / ".claude/chrome-pr-tabs/pr-tabs-host"
            launcher.parent.mkdir(parents=True)
            launcher.write_text("#!/bin/sh\n")
            launcher.chmod(0o755)

            update_popup.watch_pass(self.env, now=now + update_popup.CHECK_INTERVAL_S)
            opener.assert_called_once()
            self.assertEqual(
                self.make_app().updates.lines,
                ["New version: 1 new change", "", "- chrome change"],
            )

    def test_popup_shows_changes_truncation_and_advisor_items(self):
        self.commit(*(f"change {n}" for n in range(7)))
        self.git(self.clone, "fetch", "-q", "origin")
        advisor = {
            "models": [
                "models.architect: claude-opus-5-5 → claude-opus-5-6 (newer listed generation in the same tier)"
            ],
            "tools": [
                {
                    "tool": "codex",
                    "message": "0.9.0 → 0.10.0",
                    "command": ["brew", "upgrade", "--cask", "codex"],
                }
            ],
        }
        self.make_app(advisor=advisor)
        rendered = self.frame()
        self.assertIn("New version: 7 new changes\r\n", rendered)
        self.assertEqual(rendered.count("- change "), 5)
        self.assertIn("- change 6", rendered)
        self.assertIn("- change 2", rendered)
        self.assertNotIn("- change 1", rendered)
        self.assertIn("and 2 more", rendered)
        self.assertIn("Newer models:", rendered)
        self.assertIn("models.architect: claude-opus-5-5 → claude-opus-5-6", rendered)
        self.assertIn("Tool updates (included in Update now):", rendered)
        self.assertIn("- codex: 0.9.0 → 0.10.0", rendered)
        self.assertIn("  $ brew upgrade --cask codex", rendered)

    def test_the_tool_log_shows_under_the_step_list(self):
        app = self.make_app()
        app.folder.mkdir(parents=True, exist_ok=True)
        (app.folder / "updates.log").write_text("tool output line\n")
        app.updates.ran = True
        app.updates.lines = [update_check.UPDATING_TOOLS, "", "done     Link files"]
        app.tick()
        self.assertIn("done     Link files", self.frame())
        self.assertIn("tool output line", self.frame())

    def test_update_now_runs_orchestrator_update_and_tool_batch_together(self):
        target = self.commit("ship popup")
        self.git(self.clone, "fetch", "-q", "origin")
        marker = self.root / "tool-ran.txt"
        advisor = {
            "models": [],
            "tools": [
                {
                    "tool": "claude",
                    "message": "1.0.0 → 1.1.0",
                    "command": [
                        sys.executable,
                        "-c",
                        f"from pathlib import Path; Path({str(marker)!r}).write_text('tool-ok\\n')",
                    ],
                }
            ],
        }
        app = self.make_app(advisor=advisor)
        self.keys(app, "u")
        self.assertIsNotNone(app.updates.process)
        app.updates.process.wait(60)
        app.tick()
        self.assertIn("Updated.", self.frame())
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), target)
        self.assertEqual(self.stub_log.read_text(), "installed\n")
        self.assertEqual(marker.read_text(), "tool-ok\n")
        log = (doctor_tab.state_folder(self.env) / "updates.log").read_text()
        self.assertIn("[exit 0]", log)

    def test_remind_uses_shared_picker_and_reopens_only_when_due(self):
        self.commit("new commit")
        self.git(self.clone, "fetch", "-q", "origin")
        now = 1_700_000_000.0
        app = self.make_app(clock=lambda: now)
        self.keys(app, "r")
        self.assertIn("Remind me in:", self.frame())
        self.keys(app, "1")
        self.assertTrue(app.closing)
        remind = question_remind.remind_path(update_popup.state_path(self.env))
        self.assertEqual(float(remind.read_text()), now + 900)
        opens = []
        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(
                update_popup, "doctor_advice", return_value={"models": [], "tools": []}
            ),
            patch.object(
                update_popup,
                "open_if_free",
                side_effect=lambda *_a, **_k: opens.append(True) or update_popup.OPENED,
            ),
        ):
            update_popup.watch_pass(self.env, now=now + 60)
            self.assertEqual(opens, [])
            self.assertTrue(remind.is_file())
            update_popup.watch_pass(self.env, now=now + 900)
        self.assertEqual(len(opens), 1)
        self.assertFalse(remind.exists())

    def test_escape_later_remembers_dismissed_sha_and_stays_quiet_until_newer_commit(
        self,
    ):
        first = self.commit("first update")
        self.git(self.clone, "fetch", "-q", "origin")
        now = 1_700_000_000.0
        update_popup.schedule_remind(first, now + 60, self.env)
        app = self.make_app(clock=lambda: now)
        self.keys(app, ESC)
        self.assertTrue(app.closing)
        state = update_popup.read_state(update_popup.state_path(self.env))
        self.assertEqual(state["dismissed_sha"], first)
        opens = []
        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(
                update_popup, "doctor_advice", return_value={"models": [], "tools": []}
            ),
            patch.object(
                update_popup,
                "open_if_free",
                side_effect=lambda *_a, **_k: opens.append(True) or update_popup.OPENED,
            ),
        ):
            update_popup.watch_pass(self.env, now=now + 1000)
            self.assertEqual(opens, [])
            self.commit("docs after dismissal", path="docs/guide.md")
            update_popup.watch_pass(self.env, now=now + 2000)
            self.assertEqual(opens, [])
            second = self.commit("second update")
            update_popup.watch_pass(self.env, now=now + 3000)
        self.assertEqual(len(opens), 1)
        self.assertEqual(
            update_popup.read_state(update_popup.state_path(self.env))["shown_sha"],
            second,
        )

    def test_newer_version_during_pending_reminder_opens_immediately(self):
        first = self.commit("v1")
        self.git(self.clone, "fetch", "-q", "origin")
        now = 1_700_000_000.0
        update_popup.schedule_remind(first, now + 14400, self.env)
        remind = question_remind.remind_path(update_popup.state_path(self.env))
        self.assertTrue(remind.is_file())
        second = self.commit("v2")
        opens = []
        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(
                update_popup, "doctor_advice", return_value={"models": [], "tools": []}
            ),
            patch.object(
                update_popup,
                "open_if_free",
                side_effect=lambda *_a, **_k: opens.append(True) or update_popup.OPENED,
            ),
        ):
            update_popup.watch_pass(self.env, now=now + 900)
        self.assertEqual(len(opens), 1)
        self.assertFalse(remind.exists())
        self.assertEqual(
            update_popup.read_state(update_popup.state_path(self.env))["shown_sha"],
            second,
        )

    def test_open_if_free_never_steals_focus_from_open_popup_and_caps_concurrency(self):
        identity = {"started": "Sat Nov 28 22:00:00 2026", "command": "python3 x"}
        with update_popup._patched_environ(self.env):
            update_popup.configure_popup()
            own_file = todo_popup.pidfile()
        other_file = own_file.with_name(
            own_file.name.replace("update-popup", "settings-popup")
        )
        other_file.write_text(
            json.dumps(
                {
                    "pid": 4321,
                    "identity": identity,
                    "socket": self.env["HERDR_SOCKET_PATH"],
                }
            )
        )
        with (
            patch.object(update_popup, "process_signature", return_value=identity),
            patch.object(update_popup.subprocess, "run") as run,
        ):
            self.assertEqual(update_popup.open_if_free(self.env), update_popup.BUSY)
            run.assert_not_called()
        other_file.unlink()
        own_file.write_text(
            json.dumps(
                {
                    "pid": 4321,
                    "identity": identity,
                    "socket": self.env["HERDR_SOCKET_PATH"],
                }
            )
        )
        with (
            patch.object(update_popup, "process_signature", return_value=identity),
            patch.object(update_popup.subprocess, "run") as run,
        ):
            self.assertEqual(
                update_popup.open_if_free(self.env), update_popup.ALREADY_OPEN
            )
            run.assert_not_called()
        own_file.unlink()
        busy = subprocess.CompletedProcess(
            [], 1, stdout=json.dumps({"error": {"code": "ui_busy"}}), stderr=""
        )
        with (
            patch.object(todo_popup, "rpc", return_value={"result": {"panes": []}}),
            patch.object(update_popup.subprocess, "run", return_value=busy) as run,
        ):
            self.assertEqual(update_popup.open_if_free(self.env), update_popup.BUSY)
            self.assertEqual(run.call_count, 1)

    def test_parse_doctor_json_extracts_only_model_upgrades_and_tool_commands(self):
        payload = json.dumps(
            {
                "checks": {
                    "claude models": {
                        "ok": False,
                        "message": "models.architect → claude-opus-5-6 (newer listed generation in the same tier).",
                        "changes": [
                            {
                                "key": "models.architect",
                                "current": "claude-opus-5-5",
                                "model": "claude-opus-5-6",
                            }
                        ],
                        "command": [],
                    },
                    "codex models": {
                        "ok": False,
                        "message": "Refresh the Codex CLI model list.",
                        "changes": [],
                        "command": [],
                    },
                    "pi models": {
                        "ok": False,
                        "message": "models.pi_models → lmstudio/qwen-4 (newer listed generation in the same tier).",
                        "changes": [],
                        "command": [],
                    },
                    "claude version": {
                        "ok": True,
                        "message": "1.0.21 is current.",
                        "changes": [],
                        "command": [],
                    },
                    "herdr version": {
                        "ok": False,
                        "message": "0.9.1 → 0.9.2.",
                        "changes": [],
                        "command": ["herdr", "update", "--handoff"],
                    },
                },
                "exit_code": 1,
            }
        )
        parsed = update_popup.parse_doctor_json(payload)
        self.assertEqual(
            parsed["models"],
            [
                "models.architect: claude-opus-5-5 → claude-opus-5-6 (newer listed generation in the same tier)",
                "models.pi_models → lmstudio/qwen-4 (newer listed generation in the same tier)",
            ],
        )
        self.assertEqual(
            parsed["tools"],
            [
                {
                    "tool": "herdr",
                    "message": "0.9.1 → 0.9.2",
                    "command": ["herdr", "update", "--handoff"],
                }
            ],
        )

    def test_watcher_throttles_network_fetch_even_after_fetch_error(self):
        self.git(self.clone, "remote", "set-url", "origin", str(self.root / "missing"))
        calls = []
        real = update_check.inspect_clone

        def spy(repo, runs=None, fetch=True, shown=update_check.SHOWN, **kwargs):
            calls.append(fetch)
            return real(repo, runs=runs, fetch=fetch, shown=shown, **kwargs)

        now = 1_700_000_000.0
        with patch.object(update_check, "inspect_clone", side_effect=spy):
            update_popup.watch_pass(self.env, now=now)
            update_popup.watch_pass(self.env, now=now + 60)
        self.assertEqual(calls, [True])

    def test_watch_pass_skips_checks_when_update_popup_setting_disabled(self):
        self.commit("new version")
        self.config.write_text(
            f'[install]\nrepo_path = "{self.clone}"\n\n[herdr]\nupdate_popup = false\n'
        )
        with (
            patch.object(update_check, "inspect_clone") as inspect,
            patch.object(update_popup, "open_if_free") as open_popup,
        ):
            update_popup.watch_pass(self.env, now=1_700_000_000.0)
        inspect.assert_not_called()
        open_popup.assert_not_called()

    def test_successful_popup_update_appends_version_line_to_notes_md(self):
        self.git(self.origin, "tag", "v1.3.0")
        self.commit("feat one", "feat two")
        self.commit("CI only", path=".github/workflows/check.yml")
        self.commit("chrome change", path="chrome/pr-tabs/host/pr_tabs_host.py")
        self.git(self.clone, "fetch", "-q", "--tags", "origin")
        notes = self.home / ".claude/coordinator/notes.md"
        notes.parent.mkdir(parents=True)
        notes.write_text("# Broadcast notes\n")
        app = self.make_app()
        self.keys(app, "u")
        app.updates.process.wait(60)
        app.tick()
        lines = notes.read_text().splitlines()
        self.assertEqual(lines[0], "# Broadcast notes")
        self.assertEqual(len(lines), 2)
        self.assertRegex(
            lines[1],
            r"^- \d{4}-\d\d-\d\d \d\d:\d\d: orch updated to v1\.3\.0-4-g[0-9a-f]+: 2 changes$",
        )

    def test_successful_popup_update_sends_same_line_to_coordinator_binding(self):
        self.git(self.origin, "tag", "v1.4.0")
        self.commit("single fix")
        self.git(self.clone, "fetch", "-q", "--tags", "origin")
        holder = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(15)"],
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (holder.terminate(), holder.wait()))
        socks_dir = Path(f"/tmp/cc-socks-{os.getuid()}")
        socks_dir.mkdir(exist_ok=True)
        sock_path = socks_dir / f"{holder.pid}.sock"
        self.addCleanup(sock_path.unlink, missing_ok=True)
        sessions = self.home / ".claude/sessions"
        sessions.mkdir(parents=True)
        (sessions / f"{holder.pid}.json").write_text(
            json.dumps(
                {
                    "sessionId": "coord-session",
                    "procStart": 123,
                    "messagingSocketPath": str(sock_path),
                }
            )
        )
        bindings = self.home / ".claude/coordinator/watchers/bindings"
        bindings.mkdir(parents=True)
        coord = bindings / "coordinator.json"
        coord.write_text(
            json.dumps(
                {
                    "pid": holder.pid,
                    "session_id": "coord-session",
                    "proc_start": 123,
                    "socket": str(sock_path),
                    "token": "coord-secret-token",
                }
            )
        )
        coord.chmod(0o600)
        received = []
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(sock_path))
            server.listen(1)
            server.settimeout(5)

            def accept_one():
                conn, _ = server.accept()
                with conn:
                    data = b""
                    while part := conn.recv(4096):
                        data += part
                    received.extend(json.loads(row) for row in data.splitlines())

            listener = threading.Thread(target=accept_one, daemon=True)
            listener.start()
            app = self.make_app()
            self.keys(app, "u")
            app.updates.process.wait(60)
            listener.join(5)
        note_line = (
            (self.home / ".claude/coordinator/notes.md").read_text().splitlines()[-1]
        )
        self.assertRegex(
            note_line,
            r"^- \d{4}-\d\d-\d\d \d\d:\d\d: orch updated to v1\.4\.0-1-g[0-9a-f]+: 1 change$",
        )
        self.assertEqual(
            received,
            [
                {"type": "auth", "token": "coord-secret-token"},
                {"type": "user", "message": {"role": "user", "content": note_line}},
            ],
        )

    def test_popup_shows_check_result_without_refetching_when_nothing_pre_fetched(self):
        fetches = []
        real_inspect = update_check.inspect_clone

        def spy(repo, runs=None, fetch=True, shown=update_check.SHOWN, **kwargs):
            if fetch:
                fetches.append(True)
            return real_inspect(repo, runs=runs, fetch=fetch, shown=shown, **kwargs)

        with (
            patch.object(update_check, "inspect_clone", side_effect=spy),
            patch.object(self.view, "REFRESH_S", 0),
        ):
            self.out = io.StringIO()
            app = self.view.App(
                self.env,
                self.out,
                lambda: self.size,
                doctor_fn=lambda *_: {"models": [], "tools": []},
            )
            self.addCleanup(app.close)
            if app.doctor_thread:
                app.doctor_thread.join(30)
            if app.updates.thread:
                app.updates.thread.join(30)
            for _ in range(3):
                app.tick()
            self.assertIn("Orchestrator is up to date.", self.frame())
            self.assertEqual(len(fetches), 1)

            self.commit("unfetched fix")
            out2 = io.StringIO()
            app2 = self.view.App(
                self.env,
                out2,
                lambda: self.size,
                doctor_fn=lambda *_: {"models": [], "tools": []},
            )
            self.addCleanup(app2.close)
            if app2.doctor_thread:
                app2.doctor_thread.join(30)
            if app2.updates.thread:
                app2.updates.thread.join(30)
            app2.tick()
            frame2 = SGR.sub("", out2.getvalue().split("\033[2J")[-1])
            self.assertIn("New version: 1 new change\r\n", frame2)
            self.assertIn("- unfetched fix", frame2)
            self.assertEqual(len(fetches), 2)

    def test_git_timeout_while_recording_update_note_keeps_update_green_and_runs_tools(
        self,
    ):
        for failing_subcmd in ("describe", "log"):
            with self.subTest(failing_subcmd=failing_subcmd):
                target = self.commit(f"ship {failing_subcmd}")
                marker = self.root / f"tool-{failing_subcmd}.txt"
                real_git = update_check.git
                pulled = False

                def flaky_git(repo, *args, **kwargs):
                    nonlocal pulled
                    if args and args[0] == "pull":
                        res = real_git(repo, *args, **kwargs)
                        pulled = True
                        return res
                    if pulled and args and args[0] == failing_subcmd:
                        raise subprocess.TimeoutExpired("git", 15)
                    return real_git(repo, *args, **kwargs)

                with patch.object(update_check, "git", side_effect=flaky_git):
                    rc = update_check.run_update(
                        str(self.clone),
                        {
                            "notify": True,
                            "folder": str(doctor_tab.state_folder(self.env)),
                            "commands": [
                                [
                                    sys.executable,
                                    "-c",
                                    f"from pathlib import Path; Path({str(marker)!r}).write_text('ok\\n')",
                                ]
                            ],
                        },
                    )
                self.assertEqual(rc, 0)
                self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), target)
                self.assertEqual(marker.read_text(), "ok\n")

    def test_update_now_while_advisor_loading_waits_and_runs_tool_updates(self):
        target = self.commit("ship while loading")
        self.git(self.clone, "fetch", "-q", "origin")
        marker = self.root / "late-tool.txt"
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_doctor(*_args):
            started.set()
            release.wait(10)
            return {
                "models": [],
                "tools": [
                    {
                        "tool": "codex",
                        "message": "0.9.0 → 0.10.0",
                        "command": [
                            sys.executable,
                            "-c",
                            f"from pathlib import Path; Path({str(marker)!r}).write_text('late-ok\\n')",
                        ],
                    }
                ],
            }

        self.out = io.StringIO()
        app = self.view.App(
            self.env,
            self.out,
            lambda: self.size,
            doctor_fn=slow_doctor,
        )
        self.addCleanup(app.close)
        self.assertTrue(started.wait(5))
        self.keys(app, "u")
        release.set()
        if app.doctor_thread:
            app.doctor_thread.join(10)
        app.tick()
        self.assertIsNotNone(app.updates.process)
        app.updates.process.wait(60)
        app.tick()
        self.assertIn("Updated.", self.frame())
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), target)
        self.assertEqual(marker.read_text(), "late-ok\n")

    def test_failed_popup_open_backs_off_doctor_and_open_retries(self):
        self.commit("new version")
        doctor_runs = []
        open_tries = []
        now = 1_700_000_000.0
        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(
                update_popup,
                "doctor_advice",
                side_effect=lambda *_a, **_k: (
                    doctor_runs.append(1) or {"models": [], "tools": []}
                ),
            ),
            patch.object(
                update_popup,
                "open_if_free",
                side_effect=lambda *_a, **_k: open_tries.append(1) or 1,
            ),
        ):
            for step in range(5):
                update_popup.watch_pass(self.env, now=now + step * 60)
            self.assertEqual(len(doctor_runs), 1)
            self.assertEqual(len(open_tries), 1)
            update_popup.watch_pass(
                self.env, now=now + getattr(update_popup, "OPEN_RETRY_S", 300)
            )
            self.assertEqual(len(open_tries), 2)

    def test_resolve_settings_does_not_grow_sys_path(self):
        update_popup.resolve_settings(self.env)
        before = list(sys.path)
        for _ in range(10):
            update_popup.resolve_settings(self.env)
        self.assertEqual(sys.path, before)

    def test_answers_watcher_prints_answer_line_before_running_update_popup_pass(self):
        buf = io.StringIO()
        seen_stdout = []
        line = '{"mode": "answers", "events": ["ANSWER"]}'
        with (
            patch.object(
                sys,
                "argv",
                ["watchers.py", "answers", "--state-dir", str(self.root / "w")],
            ),
            patch.object(watchers, "answers_lock", contextlib.nullcontext),
            patch.object(watchers, "cycle_pass", return_value=line),
            patch.object(sys, "stdout", buf),
            patch.object(
                update_popup,
                "watch_pass",
                side_effect=lambda *_a, **_k: seen_stdout.append(buf.getvalue()),
            ),
        ):
            watchers.main()
        self.assertEqual(seen_stdout, [line + "\n"])

    def test_update_now_refuses_to_update_different_clone_when_repo_path_changes(self):
        clone_b = self.root / "clone-b"
        self.git(self.root, "clone", "-q", str(self.origin), str(clone_b))
        self.commit("commit for A")
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(clone_b, "fetch", "-q", "origin")
        head_b_before = self.git(clone_b, "rev-parse", "HEAD")

        app = self.make_app()
        self.config.write_text(f'[install]\nrepo_path = "{clone_b}"\n')
        self.keys(app, "u")
        self.assertIsNone(app.updates.process)
        self.assertEqual(self.git(clone_b, "rev-parse", "HEAD"), head_b_before)

        self.config.write_text(f'[install]\nrepo_path = "{self.clone}"\n')
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_doctor(*_args):
            started.set()
            release.wait(10)
            return {"models": [], "tools": []}

        out2 = io.StringIO()
        app2 = self.view.App(self.env, out2, lambda: self.size, doctor_fn=slow_doctor)
        self.addCleanup(app2.close)
        self.assertTrue(started.wait(5))
        self.keys(app2, "u")
        self.config.write_text(f'[install]\nrepo_path = "{clone_b}"\n')
        release.set()
        if app2.doctor_thread:
            app2.doctor_thread.join(10)
        app2.tick()
        self.assertIsNone(app2.updates.process)
        self.assertEqual(self.git(clone_b, "rev-parse", "HEAD"), head_b_before)

    def test_switching_from_current_clone_to_offered_clone_loads_advisor(self):
        origin_b = self.root / "origin-b"
        clone_b = self.root / "clone-b"
        origin_b.mkdir()
        self.git(origin_b, "init", "-q", "-b", "main")
        stub = origin_b / "install.sh"
        stub.write_text(INSTALL_STUB)
        stub.chmod(0o755)
        self.git(origin_b, "add", "install.sh")
        self.git(origin_b, "commit", "-qm", "init-b")
        self.git(self.root, "clone", "-q", str(origin_b), str(clone_b))
        stub.write_text(INSTALL_STUB + "# upgrade-b\n")
        self.git(origin_b, "commit", "-qam", "upgrade-b")
        self.git(clone_b, "fetch", "-q", "origin")

        self.out = io.StringIO()
        app = self.view.App(
            self.env,
            self.out,
            lambda: self.size,
            doctor_fn=lambda *_: {
                "models": ["models.architect: claude-opus-5-5 → claude-opus-5-6"],
                "tools": [],
            },
        )
        self.addCleanup(app.close)
        if app.doctor_thread:
            app.doctor_thread.join(10)
        app.tick()
        self.assertIn("Orchestrator is up to date.", self.frame())

        self.config.write_text(f'[install]\nrepo_path = "{clone_b}"\n')
        app.last_refresh = 0
        app.tick()
        if app.doctor_thread:
            app.doctor_thread.join(10)
        app.tick()
        rendered = self.frame()
        self.assertIn("New version: 1 new change", rendered)
        self.assertIn("models.architect: claude-opus-5-5 → claude-opus-5-6", rendered)

    def test_escape_after_failed_check_of_new_clone_does_not_dismiss_previous_sha(self):
        first = self.commit("offer-a")
        self.git(self.clone, "fetch", "-q", "origin")
        app = self.make_app()
        self.config.write_text(f'[install]\nrepo_path = "{self.root / "missing"}"\n')
        app.last_refresh = 0
        app.tick()
        if app.doctor_thread:
            app.doctor_thread.join(10)
        app.tick()
        self.assertIn("missing", self.frame())
        self.keys(app, ESC)
        state = update_popup.read_state(update_popup.state_path(self.env))
        self.assertNotEqual(state.get("dismissed_sha"), first)

    def test_newly_scheduled_reminder_survives_popup_open_and_due_reopen(self):
        sha = self.commit("v1")
        now = 1_700_000_000.0
        remind = question_remind.remind_path(update_popup.state_path(self.env))

        def open_and_schedule(*_a, **_k):
            update_popup.schedule_remind(sha, now + 3600, self.env)
            return update_popup.OPENED

        with (
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(
                update_popup, "doctor_advice", return_value={"models": [], "tools": []}
            ),
            patch.object(update_popup, "open_if_free", side_effect=open_and_schedule),
        ):
            update_popup.watch_pass(self.env, now=now)
        self.assertTrue(remind.is_file())
        self.assertEqual(float(remind.read_text()), now + 3600)

        for status, future in (
            (update_popup.OPENED, now + 7200),
            (update_popup.ALREADY_OPEN, now + 10800),
        ):
            with self.subTest(status=status):
                update_popup.schedule_remind(sha, now + 3600, self.env)
                with (
                    patch.object(update_popup, "popup_state", return_value="free"),
                    patch.object(
                        update_popup,
                        "doctor_advice",
                        return_value={"models": [], "tools": []},
                    ),
                    patch.object(
                        update_popup,
                        "open_if_free",
                        side_effect=lambda *_a, f=future, s=status, **_k: (
                            update_popup.schedule_remind(sha, f, self.env) or s
                        ),
                    ),
                ):
                    update_popup.watch_pass(self.env, now=now + 3700)
                self.assertTrue(remind.is_file())
                self.assertEqual(float(remind.read_text()), future)

        q_dir = self.root / "reopen-same-inode"
        q_dir.mkdir()
        (q_dir / "item.json").write_text("{}\n")
        q_remind = q_dir / "item.remind"
        q_remind.write_text(f"{now}\n")
        fixed_stat = os.stat_result((0o100644, 42, 1, 1, 0, 0, 12, 0, 0, 0))
        real_stat = Path.stat
        with patch.object(
            Path,
            "stat",
            autospec=True,
            side_effect=lambda p, *a, **k: (
                fixed_stat if p == q_remind else real_stat(p, *a, **k)
            ),
        ):
            question_remind.reopen_due(
                q_dir,
                now + 10,
                lambda *_a: (
                    question_remind.write_remind(q_dir / "item.json", now + 900)
                    or question_remind.OPENED
                ),
                suffix=".json",
            )
        self.assertTrue(q_remind.is_file())
        self.assertEqual(float(q_remind.read_text()), now + 900)

    def test_launch_exception_records_open_retry_backoff(self):
        self.commit("v1")
        now = 1_700_000_000.0
        doctor_runs = []
        launches = []
        with (
            patch.object(todo_popup, "rpc", return_value={"result": {"panes": []}}),
            patch.object(
                update_popup,
                "doctor_advice",
                side_effect=lambda *_a, **_k: (
                    doctor_runs.append(1) or {"models": [], "tools": []}
                ),
            ),
            patch.object(
                update_popup.subprocess,
                "run",
                side_effect=lambda *a, **k: (
                    launches.append(1),
                    (_ for _ in ()).throw(subprocess.TimeoutExpired("herdr", 5)),
                )[1],
            ),
        ):
            update_popup.watch_pass(self.env, now=now)
            update_popup.watch_pass(self.env, now=now + 60)
        self.assertEqual(len(launches), 1)
        self.assertEqual(len(doctor_runs), 1)

    def test_watch_pass_with_real_doctor_fetches_clone_only_once(self):
        real_git = shutil.which("git")
        fetch_log = self.root / "fetches.log"
        bin_dir = self.root / "git-bin"
        bin_dir.mkdir()
        git_shim = bin_dir / "git"
        git_shim.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "if 'fetch' in sys.argv[1:]:\n"
            f"    with open({str(fetch_log)!r}, 'a') as f:\n"
            "        f.write('fetch\\n')\n"
            f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n"
        )
        git_shim.chmod(0o755)
        catalog_dir = self.home / ".claude/cache/model-catalog"
        catalog_dir.mkdir(parents=True)
        (catalog_dir / "1-cc.json").write_text(
            json.dumps(
                {
                    "catalog": {
                        "config": {
                            "models": [
                                {"id": "claude-opus-4-5"},
                                {"id": "claude-opus-4-6"},
                            ]
                        }
                    }
                }
            )
        )
        self.config.write_text(
            f'[install]\nrepo_path = "{self.clone}"\n\n'
            '[providers]\nenabled = ["claude"]\n\n'
            '[models]\ncoordinator = "claude-opus-4-5"\narchitect = "claude-opus-4-5"\n'
        )
        sha = self.commit("upstream change")
        wrapped_path = f"{bin_dir}:{self.env['PATH']}"
        env = {**self.env, "PATH": wrapped_path}
        with (
            patch.dict(os.environ, {"PATH": wrapped_path}),
            patch.object(update_popup, "popup_state", return_value="free"),
            patch.object(
                update_popup, "open_if_free", return_value=update_popup.OPENED
            ),
        ):
            update_popup.watch_pass(env, now=1_700_000_000.0)
        self.assertEqual(fetch_log.read_text().splitlines(), ["fetch"])
        advice = update_popup.cached_advice(env, sha, 1_700_000_000.0)
        self.assertIsNotNone(advice)
        self.assertTrue(
            any("claude-opus-4-6" in item for item in advice["models"]),
            advice,
        )

    def test_verbose_install_output_over_log_tail_preserves_tool_stage_status(self):
        (self.origin / "install.sh").write_text(
            f"#!{sys.executable}\nprint('x' * 70000)\n"
        )
        self.git(self.origin, "add", "install.sh")
        self.commit("verbose install")
        self.git(self.clone, "fetch", "-q", "origin")
        folder = doctor_tab.state_folder(self.env)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "updates.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            app = self.make_app(
                advisor={
                    "models": [],
                    "tools": [
                        {
                            "tool": "codex",
                            "message": "0.9 -> 0.10",
                            "command": [sys.executable, "-c", "pass"],
                        }
                    ],
                }
            )
            self.keys(app, "u")
            app.updates.process.wait(60)
            app.tick()
        self.assertEqual(app.updates.lines, [update_check.TOOLS_BUSY])

    def test_settings_update_without_notify_skips_pre_pull_head_lookup(self):
        target = self.commit("settings pull")
        real_git = update_check.git

        def strict_git(repo, *args, **kwargs):
            if args == ("rev-parse", "HEAD"):
                raise subprocess.TimeoutExpired("git", 15)
            return real_git(repo, *args, **kwargs)

        with patch.object(update_check, "git", side_effect=strict_git):
            rc = update_check.run_update(str(self.clone))
        self.assertEqual(rc, 0)
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), target)

    def test_typed_reminder_mode_omits_ignored_scroll_hint(self):
        self.commit(*(f"item {n}" for n in range(10)))
        self.git(self.clone, "fetch", "-q", "origin")
        self.size = Size(43, 12)
        app = self.make_app()
        self.keys(app, "r", "t")
        rendered = self.frame()
        self.assertIn("Remind in", rendered)
        self.assertNotIn("↑↓ scroll", rendered)

    def test_watcher_tracks_real_popup_in_herdr_plugin_state_dir(self):
        sha = self.commit("upstream popup layout fix")
        plugin_dir = self.home / ".local/state/herdr/plugins/combinaut.update"
        launches = self.root / "herdr-launches.log"
        pids_file = self.root / "popup-pids.log"
        popup_out = self.root / "popup-pty.log"
        holder = self.root / "pty_holder.py"
        holder.write_text(
            "import fcntl, os, pty, select, signal, struct, subprocess, sys, termios, time\n"
            "view, pids_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]\n"
            "master, slave = pty.openpty()\n"
            "fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 100, 0, 0))\n"
            "proc = subprocess.Popen([sys.executable, view, '--popup'], stdin=slave, stdout=slave, stderr=slave, close_fds=True)\n"
            "os.close(slave)\n"
            "with open(pids_path, 'a') as fh:\n"
            "    fh.write(f'{os.getpid()} {proc.pid}\\n')\n"
            "    fh.flush()\n"
            "deadline = time.monotonic() + 25\n"
            "with open(out_path, 'ab') as log:\n"
            "    while proc.poll() is None and time.monotonic() < deadline:\n"
            "        try:\n"
            "            ready, _, _ = select.select([master], [], [], 0.1)\n"
            "            if ready:\n"
            "                chunk = os.read(master, 4096)\n"
            "                if not chunk:\n"
            "                    break\n"
            "                log.write(chunk)\n"
            "                log.flush()\n"
            "        except OSError:\n"
            "            break\n"
            "if proc.poll() is None:\n"
            "    proc.kill()\n"
            "proc.wait(timeout=5)\n"
            "os.close(master)\n"
        )
        fake_herdr = self.root / "fake-herdr"
        fake_herdr.write_text(
            f"#!{sys.executable}\n"
            "import os, subprocess, sys\n"
            "if sys.argv[1:4] != ['plugin', 'pane', 'open']:\n"
            "    sys.exit(0)\n"
            f"with open({str(launches)!r}, 'a') as fh:\n"
            "    fh.write('open\\n')\n"
            "env = dict(os.environ)\n"
            "for i, arg in enumerate(sys.argv):\n"
            "    if arg == '--env' and i + 1 < len(sys.argv):\n"
            "        key, value = sys.argv[i + 1].split('=', 1)\n"
            "        env[key] = value\n"
            f"env['HERDR_PLUGIN_STATE_DIR'] = {str(plugin_dir)!r}\n"
            "env['TERM'] = 'xterm'\n"
            "env.pop('HERDR_PANE_ID', None)\n"
            "subprocess.Popen(\n"
            f"    [sys.executable, {str(holder)!r}, {str(WATCHERS.parent / 'update-view.py')!r}, {str(pids_file)!r}, {str(popup_out)!r}],\n"
            "    env=env,\n"
            "    stdin=subprocess.DEVNULL,\n"
            "    stdout=subprocess.DEVNULL,\n"
            "    stderr=subprocess.DEVNULL,\n"
            "    start_new_session=True,\n"
            ")\n"
            "print('{}')\n"
        )
        fake_herdr.chmod(0o755)

        def reap():
            if not pids_file.exists():
                return
            rows = pids_file.read_text().splitlines()
            pids_file.unlink(missing_ok=True)
            for row in rows:
                holder_pid, view_pid = (int(x) for x in row.split())
                with contextlib.suppress(ProcessLookupError):
                    os.kill(view_pid, signal.SIGKILL)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if update_popup.process_signature(view_pid) is None:
                        break
                    time.sleep(0.02)
                with contextlib.suppress(ProcessLookupError):
                    os.kill(holder_pid, signal.SIGKILL)

        self.addCleanup(reap)
        watcher_env = {
            k: v for k, v in self.env.items() if k != "HERDR_PLUGIN_STATE_DIR"
        }
        watcher_env["HERDR_BIN_PATH"] = str(fake_herdr)
        ps_blocked = False
        try:
            subprocess.run(
                ["ps", "-p", str(os.getpid())],
                capture_output=True,
                timeout=1,
                check=False,
            )
        except OSError:
            ps_blocked = True
        if ps_blocked:
            shim_dir = self.root / "ps-bin"
            shim_dir.mkdir()
            view_cmd = f"{sys.executable} {WATCHERS.parent / 'update-view.py'} --popup"
            ps_shim = shim_dir / "ps"
            ps_shim.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                "pid = int(sys.argv[sys.argv.index('-p') + 1])\n"
                "try:\n"
                "    os.kill(pid, 0)\n"
                "except OSError:\n"
                "    sys.exit(1)\n"
                f"known = set()\n"
                f"if os.path.exists({str(pids_file)!r}):\n"
                f"    for line in open({str(pids_file)!r}):\n"
                "        parts = line.split()\n"
                "        if len(parts) == 2:\n"
                "            known.add(int(parts[1]))\n"
                "if pid == os.getppid() or pid in known:\n"
                f"    print('Sun Nov 29 13:00:00 2026 ' + {view_cmd!r})\n"
                "    sys.exit(0)\n"
                "sys.exit(1)\n"
            )
            ps_shim.chmod(0o755)
            watcher_env["PATH"] = f"{shim_dir}:{watcher_env['PATH']}"
        with (
            patch.dict(os.environ, {"PATH": watcher_env["PATH"]}),
            patch.object(
                update_popup,
                "doctor_advice",
                return_value={"models": [], "tools": []},
            ),
            patch.object(todo_popup, "rpc", return_value={"result": {"panes": []}}),
        ):
            update_popup.watch_pass(watcher_env, now=1_700_000_000.0)
            receipts = list(plugin_dir.glob("update-popup-*.json"))
            self.assertEqual(len(receipts), 1)
            self.assertEqual(
                list((self.home / ".claude/coordinator").glob("*-popup-*.json")), []
            )
            self.assertEqual(update_popup.popup_state(watcher_env), "own")
            state = update_popup.read_state(update_popup.state_path(watcher_env))
            self.assertEqual(state.get("shown_sha"), sha)
            self.assertNotIn("open_failed_at", state)

            update_popup.watch_pass(watcher_env, now=1_700_000_305.0)
            self.assertEqual(launches.read_text().splitlines(), ["open"])
            reap()

            remind = question_remind.remind_path(update_popup.state_path(watcher_env))
            update_popup.schedule_remind(sha, 1_700_000_310.0, watcher_env)
            self.assertTrue(remind.exists())

            update_popup.watch_pass(watcher_env, now=1_700_000_400.0)
            state = update_popup.read_state(update_popup.state_path(watcher_env))
            self.assertNotIn("open_failed_at", state)
            self.assertFalse(remind.exists())
            self.assertEqual(launches.read_text().splitlines(), ["open", "open"])
            reap()

            update_popup.watch_pass(watcher_env, now=1_700_000_705.0)
            self.assertEqual(launches.read_text().splitlines(), ["open", "open"])

    def test_other_popup_check_detects_todo_and_settings_in_plugin_state_dirs(self):
        self.commit("upstream while sibling popup open")
        watcher_env = {
            k: v for k, v in self.env.items() if k != "HERDR_PLUGIN_STATE_DIR"
        }
        session = hashlib.sha256(watcher_env["HERDR_SOCKET_PATH"].encode()).hexdigest()[
            :16
        ]
        plugins_root = self.home / ".local/state/herdr/plugins"
        sibling_popups = (
            (
                "combinaut.todo",
                WATCHERS.parent / "user-todo-view.py",
                "ORCH_TODO_POPUP_TOKEN",
                "todo-popup",
                "to-do popup",
            ),
            (
                "combinaut.settings",
                WATCHERS.parent / "settings-view.py",
                "ORCH_SETTINGS_POPUP_TOKEN",
                "settings-popup",
                "settings popup",
            ),
        )
        for plugin_id, view_path, token_env, stem, name in sibling_popups:
            with self.subTest(plugin=plugin_id):
                shutil.rmtree(plugins_root, ignore_errors=True)
                shutil.rmtree(self.state_dir, ignore_errors=True)
                identity = {
                    "started": "Sun Nov 29 13:00:00 2026",
                    "command": f"{sys.executable} {view_path} --popup",
                }
                popup_env = {
                    **watcher_env,
                    "HERDR_PLUGIN_STATE_DIR": str(plugins_root / plugin_id),
                    token_env: "tok-sibling",
                }
                with (
                    update_popup._patched_environ(popup_env),
                    patch.object(todo_popup, "process_identity", return_value=identity),
                ):
                    todo_popup.configure(view_path, plugin_id, token_env, stem, name)
                    todo_popup.register()
                expected = plugins_root / plugin_id / f"{stem}-{session}.json"
                self.assertTrue(expected.is_file())
                self.assertFalse((plugins_root / "combinaut.update").exists())
                with (
                    patch.object(
                        update_popup, "process_signature", return_value=identity
                    ),
                    patch.object(
                        todo_popup, "rpc", return_value={"result": {"panes": []}}
                    ),
                    patch.object(update_popup.subprocess, "run") as run,
                ):
                    self.assertEqual(update_popup.popup_state(watcher_env), "other")
                    self.assertEqual(
                        update_popup.open_if_free(watcher_env), update_popup.BUSY
                    )
                    run.assert_not_called()
                    action_env = {
                        **watcher_env,
                        "HERDR_PLUGIN_STATE_DIR": str(
                            plugins_root / "combinaut.update"
                        ),
                    }
                    self.assertEqual(update_popup.popup_state(action_env), "other")
                    self.assertEqual(
                        update_popup.open_if_free(action_env), update_popup.BUSY
                    )
                    run.assert_not_called()
                with (
                    patch.object(
                        update_popup, "process_signature", return_value=identity
                    ),
                    patch.object(
                        todo_popup, "rpc", return_value={"result": {"panes": []}}
                    ),
                    patch.object(update_popup, "open_if_free") as opener,
                ):
                    update_popup.watch_pass(watcher_env, now=1_700_000_000.0)
                    opener.assert_not_called()
                state = update_popup.read_state(update_popup.state_path(watcher_env))
                self.assertNotIn("open_failed_at", state)
                self.assertNotIn("shown_sha", state)

    def test_parse_doctor_json_preserves_multiple_upgrades_for_list_model_setting(self):
        payload = json.dumps(
            {
                "checks": {
                    "pi models": {
                        "ok": False,
                        "message": (
                            "models.pi_models → lmstudio/qwen-4 (newer listed generation in the same tier). "
                            "models.pi_models → ollama/llama-4 (the CLI names this successor)."
                        ),
                        "changes": [],
                        "command": [],
                    }
                }
            }
        )
        parsed = update_popup.parse_doctor_json(payload)
        self.assertEqual(
            parsed["models"],
            [
                "models.pi_models → lmstudio/qwen-4 (newer listed generation in the same tier)",
                "models.pi_models → ollama/llama-4 (the CLI names this successor)",
            ],
        )


class OutdatedCodeTest(IsolatedTestCase):
    """The popup after the installed settings schema changed under it."""

    NEW_KEY = "\n[statusline]\nkey_from_newer_code = true\n"
    BROKEN = "Fix the settings file first."

    setUp = UpdatePopupTest.setUp
    git = UpdatePopupTest.git
    commit = UpdatePopupTest.commit
    make_app = UpdatePopupTest.make_app
    keys = UpdatePopupTest.keys
    frame = UpdatePopupTest.frame

    def schema(self):
        copy = self.root / "loaded_orch_settings.py"
        copy.write_text("old schema\n")
        patcher = patch.object(self.view.orch_settings, "__file__", str(copy))
        patcher.start()
        self.addCleanup(patcher.stop)
        return copy

    def add_new_key(self):
        with self.config.open("a") as stream:
            stream.write(self.NEW_KEY)

    def offer(self, install):
        stub = self.origin / "install.sh"
        stub.write_text("#!/bin/sh\n" + install)
        self.git(self.origin, "add", "install.sh")
        self.git(self.origin, "commit", "-q", "-m", "new setting")
        self.git(self.clone, "fetch", "-q")

    def run_update(self, app):
        self.keys(app, "u")
        app.updates.process.wait(60)
        app.load()
        app.render()
        return " ".join(self.frame().split())

    def install_new_schema(self, copy, code=0):
        return (
            f"echo new >'{copy}'\n"
            f"printf '\\n[statusline]\\nkey_from_newer_code = true\\n' >>'{self.config}'\n"
            f"echo '@step done link'\nexit {code}\n"
        )

    def test_own_update_that_adds_a_key_keeps_its_result(self):
        copy = self.schema()
        self.offer(self.install_new_schema(copy))
        app = self.make_app()
        frame = self.run_update(app)
        self.assertNotIn(self.BROKEN, frame)
        self.assertNotIn("unknown key", frame)
        self.assertIn("done link", frame)
        self.assertEqual(frame.count(update_check.UPDATED), 1)

    def test_own_failed_update_keeps_its_reason(self):
        copy = self.schema()
        self.offer("echo 'ERROR: link broke'\n" + self.install_new_schema(copy, 1))
        app = self.make_app()
        frame = self.run_update(app)
        self.assertNotIn(self.BROKEN, frame)
        self.assertNotIn("unknown key", frame)
        self.assertIn("Update failed: link broke", frame)
        self.assertIn("done link", frame)
        self.assertIn("The code on disk changed. Close and reopen this popup.", frame)
        self.assertNotIn("Updated.", frame)

    def test_outside_update_asks_to_reopen_and_offers_nothing(self):
        copy = self.schema()
        self.offer("exit 0\n")
        app = self.make_app()
        self.assertTrue(app.offered())
        self.keys(app, "r")
        copy.write_text("new schema\n")
        self.add_new_key()
        app.load()
        app.render()
        frame = " ".join(self.frame().split())
        self.assertIn(update_check.CODE_CHANGED, frame)
        self.assertNotIn("Updated.", frame)
        self.assertNotIn(self.BROKEN, frame)
        self.assertNotIn("unknown key", frame)
        self.assertNotIn("u update now", frame)
        self.assertIsNone(app.picker)
        head = self.git(self.clone, "rev-parse", "HEAD")
        self.keys(app, "u")
        self.assertFalse(app.updates.ran)
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), head)
        self.keys(app, "q")
        self.assertNotIn(
            "dismissed_sha",
            update_popup.read_state(update_popup.state_path(self.env)),
        )

    def test_waiting_update_does_not_start_after_the_code_changed(self):
        copy = self.schema()
        self.offer("exit 0\n")
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_doctor(*_):
            release.wait(30)
            return {"models": [], "tools": []}

        app = self.view.App(
            self.env, io.StringIO(), lambda: self.size, doctor_fn=slow_doctor
        )
        self.addCleanup(app.close)
        self.keys(app, "u")
        self.assertTrue(app.pending_update)
        copy.write_text("new schema\n")
        release.set()
        app.doctor_thread.join(30)
        with patch.object(app.updates, "update") as update:
            app.poll()
        self.assertTrue(app.outdated)
        update.assert_not_called()

    def test_changed_code_starts_no_new_check(self):
        copy = self.schema()
        app = self.make_app()
        copy.write_text("new schema\n")
        app.load()
        with patch.object(app.updates, "seed", return_value=False) as seed:
            with patch.object(update_check, "inspect_clone", side_effect=OSError):
                app.start_checks()
        seed.assert_not_called()

    def test_check_in_flight_starts_no_doctor_after_the_code_changed(self):
        for detected in (True, False):
            with self.subTest(detected=detected):
                copy = self.schema()
                release = threading.Event()
                self.addCleanup(release.set)

                # Only the fetch waits; the local seed finds nothing.
                def slow_inspect(*_, fetch, release=release, **__):
                    if fetch:
                        release.wait(30)
                    return {
                        "error": "",
                        "offer": fetch,
                        "count": 1,
                        "subjects": ["x"],
                        "update_sha": "abc",
                    }

                doctor = Mock(return_value={"models": [], "tools": []})
                with patch.object(update_check, "inspect_clone", slow_inspect):
                    app = self.view.App(
                        self.env, io.StringIO(), lambda: self.size, doctor_fn=doctor
                    )
                    self.addCleanup(app.close)
                    copy.write_text("new schema\n")
                    if detected:
                        app.load()
                    release.set()
                    app.doctor_thread.join(30)
                doctor.assert_not_called()

    def stale_app(self, copy):
        """An offered popup; the caller changes the code before the next refresh."""
        copy.write_text("old schema\n")
        app = self.make_app()
        self.assertTrue(app.offered())
        return app

    def test_leaving_before_the_next_refresh_dismisses_nothing(self):
        copy = self.schema()
        self.offer("exit 0\n")
        for how in ("q", "\x1b", "click"):
            with self.subTest(how=how):
                app = self.stale_app(copy)
                hit = next(h for h in app.hits if h[3] == "later")
                copy.write_text("new schema\n")
                with patch.object(update_popup, "dismiss") as dismiss:
                    if how == "click":
                        app.click(hit[1], hit[0])
                    else:
                        self.keys(app, how)
                dismiss.assert_not_called()
                self.assertTrue(app.closing)

    def test_reminder_key_before_the_next_refresh_opens_no_picker(self):
        copy = self.schema()
        self.offer("exit 0\n")
        app = self.stale_app(copy)
        copy.write_text("new schema\n")
        self.keys(app, "r")
        self.assertIsNone(app.picker)

    def test_reminder_pick_before_the_next_refresh_schedules_nothing(self):
        copy = self.schema()
        self.offer("exit 0\n")
        app = self.stale_app(copy)
        self.keys(app, "r")
        self.assertIsNotNone(app.picker)
        copy.write_text("new schema\n")
        with patch.object(update_popup, "schedule_remind") as schedule:
            self.keys(app, next(iter(self.view.PICK_KEYS)))
        schedule.assert_not_called()
        self.assertFalse(app.closing)

    def test_found_check_before_the_next_refresh_shows_no_offer(self):
        copy = self.schema()
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_inspect(*_, fetch, **__):
            if fetch:
                release.wait(30)
            return {
                "error": "",
                "offer": fetch,
                "count": 1,
                "subjects": ["x"],
                "update_sha": "abc",
            }

        doctor = Mock(return_value={"models": [], "tools": []})
        with (
            patch.object(update_check, "inspect_clone", slow_inspect),
            patch.object(update_popup, "mark_shown") as shown,
        ):
            app = self.view.App(
                self.env, io.StringIO(), lambda: self.size, doctor_fn=doctor
            )
            self.addCleanup(app.close)
            copy.write_text("new schema\n")
            release.set()
            app.doctor_thread.join(30)
            shown.reset_mock()
            app.poll()
        shown.assert_not_called()
        self.assertFalse(app.updates.offer)

    def test_broken_file_with_unchanged_code_still_shows_the_error(self):
        self.schema()
        self.add_new_key()
        self.make_app()
        frame = " ".join(self.frame().split())
        self.assertIn(self.BROKEN, frame)
        self.assertIn("unknown key", frame)
        self.assertNotIn(update_check.UPDATED, frame)


if __name__ == "__main__":
    unittest.main()
