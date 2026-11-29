import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from test_support import IsolatedTestCase

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))

import doctor_advisor as advisor  # noqa: E402
import doctor_tab as tab  # noqa: E402
import orch_doctor as doctor  # noqa: E402


class DoctorTest(IsolatedTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.path = self.home / "orchestration.toml"
        self.path.write_text('[models]\ncodex_worker = "gpt-1-small"\n')
        self.env = {
            "HOME": temp.name,
            "ORCH_CONFIG": str(self.path),
            "PATH": os.environ["PATH"],
        }
        self.ctx = doctor.Context(self.env)

    def test_missing_enabled_models(self):
        self.ctx.values.update(ORCH_CODEX_WORKER_MODEL="", ORCH_CODEX_SMART_MODEL="")
        self.assertIn("models.codex_worker", doctor.configuration(self.ctx).message)

    def test_watcher_check_leaves_notifier_lock_available(self):
        from watch_timing import WATCH_TIMING

        base = self.ctx.state / "prod-context"
        base.mkdir(parents=True)
        for name in WATCH_TIMING:
            (base / f"{name}.heartbeat").touch()
        (base / "coordinator-deliver.lock").touch()
        with patch("fcntl.flock", side_effect=AssertionError("diagnostic took a lock")):
            self.assertTrue(doctor.watchers(self.ctx).ok)
            os.utime(base / "host.heartbeat", (1, 1))
            self.assertIn("host", doctor.watchers(self.ctx).message)

    def test_install_block_is_not_up_to_date(self):
        with patch.object(
            doctor.update_check,
            "check",
            return_value=(["Cannot reach upstream"], False),
        ):
            self.assertFalse(doctor.install(self.ctx).ok)

    def test_herdr_uses_configured_socket(self):
        self.ctx.values["ORCH_HERDR_SOCKET"] = "/fixture.sock"
        self.ctx.run = Mock(return_value="one\ntwo")
        self.assertIn("2 agents", doctor.herdr(self.ctx).message)
        self.assertEqual(
            self.ctx.run.call_args.kwargs["env"]["HERDR_SOCKET_PATH"], "/fixture.sock"
        )

    def test_herdr_session_overrides_config(self):
        live = {
            "HERDR_BIN_PATH": "/session/herdr",
            "HERDR_SOCKET_PATH": "/session/socket",
        }
        self.ctx.env.update(live)
        self.ctx.values.update(
            ORCH_HERDR_BIN="/old/herdr", ORCH_HERDR_SOCKET="/old/socket"
        )
        self.ctx.run = Mock(return_value="")
        doctor.herdr(self.ctx)
        effective = {**self.ctx.env, **self.ctx.run.call_args.kwargs["env"]}
        self.assertEqual({key: effective[key] for key in live}, live)

    def test_startup_failure_keeps_json_shape(self):
        executable = self.home / "orch-doctor"
        executable.write_bytes((ROOT / "orch-doctor").read_bytes())
        proc = subprocess.run(
            [sys.executable, "-I", str(executable), "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)
        data = json.loads(proc.stdout)
        self.assertEqual(data["checks"], {})
        self.assertEqual(data["exit_code"], 2)
        self.assertTrue(data["error"])

    def test_date_suffix_is_not_a_model_generation(self):
        provider = doctor.settings.PROVIDERS[0]
        self.ctx.values.update(
            ORCH_ARCHITECT_MODEL="claude-opus-4-1",
            ORCH_COORDINATOR_MODEL="claude-opus-4-20250514",
        )
        catalog = ["claude-opus-4-20250514", "claude-opus-4-1"]
        with patch.object(advisor, "catalog", return_value=(catalog, {})):
            result = advisor.model_advice(self.ctx, provider)
        self.assertEqual(
            [(c["key"], c["model"]) for c in result.changes],
            [("models.coordinator", "claude-opus-4-1")],
        )

    def test_inherited_tier_remains_unset(self):
        for provider in doctor.settings.PROVIDERS:
            if provider.need != "one":
                continue
            with self.subTest(provider=provider.name):
                key = doctor.settings.BY_ENV[provider.models[0]]
                self.path.write_text(f'[models]\n{key.name} = "model-1"\n')
                with patch.object(advisor, "catalog", return_value=(["model-2"], {})):
                    res = advisor.model_advice(doctor.Context(self.env), provider)
                self.assertEqual([c["key"] for c in res.changes], [key.key])
                self.assertNotIn(
                    doctor.settings.BY_ENV[provider.models[1]].key, res.message
                )

    def test_different_codex_client_requires_catalog_refresh(self):
        base = self.home / ".codex"
        base.mkdir()
        (base / "models_cache.json").write_text(
            json.dumps(
                {
                    "client_version": "1.0.0",
                    "models": [{"slug": "gpt-2-small", "visibility": "list"}],
                }
            )
        )
        self.ctx.run = Mock(return_value="codex-cli 2.0.0")
        provider = next(p for p in doctor.settings.PROVIDERS if p.name == "codex")
        res = advisor.model_advice(self.ctx, provider)
        self.assertFalse(res.ok)
        self.assertIn("refresh", res.message.lower())
        self.assertFalse(res.changes)

    def test_reopen_after_finished_update_checks_immediately(self):
        panel = tab.DoctorTab(self.env)
        self.addCleanup(panel.close)
        panel.process = Mock()
        panel.process.poll.return_value = 0
        with patch.object(doctor, "inspect", return_value=({}, 0)) as inspect:
            panel.open()
            self.assertIsNotNone(panel.job)
            panel.job.result(timeout=2)
            inspect.assert_called_once()

    def test_gemini_rules_only_when_enabled(self):
        self.assertTrue(doctor.agy_rules(self.ctx).ok)
        self.ctx.values["ORCH_PROVIDERS"] = "claude,gemini"
        self.assertFalse(doctor.agy_rules(self.ctx).ok)

    def codex_install(self):
        self.ctx.values["ORCH_PROVIDERS"] = "claude,codex"
        self.ctx.clone = self.home / "clone"
        skill = self.ctx.clone / "skills/demo"
        skill.mkdir(parents=True)
        agents = self.home / ".agents/skills"
        agents.mkdir(parents=True)
        (agents / "demo").symlink_to(skill)
        codex = self.home / "codex-home"
        codex.mkdir()
        (codex / "AGENTS.md").write_text("\n".join(doctor.CODEX_MARKERS) + "\n")
        self.ctx.env["CODEX_HOME"] = str(codex)
        return codex, agents / "demo"

    def test_codex_rules_only_when_enabled(self):
        self.ctx.values["ORCH_PROVIDERS"] = "claude"
        self.assertTrue(doctor.codex_setup(self.ctx).ok)
        self.ctx.values["ORCH_PROVIDERS"] = "claude,codex"
        self.assertFalse(doctor.codex_setup(self.ctx).ok)

    def test_codex_installed(self):
        self.codex_install()
        self.assertTrue(doctor.codex_setup(self.ctx).ok)
        self.assertIn("Codex rules", [name for name, _, _ in doctor.CHECKS])

    def test_codex_rules_block_missing(self):
        codex, _ = self.codex_install()
        (codex / "AGENTS.md").write_text("my own text\n")
        self.assertIn("marker", doctor.codex_setup(self.ctx).message)
        (codex / "AGENTS.md").write_text(doctor.CODEX_MARKERS[0] + "\n")
        self.assertIn("marker", doctor.codex_setup(self.ctx).message)

    def test_codex_markers_the_installer_refuses(self):
        codex, _ = self.codex_install()
        start, end = (marker + "\n" for marker in doctor.CODEX_MARKERS)
        edited = start.replace(" -->", " x -->")
        cases = (end, end + start, start + start + end, start + end + end, edited + end)
        for text in cases:
            with self.subTest(text=text):
                (codex / "AGENTS.md").write_text(text)
                self.assertFalse(doctor.codex_setup(self.ctx).ok)

    def test_codex_lines_end_at_lf_only(self):
        codex, _ = self.codex_install()
        agents = codex / "AGENTS.md"
        for separator, ok in (("\r\n", True), ("\r", False), ("\u2028", False)):
            with self.subTest(separator=separator):
                text = separator.join(("own", *doctor.CODEX_MARKERS, ""))
                agents.write_bytes(text.encode())
                self.assertEqual(doctor.codex_setup(self.ctx).ok, ok)

    def test_codex_agents_linked_to_claude_md(self):
        codex, link = self.codex_install()
        claude = self.home / ".claude/CLAUDE.md"
        claude.parent.mkdir(exist_ok=True)
        claude.write_text("my rules\n")
        (codex / "AGENTS.md").unlink()
        (codex / "AGENTS.md").symlink_to(claude)
        self.assertTrue(doctor.codex_setup(self.ctx).ok)
        link.unlink()
        self.assertIn("demo", doctor.codex_setup(self.ctx).message)

    def test_codex_markers_match_the_installer(self):
        installer = (Path(doctor.ROOT) / "install.sh").read_text()
        for marker in doctor.CODEX_MARKERS:
            self.assertIn(f"='{marker}'", installer)

    def test_codex_default_home(self):
        codex, _ = self.codex_install()
        codex.rename(self.home / ".codex")
        self.ctx.env.pop("CODEX_HOME")
        self.assertTrue(doctor.codex_setup(self.ctx).ok)

    def test_codex_unreadable_settings(self):
        self.ctx.values = {}
        result = doctor.codex_setup(self.ctx)
        self.assertFalse(result.ok)
        self.assertIn("Fix settings", result.message)

    def test_codex_override_hides_rules(self):
        codex, _ = self.codex_install()
        (codex / "AGENTS.override.md").write_text("\n")
        self.assertTrue(doctor.codex_setup(self.ctx).ok)
        (codex / "AGENTS.override.md").write_text("mine\n")
        self.assertIn("override", doctor.codex_setup(self.ctx).message)

    def test_codex_skill_not_ours(self):
        _, link = self.codex_install()
        link.unlink()
        link.mkdir()
        self.assertIn("demo", doctor.codex_setup(self.ctx).message)

    def test_prunable_git_records(self):
        self.ctx.run = Mock(
            return_value="worktree /gone\0HEAD abc\0prunable gitdir missing\0\0"
        )
        self.assertIn("1 prunable", doctor.worktrees(self.ctx).message)

    def test_ai_hides_worktree_paths_with_spaces(self):
        self.ctx.clone = self.home / "Private Workspace" / "private-repo"
        self.ctx.run = Mock(return_value="worktree /gone\0prunable gitdir missing\0")
        result = doctor.worktrees(self.ctx)
        self.ctx.run = Mock(return_value="one suggestion")
        doctor.ask_ai(self.ctx, {"Worktrees": result})
        checks = json.loads(self.ctx.run.call_args.kwargs["input_text"])["checks"]
        self.assertEqual(
            checks[0]["message"],
            "Inspect git worktree prune --dry-run in <redacted> (1 prunable).",
        )

    def test_slot_note_does_not_count_as_state(self):
        self.ctx.run = Mock(
            return_value="a pid=2 age=3s note=stale live\nb pid=5 age=2s note=x stale"
        )
        self.assertIn("1 stale", doctor.slots(self.ctx).message)

    def test_invalid_binding(self):
        folder = self.ctx.state / "bindings"
        folder.mkdir(parents=True)
        (folder / "coordinator.json").write_text("{}")
        self.assertFalse(doctor.bindings(self.ctx).ok)

    def test_failed_check_continues_and_exit_codes(self):
        ok = Mock(return_value=doctor.Result(True, "fine"))
        for error, code in [(OSError(), 1), (AssertionError(), 2)]:
            checks = [
                ("first", Mock(side_effect=error), "inspect"),
                ("second", ok, "inspect"),
            ]
            with (
                patch.object(doctor, "CHECKS", checks),
                patch.object(advisor, "advisor_checks", return_value=[]),
            ):
                results, actual = doctor.inspect(self.ctx)
                self.assertEqual(list(results), ["first", "second"])
                self.assertEqual(actual, code)
        self.assertEqual(ok.call_count, 2)

    def test_cli_json_exit_status(self):
        result = {"Settings": doctor.Result(True, "configured")}
        with (
            patch.object(doctor, "inspect", return_value=(result, 0)),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(doctor.main(["--json"]), 0)
        self.assertTrue(json.loads(out.getvalue())["checks"]["Settings"]["ok"])

    def test_ai_payload_excludes_secrets_and_uses_worker_tier(self):
        secrets = [
            "sk-ant-private-test-abcdef1234",
            "ghp_fake1234567890",
            "secret.sock",
            "super-private-binding",
        ]
        self.ctx.values.update(
            ORCH_PR_AUTHOR=secrets[0],
            ORCH_HERDR_SOCKET=secrets[2],
            ORCH_CODEX_SMART_MODEL=secrets[3],
            ORCH_CLAUDE_TIERS="sonnet,opus",
        )
        self.ctx.run = Mock(return_value="one suggestion")
        self.assertTrue(
            doctor.ask_ai(
                self.ctx,
                {
                    "Install": doctor.Result(
                        False, f"Fetch failed with {secrets[1]} in {self.home}/clone."
                    ),
                    f"Check {secrets[3]}": doctor.Result(
                        False, "Update available.", command=["update", secrets[2]]
                    ),
                },
            ).ok
        )
        call = self.ctx.run.call_args
        payload = call.kwargs["input_text"]
        for secret in secrets:
            self.assertNotIn(secret, payload)
        checks = json.loads(payload)["checks"]
        self.assertNotIn(str(self.home), payload)
        self.assertEqual(
            checks[0]["message"], "Fetch failed with <redacted> in <redacted>"
        )
        self.assertEqual(checks[1]["name"], "Check <redacted>")
        self.assertEqual(checks[1]["hint"], "update '<redacted>'")
        self.assertEqual(call.args[call.args.index("--model") + 1], "sonnet")
        self.assertEqual(call.args[call.args.index("--tools") + 1], "")

    def test_ai_payload_includes_diagnostics_and_fix_hints(self):
        self.ctx.run = Mock(return_value="one suggestion")
        results = {
            "Bindings": doctor.Result(False, "4 stale or invalid bindings."),
            "codex models": doctor.Result(False, "Cache belongs to another client."),
            "codex version": doctor.Result(
                False, "1.0.0 → 2.0.0.", command=["/opt/bin/brew", "upgrade", "codex"]
            ),
            "Settings": doctor.Result(True, "Settings resolve."),
        }
        self.ctx.values["ORCH_PROVIDERS"] = "claude,codex"
        doctor.ask_ai(self.ctx, results)
        call = self.ctx.run.call_args
        self.assertEqual(
            json.loads(call.kwargs["input_text"])["checks"],
            [
                {
                    "name": "Bindings",
                    "ok": False,
                    "message": "4 stale or invalid bindings.",
                    "hint": "Inspect the bindings directory and rebind stale sessions.",
                },
                {
                    "name": "codex models",
                    "ok": False,
                    "message": "Cache belongs to another client.",
                    "hint": "Refresh the codex CLI model list.",
                },
                {
                    "name": "codex version",
                    "ok": False,
                    "message": "1.0.0 → 2.0.0.",
                    "hint": "brew upgrade codex",
                },
                {
                    "name": "Settings",
                    "ok": True,
                    "message": "Settings resolve.",
                    "hint": "",
                },
            ],
        )
        self.assertIn("unknown", call.args[call.args.index("--system-prompt") + 1])

    def test_ai_keeps_checks_whose_names_redact_to_the_same_value(self):
        self.ctx.values.update(ORCH_PR_AUTHOR="Settings", ORCH_HERDR_SOCKET="Herdr")
        results = {
            "Settings": doctor.Result(False, "First problem."),
            "Herdr": doctor.Result(False, "Second problem."),
        }
        self.ctx.run = Mock(return_value="one suggestion")
        doctor.ask_ai(self.ctx, results)
        checks = json.loads(self.ctx.run.call_args.kwargs["input_text"])["checks"]
        self.assertEqual(len(checks), 2)

    def test_ai_preserves_herdr_check_name_when_herdr_is_configured(self):
        self.ctx.values["ORCH_ENV"] = "herdr"
        self.ctx.run = Mock(return_value="one suggestion")
        doctor.ask_ai(
            self.ctx, {"herdr version": doctor.Result(False, "Update available.")}
        )
        checks = json.loads(self.ctx.run.call_args.kwargs["input_text"])["checks"]
        self.assertEqual(checks[0]["name"], "herdr version")

    def test_ai_hides_installed_clone_branch(self):
        branch = "fix/internal-project"
        self.ctx.run = Mock(return_value="one suggestion")
        with (
            patch.object(doctor.update_check, "git", return_value=branch),
            self.assertRaises(doctor.update_check.Blocked) as error,
        ):
            doctor.update_check.require_clean_main(self.ctx.clone)
        result = doctor.Result(False, str(error.exception))
        doctor.ask_ai(self.ctx, {"Install": result})
        checks = json.loads(self.ctx.run.call_args.kwargs["input_text"])["checks"]
        self.assertEqual(
            checks[0]["message"],
            "This copy is on branch <redacted>, not main, so it cannot be updated here.",
        )

    def test_ai_uses_fallback_for_custom_update_executable(self):
        self.ctx.run = Mock(return_value="one suggestion")
        result = doctor.Result(
            False,
            "Update available.",
            command=["/opt/bin/herdr-preview", "update", "--handoff"],
        )
        doctor.ask_ai(self.ctx, {"herdr version": result})
        checks = json.loads(self.ctx.run.call_args.kwargs["input_text"])["checks"]
        self.assertEqual(
            checks[0]["hint"],
            "Verify the herdr installation, updater and release source.",
        )

    def test_ai_hides_quoted_update_command_path(self):
        self.ctx.run = Mock(return_value="one suggestion")
        doctor.ask_ai(
            self.ctx,
            {
                "herdr version": doctor.Result(
                    False,
                    "Update available.",
                    command=["/tmp/Build's Folder/herdr", "update"],
                )
            },
        )
        payload = self.ctx.run.call_args.kwargs["input_text"]
        self.assertNotIn("Folder/herdr", payload)
        self.assertEqual(json.loads(payload)["checks"][0]["hint"], "herdr update")

    def test_ai_keeps_scoped_npm_package_tag(self):
        self.ctx.run = Mock(return_value="one suggestion")
        doctor.ask_ai(
            self.ctx,
            {
                "codex version": doctor.Result(
                    False,
                    "Update available.",
                    command=["/opt/bin/npm", "install", "-g", "@openai/codex@latest"],
                )
            },
        )
        payload = self.ctx.run.call_args.kwargs["input_text"]
        self.assertIn("npm install -g @openai/codex@latest", payload)

    def test_disabled_ai_starts_nothing(self):
        self.ctx.values["ORCH_DOCTOR_AI"] = "0"
        self.ctx.run = Mock()
        self.assertFalse(doctor.ask_ai(self.ctx, {}).ok)
        self.ctx.run.assert_not_called()

    def test_ai_timeout_from_settings(self):
        self.ctx.values["ORCH_DOCTOR_TIMEOUT_S"] = "7"
        self.ctx.run = Mock(return_value="suggestion")
        doctor.ask_ai(self.ctx, {})
        self.assertEqual(self.ctx.run.call_args.kwargs["timeout"], 7)

    def test_codex_vendor_successor_skips_hidden_model(self):
        provider = next(p for p in doctor.settings.PROVIDERS if p.name == "codex")
        base = self.home / ".codex"
        base.mkdir()
        (base / "models_cache.json").write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "slug": "gpt-1-small",
                            "visibility": "list",
                            "upgrade": {"model": "gpt-2-small"},
                        },
                        {"slug": "gpt-2-small", "visibility": "list"},
                        {"slug": "gpt-9-small", "visibility": "hide"},
                    ]
                }
            )
        )
        self.ctx.values["ORCH_CODEX_SMART_MODEL"] = "gpt-missing-other-tier"
        result = advisor.model_advice(self.ctx, provider)
        self.assertEqual([c["key"] for c in result.changes], ["models.codex_worker"])
        self.assertIn("CLI names this successor", result.message)
        self.assertEqual({c["model"] for c in result.changes}, {"gpt-2-small"})

    def test_claude_same_tier_generation(self):
        cfg = self.home / ".claude/cache/model-catalog"
        cfg.mkdir(parents=True)
        (cfg / "example-cc.json").write_text(
            json.dumps(
                {
                    "catalog": {
                        "config": {
                            "models": [
                                {"id": "claude-opus-5-2"},
                                {"id": "claude-haiku-6"},
                            ]
                        }
                    }
                }
            )
        )
        self.ctx.values["ORCH_ARCHITECT_MODEL"] = "claude-opus-5"
        res = advisor.model_advice(self.ctx, doctor.settings.PROVIDERS[0])
        self.assertIn("models.architect → claude-opus-5-2 (newer", res.message)

    def test_agy_catalog_skips_progress_text(self):
        self.ctx.run = Mock(
            return_value="Fetching available models...\ngemini-4-low\tGemini 4 (Low)"
        )
        self.assertEqual(advisor.catalog(self.ctx, "gemini")[0], ["gemini-4-low"])

    def test_absent_agy_follows_enabled_provider(self):
        with patch.object(advisor, "program", return_value=None):
            self.ctx.values["ORCH_PROVIDERS"] = "claude"
            self.assertTrue(advisor.tool_version(self.ctx, "agy").ok)
            self.ctx.values["ORCH_PROVIDERS"] = "claude,gemini"
            self.assertFalse(advisor.tool_version(self.ctx, "agy").ok)

    def test_unknown_install_has_no_update_command(self):
        self.ctx.run = Mock(return_value="1.0.0")
        with self.assertRaisesRegex(ValueError, "unrecognized installer"):
            advisor.distribution(self.ctx, "agy", self.home / "unmanaged" / "agy")

    def test_numeric_tool_update(self):
        self.ctx.run = Mock(return_value="tool 1.9.0")
        command = ["brew", "upgrade", "--cask", "codex"]
        with (
            patch.object(advisor, "program", return_value=Path("/fixture/codex")),
            patch.object(advisor, "distribution", return_value=("1.10.0", command)),
        ):
            result = advisor.tool_version(self.ctx, "codex")
            self.assertEqual(result.command, command)
            self.assertFalse(result.ok)

    def test_herdr_update_hands_off(self):
        self.ctx.run = Mock(return_value="stable")
        with patch.object(advisor, "release", return_value="2.0.0"):
            self.assertEqual(
                advisor.distribution(self.ctx, "herdr", self.home / "herdr")[1][-2:],
                ["update", "--handoff"],
            )

    def test_update_requires_preview_and_confirm(self):
        panel = tab.DoctorTab(self.env)
        self.addCleanup(panel.close)
        panel.results = {
            "Herdr": doctor.Result(True, "2 agents registered"),
            "herdr version": doctor.Result(
                False, "update", command=["herdr", "update", "--handoff"]
            ),
        }
        with patch.object(tab, "start_batch") as launch:
            panel.key("u", None)
            self.assertIn("2 agents registered", "\n".join(panel.lines()))
            launch.assert_not_called()
            panel.key("\r", None)
            launch.assert_called_once_with(
                panel.folder, [["herdr", "update", "--handoff"]]
            )

    def test_model_requires_confirmation(self):
        panel = tab.DoctorTab(self.env)
        self.addCleanup(panel.close)
        panel.results = {
            "codex models": doctor.Result(
                False,
                "newer",
                changes=[
                    dict(
                        key="models.codex_worker",
                        current="gpt-1-small",
                        model="gpt-2-small",
                    )
                ],
            )
        }
        app = Mock()
        panel.key("m", app)
        app.save.assert_not_called()
        panel.key("\r", app)
        self.assertEqual(app.save.call_args.args[1], "gpt-2-small")

    def test_batch_outlives_popup_and_runs_after_failure(self):
        panel = tab.DoctorTab(self.env)
        commands = [
            [sys.executable, "-c", "import time,sys; time.sleep(0.1); sys.exit(3)"],
            [sys.executable, "-c", "print('second finished')"],
        ]
        panel.process = tab.start_batch(panel.folder, commands)
        panel.close()
        self.assertEqual(panel.process.wait(timeout=10), 1)
        log = (panel.folder / "updates.log").read_text()
        self.assertIn("[exit 3]", log)
        self.assertIn("second finished\n[exit 0]", log)

    def test_owned_command_timeout_reaps_child(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.ctx.run(
                sys.executable, "-c", "import time; time.sleep(15)", timeout=0.02
            )
        self.assertFalse(self.ctx.runs.processes)
