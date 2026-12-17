import fcntl
import os
import socket
import subprocess
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from unittest.mock import patch

from test_support import IsolatedTestCase

import agent_order
import sidebar
import sidebar_layout
import sidebar_rows
import sidebar_states
import sidebar_tabbar
from test_agent_order import snapshot


class SidebarTest(IsolatedTestCase):
    def setUp(self):
        self.options = sidebar_rows.settings({})

    def test_lifecycle_and_idle_tiers(self):
        activity = sidebar_states.Activity(0)

        def observe(status, now, focused=False):
            return activity.update(
                dict(agent_status=status, focused=focused), now, self.options
            )

        self.assertEqual(observe("working", 1), "working")
        self.assertEqual(observe("idle", 2), "working")
        self.assertEqual(observe("idle", 4), "done")
        self.assertEqual(observe("idle", 42), "done")
        self.assertEqual(observe("idle", 45, True), "fresh")
        self.assertEqual(observe("idle", 2000), "idle")
        self.assertEqual(observe("idle", 40000), "stale")
        self.assertEqual(observe("blocked", 40001), "blocked")
        self.assertEqual(observe("idle", 40002), "blocked")
        self.assertEqual(observe("working", 40003), "working")

    def test_layout_keeps_user_keys_and_manual_theme(self):
        user = '[ui]\nsidebar_width = 40\n[theme]\nname = "custom"\n[[keys.command]]\nkey = "prefix+a"\ncommand = "self"\n'
        first = sidebar_layout.render(user, "System")
        self.assertEqual(sidebar_layout.render(first, "System"), first)
        self.assertEqual(sidebar_layout.strip_blocks(first), user)
        self.assertEqual(tomllib.loads(first)["theme"], {"name": "custom"})
        self.assertEqual(
            tomllib.loads(sidebar_layout.render("", "System"))["theme"]["auto_switch"],
            True,
        )

    def test_completion_between_frames_and_seen_tick(self):
        state = sidebar_states.Activity(0)
        agent = dict(agent_status="idle", completion_seq=2)
        self.assertEqual(state.update(agent, 1, self.options), "done")
        self.assertEqual(
            state.update(dict(agent, focused=True), 2, self.options), "fresh"
        )
        self.assertEqual(state.update(agent, 3, self.options), "fresh")

    def test_layout_refresh_replaces_only_managed_settings(self):
        text = sidebar_layout.render("", "System")
        self.assertEqual(sidebar_layout.render(text, "System"), text)
        dark = tomllib.loads(sidebar_layout.render(text, "Dark", "Slate"))
        self.assertEqual(dark["theme"]["name"], "gruvbox")
        self.assertNotIn("light", dark["theme"]["custom"])

    def test_tabbar_segments(self):
        panes = [dict(focused=True, cwd="/example/shop", tokens={"tabbar": "To-do 3"})]
        self.assertEqual(sidebar_tabbar.compose(panes, self.options), "shop · To-do 3")
        self.options["extras"] = False
        self.assertEqual(sidebar_tabbar.compose(panes, self.options), "shop")

    def test_full_path_abbreviates_only_the_home_directory_and_its_children(self):
        self.options.update(path="Full", branch=False)
        with patch.dict(os.environ, HOME="/home/demo"):
            for cwd, expected in (
                ("/home/demo", "~"),
                ("/home/demo/shop", "~/shop"),
                ("/home/demo-other", "/home/demo-other"),
                ("/mnt/home/demo", "/mnt/home/demo"),
            ):
                panes = [dict(focused=True, cwd=cwd)]
                self.assertEqual(sidebar_tabbar.compose(panes, self.options), expected)

    def test_session_title_precedes_short_agent_name(self):
        groups = agent_order.Groups(snapshot(dict(a=None), a="architect"), {})
        agent = dict(workspace_id="a", name="demo-123", tokens={"role": "architect"})
        for terminal, tab, pane, expected in (
            ("Architect::Demo::App", "1", None, "Architect::Demo::App"),
            ("shell", "Architect::Ops", None, "Architect::Ops"),
            (None, "1", "PR::Reviewer", "PR::Reviewer"),
            ("Coordinator", "1", None, "Coordinator"),
        ):
            agent["terminal_title_stripped"] = terminal
            row = sidebar_rows.tokens(
                agent, groups, tab, "done", 0, self.options, pane=pane
            )
            self.assertEqual(row["side_lead_done"], "✓ " + expected)

    def test_antigravity_and_gemini_have_distinct_marks(self):
        self.assertEqual(sidebar_rows.icon({"agent": "agy"}, "Font"), "\U00102012")
        self.assertEqual(sidebar_rows.icon({"agent": "gemini"}, "Font"), "\U0010200e")

    def test_default_icons_require_the_vendor_face_and_probe_once(self):
        self.enterContext(patch.object(sidebar_rows, "_icon_cache", None))
        cases = [
            (subprocess.CompletedProcess([], 0, b"Herdr Sidebar Icons"), "Font"),
            (subprocess.CompletedProcess([], 0, b"STIX Two Math"), "Text"),
            (subprocess.TimeoutExpired("fc-match", 1), "Text"),
            (FileNotFoundError(), "Text"),
        ]
        for result, expected in cases:
            sidebar_rows._icon_cache = None
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(subprocess, "run", side_effect=[result]) as probe,
            ):
                self.assertEqual(
                    sidebar_rows.settings({"icons": "Font"})["icons"], "Font"
                )
                probe.assert_not_called()
                for _ in range(3):
                    self.assertEqual(sidebar_rows.settings({})["icons"], expected)
                self.assertEqual(probe.call_count, 1)
                self.assertEqual(probe.call_args.kwargs["timeout"], 1)

    def test_font_timeout_retries_after_a_minute_then_caches_the_answer(self):
        with (
            patch.object(sidebar_rows, "_icon_cache", None),
            patch.object(time, "monotonic", return_value=10) as clock,
            patch.object(
                sidebar_rows,
                "probe_icons",
                side_effect=[subprocess.TimeoutExpired("font", 1), "Font"],
            ) as probe,
        ):
            for now, expected in [
                (10, "Text"),
                (69, "Text"),
                (70, "Font"),
                (700, "Font"),
            ]:
                clock.return_value = now
                self.assertEqual(sidebar_rows.default_icons(), expected)
            self.assertEqual(probe.call_count, 2)

    def test_mac_vendor_icons_without_fontconfig(self):
        self.enterContext(patch.object(sidebar_rows, "_icon_cache", None))
        face = b"Herdr Sidebar Icons"
        for terminal in ("Apple_Terminal", "iTerm.app", "ghostty"):
            sidebar_rows._icon_cache = None
            ghostty = terminal == "ghostty"
            count = len(sidebar_rows.GLYPHS) if ghostty else 1
            result = subprocess.CompletedProcess([], 0, face * count)
            with (
                patch.dict(
                    os.environ,
                    {"TERM_PROGRAM": terminal, "PATH": "/usr/bin:/bin"},
                    clear=True,
                ),
                patch.object(sidebar_rows.sys, "platform", "darwin"),
                patch.object(subprocess, "run", return_value=result) as probe,
            ):
                self.assertEqual(sidebar_rows.settings({})["icons"], "Font")
                command = probe.call_args.args[0]
                self.assertTrue(
                    command[0].endswith("ghostty" if ghostty else "osascript")
                )
                self.assertIn(sidebar_rows.GLYPHS["claude"], command[-1])

    def test_plain_agent_without_a_title_uses_the_vendor_instead_of_ids(self):
        groups = agent_order.Groups(snapshot({"w1": None}), {})
        agent = dict(agent="codex", workspace_id="w1", pane_id="w1:p1", name="w1:p1")
        options = sidebar_rows.settings({"icons": "Text"})
        row = sidebar_rows.tokens(agent, groups, "1", "working", 0, options)
        self.assertEqual(row["side_icon"], "Codex")
        self.assertEqual(row["side_working"], "⠋ Codex")

    def test_worker_shares_band_and_has_its_own_mark(self):
        data = snapshot(dict(a=None, b="a"), a="architect")
        groups = agent_order.Groups(data, {})
        agent = dict(
            workspace_id="b",
            agent="claude",
            name="Worker::Index",
            terminal_title_stripped="Architect::Demo",
        )
        row = sidebar_rows.tokens(agent, groups, None, "done", 0, self.options)
        self.assertEqual(row["side_done"], "✓ Index")
        self.assertEqual(row["side_band"], "▎")
        self.assertTrue(row["side_icon"])
        self.assertEqual(sidebar.patch(dict(tokens={**row, "role": "worker"}), row), {})

    def test_group_aligns_titles_and_fades_the_entire_idle_worker(self):
        data = snapshot(dict(a=None, b="a"), a="architect")
        groups = agent_order.Groups(data, {"colors": {"a": "Pink"}})
        groups.worktrees["b"] = "repo"
        lead = dict(workspace_id="a", name="Architect::Demo", agent="claude")
        worker = dict(
            workspace_id="b",
            name="short",
            agent="codex",
            terminal_title_stripped="perf(db): covering index",
        )

        def render(agent, status):
            return sidebar_rows.tokens(agent, groups, "1", status, 0, self.options)

        head = render(lead, "done")
        done = render(worker, "done")
        self.assertEqual(head["side_band"].replace("█", "▎"), done["side_band"])
        self.assertEqual(done["side_done"], "✓ perf(db): covering index")
        for status in ("fresh", "idle", "stale"):
            faded = render(worker, status)
            self.assertEqual(faded["side_" + status], "perf(db): covering index")
            self.assertEqual(faded[f"side_{status}_icon"], done["side_icon"])
            self.assertIsNone(sidebar.patch({"tokens": done}, faded)["side_icon"])
            self.assertIsNone(
                sidebar.patch({"tokens": faded}, done)[f"side_{status}_icon"]
            )

    def test_worker_title_falls_back_to_named_tab_and_pane(self):
        worker = dict(name="short")
        self.assertEqual(
            sidebar_rows.worker_title(worker, "Review changes", "pane"),
            "Review changes",
        )
        self.assertEqual(
            sidebar_rows.worker_title(worker, "1", "Review changes"), "Review changes"
        )

    def test_large_frame_resumes_after_budget(self):
        renderer = sidebar.Renderer()
        rows = [("pane", dict(pane_id=i), {"side_idle": "·"}) for i in range(300)]
        with patch.object(agent_order, "call") as rpc:
            renderer.paint(rows)
            self.assertEqual(rpc.call_count, sidebar.WRITE_BUDGET)
            rpc.reset_mock()
            renderer.paint(rows)
            self.assertEqual(
                rpc.call_args_list[0].kwargs["pane_id"], sidebar.WRITE_BUDGET
            )


