import fcntl
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from collections import namedtuple
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from test_support import IsolatedTestCase

import feed_actions
import feed_attach

WATCHERS = Path(__file__).resolve().parent
sys.path.insert(0, str(WATCHERS.parents[1] / "lib"))
import orch_settings as s  # noqa: E402
from reminder_picker import SGR  # noqa: E402

Size = namedtuple("Size", "columns lines")
UP, DOWN, RIGHT, LEFT = "\x1b[A", "\x1b[B", "\x1b[C", "\x1b[D"
ENTER, ESC, BACKSPACE, CLEAR = "\r", "\x1b", "\x7f", "\x15"
FILLED = re.compile(r"\x1b\[[\d;]*48;5;\d+[\d;]*m ([A-Za-z ]+) \x1b\[0m")


def load_view():
    spec = importlib.util.spec_from_file_location(
        "settings_view", WATCHERS.parent / "settings-view.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NoUpdates:
    """Stands in for the updater so no test of the other tabs runs git."""

    lines, offer = ["no update check"], False

    def __init__(self):
        self.checked, self.updated = [], []

    def check(self, repo):
        self.checked.append(repo)

    def update(self, repo):
        self.updated.append(repo)

    def poll(self):
        pass


class ViewCase(IsolatedTestCase):
    TEXT = '# mine\n[pr]\nauthor = "me"  # who\n'

    def setUp(self):
        self.view = load_view()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "orchestration.toml"
        self.path.write_text(self.TEXT)
        self.env = {"ORCH_CONFIG": str(self.path)}
        self.size = Size(100, 30)
        self.feed = Path(tmp.name) / "coordinator-feed.log"
        feed_attach.write_record(self.feed.with_name(feed_attach.MONITOR_NAME), 1, 0, 0)

    def updater(self):
        return NoUpdates()

    def statusline_preview(self):
        return None

    def app(self):
        self.out = io.StringIO()
        app = self.view.App(
            self.env,
            self.out,
            lambda: self.size,
            feed=self.feed,
            updates=self.updater(),
            doctor=unittest.mock.Mock(
                lines=lambda: ["Doctor checks"],
                hint=lambda: "Doctor",
                key=lambda *_: False,
                escape=lambda: False,
                scroll=0,
            ),
            statusline_preview=self.statusline_preview(),
        )
        app.tick()
        return app

    def select(self, app, key):
        app.show_tab(self.view.tab_of(s.BY_KEY[key]))
        app.selected = [row.key for row in app.rows].index(key)
        app.render()

    def at(self, key):
        app = self.app()
        self.select(app, key)
        return app

    def keys(self, app, *keys):
        for key in keys:
            app.feed(key)
            app.lone_escape()

    def frame(self):
        return SGR.sub("", self.out.getvalue().split("\033[2J")[-1])

    def active(self):
        """The tab name drawn on a background colour."""
        (name,) = FILLED.findall(self.out.getvalue().split("\033[2J")[-1])
        return name

    def saved(self, key):
        return s.read_file(self.path, "global").get(s.BY_KEY[key])


class CoverageTest(ViewCase):
    def test_every_global_setting_says_when_it_takes_effect(self):
        self.assertEqual(
            sorted(self.view.APPLIES), sorted(x.key for x in s.listed("global"))
        )

    def test_apply_times_name_every_kind_of_reader(self):
        both = self.view.BOTH
        self.assertEqual(self.view.APPLIES["legacy.reads_max"], both)
        for key, words in (
            ("recycle.tokens", ("watchers", "sessions")),
            ("recycle.pct", ("script run", "watchers", "sessions")),
            ("heavy_slots.max", ("script run", "watchers", "sessions")),
            ("pr.author", ("script run", "services", "install.sh")),
            ("herdr.bin", ("script run", "services", "install.sh")),
            ("watchers.python3", ("script run", "services", "install.sh")),
            ("review.finalize_commands", ("script run", "session")),
        ):
            with self.subTest(key=key):
                for word in words:
                    self.assertIn(word, self.view.APPLIES[key])

    def test_every_global_setting_has_an_editor(self):
        kinds = {x.key: self.view.editor_kind(x) for x in s.listed("global")}
        self.assertEqual(
            set(kinds.values()),
            {"toggle", "cycle", "checklist", "list", "number", "text"},
        )
        self.assertEqual(
            [
                kinds[key]
                for key in (
                    "herdr.todo_pane",
                    "models.worker_effort",
                    "providers.claude",
                    "watchers.path",
                    "host.load_max",
                    "recycle.tokens",
                    "pr.author",
                )
            ],
            ["toggle", "cycle", "checklist", "list", "number", "number", "text"],
        )


TABS = [
    ("Sidebar", ()),
    ("Herdr", ("herdr", "user_todo", "user_questions", "remote_control")),
    ("Source control", ("pr", "pr_tabs", "audit", "legacy")),
    ("Models", ("providers", "models", "pi")),
    ("Doctor", ()),
    ("Update", ()),
    (
        "Advanced",
        (
            "workers",
            "recycle",
            "heavy_slots",
            "review",
            "guard",
            "focus",
            "watchers",
            "architects",
            "alerts",
            "hog",
            "host",
            "install",
            "doctor",
            "statusline",
        ),
    ),
]


class TabTest(ViewCase):
    def tab_names(self):
        return [name for name, _ in TABS]

    def test_the_tabs_are_in_order(self):
        self.assertEqual(list(self.view.TABS), TABS)

    def test_every_section_of_the_schema_is_on_exactly_one_tab(self):
        listed = [table for _, tables in self.view.TABS for table in tables]
        self.assertEqual(sorted(listed), sorted({x.table for x in s.SETTINGS}))

    def test_each_tab_lists_its_sections_in_order_and_nothing_is_lost(self):
        app = self.app()
        seen = []
        for _, tables in TABS:
            with self.subTest(tables=tables):
                keys = [row.key for row in app.rows]
                expected = [
                    x.key
                    for table in tables
                    for x in s.listed("global")
                    if x.table == table
                ]
                self.assertEqual(keys, expected)
                seen += keys
                self.keys(app, RIGHT)
        self.assertEqual(sorted(seen), sorted(x.key for x in s.listed("global")))

    def test_models_shows_short_names_without_section_headers(self):
        self.at("models.architect")
        self.assertRegex(self.frame(), r"> architect +\S")
        self.assertIn("\n  enabled ", self.frame())
        self.assertNotIn("[providers]", self.frame())

    def test_sections_list_their_settings_in_order(self):
        app = self.app()
        for tab, (title, tables) in enumerate(TABS):
            if not tables:
                continue
            with self.subTest(tab=title):
                app.show_tab(tab)
                lines, _, rows = app.body(self.size.columns)
                labels = [SGR.sub("", lines[index])[2:].split()[0] for index in rows]
                regular = [
                    setting.name
                    for setting in app.rows
                    if setting.key != self.view.STATUSLINE_KEY
                ]
                self.assertEqual(labels, regular)

    def test_source_control_headings_and_help(self):
        app = self.app()
        self.keys(app, RIGHT, RIGHT)
        self.assertEqual(self.active(), "Source control")
        lines, _, rows = app.body(120)
        self.assertEqual(
            [SGR.sub("", line) for i, line in enumerate(lines) if i not in rows],
            ["Pull requests", "PR tabs", "Audits", "Legacy check"],
        )
        for _ in app.rows:
            self.assertNotIn("github", self.frame().lower())
            self.keys(app, DOWN)

    def test_the_longest_setting_name_keeps_a_gap_before_its_value(self):
        longest = max(s.listed("global"), key=lambda setting: len(setting.name))
        self.at(longest.key)
        self.assertRegex(self.frame(), rf"> {longest.name}  +\S")

    def test_arrows_switch_tabs_both_ways_and_wrap(self):
        app = self.app()
        names = []
        for key in (None, RIGHT, LEFT, LEFT, RIGHT):
            if key:
                self.keys(app, key)
            else:
                app.render()
            names.append(self.active())
        self.assertEqual(names, ["Sidebar", "Herdr", "Sidebar", "Advanced", "Sidebar"])

    def test_a_new_tab_starts_on_its_first_row(self):
        app = self.app()
        self.keys(app, DOWN, DOWN, RIGHT)
        self.assertEqual(app.selected, 0)

    def test_arrows_on_the_list_never_write(self):
        for key in ("models.worker_effort", "herdr.todo_pane"):
            with self.subTest(key=key):
                for arrow in (RIGHT, LEFT):
                    app = self.at(key)
                    self.keys(app, arrow)
                    self.assertFalse(app.pending)
                self.assertEqual(self.path.read_text(), self.TEXT)

    def test_the_tab_bar_names_all_tabs(self):
        self.app()
        self.assertRegex(self.frame(), " +".join(self.tab_names()))

    def test_a_narrow_terminal_still_shows_the_active_tab(self):
        self.size = Size(30, 30)
        app = self.app()
        self.keys(app, LEFT)
        self.assertEqual(self.active(), "Advanced")

    def test_the_help_line_names_the_tab_keys(self):
        self.size = Size(100, 30)
        self.at("models.architect")
        self.assertIn(
            "←→ tab · ↑↓ select · Enter edit · u default · a Apply · / filter · Esc/q close",
            self.frame(),
        )


class TabLookTest(ViewCase):
    def tab_rows(self):
        """The raw first two lines of the screen: tab row and the line under it."""
        frame = self.out.getvalue().split("\033[2J")[-1]
        return frame.split("\r\n")[:2]

    def test_the_active_tab_is_a_filled_bold_block_and_the_others_are_plain(self):
        self.app()
        names = self.tab_rows()[0]
        self.assertEqual(SGR.findall(names), ["\033[1;48;5;141;38;5;16m", "\033[0m"])
        self.assertIn("\033[1;48;5;141;38;5;16m Sidebar \033[0m", names)

    def test_a_thin_rule_runs_under_the_tab_row(self):
        for width in (100, 30):
            with self.subTest(width=width):
                self.size = Size(width, 30)
                self.app()
                self.assertEqual(self.tab_rows()[1], "─" * width)


class AdvancedTabTest(ViewCase):
    def test_the_advanced_tab_alone_shows_the_file_path(self):
        self.size = Size(200, 30)
        app = self.app()
        self.assertNotIn(str(self.path), self.frame())
        self.keys(app, LEFT)
        self.assertEqual(self.active(), "Advanced")
        self.assertIn(f"Settings file: {self.path}", self.frame())
        self.assertNotIn("no setting matches", self.frame())

    def test_a_narrow_advanced_tab_wraps_the_whole_path(self):
        self.size = Size(30, 40)
        app = self.app()
        self.keys(app, LEFT)
        self.assertIn(str(self.path), self.frame().replace("\r\n", ""))

    def test_section_headings_follow_the_path_in_advanced(self):
        app = self.app()
        self.keys(app, LEFT)
        frame = "\n".join(SGR.sub("", line) for line in app.body(120)[0])
        order = [
            frame.index(text)
            for text in (
                "Settings file:",
                "Workers",
                "Recycle",
                "Heavy slots",
                "Review",
                "Guard",
                "Focus",
                "Watchers",
                "Architects",
                "Alerts",
                "Resource hogs",
                "Host",
                "Install",
                " repo_path ",
                " env ",
                "Doctor",
                "Status line",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_an_install_setting_is_still_edited_on_the_advanced_tab(self):
        app = self.at("install.env")
        self.keys(app, ENTER, "x", ENTER)
        self.assertEqual(app.value(s.BY_KEY["install.env"]), "x")

    def test_a_short_advanced_tab_scrolls_back_up_to_the_path(self):
        self.size = Size(60, 12)
        app = self.app()
        app.path = "/folder" * 14  # two screen rows, whatever the temporary path is
        self.keys(app, LEFT, DOWN, DOWN)
        self.assertNotIn("Settings file:", self.frame())
        self.keys(app, UP, UP)
        self.assertIn("Settings file:", self.frame())
        self.assertEqual(app.current().table, "workers")

    def test_a_filter_with_no_match_on_the_advanced_tab_says_so(self):
        app = self.app()
        self.keys(app, LEFT, "/", *"zzzz")
        self.assertIn("no setting matches", self.frame())
        self.assertNotIn("Settings file:", self.frame())

    def test_closing_an_empty_filter_returns_to_the_update_tab(self):
        for closing in (ESC, ENTER):
            with self.subTest(closing=closing):
                app = self.app()
                self.keys(app, LEFT, LEFT, "/", closing)
                self.assertEqual(self.active(), "Update")

    def test_a_match_picked_from_the_update_tab_opens_its_own_tab(self):
        app = self.app()
        self.keys(app, LEFT, LEFT, "/", *"herdr.todo_pane", ENTER, ESC)
        self.assertEqual(self.active(), "Herdr")
        self.assertEqual(app.rows[app.selected].key, "herdr.todo_pane")


class SidebarTest(ViewCase):
    def setUp(self):
        super().setUp()
        import agent_order
        from test_agent_order import snapshot

        self.env.update(
            HOME=str(self.path.parent),
            HERDR_SOCKET_PATH="demo",
            XDG_CONFIG_HOME=str(self.path.parent),
        )
        self.enterContext(patch.dict(os.environ, self.env))
        self.order_path = agent_order.order_path()
        self.order_path.parent.mkdir()
        self.data = snapshot(
            dict(a=None, b=None, c=None, one="a", two="b", three="b"),
            a="architect",
            b="architect",
            c="architect",
        )
        self.rpc = self.enterContext(
            patch.object(agent_order, "call", return_value={"snapshot": self.data})
        )
        self.app_view = self.app()

    def test_order_uses_session_titles_through_move_and_save(self):
        for space, pane, label in zip(
            self.data["workspaces"][:3],
            self.data["panes"],
            ["Demo", "Custom Tools", "PR Reviewer"],
        ):
            space["label"] = label
            pane.update(pane_id=pane["workspace_id"], tab_id=pane["workspace_id"])
        self.data["agents"] = [
            dict(
                pane_id="a", name="demo-123", terminal_title_stripped="Architect::Demo"
            ),
            dict(pane_id="b", name="custom-tools"),
        ]
        self.data["tabs"] = [dict(tab_id="b", label="Architect::Custom::Tools")]
        self.data["panes"][2]["label"] = "PR::Reviewer"
        self.keys(self.app_view, "r")
        self.assertIn("1. Architect::Demo  1 worker", self.frame())
        self.assertIn("2. Architect::Custom::Tools  2 workers", self.frame())
        self.assertIn("3. PR::Reviewer", self.frame())
        self.keys(self.app_view, "\x1b[1;2B", "s")
        self.assertIn("1. Architect::Custom::Tools  2 workers", self.frame())
        self.assertIn("2. Architect::Demo  1 worker", self.frame())
        self.data["panes"][0]["tokens"].clear()
        self.keys(self.app_view, "r")
        self.assertIn("2. Architect::Demo  1 worker", self.frame())

    def test_counts_move_reset_and_save_with_arrival(self):
        app = self.app_view
        self.assertIn("Coordinator", self.frame())
        self.assertIn("> 1. a  1 worker", self.frame())
        self.assertIn("2. b  2 workers", self.frame())
        self.assertNotIn("3. c  0", self.frame())
        self.keys(app, DOWN, "\x1b[1;2A")
        self.assertIn("> 1. b", self.frame())
        self.keys(app, "r")
        self.assertIn("> 1. a", self.frame())
        self.assertFalse(self.order_path.exists())
        self.keys(app, "\x1b[1;2B")
        self.data["workspaces"].append({"workspace_id": "d"})
        self.data["panes"].append(dict(workspace_id="d", tokens=dict(role="architect")))
        self.keys(app, "s")
        self.rpc.assert_any_call(
            "workspace.move_block",
            workspace_ids=["b", "two", "three", "a", "one", "c", "d"],
        )
        self.keys(app, "r")
        self.assertIn("> 1. b", self.frame())
        self.assertIn("4. d", self.frame())

    def test_manual_colour_displaces_an_automatic_choice_and_survives_reload(self):
        app = self.app_view
        self.keys(app, "c")
        preview = app.sidebar.groups.colors.copy()
        self.assertEqual(preview, {"a": "Violet", "b": "Blue", "c": "Ochre"})
        self.keys(app, "s", "r")
        self.assertEqual(app.sidebar.groups.colors, preview)
        self.assertEqual(app.sidebar.groups.state()["chosen_colors"], ["a"])

    def test_colour_leads_each_row_and_moves_with_the_architect(self):
        app = self.app_view
        self.keys(app, "c")
        lines = app.sidebar.body()[0]
        for line in lines[1:5]:
            self.assertTrue(line.startswith("\033[38;2;"))
            self.assertEqual(line.count("█"), 1)
        band, row = lines[2].split(">", 1)
        self.assertEqual(row, " 1. a  1 worker")
        self.keys(app, "\x1b[1;2B", "s")
        self.assertEqual(app.sidebar.body()[0][3], band + "> 2. a  1 worker")
        app.sidebar.groups.options["bands"] = False
        self.assertNotIn("█", "".join(app.sidebar.body()[0]))

    def test_tab_navigation_preserves_edits_until_save_or_reset(self):
        app = self.app_view
        self.keys(app, "\x1b[1;2B", "c", "e", " ", RIGHT, LEFT)
        self.assertIn("Unsaved sidebar changes", self.frame())
        self.assertEqual(app.sidebar.groups.options["label"], "Tab")
        self.keys(app, "e")
        self.assertIn("2. a  1 worker", self.frame())
        self.keys(app, "s", RIGHT, LEFT)
        self.assertIn("2. a  1 worker", self.frame())
        self.assertIn("a", app.sidebar.groups.colors)
        self.keys(app, "\x1b[1;2B", RIGHT, LEFT, "r")
        self.assertIn("1. b  2 workers", self.frame())
        self.assertNotIn("Unsaved sidebar changes", self.frame())

    def test_preview_and_colour_survive_save(self):
        app = self.app_view
        self.keys(app, "c", "e", " ")
        self.assertIn("Index", self.frame())
        self.keys(app, "s", "r")
        self.assertEqual(app.sidebar.groups.options["label"], "Tab")
        self.assertIn("a", app.sidebar.groups.colors)


class DoctorScrollTest(ViewCase):
    def doctor_app(self):
        app = self.app()
        panel = self.view.doctor_tab.DoctorTab(self.env)
        self.addCleanup(panel.close)
        app.doctor = panel
        app.on_doctor = True
        app.show_tab(self.view.DOCTOR_TAB)
        self.size = Size(28, 11)
        return app, panel

    def test_each_arrow_scrolls_one_display_row(self):
        app, panel = self.doctor_app()
        with patch.object(
            panel, "lines", return_value=[f"line {i}" for i in range(20)]
        ):
            app.render()
            self.keys(app, DOWN)
            self.assertEqual(app.top, 1)
            for _ in range(30):
                self.keys(app, DOWN)
            bottom = app.top
            self.keys(app, UP)
            self.assertEqual(app.top, bottom - 1)

    def test_model_selection_stays_visible_after_wrapping(self):
        app, panel = self.doctor_app()
        long_model = "long-model-name-" * 4
        panel.results = {
            "models": self.view.doctor_tab.doctor.Result(
                False,
                "suggestions",
                changes=[
                    {
                        "key": f"models.pick{i}",
                        "current": long_model,
                        "model": long_model + "2",
                    }
                    for i in range(4)
                ],
            )
        }
        self.keys(app, "m", DOWN, DOWN)
        self.assertIn("> models.pick2", self.frame())

    def test_applying_a_doctor_model_clears_its_ready_notice(self):
        app, panel = self.doctor_app()
        self.size = Size(100, 30)
        self.path.write_text('[models]\ncoordinator = "old-model"\n')
        panel.results = {
            "models": self.view.doctor_tab.doctor.Result(
                False,
                "suggestions",
                changes=[
                    {
                        "key": "models.coordinator",
                        "current": "old-model",
                        "model": "new-model",
                    }
                ],
            )
        }
        self.keys(app, "m", ENTER)
        self.assertIn("models.coordinator is ready to apply.", self.frame())
        self.keys(app, "a")
        self.assertNotIn("is ready to apply", self.frame())
        self.assertIn("Sent to the Coordinator", self.frame())
        self.assertEqual(self.saved("models.coordinator"), "new-model")

    def test_doctor_conflict_directs_the_user_to_the_setting_row(self):
        app, panel = self.doctor_app()
        self.size = Size(110, 30)
        for current, suggestion in (("first", "second"), ("external", "third")):
            self.path.write_text(f'[models]\ncoordinator = "{current}"\n')
            panel.results = {
                "models": self.view.doctor_tab.doctor.Result(
                    False,
                    "suggestions",
                    changes=[
                        {
                            "key": "models.coordinator",
                            "current": current,
                            "model": suggestion,
                        }
                    ],
                )
            }
            self.keys(app, "m", ENTER)
        self.assertIn("Search for models.coordinator with /", self.frame())
        self.keys(app, "/", *"models.coordinator", ENTER, "r")
        self.assertFalse(app.pending)
        self.assertEqual(self.saved("models.coordinator"), "external")


class UpdateKeyTest(ViewCase):
    def app(self):
        self.fake = NoUpdates()
        self.updater = lambda: self.fake
        return super().app()

    def test_u_updates_only_on_the_update_tab(self):
        app = self.at("pr.author")
        self.keys(app, "u")
        self.assertEqual(self.fake.updated, [])
        self.keys(self.app(), LEFT, LEFT, "u")
        self.assertEqual(len(self.fake.updated), 1)

    def test_u_on_a_match_found_from_the_update_tab_means_default(self):
        app = self.app()
        self.keys(app, LEFT, LEFT, "/", *"pr.author", ENTER, "u")
        self.assertEqual(self.fake.updated, [])
        self.assertEqual(app.value(s.BY_KEY["pr.author"]), "")

    def test_each_opening_of_the_tab_checks_once(self):
        app = self.app()
        self.assertEqual(self.fake.checked, [])
        self.keys(app, LEFT, LEFT)
        app.render()
        self.assertEqual(len(self.fake.checked), 1)
        self.keys(app, LEFT, RIGHT)
        self.assertEqual(len(self.fake.checked), 2)

    def test_the_checked_folder_follows_the_setting_and_the_environment(self):
        default = str(Path("~/.claude/ai-agent-orchestration").expanduser())
        for text, env, wanted in (
            ("", {}, default),
            ('[install]\nrepo_path = "/tmp/set"\n', {}, "/tmp/set"),
            (
                '[install]\nrepo_path = "/tmp/set"\n',
                {"ORCH_REPO_PATH": "/tmp/env"},
                "/tmp/env",
            ),
        ):
            with self.subTest(wanted=wanted):
                self.path.write_text(text)
                self.env = {"ORCH_CONFIG": str(self.path), **env}
                self.keys(self.app(), LEFT, LEFT)
                self.assertEqual(self.fake.checked, [wanted])

    def break_file(self):
        self.path.write_text("[install\n")

    def test_a_settings_file_that_does_not_load_is_never_checked(self):
        self.break_file()
        app = self.app()
        self.keys(app, LEFT, LEFT)
        self.assertEqual(self.fake.checked, [])
        self.assertIn("Fix the settings file first.", self.frame())
        self.assertNotIn("no update check", self.frame())

    def test_u_does_not_take_an_offer_once_the_file_stops_loading(self):
        self.size = Size(100, 30)
        app = self.app()
        self.fake.offer = True
        self.keys(app, LEFT, LEFT)
        self.assertIn("u Update now", self.frame())
        self.break_file()
        self.keys(app, "u")
        self.assertEqual(self.fake.updated, [])
        self.assertNotIn("u Update now", self.frame())

    def test_the_environment_names_the_clone_even_with_a_broken_file(self):
        self.break_file()
        self.env["ORCH_REPO_PATH"] = "/tmp/env"
        self.keys(self.app(), LEFT, LEFT)
        self.assertEqual(self.fake.checked, ["/tmp/env"])

    def test_a_repaired_file_is_checked_while_the_tab_is_open(self):
        self.break_file()
        app = self.app()
        self.keys(app, LEFT, LEFT)
        self.path.write_text('[install]\nrepo_path = "/tmp/set"\n')
        app.last_refresh = None
        app.tick()
        self.assertEqual(self.fake.checked[-1:], ["/tmp/set"])


class PopupExitTest(ViewCase):
    def test_reopening_settings_keeps_an_identified_existing_popup(self):
        popup = self.view.todo_popup
        pidfile = self.path.with_suffix(".json")
        record = {"pid": 4321, "identity": {"command": "settings-view.py --popup"}}
        with (
            patch.object(sys, "argv", ["settings-view.py", "--open-popup"]),
            patch.object(popup, "configure") as configure,
            patch.object(popup, "pidfile", return_value=pidfile),
            patch.object(popup, "read_record", return_value=record),
            patch.object(
                popup, "owns", side_effect=lambda candidate: candidate == record
            ),
            patch.object(
                popup, "replace", side_effect=AssertionError("replaced popup")
            ),
            patch.object(popup.subprocess, "run") as run,
        ):
            self.assertEqual(self.view.main(), 0)
        configure.assert_called_once_with(
            self.view.__file__,
            "combinaut.settings",
            "ORCH_SETTINGS_POPUP_TOKEN",
            "settings-popup",
            "settings popup",
        )
        run.assert_not_called()

    def test_leaving_the_popup_closes_the_updater(self):
        closed = []

        class Spy(NoUpdates):
            def close(self):
                closed.append(True)

        def serve(*_):
            raise SystemExit(143)

        with (
            patch.object(self.view.update_check, "Updater", Spy),
            patch.object(self.view.popup_terminal, "serve", serve),
            patch.object(self.view.todo_popup, "configure"),
            patch.object(sys, "argv", ["settings-view.py"]),
            self.assertRaises(SystemExit),
        ):
            self.view.main()
        self.assertEqual(closed, [True])


INSTALL_STUB = """#!/bin/sh
printf 'ran\\n' >>"$STUB_LOG"
if [ "${ORCH_INSTALL_PROGRESS:-}" = 1 ]; then
  printf '@step plan %s\\n' 'Link files' 'Set up tools' 'Finish'
  printf '@step running Link files\\n@step done Link files\\n@step running Set up tools\\n'
fi
while [ -n "${STUB_HOLD:-}" ] && [ -e "$STUB_HOLD" ]; do sleep 0.1; done
if [ -n "${STUB_FAIL:-}" ]; then
  echo "ERROR: the stub install broke" >&2
  [ -z "${ORCH_INSTALL_PROGRESS:-}" ] || echo '@step failed Set up tools'
  exit 1
fi
if [ "${ORCH_INSTALL_PROGRESS:-}" = 1 ]; then
  printf '@step done Set up tools\\n@step running Finish\\n@step done Finish\\n'
fi
"""


class UpdateTest(ViewCase):
    """The update tab against a temporary origin and clone with a stub install.sh."""

    def setUp(self):
        super().setUp()
        root = self.path.parent
        self.origin, self.clone = root / "origin", root / "clone"
        self.stub_log = root / "stub.log"
        patcher = patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
                "STUB_LOG": str(self.stub_log),
            },
        )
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
        self.commit("first")
        self.git(root, "clone", "-q", str(self.origin), str(self.clone))
        self.path.write_text(f'[install]\nrepo_path = "{self.clone}"\n')

    def updater(self):
        import update_check

        self.updates = update_check.Updater()
        return self.updates

    def git(self, folder, *args):
        return subprocess.run(
            ["git", "-C", str(folder), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, *subjects):
        fixture = self.origin / "lib/test-fixture.py"
        fixture.parent.mkdir(exist_ok=True)
        for subject in subjects:
            fixture.write_text(subject + "\n")
            self.git(self.origin, "add", "lib/test-fixture.py")
            self.git(self.origin, "commit", "-q", "-m", subject)

    def settle(self, app):
        if self.updates.thread:
            self.updates.thread.join(60)
        if self.updates.process:
            self.updates.process.wait(60)
        app.tick()
        return self.frame()

    def open_tab(self):
        self.size = Size(100, 40)
        app = self.app()
        self.keys(app, LEFT, LEFT)
        return app, self.settle(app)

    def head(self):
        return self.git(self.clone, "rev-parse", "HEAD")

    def test_a_current_clone_says_so_and_offers_nothing(self):
        app, frame = self.open_tab()
        self.assertIn("Orchestrator is up to date.", frame)
        self.assertNotIn("u Update now", frame)
        self.keys(app, "u")
        self.assertIsNone(self.updates.process)

    def test_new_commits_are_counted_and_listed_newest_first(self):
        self.commit("older change", "newer change")
        _, frame = self.open_tab()
        self.assertIn("Update available: 2 new changes.", frame)
        self.assertLess(frame.index("- newer change"), frame.index("- older change"))
        self.assertIn("u Update now", frame)
        self.assertNotIn("more", frame)
        self.assertNotIn(str(self.path.parent), frame)

    def test_one_new_commit_is_one_change(self):
        self.commit("only")
        self.assertIn("Update available: 1 new change.\r\n", self.open_tab()[1])

    def test_a_long_list_is_cut_after_eight(self):
        self.commit(*(f"change {n:02}" for n in range(11)))
        _, frame = self.open_tab()
        self.assertIn("Update available: 11 new changes.", frame)
        self.assertEqual(frame.count("- change "), 8)
        self.assertIn("- change 03", frame)
        self.assertIn("and 3 more", frame)

    def test_checking_is_shown_while_the_fetch_runs(self):
        import update_check

        release = threading.Event()
        self.addCleanup(release.set)

        def slow(repo, runs):
            release.wait(60)
            return ["done"], False

        with patch.object(update_check, "check", slow):
            app = self.app()
            self.keys(app, LEFT, LEFT)
            self.assertIn("Checking for updates...", self.frame())
            first = self.updates.thread
            self.keys(app, LEFT, RIGHT)
            self.assertIs(self.updates.thread, first)
            release.set()
            self.assertIn("done", self.settle(app))

    def test_a_fetch_error_is_one_plain_line(self):
        self.git(self.clone, "remote", "set-url", "origin", str(self.clone) + "-gone")
        _, frame = self.open_tab()
        (line,) = [x for x in frame.split("\r\n") if "Could not check" in x]
        self.assertIn("does not appear to be a git repository", line)
        self.assertNotIn("fatal:", frame)
        self.assertNotIn("u Update now", frame)

    def test_a_slow_git_is_reported(self):
        import update_check

        with patch.object(update_check, "FETCH_S", 0):
            self.assertIn(
                "Could not check for updates: git took too long", self.open_tab()[1]
            )

    def refused(self, words):
        before = self.head()
        app, frame = self.open_tab()
        self.assertIn(words, frame)
        self.assertNotIn("u Update now", frame)
        self.keys(app, "u")
        self.assertIsNone(self.updates.process)
        self.assertEqual(self.head(), before)
        self.assertFalse(self.stub_log.exists())

    def test_local_edits_are_named_and_no_update_is_offered(self):
        self.commit("new")
        (self.clone / "mine.txt").write_text("mine")
        self.refused("This copy has local changes, so it cannot be updated here.")

    def test_another_branch_is_named_and_no_update_is_offered(self):
        self.commit("new")
        self.git(self.clone, "switch", "-q", "-c", "side", "--track", "origin/main")
        self.refused("This copy is on branch side, not main")

    def test_local_commits_are_named_and_no_update_is_offered(self):
        self.commit("new")
        self.git(self.clone, "commit", "-q", "--allow-empty", "-m", "mine")
        self.refused("This copy has its own commits")

    def test_u_pulls_then_installs_and_says_updated(self):
        self.commit("new")
        app, _ = self.open_tab()
        self.keys(app, "u")
        frame = self.settle(app)
        self.assertIn("Updated. Close and reopen this popup", frame)
        self.assertEqual(self.head(), self.git(self.origin, "rev-parse", "HEAD"))
        self.assertEqual(self.stub_log.read_text(), "ran\n")
        self.assertFalse(self.updates.log.exists())
        self.keys(app, LEFT, RIGHT)
        self.assertIn("Updated.", self.settle(app))

    def steps(self, frame):
        states = ("waiting ", "running ", "done ", "failed ")
        return [x for x in frame.split("\r\n") if x.startswith(states)]

    def test_the_step_list_follows_the_installer_while_it_runs(self):
        app, hold = self.held_update()
        self.until(lambda: "running  Set up tools" in (app.tick() or self.frame()))
        self.assertEqual(
            self.steps(self.frame()),
            ["done     Link files", "running  Set up tools", "waiting  Finish"],
        )
        self.assertIn("Updating: installing...", self.frame())
        hold.unlink()
        frame = self.settle(app)
        self.assertEqual(
            self.steps(frame),
            ["done     Link files", "done     Set up tools", "done     Finish"],
        )
        self.assertIn("Updated. Close and reopen this popup", frame)

    def test_a_failed_step_stays_listed_above_its_error_line(self):
        self.commit("new")
        app, _ = self.open_tab()
        with patch.dict(os.environ, {"STUB_FAIL": "1"}):
            self.keys(app, "u")
            frame = self.settle(app)
        self.assertEqual(
            self.steps(frame),
            ["done     Link files", "failed   Set up tools", "waiting  Finish"],
        )
        self.assertIn("Update failed: the stub install broke", frame)
        self.assertNotIn("@step", frame)

    def test_an_installer_that_dies_silently_fails_its_running_step(self):
        stub = self.origin / "install.sh"
        stub.write_text(
            "#!/bin/sh\necho '@step plan Link files'\n"
            "echo '@step running Link files'\nexit 1\n"
        )
        self.git(self.origin, "commit", "-qam", "silent")
        self.git(self.clone, "pull", "-q")
        self.commit("new")
        app, _ = self.open_tab()
        self.keys(app, "u")
        frame = self.settle(app)
        self.assertEqual(self.steps(frame), ["failed   Link files"])
        self.assertIn("Update failed: no reason given", frame)

    def test_a_failed_install_shows_its_error_in_one_line(self):
        self.commit("new")
        app, _ = self.open_tab()
        with patch.dict(os.environ, {"STUB_FAIL": "1"}):
            self.keys(app, "u")
            frame = self.settle(app)
        self.assertIn("Update failed: the stub install broke\r\n", frame)
        self.assertNotIn("Updated.", frame)

    def test_a_branch_changed_after_the_check_is_not_pulled(self):
        self.commit("new")
        app, _ = self.open_tab()
        self.git(self.clone, "switch", "-q", "-c", "side", "--track", "origin/main")
        before = self.head()
        self.keys(app, "u")
        self.assertIn("Update failed: This copy is on branch side", self.settle(app))
        self.assertEqual(self.head(), before)
        self.assertFalse(self.stub_log.exists())

    def until(self, found):
        deadline = time.monotonic() + 30
        while not found():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.05)

    def gone(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def held_update(self):
        """An update stopped inside the stub install.sh until the returned file goes."""
        self.commit("new")
        hold = self.path.parent / "hold"
        hold.write_text("")
        patcher = patch.dict(os.environ, {"STUB_HOLD": str(hold)})
        patcher.start()
        self.addCleanup(patcher.stop)
        app, _ = self.open_tab()
        self.addCleanup(self.settle, app)
        self.addCleanup(hold.unlink, missing_ok=True)
        self.keys(app, "u")
        self.until(self.stub_log.exists)
        return app, hold

    def test_a_second_popup_sees_the_update_until_install_ends(self):
        import update_check

        app, hold = self.held_update()
        self.assertEqual(
            update_check.check(str(self.clone)),
            (["An update is already running."], False),
        )
        hold.unlink()
        self.assertIn("Updated.", self.settle(app))
        self.assertEqual(
            update_check.check(str(self.clone)),
            (["Orchestrator is up to date."], False),
        )

    def test_a_second_update_does_not_pull_while_one_holds_the_clone(self):
        import update_check

        self.commit("new")
        before = self.head()
        out = io.StringIO()
        with (self.clone / ".git/orch-update.lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with redirect_stdout(out):
                self.assertEqual(update_check.run_update(str(self.clone)), 1)
        self.assertEqual(out.getvalue(), "ERROR: an update is already running\n")
        self.assertEqual(self.head(), before)
        self.assertFalse(self.stub_log.exists())

    def test_a_slow_pull_is_reported_plainly(self):
        import update_check

        out = io.StringIO()
        with patch.object(update_check, "PULL_S", 0), redirect_stdout(out):
            self.assertEqual(update_check.run_update(str(self.clone)), 1)
        self.assertEqual(out.getvalue(), "ERROR: git took too long\n")

    def test_a_git_timeout_leaves_no_child_behind(self):
        import update_check

        record = self.path.parent / "child.pid"
        alias = f"alias.hang=!trap '' TERM; sleep 60 & echo $! >'{record}'; wait"
        with self.assertRaises(subprocess.TimeoutExpired):
            update_check.git(self.clone, "-c", alias, "hang", timeout=3)
        pid = int(record.read_text())
        try:
            self.until(lambda: self.gone(pid))
        finally:
            if not self.gone(pid):
                os.kill(pid, 9)

    def test_closing_stops_a_check_that_is_still_fetching(self):
        record = self.path.parent / "ssh.pid"
        ssh = self.path.parent / "ssh-stub"
        ssh.write_text(f"#!/bin/sh\necho $$ >'{record}'\nexec sleep 60\n")
        ssh.chmod(0o755)
        self.git(self.clone, "config", "core.sshCommand", str(ssh))
        self.git(self.clone, "remote", "set-url", "origin", "ssh://stub/repo")
        app = self.app()
        self.keys(app, LEFT, LEFT)
        self.until(lambda: record.exists() and record.read_text().strip())
        pid = int(record.read_text())
        try:
            self.updates.close()
            self.until(lambda: self.gone(pid))
            self.updates.thread.join(30)
            self.assertFalse(self.updates.thread.is_alive())
        finally:
            if not self.gone(pid):
                os.kill(pid, 9)

    def test_a_closed_updater_starts_no_more_git(self):
        updates = self.updater()
        updates.close()
        updates.check(str(self.clone))
        updates.thread.join(30)
        updates.poll()
        self.assertEqual(
            updates.lines, ["Could not check for updates: the popup closed"]
        )

    def test_closing_leaves_a_running_update_alone(self):
        app, hold = self.held_update()
        self.updates.close()
        time.sleep(0.5)
        self.assertIsNone(self.updates.process.poll())
        hold.unlink()
        self.assertIn("Updated.", self.settle(app))

    def test_the_update_runs_in_its_own_session(self):
        self.commit("new")
        app, _ = self.open_tab()
        self.keys(app, "u")
        pid = self.updates.process.pid
        try:
            self.assertNotEqual(os.getsid(pid), os.getsid(0))
        finally:
            self.settle(app)


class OutdatedCodeTest(ViewCase):
    """The settings popup after the installed settings schema changed under it."""

    NEW_KEY = "\n[statusline]\nkey_from_newer_code = true\n"
    BROKEN = "Fix the settings file first."

    def setUp(self):
        super().setUp()
        root = self.path.parent
        self.origin, self.clone = root / "origin", root / "clone"
        patcher = patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.origin.mkdir()
        self.git(self.origin, "init", "-q", "-b", "main")
        stub = self.origin / "install.sh"
        stub.write_text("#!/bin/sh\n")
        stub.chmod(0o755)
        self.git(self.origin, "add", "install.sh")
        self.commit("first")
        self.git(root, "clone", "-q", str(self.origin), str(self.clone))
        self.path.write_text(f'[install]\nrepo_path = "{self.clone}"\n')

    updater = UpdateTest.updater
    git = UpdateTest.git
    commit = UpdateTest.commit
    settle = UpdateTest.settle
    open_tab = UpdateTest.open_tab

    def schema(self):
        copy = self.path.parent / "loaded_orch_settings.py"
        copy.write_text("old schema\n")
        patcher = patch.object(self.view.orch_settings, "__file__", str(copy))
        patcher.start()
        self.addCleanup(patcher.stop)
        return copy

    def change_code(self, copy):
        copy.write_text("new schema\n")
        with self.path.open("a") as stream:
            stream.write(self.NEW_KEY)

    def shown(self, app):
        app.last_refresh = None
        app.tick()
        return " ".join(self.frame().split())

    def start_update(self, code):
        copy = self.schema()
        stub = self.origin / "install.sh"
        stub.write_text(
            "#!/bin/sh\n"
            "echo 'ERROR: link broke'\n"
            f"echo new >'{copy}'\n"
            f"printf '\\n[statusline]\\nkey_from_newer_code = true\\n' >>'{self.path}'\n"
            f"echo '@step done link'\nexit {code}\n"
        )
        self.git(self.origin, "add", "install.sh")
        self.git(self.origin, "commit", "-q", "-m", "new setting")
        app, frame = self.open_tab()
        self.assertIn("u Update now", frame)
        self.keys(app, "u")
        self.updates.process.wait(60)
        return app

    def run_update(self, code):
        frame = self.shown(self.start_update(code))
        self.assertNotIn(self.BROKEN, frame)
        self.assertNotIn("unknown key", frame)
        self.assertIn("done link", frame)
        return frame

    def test_own_update_that_adds_a_key_keeps_its_result(self):
        import update_check

        self.assertIn(update_check.UPDATED, self.run_update(0))

    def test_a_finished_update_leaves_no_installing_line(self):
        import update_check

        app = self.start_update(0)
        app.load()  # A refresh that still sees the update running.
        self.assertEqual(app.error, update_check.INSTALLING)
        app.tick()
        frame = " ".join(self.frame().split())
        self.assertIn("done link", frame)
        self.assertNotIn(update_check.INSTALLING, frame)
        self.assertIn(update_check.UPDATED, frame)

    def test_own_failed_update_keeps_its_reason(self):
        frame = self.run_update(1)
        self.assertIn("Update failed: link broke", frame)
        self.assertIn("The code on disk changed. Close and reopen this popup.", frame)
        self.assertNotIn("Updated.", frame)

    def test_outside_update_asks_to_reopen_and_allows_nothing(self):
        import update_check

        copy = self.schema()
        self.commit("pending change")
        app, frame = self.open_tab()
        self.assertIn("u Update now", frame)
        self.change_code(copy)
        before = self.path.read_bytes()
        frame = self.shown(app)
        self.assertIn(update_check.CODE_CHANGED, frame)
        self.assertNotIn("Updated.", frame)
        self.assertNotIn(self.BROKEN, frame)
        self.assertNotIn("unknown key", frame)
        self.assertNotIn("u Update now", frame)
        self.keys(app, "u")
        self.assertFalse(self.updates.ran)
        with patch.object(self.updates, "check") as check:
            self.keys(app, LEFT, RIGHT)
        check.assert_not_called()
        self.select(app, "pr.author")
        setting = s.BY_KEY["pr.author"]
        self.assertEqual(
            app.save(setting, "x", app.value(setting)), update_check.CODE_CHANGED
        )
        self.assertEqual(app.pending, {})
        self.assertEqual(self.path.read_bytes(), before)

    def test_staged_edit_is_not_applied_after_the_code_changed(self):
        import update_check

        copy = self.schema()
        app = self.app()
        setting = s.BY_KEY["pr.author"]
        self.assertEqual(app.save(setting, "x", app.value(setting)), "")
        self.change_code(copy)
        before = self.path.read_bytes()
        self.assertFalse(app.apply())
        self.assertEqual(app.status, update_check.CODE_CHANGED)
        self.assertEqual(self.path.read_bytes(), before)

    def test_escape_before_the_next_refresh_starts_no_check(self):
        for tab in (self.view.UPDATE_TAB, self.view.DOCTOR_TAB):
            with self.subTest(tab=tab):
                copy = self.schema()
                app = self.app()
                app.show_tab(tab)
                self.keys(app, "/")
                app.doctor.open.reset_mock()
                self.change_code(copy)
                with patch.object(self.updates, "check") as check:
                    self.keys(app, ESC)
                self.assertEqual((app.tab, app.filtering), (tab, False))
                check.assert_not_called()
                app.doctor.open.assert_not_called()

    def test_key_before_the_next_refresh_starts_no_check(self):
        for tab in (self.view.UPDATE_TAB, self.view.DOCTOR_TAB):
            for refreshed in (False, True):
                with self.subTest(tab=tab, after_a_refresh=refreshed):
                    copy = self.schema()
                    app = self.app()
                    app.show_tab(tab - 1)
                    self.change_code(copy)
                    if refreshed:
                        app.load()
                    with patch.object(self.updates, "check") as check:
                        self.keys(app, RIGHT)
                    self.assertEqual(app.tab, tab)
                    check.assert_not_called()
                    app.doctor.open.assert_not_called()

    def test_key_before_the_next_refresh_runs_no_doctor_preview(self):
        for refreshed in (False, True):
            with self.subTest(after_a_refresh=refreshed):
                copy = self.schema()
                app = self.app()
                panel = self.view.doctor_tab.DoctorTab(self.env)
                self.addCleanup(panel.close)
                panel.results = {"Tool": unittest.mock.Mock(command=["true"])}
                panel.mode = "update"
                app.doctor, app.on_doctor = panel, True
                app.show_tab(self.view.DOCTOR_TAB)
                self.change_code(copy)
                if refreshed:
                    app.load()
                with patch.object(self.view.doctor_tab, "start_batch") as start:
                    self.keys(app, "\r")
                start.assert_not_called()

    def test_click_before_the_next_refresh_opens_no_editor(self):
        copy = self.schema()
        app = self.at("models.architect")
        self.change_code(copy)
        column, line = self.view.VALUE_COLUMN, next(iter(app.hits))
        app.feed(f"\x1b[<0;{column};{line}M")
        self.assertIsNone(app.field)
        self.assertIsNone(app.editor)
        self.assertEqual(app.pending, {})

    def test_escape_on_an_outdated_doctor_tab_closes_the_popup(self):
        copy = self.schema()
        app = self.app()
        panel = self.view.doctor_tab.DoctorTab(self.env)
        self.addCleanup(panel.close)
        panel.mode = "log"
        app.doctor, app.on_doctor = panel, True
        app.show_tab(self.view.DOCTOR_TAB)
        self.change_code(copy)
        app.load()
        self.keys(app, ESC)
        self.assertEqual(panel.mode, "log")
        self.assertTrue(app.closing)

    def test_key_between_the_update_exit_and_the_poll_leaves_no_installing_line(self):
        import update_check

        app = self.start_update(0)
        self.assertTrue(app.updates.busy())
        self.keys(app, DOWN)
        self.assertNotEqual(app.error, update_check.INSTALLING)
        self.assertNotIn(update_check.INSTALLING, " ".join(self.frame().split()))

    def test_broken_file_with_unchanged_code_still_shows_the_error(self):
        import update_check

        self.schema()
        with self.path.open("a") as stream:
            stream.write(self.NEW_KEY)
        app, frame = self.open_tab()
        frame = " ".join(frame.split())
        self.assertIn(self.BROKEN, frame)
        self.assertIn("unknown key", frame)
        self.assertNotIn(update_check.UPDATED, frame)


class TitleTest(ViewCase):
    def test_the_view_leaves_the_title_to_the_popup_border(self):
        app = self.app()
        for _ in TABS:
            self.assertNotIn("Settings Orchestrator", self.frame())
            self.keys(app, RIGHT)

    def test_the_herdr_manifest_has_the_title(self):
        manifest = tomllib.loads(
            (
                WATCHERS.parents[1] / "env/herdr/settings-plugin/herdr-plugin.toml"
            ).read_text()
        )
        self.assertEqual(manifest["panes"][0]["title"], "Settings Orchestrator")
        self.assertEqual(
            manifest["actions"][0]["title"], "Settings Orchestrator: open the popup"
        )
        self.assertIn("'Settings Orchestrator'", manifest["description"])


class InlineEditTest(ViewCase):
    def row(self, key):
        name = s.BY_KEY[key].name
        return next(
            line for line in self.frame().split("\r\n") if line.startswith(f"> {name} ")
        )

    def test_a_text_value_is_edited_inside_its_row(self):
        app = self.at("pr.author")
        self.keys(app, ENTER, "x")
        self.assertRegex(self.row("pr.author"), r" \[mex▏ *\]$")
        self.assertNotIn("edit:", self.frame())
        self.assertIn("Enter confirm · Esc cancel", self.frame())

    def test_a_long_value_keeps_its_end_and_the_cursor_in_a_narrow_row(self):
        for width in (80, 40):
            with self.subTest(width=width):
                self.size = Size(width, 30)
                app = self.at("pr.author")
                self.keys(app, ENTER, CLEAR, *("a" * 90), *"END")
                line = next(x for x in self.frame().split("\r\n") if x.startswith("> "))
                self.assertTrue(line.endswith("END▏]"), line)
                self.assertLessEqual(len(line), width)

    def test_wide_characters_do_not_push_the_cursor_off_the_row(self):
        self.size = Size(60, 30)
        app = self.at("pr.author")
        self.keys(app, ENTER, CLEAR, *("界" * 40))
        line = next(x for x in self.frame().split("\r\n") if x.startswith("> "))
        self.assertTrue(line.endswith("界▏]"), line)

    def test_a_boolean_is_chosen_with_arrows_and_staged_by_enter(self):
        app = self.at("herdr.todo_pane")
        self.keys(app, ENTER)
        self.assertIn("‹ on ›", self.row("herdr.todo_pane"))
        self.keys(app, RIGHT)
        self.assertIn("‹ off ›", self.row("herdr.todo_pane"))
        self.assertEqual(self.path.read_text(), self.TEXT, "written before Enter")
        self.assertFalse(app.pending)
        self.keys(app, ENTER)
        self.assertIs(app.value(s.BY_KEY["herdr.todo_pane"]), False)
        self.assertIsNone(app.field)

    def test_arrows_walk_fixed_choices_both_ways(self):
        app = self.at("models.worker_effort")
        self.keys(app, ENTER, RIGHT, ENTER)
        self.assertEqual(app.value(s.BY_KEY["models.worker_effort"]), "low")
        self.keys(app, ENTER, LEFT, LEFT, ENTER)
        self.assertEqual(app.value(s.BY_KEY["models.worker_effort"]), "max")

    def test_space_stages_the_next_choice(self):
        app = self.at("models.worker_effort")
        self.keys(app, " ")
        self.assertEqual(app.value(s.BY_KEY["models.worker_effort"]), "low")
        self.assertIsNone(app.field)

    def test_escape_cancels_a_choice(self):
        app = self.at("models.worker_effort")
        self.keys(app, ENTER, RIGHT, ESC)
        self.assertEqual((app.field, app.closing), (None, False))
        self.assertNotIn("‹", self.frame())
        self.assertFalse(app.pending)
        self.assertEqual(self.path.read_text(), self.TEXT)

    def test_typing_does_nothing_to_a_choice(self):
        app = self.at("models.worker_effort")
        self.keys(app, ENTER, RIGHT, "x", BACKSPACE, CLEAR, ENTER)
        self.assertEqual(app.value(s.BY_KEY["models.worker_effort"]), "low")

    def test_a_choice_changed_in_the_file_while_open_is_not_overwritten(self):
        app = self.at("models.worker_effort")
        self.keys(app, ENTER, RIGHT)
        self.path.write_text('[models]\nworker_effort = "high"\n')
        self.keys(app, ENTER)
        self.assertIn("changed in the file", self.frame())
        self.assertEqual(self.saved("models.worker_effort"), "high")

    def test_a_list_entry_is_edited_inside_its_row(self):
        app = self.at("pr_tabs.repos")
        self.keys(app, ENTER, "a", *"one")
        self.assertIn("\n > [one▏]", self.frame())
        self.assertNotIn("(no entries)", self.frame())
        self.keys(app, ENTER, "a", *"two", ENTER, UP, ENTER, "!")
        self.assertIn("\n > [one!▏]", self.frame())
        self.assertIn("\n   two", self.frame())

    def test_the_edited_row_stays_visible_on_a_very_short_terminal(self):
        for height in range(5, 12):
            with self.subTest(height=height):
                self.size = Size(80, height)
                app = self.at("audit.page_prs")
                for key in (ENTER, CLEAR, *"777"):
                    self.keys(app, key)
                    self.assertIn("▏]", self.frame())
                    self.assertLessEqual(len(self.frame().split("\r\n")), height)


class FilterTest(ViewCase):
    def test_the_filter_searches_every_tab_and_groups_by_tab_name(self):
        app = self.app()
        self.keys(app, "/", *"max", ENTER)
        self.assertEqual(
            [row.key for row in app.rows],
            [
                row.key
                for _, tables in TABS
                for table in tables
                for row in s.listed("global")
                if row.table == table and "max" in row.key
            ],
        )
        lines = [line.rstrip() for line in self.frame().split("\r\n")]
        groups = [line for line in lines if line in dict(TABS)]
        self.assertEqual(groups, ["Source control", "Advanced"])

    def test_slash_alone_lists_every_tab(self):
        app = self.app()
        self.keys(app, "/")
        self.assertEqual(len(app.rows), len(s.listed("global")))

    def test_the_active_tab_follows_the_selected_match(self):
        app = self.app()
        self.keys(app, "/", *"herdr.todo_pane", ENTER)
        self.assertEqual(self.active(), "Herdr")

    def test_escape_returns_to_the_tab_of_the_selected_match(self):
        app = self.app()
        self.keys(app, "/", *"herdr.todo_pane", ENTER, ESC)
        self.assertEqual(app.rows[app.selected].key, "herdr.todo_pane")
        self.assertEqual(app.rows[0].table, "herdr")

    def test_escape_with_no_match_returns_to_the_tab_it_started_on(self):
        app = self.app()
        self.keys(app, RIGHT, RIGHT, "/", *"zzz", ENTER)
        self.assertIn("no setting matches", self.frame())
        self.keys(app, ESC)
        self.assertEqual(app.rows[0].table, "pr")

    def test_arrows_do_not_leave_the_search_results(self):
        app = self.app()
        self.keys(app, "/", *"max", ENTER)
        before = list(app.rows)
        self.keys(app, DOWN, RIGHT)
        self.assertEqual((app.rows, app.selected), (before, 1))


class EditTest(ViewCase):
    def test_a_short_terminal_keeps_the_field_and_its_error_on_screen(self):
        self.size = Size(80, 11)
        app = self.at("audit.page_prs")
        self.keys(app, ENTER, CLEAR, *"101", ENTER)
        self.assertIn("[101▏]", self.frame())
        self.assertIn("at most 100", self.frame())

    def test_q_and_escape_close_the_editor(self):
        for key in ("q", ESC):
            with self.subTest(key=key):
                app = self.app()
                self.keys(app, key)
                self.assertTrue(app.closing)

    def test_space_stages_a_boolean_without_writing_the_file(self):
        app = self.at("herdr.todo_pane")
        self.keys(app, " ")
        self.assertIs(app.value(s.BY_KEY["herdr.todo_pane"]), False)
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.keys(app, " ")
        self.assertIs(app.value(s.BY_KEY["herdr.todo_pane"]), True)

    def test_a_text_field_starts_with_the_value_and_stages_on_enter(self):
        app = self.at("pr.author")
        self.keys(app, ENTER, BACKSPACE, "y", " ", "q")
        self.assertEqual(self.saved("pr.author"), "me")
        self.assertFalse(app.pending)
        self.keys(app, ENTER)
        self.assertEqual(app.value(s.BY_KEY["pr.author"]), "my q")
        self.assertEqual(self.path.read_text(), self.TEXT)

    def test_number_fields_stage_integers_and_decimals(self):
        for key, typed, expected in (
            ("recycle.tokens", "1000", 1000),
            ("host.load_max", "12.5", 12.5),
        ):
            with self.subTest(key=key):
                app = self.at(key)
                self.keys(app, ENTER, CLEAR, *typed, ENTER)
                self.assertEqual(app.value(s.BY_KEY[key]), expected)

    def test_a_bad_value_stays_in_the_field_with_the_reason_and_writes_nothing(self):
        for key, typed, reason in (
            ("recycle.tokens", "1.5", "not a whole number"),
            ("host.load_max", "6O", "not a number"),
            ("host.load_max", "nan", "not a number"),
            ("host.load_max", "1e999", "finite"),
            ("audit.page_prs", "101", "at most 100"),
            ("models.codex_smart_reasoning_effort", "No Way", "lowercase"),
        ):
            with self.subTest(key=key, typed=typed):
                app = self.at(key)
                self.keys(app, ENTER, CLEAR, *typed, ENTER)
                self.assertEqual(app.field.text, typed)
                self.assertIn(reason, self.frame())
                self.assertEqual(self.path.read_text(), self.TEXT)

    def test_escape_leaves_the_field_first_and_closes_the_popup_second(self):
        app = self.at("pr.author")
        self.keys(app, ENTER, "x", ESC)
        self.assertIsNone(app.field)
        self.assertFalse(app.closing)
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.keys(app, ESC)
        self.assertTrue(app.closing)

    def test_the_text_field_is_bounded(self):
        app = self.at("pr.author")
        self.keys(app, ENTER)
        app.field.text = "x" * self.view.FIELD_MAX
        self.keys(app, "y")
        self.assertEqual(len(app.field.text), self.view.FIELD_MAX)

    def test_u_stages_the_default(self):
        app = self.at("pr.author")
        self.keys(app, "u")
        self.assertEqual(app.value(s.BY_KEY["pr.author"]), "")

    def test_a_checklist_stages_the_ticked_choices_in_schema_order(self):
        app = self.at("providers.claude")
        self.keys(app, ENTER)
        self.assertEqual(app.editor_body(self.size.columns)[0][0], "claude")
        self.keys(app, " ", DOWN, " ", " ", "s")
        self.assertEqual(
            app.value(s.BY_KEY["providers.claude"]), ["sonnet", "opus", "fable"]
        )
        self.keys(app, ENTER, " ", "s")
        self.assertEqual(
            app.value(s.BY_KEY["providers.claude"]),
            ["haiku", "sonnet", "opus", "fable"],
        )

    def test_a_checklist_the_schema_rejects_writes_nothing(self):
        app = self.at("providers.enabled")
        self.keys(app, ENTER, DOWN, " ", "s")
        self.assertIn("must include", self.frame())
        self.assertEqual(self.path.read_text(), self.TEXT)

    def test_turning_a_provider_on_names_the_models_still_missing(self):
        app = self.at("providers.enabled")
        self.keys(app, ENTER, " ", DOWN, " ", "s")
        self.assertEqual(app.value(s.BY_KEY["providers.enabled"]), ["claude", "codex"])
        self.assertIn("ORCH_CODEX_WORKER_MODEL", app.status)

    def test_the_list_editor_adds_edits_moves_and_deletes_entries(self):
        app = self.at("pr_tabs.repos")
        self.keys(app, ENTER, "a", *"one", ENTER, "a", *"two", ENTER)
        self.keys(app, "a", *"three", ENTER, "K", ENTER, "!", ENTER)
        self.keys(app, DOWN, "x")
        self.assertEqual(self.path.read_text(), self.TEXT, "written before s")
        self.assertFalse(app.pending)
        self.keys(app, "s")
        self.assertEqual(app.value(s.BY_KEY["pr_tabs.repos"]), ["one", "three!"])

    def test_the_list_editor_moves_an_entry_down(self):
        app = self.at("pr_tabs.repos")
        self.keys(app, ENTER, "a", "a", ENTER, "a", "b", ENTER, UP, "J", "s")
        self.assertEqual(app.value(s.BY_KEY["pr_tabs.repos"]), ["b", "a"])

    def test_escape_discards_the_list_changes(self):
        app = self.at("watchers.path")
        self.keys(app, ENTER, "x", ESC)
        self.assertEqual((app.editor, app.closing), (None, False))
        self.assertFalse(app.pending)
        self.assertEqual(self.path.read_text(), self.TEXT)

    def test_a_list_entry_the_schema_rejects_keeps_the_editor_open(self):
        app = self.at("pr_tabs.repos")
        self.keys(app, ENTER, "a", *"a,b", ENTER, "s")
        self.assertIsNotNone(app.editor)
        self.assertIn("separates entries", self.frame())
        self.assertEqual(self.path.read_text(), self.TEXT)

    def test_the_list_editor_is_bounded(self):
        app = self.at("pr_tabs.repos")
        self.keys(app, ENTER)
        app.editor.items = ["x"] * self.view.LIST_MAX
        self.keys(app, "a")
        self.assertIsNone(app.field)

    def test_a_value_changed_in_the_file_while_editing_is_not_overwritten(self):
        app = self.at("pr.author")
        self.keys(app, ENTER, "x")
        self.path.write_text('[pr]\nauthor = "other"\n')
        self.keys(app, ENTER)
        self.assertIn("changed in the file", self.frame())
        self.assertEqual(self.saved("pr.author"), "other")


class ApplyTest(ViewCase):
    def change(self, app, key, *keys):
        self.select(app, key)
        self.keys(app, *keys)

    def two_changes(self):
        app = self.app()
        self.change(app, "herdr.todo_pane", " ")
        self.change(app, "pr.author", ENTER, "x", ENTER)
        return app

    def sent(self):
        return self.feed.read_text().splitlines() if self.feed.exists() else []

    def test_the_footer_count_falls_when_a_staged_edit_is_reverted(self):
        app = self.app()
        self.assertNotIn("not applied", self.frame())
        self.change(app, "herdr.todo_pane", " ")
        self.assertIn("\r\n1 change not applied\r\n", self.frame())
        self.change(app, "pr.author", ENTER, "x", ENTER)
        self.assertIn("\r\n2 changes not applied\r\n", self.frame())
        self.change(app, "herdr.todo_pane", " ")
        self.assertIn("\r\n1 change not applied\r\n", self.frame())

    def test_a_save_that_changes_no_value_is_not_pending(self):
        app = self.app()
        self.change(app, "pr.author", ENTER, ENTER)
        self.change(app, "herdr.todo_pane", "u")
        self.assertFalse(app.pending)

    def test_a_refused_value_is_not_pending(self):
        app = self.app()
        self.change(app, "audit.page_prs", ENTER, CLEAR, *"101", ENTER)
        self.assertFalse(app.pending)

    def test_a_sends_one_line_naming_the_keys_and_clears_the_list(self):
        app = self.two_changes()
        self.keys(app, "a")
        (line,) = self.sent()
        self.assertRegex(line, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} ")
        self.assertEqual(
            line.split(" ", 1)[1],
            "settings: SETTINGS APPLY herdr.todo_pane, pr.author (start)",
        )
        self.assertEqual(self.saved("pr.author"), "mex")
        self.assertIs(self.saved("herdr.todo_pane"), False)
        self.assertIn('# mine\n[pr]\nauthor = "mex"  # who\n', self.path.read_text())
        self.assertEqual(app.status, "Sent to the Coordinator")
        self.assertIn("Sent to the Coordinator", self.frame())
        self.assertNotIn("not applied", self.frame())

    def test_a_feed_that_cannot_be_written_shows_the_error_and_keeps_the_list(self):
        app = self.two_changes()
        self.feed.mkdir()
        self.keys(app, "a")
        self.assertIn("not sent:", self.frame())
        self.assertIn("directory", app.status)
        self.assertIn("2 changes not applied", self.frame())

    def test_without_a_feed_monitor_nothing_is_sent_and_the_list_stays(self):
        app = self.two_changes()
        self.feed.with_name(feed_attach.MONITOR_NAME).unlink()
        self.keys(app, "a")
        self.assertIn("no Coordinator Feed Monitor", app.status)
        self.assertEqual(self.sent(), [])
        self.assertEqual(
            [setting.key for setting in app.pending], ["herdr.todo_pane", "pr.author"]
        )

    def test_a_heartbeat_without_a_running_follower_sends_nothing(self):
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        app = self.two_changes()
        beat = self.feed.with_name(feed_attach.MONITOR_NAME)
        for record in (f"1 0 0 0 {gone.pid}", "1 0 0", "1 0 0 0 0", "1 0 0 0 x"):
            with self.subTest(record=record):
                beat.write_text(record + "\n")
                self.keys(app, "a")
                self.assertIn("no Coordinator Feed Monitor", app.status)
                self.assertEqual(self.sent(), [])
                self.assertEqual(len(app.pending), 2)

    def test_a_stale_heartbeat_sends_nothing(self):
        app = self.two_changes()
        beat = self.feed.with_name(feed_attach.MONITOR_NAME)
        old = beat.stat().st_mtime - feed_attach.MONITOR_FRESH_SECONDS - 1
        os.utime(beat, (old, old))
        self.keys(app, "a")
        self.assertEqual((self.sent(), len(app.pending)), ([], 2))

    def test_a_with_nothing_changed_sends_nothing(self):
        self.keys(self.app(), "a")
        self.assertEqual(self.sent(), [])

    def test_a_typed_into_a_field_or_the_filter_sends_nothing(self):
        app = self.two_changes()
        self.keys(app, ENTER, "a", ESC, "/", "a", ENTER)
        self.assertEqual(self.sent(), [])
        self.assertEqual(app.filter, "a")

    def test_a_short_terminal_keeps_the_count_of_unapplied_changes(self):
        app = self.two_changes()
        self.size = Size(100, 9)
        app.render()
        self.assertIn("2 changes not applied", self.frame())
        self.assertLessEqual(len(self.frame().split("\r\n")), 9)

    def test_the_feed_monitor_prints_the_sent_line_as_an_action(self):
        app = self.two_changes()
        self.keys(app, "a")
        (line,) = self.sent()
        patterns = feed_actions.action_patterns()
        self.assertTrue(feed_actions.is_action(line, patterns))
        self.assertFalse(feed_actions.is_action(line, feed_actions.fyi_patterns()))
        self.assertEqual(feed_actions.native(line), line)
        for other in (
            line.replace("pr.author", "pr.author; rm -rf x"),
            line.replace("settings:", "todo:"),
        ):
            self.assertFalse(feed_actions.is_action(other, patterns), other)

    prompt = "Unsaved changes. a Apply · s Skip · Esc back"

    def test_dirty_close_applies_and_exits(self):
        app = self.two_changes()
        self.keys(app, ESC)
        self.assertIn(self.prompt, self.frame())
        self.assertFalse(app.closing)
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.keys(app, "a")
        self.assertTrue(app.closing)
        self.assertIs(self.saved("herdr.todo_pane"), False)
        self.assertEqual(self.saved("pr.author"), "mex")
        self.assertEqual(len(self.sent()), 1)

    def test_dirty_close_skips_changes_and_exits(self):
        app = self.two_changes()
        self.keys(app, "q")
        self.assertIn(self.prompt, self.frame())
        self.keys(app, "s")
        self.assertTrue(app.closing)
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.assertEqual(self.sent(), [])

    def test_dirty_close_escape_returns_to_the_editor(self):
        app = self.two_changes()
        self.keys(app, "q", ESC)
        self.assertFalse(app.closing)
        self.assertNotIn(self.prompt, self.frame())
        self.assertIn('"mex"', self.frame())
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.keys(app, "a")
        self.assertEqual(self.saved("pr.author"), "mex")

    def test_close_after_reverting_an_edit_is_immediate(self):
        for key in (ESC, "q"):
            with self.subTest(key=key):
                app = self.at("herdr.todo_pane")
                self.keys(app, " ", " ", key)
                self.assertTrue(app.closing)
                self.assertNotIn(self.prompt, self.frame())
                self.assertEqual(self.path.read_text(), self.TEXT)

    def test_apply_with_a_conflicting_edit_keeps_the_popup_open(self):
        app = self.two_changes()
        other = self.TEXT.replace('"me"', '"other"')
        self.path.write_text(other)
        self.keys(app, "q", "a")
        self.assertFalse(app.closing)
        self.assertIn("changed in the file", self.frame())
        self.assertEqual(self.path.read_text(), other)
        self.assertEqual(self.sent(), [])

    def test_discarding_one_conflicting_edit_keeps_the_rest_of_the_batch(self):
        app = self.two_changes()
        self.path.write_text(self.TEXT.replace('"me"', '"other"'))
        self.keys(app, "q", "a")
        self.keys(app, ESC)
        self.assertIn("r Revert", self.frame())
        self.keys(app, "r", "q", "a")
        self.assertTrue(app.closing)
        self.assertEqual(self.saved("pr.author"), "other")
        self.assertIs(self.saved("herdr.todo_pane"), False)
        (line,) = self.sent()
        self.assertIn("SETTINGS APPLY herdr.todo_pane (start)", line)

    def test_a_staged_edit_conflict_explains_how_to_revert(self):
        app = self.two_changes()
        self.path.write_text(self.TEXT.replace('"me"', '"other"'))
        self.keys(app, ENTER, ENTER)
        self.assertIn("Esc, then r to revert this edit", self.frame())

    def test_skipping_with_new_edits_and_an_unsent_notification_explains_both(self):
        app = self.two_changes()
        self.feed.mkdir()
        self.keys(app, "a")
        committed = self.path.read_text()
        self.assertEqual(self.saved("pr.author"), "mex")
        self.change(app, "herdr.todo_pane", " ")
        self.keys(app, "q")
        self.assertIn(
            "Skip discards new edits and drops the notification. Saved settings stay.",
            self.frame(),
        )
        self.keys(app, "s")
        self.assertTrue(app.closing)
        self.assertEqual(self.path.read_text(), committed)


class OverrideAndErrorTest(ViewCase):
    def test_an_environment_override_is_shown_and_nothing_is_written(self):
        self.env["ORCH_PARK_IDLE"] = "1"
        app = self.at("recycle.park_idle")
        self.assertIn("env ORCH_PARK_IDLE wins", self.frame())
        for key in (" ", ENTER, "u"):
            self.keys(app, key)
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.assertIn("nothing written", app.status)

    def test_control_characters_never_reach_the_terminal(self):
        self.env["ORCH_PR_AUTHOR"] = "a\x1b]0;x\x07b"
        self.at("pr.author")
        self.assertNotIn("\x07", self.out.getvalue())

    def test_a_broken_file_shows_the_error_and_edits_nothing(self):
        broken = "[pr\n"
        self.path.write_text(broken)
        app = self.at("herdr.todo_pane")
        self.assertIn("invalid TOML", app.error)
        self.assertIn("ERROR:", self.frame())
        self.keys(app, " ", "u")
        self.assertEqual(self.path.read_text(), broken)

    def test_a_missing_selected_file_is_an_error_and_is_not_created(self):
        self.path.unlink()
        app = self.at("herdr.todo_pane")
        self.keys(app, " ")
        self.assertIn("ORCH_CONFIG", self.frame())
        self.assertFalse(self.path.exists())

    def test_a_missing_default_file_is_created_from_the_example(self):
        home = self.path.parent / "home"
        self.env = {}
        with patch.dict(os.environ, {"HOME": str(home)}):
            self.keys(self.at("herdr.todo_pane"), " ", "a")
        text = (home / ".claude/orchestration.toml").read_text()
        self.assertIn("todo_pane = false", text)
        self.assertIn("# Global settings", text)


class ScreenTest(ViewCase):
    def test_setting_help_omits_script_and_environment_variable_names(self):
        self.size = Size(250, 40)
        app = self.app()
        env_names = re.compile(r"\b(?:%s)\b" % "|".join(map(re.escape, s.env_names())))
        for setting in app.settings:
            with self.subTest(setting=setting.key):
                self.select(app, setting.key)
                footer = "\n".join(app.footer(self.size.columns, 10))
                self.assertNotRegex(footer, r"\b[\w-]+\.sh\b")
                self.assertNotRegex(footer, env_names)

    def test_environment_note_is_only_shown_for_an_overridden_setting(self):
        self.env["ORCH_PR_AUTHOR"] = "other"
        app = self.at("pr.author")
        self.assertIn("Overridden in this editor.", self.frame())
        self.select(app, "herdr.update_popup")
        self.assertNotIn("environment", self.frame())
        self.assertNotIn("Overridden in this editor.", self.frame())

    def test_the_selected_row_shows_its_purpose_and_when_it_applies(self):
        self.size = Size(200, 30)
        self.at("host.load_max")
        description = "Sets the system load that triggers an alert."
        self.assertIn(description, self.frame().split("\r\n"))
        self.assertNotIn("load_max", self.view.HELP["host.load_max"])
        self.assertIn("Takes effect after the watchers restart.", self.frame())

    def test_update_popup_timing_covers_checks_and_setup(self):
        self.at("herdr.update_popup")
        self.assertIn(
            "Takes effect after the watchers restart. Enabling may need the installer.",
            self.frame(),
        )
        self.assertIn("watchers restart", self.view.APPLIES["herdr.update_popup"])

    def test_usage_auto_refresh_applies_on_the_next_pass_of_a_running_watcher(self):
        self.size = Size(200, 30)
        self.at("herdr.usage_auto_refresh")
        self.assertIn(
            "Applies when the popup opens and on the running usage watcher's next pass.",
            self.frame(),
        )
        self.assertIn("Reinstall to register or remove the service.", self.frame())

    def test_the_list_scrolls_to_keep_the_selection_visible(self):
        self.size = Size(100, 14)
        app = self.at("providers.enabled")
        for _ in range(len(app.rows) + 5):
            self.keys(app, DOWN)
        self.assertEqual(app.selected, len(app.rows) - 1)
        self.assertIn("> gemini_smart ", self.frame())
        self.assertLessEqual(len(self.frame().split("\r\n")), 14)

    def test_slash_filters_rows_and_escape_clears_the_filter_before_closing(self):
        app = self.app()
        self.keys(app, "/", *"todo_p", ENTER)
        self.assertEqual(
            [row.key for row in app.rows], ["herdr.todo_popup", "herdr.todo_pane"]
        )
        self.keys(app, ESC)
        self.assertFalse(app.closing)
        self.assertGreater(len(app.rows), 2)

    def test_the_filter_is_bounded(self):
        app = self.app()
        self.keys(app, "/", *("x" * (self.view.FILTER_MAX + 5)))
        self.assertEqual(len(app.filter), self.view.FILTER_MAX)

    def click(self, app, key, column):
        name = s.BY_KEY[key].name
        line = next(
            n
            for n, text in enumerate(self.frame().split("\r\n"), 1)
            if text[2:].startswith(f"{name} ")
        )
        app.feed(f"\x1b[<0;{column};{line}M")

    def test_a_click_selects_a_row_and_a_click_on_its_value_opens_it(self):
        self.size = Size(100, 200)
        app = self.at("herdr.bin")
        self.click(app, "herdr.todo_pane", self.view.VALUE_COLUMN - 1)
        self.assertEqual(app.rows[app.selected].key, "herdr.todo_pane")
        self.assertIsNone(app.field)
        self.click(app, "herdr.todo_pane", self.view.VALUE_COLUMN)
        self.assertIsNotNone(app.field)
        self.assertEqual(self.path.read_text(), self.TEXT)


SHIFT_UP, SHIFT_DOWN = "\x1b[1;2A", "\x1b[1;2B"


class StatuslineEditorTest(ViewCase):
    def setUp(self):
        super().setUp()
        self.home = self.path.parent / "home"
        self.path = self.home / ".claude/orchestration.toml"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(self.TEXT)
        self.env = {"HOME": str(self.home), "ORCH_CONFIG": str(self.path)}
        self.size = Size(110, 36)
        self.preview_values = {
            "model": "Opus 5.5",
            "context": "81% 191k",
            "repo": "ai-agent-orchestration",
            "worktree": "",
            "branch": "main",
            "style": "ELI5",
            "usage": "C 24% · X 12% · G 8%",
        }

    def statusline_preview(self):
        return lambda: dict(self.preview_values)

    def open_statusline(self):
        app = self.app()
        self.select(app, "statusline.blocks")
        return app

    def test_advanced_tab_shows_status_line_section_blocks_and_preview(self):
        self.open_statusline()
        frame = self.frame()
        self.assertIn("Status line", frame)
        for label in (
            "[x] Model",
            "[x] Context",
            "[x] Repo",
            "[x] Worktree",
            "[x] Branch",
            "[x] Output style",
            "[x] AI usage",
        ):
            self.assertIn(label, frame)
        self.assertIn("hidden in a worktree", frame)
        self.assertIn("hidden when default", frame)
        self.assertIn(
            "Preview: Opus 5.5 | 81% 191k | ai-agent-orchestration | \ue725 main | ELI5 | C 24% · X 12% · G 8%",
            frame,
        )

    def test_arrows_move_between_advanced_settings_and_status_line_blocks(self):
        app = self.app()
        self.keys(app, LEFT)
        for _ in range(len(app.rows) - 1):
            self.keys(app, DOWN)
        self.assertEqual(app.current().key, "statusline.blocks")
        self.assertEqual(app.statusline_index, 0)
        self.keys(app, DOWN, DOWN)
        self.assertEqual(app.statusline_index, 2)
        self.keys(app, UP, UP, UP)
        self.assertEqual(app.current().key, "doctor.timeout_s")

    def test_space_toggles_block_and_updates_preview(self):
        app = self.open_statusline()
        self.keys(app, " ")
        frame = self.frame()
        self.assertIn("[ ] Model", frame)
        self.assertNotIn("Preview: Opus 5.5", frame)
        self.assertIn("Preview: 81% 191k |", frame)
        self.assertEqual(
            app.value(s.BY_KEY["statusline.blocks"]),
            ["context", "repo", "worktree", "branch", "style", "usage"],
        )

    def test_shift_arrows_reorder_blocks_and_update_preview(self):
        app = self.open_statusline()
        self.keys(app, SHIFT_DOWN, SHIFT_DOWN)
        self.assertEqual(app.statusline_index, 2)
        self.assertEqual(
            app.value(s.BY_KEY["statusline.blocks"])[:3],
            ["context", "repo", "model"],
        )
        self.assertIn(
            "Preview: 81% 191k | ai-agent-orchestration | Opus 5.5 |",
            self.frame(),
        )
        self.keys(app, SHIFT_UP)
        self.assertEqual(app.statusline_index, 1)
        self.assertEqual(
            app.value(s.BY_KEY["statusline.blocks"])[:3],
            ["context", "model", "repo"],
        )

    def test_r_resets_to_default_order_and_all_enabled(self):
        self.path.write_text('[statusline]\nblocks = ["repo", "model"]\n')
        app = self.open_statusline()
        self.assertIn("Preview: ai-agent-orchestration | Opus 5.5\r\n", self.frame())
        self.keys(app, "r")
        self.assertEqual(
            app.value(s.BY_KEY["statusline.blocks"]),
            s.STATUSLINE_BLOCKS,
        )
        self.assertIn(
            "Preview: Opus 5.5 | 81% 191k | ai-agent-orchestration |",
            self.frame(),
        )

    def test_s_saves_setting_to_file_and_q_closes_cleanly(self):
        app = self.open_statusline()
        self.keys(app, " ", DOWN, SHIFT_DOWN, "s")
        self.assertEqual(
            self.saved("statusline.blocks"),
            ["repo", "context", "worktree", "branch", "style", "usage"],
        )
        self.assertIn('# mine\n[pr]\nauthor = "me"  # who\n', self.path.read_text())
        cache = self.home / ".claude/coordinator/statusline-blocks"
        stamp = s.statusline_config_stamp(self.path)
        self.assertEqual(
            cache.read_text(),
            f"# {stamp}\nrepo\ncontext\nworktree\nbranch\nstyle\nusage\n",
        )
        self.assertFalse(
            (
                Path(os.environ["HOME"]) / ".claude/coordinator/statusline-blocks"
            ).exists()
        )
        self.assertFalse(app.pending)
        self.keys(app, "q")
        self.assertTrue(app.closing)

    def test_unsaved_statusline_edit_prompts_on_q_and_applies_with_a(self):
        app = self.open_statusline()
        self.keys(app, " ", "q")
        self.assertFalse(app.closing)
        self.assertIn("Unsaved changes.", self.frame())
        self.keys(app, "a")
        self.assertTrue(app.closing)
        self.assertEqual(
            self.saved("statusline.blocks"),
            ["context", "repo", "worktree", "branch", "style", "usage"],
        )
        cache = self.home / ".claude/coordinator/statusline-blocks"
        stamp = s.statusline_config_stamp(self.path)
        self.assertEqual(
            cache.read_text(),
            f"# {stamp}\ncontext\nrepo\nworktree\nbranch\nstyle\nusage\n",
        )
        self.assertFalse(
            (
                Path(os.environ["HOME"]) / ".claude/coordinator/statusline-blocks"
            ).exists()
        )
        self.assertIn("SETTINGS APPLY statusline.blocks (start)", self.feed.read_text())

    def test_preview_respects_worktree_and_default_style_hide_rules(self):
        self.preview_values.update(
            {"worktree": "feat-wt", "branch": "feat/wt", "style": "default"}
        )
        self.open_statusline()
        preview = next(
            line for line in self.frame().split("\r\n") if line.startswith("Preview: ")
        )
        self.assertIn("\uf402 feat-wt", preview)
        self.assertNotIn("\ue725 feat/wt", preview)
        self.assertNotIn("default", preview)

    def test_env_override_blocks_statusline_edits_and_writes_nothing(self):
        self.env["ORCH_STATUSLINE_BLOCKS"] = "repo,model"
        app = self.open_statusline()
        for key in (" ", SHIFT_DOWN, "r", "s"):
            self.keys(app, key)
        self.assertEqual(self.path.read_text(), self.TEXT)
        self.assertIn("nothing written", app.status)

    def test_filter_enter_on_statusline_blocks_jumps_to_advanced_section(self):
        app = self.app()
        self.keys(app, "/", *"statusline.blocks", ENTER, ENTER)
        self.assertEqual(self.active(), "Advanced")
        self.assertFalse(app.searching())
        self.assertIsNone(app.editor)
        self.assertEqual(app.current().key, "statusline.blocks")

    def test_clicking_a_status_line_block_selects_it(self):
        app = self.open_statusline()
        line = next(
            n
            for n, text in enumerate(self.frame().split("\r\n"), 1)
            if "[x] Repo" in text
        )
        app.feed(f"\x1b[<0;5;{line}M")
        self.assertEqual(app.current().key, "statusline.blocks")
        self.assertEqual(app.statusline_index, 2)

    def test_probe_reads_real_git_repo_worktree_style_and_usage_cache(self):
        root = self.path.parent
        repo = root / "demo-repo"
        repo.mkdir()
        git_env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        subprocess.run(
            ["git", "-C", str(repo), "init", "-q", "-b", "feat/demo"],
            check=True,
            env=git_env,
        )
        subprocess.run(
            ["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "init"],
            check=True,
            env=git_env,
        )
        wt = root / "wt-demo"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/wt", str(wt)],
            check=True,
            env=git_env,
        )
        home = root / "probe-home"
        (home / ".claude/coordinator").mkdir(parents=True)
        (home / ".claude/settings.json").write_text('{"outputStyle":"terse"}\n')
        now = time.time()
        week = 7 * 86400
        (home / ".claude/coordinator/usage-cache.json").write_text(
            '{"gemini_probed_at":%f,"limits":{"claude":[{"label":"Weekly","used":30,"reset":%f,"duration":%d,"observed":%f,"bucket_id":null,"quota_group":null}]}}'
            % (now, now + week / 2, week, now)
        )
        main_vals = self.view.probe_statusline_values(
            {"HOME": str(home)}, cwd=str(repo)
        )
        self.assertEqual(main_vals["repo"], "demo-repo")
        self.assertEqual(main_vals["worktree"], "")
        self.assertEqual(main_vals["branch"], "feat/demo")
        self.assertEqual(main_vals["style"], "terse")
        self.assertIn("C 30%", main_vals["usage"])
        p = self.view.usage_data.PALETTE
        self.assertIn(f"{p['claude']}C", main_vals["usage_preview"])
        self.assertIn(f"{p['good']}30%", main_vals["usage_preview"])
        plain_vals = self.view.probe_statusline_values(
            {"HOME": str(home), "NO_COLOR": "1"}, cwd=str(repo)
        )
        self.assertEqual(plain_vals["usage_preview"], main_vals["usage"])

        wt_vals = self.view.probe_statusline_values({"HOME": str(home)}, cwd=str(wt))
        self.assertEqual(wt_vals["repo"], "demo-repo")
        self.assertEqual(wt_vals["worktree"], "wt-demo")
        self.assertEqual(wt_vals["branch"], "feat/wt")

    def test_enter_inside_status_line_keeps_selected_block(self):
        probes = []
        app = self.open_statusline()
        app.statusline_probe = lambda: probes.append(1) or dict(self.preview_values)
        self.keys(app, DOWN, DOWN, ENTER)
        self.assertEqual(app.statusline_index, 2)
        self.assertEqual(probes, [])
        self.env["ORCH_STATUSLINE_BLOCKS"] = "repo,model"
        app = self.open_statusline()
        self.keys(app, DOWN, ENTER)
        self.assertEqual(app.statusline_index, 1)
        self.assertEqual(app.status, "")

    def test_s_saves_after_fixing_a_temporarily_broken_file(self):
        app = self.open_statusline()
        self.keys(app, " ")
        self.path.write_text("[pr\n")
        app.load()
        self.assertIn("invalid TOML", app.error)
        self.path.write_text(self.TEXT)
        self.keys(app, "s")
        self.assertEqual(
            self.saved("statusline.blocks"),
            ["context", "repo", "worktree", "branch", "style", "usage"],
        )
        self.assertFalse(app.pending)

    def test_r_on_broken_file_keeps_pending_edit_and_shows_error(self):
        self.path.write_text('[statusline]\nblocks = ["repo", "model"]\n')
        app = self.open_statusline()
        self.keys(app, " ")
        self.path.write_text("[pr\n")
        self.keys(app, "r")
        self.assertIn(s.BY_KEY["statusline.blocks"], app.pending)
        self.assertIn("ERROR:", app.status)

    def test_saving_alternate_orch_config_leaves_default_cache_untouched(self):
        default_cfg = self.home / ".claude/orchestration.toml"
        default_cfg.parent.mkdir(parents=True, exist_ok=True)
        default_cfg.write_text('[statusline]\nblocks = ["model"]\n')
        cache = self.home / ".claude/coordinator/statusline-blocks"
        cache.parent.mkdir(parents=True, exist_ok=True)
        sentinel = "# sentinel\nmodel\n"
        cache.write_text(sentinel)

        alt_cfg = self.path.parent / "alt.toml"
        alt_cfg.write_text('[statusline]\nblocks = ["model"]\n')
        self.path = alt_cfg
        self.env["ORCH_CONFIG"] = str(alt_cfg)

        app = self.open_statusline()
        self.keys(app, " ", "s")
        self.assertEqual(self.saved("statusline.blocks"), [])
        self.assertEqual(cache.read_text(), sentinel)

        self.keys(app, " ", "q", "a")
        self.assertEqual(self.saved("statusline.blocks"), ["model"])
        self.assertEqual(cache.read_text(), sentinel)

    def test_search_shows_empty_statusline_blocks_as_empty_not_automatic(self):
        self.path.write_text("[statusline]\nblocks = []\n")
        app = self.app()
        self.keys(app, "/", *"statusline.blocks")
        frame = self.frame()
        self.assertIn("(empty) >", frame)
        self.assertNotIn("automatic >", frame)


if __name__ == "__main__":
    unittest.main()
