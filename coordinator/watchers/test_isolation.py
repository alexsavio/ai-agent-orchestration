import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import Mock

from test_support import IsolatedTestCase, guard_popen

import worker_signals

PATH_OVERRIDES = (
    "AGY_CONVERSATIONS_DIR",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "CONFIG_FILE",
    "GIT_COMMON_DIR",
    "GIT_CONFIG_GLOBAL",
    "GIT_DIR",
    "GITHUB_POLL_STATE",
    "GIT_INDEX_FILE",
    "GIT_WORK_TREE",
    "HERDR_BIN_PATH",
    "HERDR_PLUGIN_STATE_DIR",
    "HERDR_SOCKET_PATH",
    "ORCH_CLAUDE_DIR",
    "ORCH_CLOSED_DIR",
    "ORCH_CONFIG",
    "ORCH_HEAVY_SLOTS_DIR",
    "ORCH_HERDR_BIN",
    "ORCH_HERDR_SOCKET",
    "ORCH_PATH",
    "ORCH_PYTHON3",
    "ORCH_REPO_PATH",
    "ORCH_USER_QUESTIONS_DIR",
    "ORCH_USER_TODO_OUTPUT",
    "ORCH_USER_TODO_STATE",
    "ORCH_USER_TODO_STATUS_DIR",
    "PR_TABS_LOG",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
)
AFFECTED_TESTS = (
    "test_balance_followup.BalanceFollowupTests"
    ".test_linux_cycle_persists_and_prunes_samples",
    "test_todo_answers.TodoAnswerTests"
    ".test_discarded_undelivered_answer_emits_one_user_notice",
    "test_codex_subagents.SubagentWakeTests"
    ".test_codex_store_shape_wakes_idle_parent_once",
    "test_settings.RemoteReadTest"
    ".test_without_a_known_clone_only_the_committed_file_applies",
    "test_legacy_rules.RulesTests.test_the_map_ends_promptly_on_a_backtracking_pattern",
)


def assert_child_environment():
    fixtures = {"GIT_CONFIG_GLOBAL", "HERDR_BIN_PATH", "ORCH_USER_QUESTIONS_DIR"}
    leaked = set(os.environ) & set(PATH_OVERRIDES) - fixtures
    if leaked:
        raise AssertionError(leaked)
    for name, value in (("GIT_CONFIG_GLOBAL", os.devnull), ("PYTHONNOUSERSITE", "1")):
        actual = os.environ.get(name)
        if actual != value:
            raise AssertionError((name, actual))