class RendererTest(IsolatedTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(self.root),
                    "XDG_CONFIG_HOME": str(self.root),
                    "HERDR_SOCKET_PATH": str(self.root / "herdr.sock"),
                },
            )
        )
        self.path = agent_order.order_path()
        self.path.parent.mkdir()
        self.path.write_text("{}")
        self.lease = self.path.with_suffix(".renderer")

    def test_refused_connection_recovers_and_resets_the_socket_deadline(self):
        self.lease.write_text("current")
        frames = [
            ConnectionRefusedError(),
            1,
            FileNotFoundError(),
            1,
            RuntimeError("plugin_disabled"),
        ]
        with (
            patch.object(sidebar.Renderer, "tick", side_effect=frames) as tick,
            patch.object(time, "monotonic", side_effect=[0, 1, 40, 41, 42]),
            patch.object(time, "sleep") as sleep,
            patch.object(sidebar.sys, "stdout") as stdout,
            patch.object(os, "write") as ready,
        ):
            sidebar.run("current")
        self.assertEqual(tick.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
        ready.assert_called_once_with(stdout.fileno(), b"1")

    def test_missing_socket_eventually_releases_renderer(self):
        self.lease.write_text("current")
        with (
            patch.object(sidebar.Renderer, "tick", side_effect=FileNotFoundError()),
            patch.object(
                time, "monotonic", side_effect=[0, sidebar.SOCKET_GRACE_SECONDS]
            ),
            patch.object(time, "sleep") as sleep,
        ):
            sidebar.run("current")
        sleep.assert_called_once_with(sidebar.REFRESH_SECONDS)

    def test_missing_order_is_empty_until_the_next_order_pass(self):
        renderer = sidebar.Renderer()
        data = dict(snapshot({"a": None}, a="architect"), agents=[], tabs=[])
        data["panes"][0]["pane_id"] = "a:1"
        with (
            patch.object(agent_order, "call", return_value={"snapshot": data}),
            patch.object(sidebar_tabbar, "publish"),
        ):
            renderer.tick(0)
            self.path.unlink()
            renderer.tick(1)
            self.assertFalse(self.path.exists())
            renderer.tick(sidebar.ORDER_SECONDS)
            self.assertEqual(agent_order.read_state(self.path)["order"], ["a"])

    def test_tab_bar_permission_error_does_not_prevent_painting(self):
        renderer = sidebar.Renderer()
        data = dict(snapshot({}), agents=[], tabs=[])
        with (
            patch.object(agent_order, "call", return_value={"snapshot": data}),
            patch.object(renderer, "paint") as paint,
            patch.object(sidebar_tabbar, "compose", side_effect=PermissionError("cwd")),
        ):
            renderer.tick(0)
            paint.assert_called_once()
        self.assertIn("PermissionError", self.path.with_suffix(".error").read_text())

    def test_watch_pass_recovers_once_without_waiting_for_herdr(self):
        entered, release = threading.Event(), threading.Event()

        def plugins(method):
            entered.set()
            release.wait(3)
            return {"plugins": [{"plugin_id": agent_order.PLUGIN, "enabled": True}]}

        script = self.root / "frame.py"
        script.write_text(
            "import time\nprint('1', end='', flush=True)\ntime.sleep(.1)\n"
        )
        with (
            patch.object(sidebar, "__file__", str(script)),
            patch.object(agent_order, "call", side_effect=plugins) as rpc,
            patch.object(sidebar, "configure") as configure,
            patch.object(subprocess, "Popen", wraps=subprocess.Popen) as launch,
        ):
            agent_order.watch_pass()
            try:
                self.assertTrue(entered.wait(2))
                for _ in range(300):
                    agent_order.watch_pass()
                launch.assert_not_called()
            finally:
                release.set()
                agent_order._recovery.join(4)
            self.assertFalse(agent_order._recovery.is_alive())
            rpc.assert_called_once_with("plugin.list")
            configure.assert_called_once()
            launch.assert_called_once()
            self.assertTrue(self.lease.read_text())

    def test_watch_pass_skips_live_disabled_and_unlinked_plugins(self):
        with (
            patch.object(agent_order, "call") as rpc,
            patch.object(subprocess, "Popen") as launch,
        ):
            with self.lease.open("w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                agent_order.watch_pass()
                agent_order._recovery.join(2)
                rpc.assert_not_called()
            for plugins in [[], [{"plugin_id": agent_order.PLUGIN, "enabled": False}]]:
                rpc.return_value = {"plugins": plugins}
                agent_order.watch_pass()
                agent_order._recovery.join(2)
            rpc.side_effect = ConnectionRefusedError()
            agent_order.watch_pass()
            agent_order._recovery.join(2)
            self.assertEqual(rpc.call_count, 3)
            launch.assert_not_called()

    def test_start_replaces_renderer_after_module_change(self):
        script = self.root / "renderer.py"
        module = self.root / "version.py"
        output = self.root / "loaded"
        script.write_text(
            "from pathlib import Path\n"
            "import sys, time, version\n"
            f"lease = Path({str(self.lease)!r})\n"
            f"Path({str(output)!r}).write_text(version.name)\n"
            "print('1', end='', flush=True)\n"
            "while lease.read_text() == sys.argv[2]: time.sleep(.01)\n"
        )
        self.enterContext(patch.object(sidebar, "__file__", str(script)))
        self.enterContext(
            patch.object(
                agent_order, "apply", return_value=agent_order.Groups(snapshot({}), {})
            )
        )
        self.enterContext(patch.object(sidebar, "refresh_layout"))

        def launch(version):
            module.write_text(f"name = {version!r}")
            child = sidebar.start()
            self.addCleanup(child.wait, timeout=3)
            self.addCleanup(child.terminate)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if output.exists() and output.read_text() == version:
                    return child
                time.sleep(0.01)
            self.fail(f"Renderer did not load {version}")

        first = launch("initial")
        second = launch("updated module")
        self.assertEqual(first.wait(timeout=3), 0)
        self.assertIsNone(second.poll())

    def test_start_requires_a_frame_and_releases_the_lease_on_failure(self):
        script = self.root / "renderer.py"
        self.enterContext(patch.object(sidebar, "__file__", str(script)))
        self.enterContext(patch.object(sidebar, "START_SECONDS", 0.3))
        self.enterContext(patch.object(agent_order, "apply"))
        self.enterContext(patch.object(sidebar, "refresh_layout"))
        for code in ("raise SystemExit(1)", "import time; time.sleep(30)"):
            script.write_text(code)
            with self.assertRaisesRegex(RuntimeError, "first frame"):
                sidebar.start()
            with self.lease.open() as lease:
                self.assertTrue(sidebar.try_lock(lease))

    def test_unmarked_handoff_skips_unrelated_processes(self):
        holders = subprocess.CompletedProcess([], 0, "123\n234\n")
        other = subprocess.CompletedProcess([], 0, "python other.py --render")
        renderer = subprocess.CompletedProcess(
            [], 0, "python /kit/coordinator/watchers/sidebar.py --render"
        )
        with (
            patch.object(subprocess, "run", side_effect=[holders, other, renderer]),
            patch.object(os, "kill") as stop,
        ):
            sidebar.retire_unmarked_renderer(self.lease)
            stop.assert_called_once_with(234, sidebar.signal.SIGTERM)

    def test_handoff_times_out_without_starting_a_second_renderer(self):
        self.lease.write_text("occupied")
        with self.lease.open() as held, self.lease.open("r+") as contender:
            fcntl.flock(held, fcntl.LOCK_EX)
            with (
                patch.object(sidebar, "HANDOFF_SECONDS", 0),
                self.assertRaises(TimeoutError),
            ):
                sidebar.claim(contender)

    def test_fresh_install_uses_terminal_appearance_and_complete_sidebar_rows(self):
        self.assertFalse((self.root / "herdr/config.toml").exists())
        options = sidebar_rows.settings({})
        self.assertTrue(sidebar_layout.configure(options))
        self.assertFalse(sidebar_layout.configure(options))
        config = tomllib.loads((self.root / "herdr/config.toml").read_text())
        ui = config["ui"]
        self.assertEqual(ui["tab_bar_right"][0]["command"], sidebar_layout.TAB_COMMAND)
        row = ui["sidebar"]["agents"]["rows"][1]
        self.assertEqual(row[0]["token"], "$side_band")
        self.assertEqual(row[1]["token"], "$side_icon")
        self.assertIn("$side_idle_icon", [item["token"] for item in row])
        self.assertIn("$side_working", [item["token"] for item in row])
        self.assertTrue(config["theme"]["auto_switch"])
        palette = config["theme"]["custom"]
        self.assertEqual(palette["dark"]["sidebar_bg"], "#291b47")
        self.assertEqual(palette["light"]["sidebar_bg"], "#f9f5d7")
        for vendor in ("gpt", "agy"):
            self.assertNotIn(
                sidebar_rows.GLYPHS[vendor],
                [rule["equals"] for rule in row[1]["rules"]],
            )
        self.assertTrue(options["bands"] and options["marks"] and options["extras"])

    def test_malformed_replies_are_logged_and_retried(self):
        self.lease.write_text("current")
        errors = [
            KeyError("agent"),
            TypeError("invalid snapshot"),
            RuntimeError("plugin_disabled"),
        ]
        with (
            patch.object(sidebar.Renderer, "tick", side_effect=errors) as tick,
            patch.object(sidebar.time, "sleep") as sleep,
        ):
            sidebar.run("current")
        self.assertEqual(tick.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertIn(
            "TypeError: invalid snapshot", self.path.with_suffix(".error").read_text()
        )

    def test_stalled_server_times_out(self):
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(os.environ["HERDR_SOCKET_PATH"])
            server.listen(1)
            with self.assertRaises(TimeoutError):
                agent_order.call("session.snapshot")