class IsolationTests(IsolatedTestCase):
    def assert_spawn_blocked(self, args, message, **kwargs):
        # Even a mutant that removes the guard can only reach this mock.
        spawn = Mock()
        guarded = guard_popen(spawn, Path(os.environ["TEST_TOOL_LOG"]).parent)
        with self.assertRaisesRegex(AssertionError, message):
            guarded(args, **kwargs)
        spawn.assert_not_called()

    def test_tools_resolve_to_logging_fakes(self):
        base = Path(os.environ["TEST_TOOL_LOG"]).parent
        for tool in ("launchctl", "systemctl", "herdr"):
            self.assertEqual(shutil.which(tool), str(base / tool))
            subprocess.run([tool, "fixture"], check=True)
        self.assertEqual((base / "calls").read_text().splitlines(), ["fixture"] * 3)

    def test_home_and_worker_signals_are_per_run_fixtures(self):
        base = Path(os.environ["TEST_TOOL_LOG"]).parent
        for path in (Path.home(), worker_signals.directory()):
            self.assertTrue(path.is_relative_to(base), path)

    def test_inherited_path_overrides_do_not_reach_caller_files(self):
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory)
            env = dict(os.environ)
            env.pop("PYTHONNOUSERSITE", None)
            for name in PATH_OVERRIDES:
                env[name] = str(outer / name)
            files = {
                outer / "ORCH_HEAVY_SLOTS_DIR/outer.events": b"outer event\n",
                outer / "ORCH_USER_TODO_OUTPUT": b"outer output\n",
                outer / "ORCH_USER_TODO_STATE": b"{}\n",
                outer / "ORCH_CONFIG": b"not toml [\n",
                outer / "CODEX_HOME/state_999.sqlite": b"not a database\n",
            }
            for path, content in files.items():
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(content)
            git = ["git", "-C", str(outer / "repo")]
            subprocess.run(["git", "init", "-q", str(outer / "repo")], check=True)
            (outer / "repo/caller.txt").write_text("caller\n")
            index = outer / "GIT_INDEX_FILE"
            subprocess.run(
                [*git, "add", "caller.txt"],
                env=dict(os.environ, GIT_INDEX_FILE=str(index)),
                check=True,
            )
            files[index] = index.read_bytes()
            userbase = str(outer / "pyuser")
            code = "import site; print(site.getusersitepackages())"
            output = subprocess.check_output(
                [sys.executable, "-c", code],
                env=dict(os.environ, PYTHONUSERBASE=userbase),
                text=True,
            )
            site = Path(output.strip())
            site.mkdir(parents=True)
            marker = outer / "usercustomize.ran"
            (site / "usercustomize.py").write_text(
                f"open({str(marker)!r}, 'w').close()\n"
            )
            env["PYTHONUSERBASE"] = userbase
            result = subprocess.run(
                [
                    sys.executable,
                    "-s",
                    "-c",
                    "import sys, test_isolation, unittest; "
                    "run = unittest.main(module=None, exit=False); "
                    "test_isolation.assert_child_environment(); "
                    "sys.exit(not run.result.wasSuccessful())",
                    *AFFECTED_TESTS,
                ],
                cwd=Path(__file__).parent,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertFalse(marker.exists(), result.stderr)
            self.assertEqual(
                {path: path.read_bytes() if path.exists() else None for path in files},
                files,
                result.stderr,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_fixture_bootstrap_reads_no_bash_startup_file(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "startup.ran"
            startup = Path(directory) / "bash_env"
            startup.write_text(f"echo banner\n: >{shlex.quote(str(marker))}\n")
            # A near-empty environment: the banner lands on a key the fixture reads.
            env = {
                "AO_TEST_SANDBOX": os.environ["AO_TEST_SANDBOX"],
                "BASH_ENV": str(startup),
                "HOME": directory,
                "PATH": os.environ["PATH"],
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            result = subprocess.run(
                [sys.executable, "-c", "import test_support"],
                cwd=Path(__file__).parent,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertFalse(marker.exists(), result.stderr)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_fixture_bootstrap_ignores_exported_env_function(self):
        function = '() { printf "banner\\n"; }'
        # Bash versions use different names for exported functions.
        env = dict(os.environ, env=function, **{"BASH_FUNC_env%%": function})
        result = subprocess.run(
            [sys.executable, "-c", "import test_support"],
            cwd=Path(__file__).parent,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_python3_children_bypass_a_shim_that_needs_the_caller_home(self):
        with tempfile.TemporaryDirectory() as directory:
            shim = Path(directory) / "python3"
            shim.write_text(
                f'#!/bin/sh\n[ "$HOME" = {shlex.quote(directory)} ] || exit 1\n'
                f'exec {shlex.quote(sys.executable)} "$@"\n'
            )
            shim.chmod(0o755)
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import test_support, subprocess; "
                    "subprocess.run(['python3', '-c', 'pass'], check=True)",
                ],
                cwd=Path(__file__).parent,
                env=dict(
                    os.environ,
                    HOME=directory,
                    PATH=f"{directory}:{os.environ['PATH']}",
                ),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_python3_children_keep_the_virtual_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve() / "venv"
            venv.create(home)
            site = next(home.glob("lib/python*/site-packages"))
            (site / "venv_only_marker.py").write_text("")
            result = subprocess.run(
                [
                    str(home / "bin/python3"),
                    "-c",
                    "import test_support, subprocess; subprocess.run(['python3', '-c', "
                    "'import sys, venv_only_marker; print(sys.prefix)'], check=True)",
                ],
                cwd=Path(__file__).parent,
                env=dict(os.environ, PATH=f"{home / 'bin'}:{os.environ['PATH']}"),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), str(home))

    def test_inherited_alert_settings_are_cleared(self):
        self.assertEqual(
            [key for key in os.environ if key.startswith("ORCH_ALERT_")], []
        )

    def test_absolute_host_tool_is_blocked_before_spawn(self):
        for tool in ("launchctl", "systemctl", "herdr"):
            self.assert_spawn_blocked(
                ["/usr/bin/" + tool, "fixture"], "Host tool blocked"
            )

    def test_path_reset_is_blocked_before_spawn(self):
        for env in ({"PATH": "/usr/bin:/bin"}, {}):
            self.assert_spawn_blocked(
                ["launchctl", "fixture"], "Host tool blocked", env=env
            )

    def test_environment_wrappers_are_blocked_before_spawn(self):
        for executable in ("env", "/usr/bin/env"):
            for options in (["-i"], ["-u", "PATH"], ["PATH=/usr/bin:/bin"]):
                self.assert_spawn_blocked(
                    [executable, *options, "launchctl", "fixture"],
                    "Command wrapper blocked",
                )

    def test_shell_wrappers_are_blocked_before_spawn(self):
        self.assert_spawn_blocked(
            "launchctl fixture", "explicit subprocess argv", shell=True
        )
        for executable in ("sh", "/bin/bash"):
            self.assert_spawn_blocked(
                [executable, "-c", "launchctl fixture"], "Command wrapper blocked"
            )

    def test_allowed_command_forwards_arguments(self):
        spawn = Mock()
        base = Path(os.environ["TEST_TOOL_LOG"]).parent
        guarded = guard_popen(spawn, base)
        argv = [str(base / "herdr"), "fixture"]
        self.assertIs(guarded(argv, cwd="/tmp"), spawn.return_value)
        spawn.assert_called_once_with(argv, cwd="/tmp")

    def test_discovery_requires_isolated_test_cases(self):
        suite = unittest.defaultTestLoader.discover(".", pattern="test_*.py")
        pending = [suite]
        while pending:
            item = pending.pop()
            if isinstance(item, unittest.TestCase):
                self.assertIsInstance(item, IsolatedTestCase)
            else:
                pending.extend(item)
