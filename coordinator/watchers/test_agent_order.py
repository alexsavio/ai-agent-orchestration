import fcntl
import json
import os
import tempfile
from collections import Counter
from unittest.mock import patch

from test_support import IsolatedTestCase

import agent_order as panel
import sidebar_rows


def snapshot(spaces, **roles):
    return {
        "workspaces": [
            {"workspace_id": key, "tokens": {"owner": owner}}
            for key, owner in spaces.items()
        ],
        "panes": [
            {"workspace_id": key, "tokens": {"role": role}}
            for key, role in roles.items()
        ],
    }


class AgentOrderTest(IsolatedTestCase):
    def test_groups_and_new_architect(self):
        data = snapshot(
            dict(
                worker="a", other="missing", b="b", a=None, c=None, helper="b", top=None
            ),
            top="coordinator",
            **dict.fromkeys(["a", "b", "c"], "architect"),
        )
        groups = panel.Groups(data, {"order": ["gone", "a", "b"]})
        self.assertEqual(groups.order, ["a", "b", "c"])
        self.assertEqual(
            groups.spaces(), ["top", "a", "worker", "b", "helper", "c", "other"]
        )

        restored = snapshot(dict.fromkeys(groups.ids))
        restarted = panel.Groups(restored, groups.state())
        self.assertEqual(restarted.spaces(), groups.spaces())
        restored["workspaces"][0]["tokens"]["owner"] = "c"
        self.assertEqual(
            panel.Groups(restored, groups.state()).spaces()[-2:], ["worker", "other"]
        )

    def test_shortcuts_outside_groups_and_at_edges_do_not_activate(self):
        self.data["workspaces"].insert(0, {"workspace_id": "other"})
        for key, step in [("a", -1), ("b", 1), ("other", 1)]:
            os.environ["HERDR_WORKSPACE_ID"] = key
            panel.apply(step=step)
            self.rpc.assert_called_with("session.snapshot")
            self.assertFalse(panel.order_path().exists())

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        env = dict(HOME=home, HERDR_SOCKET_PATH="test", HERDR_WORKSPACE_ID="worker")
        self.enterContext(patch.dict(os.environ, env))
        panel.order_path().parent.mkdir()
        spaces = dict(a=None, b=None, worker="a")
        self.data = snapshot(spaces, a="architect", b="architect")
        self.rpc = self.enterContext(
            patch.object(panel, "call", return_value={"snapshot": self.data})
        )

    def test_worker_action_moves_group_and_survives_recycle(self):
        expected = ["b", "a", "worker"]
        panel.apply(step=1)
        self.rpc.assert_called_with("workspace.move_block", workspace_ids=expected)
        self.rpc.reset_mock()
        self.data["panes"].clear()
        panel.apply()
        self.rpc.assert_called_with("workspace.move_block", workspace_ids=expected)

    def test_first_pass_pins_coordinator_and_saves_current_architect_sequence(self):
        self.data["workspaces"].reverse()
        self.data["workspaces"].append({"workspace_id": "top"})
        self.data["panes"].append(
            dict(workspace_id="top", tokens=dict(role="coordinator"))
        )
        panel.apply()
        self.rpc.assert_any_call("agent.view.set", **panel.VIEW)
        self.rpc.assert_called_with(
            "workspace.move_block", workspace_ids=["top", "b", "a", "worker"]
        )
        self.assertEqual(
            json.loads(panel.order_path().read_text())["order"], ["b", "a"]
        )

    def test_automatic_colors_follow_moves_and_survive_restart(self):
        original = panel.apply().colors
        self.assertEqual(original, {"a": "Blue", "b": "Violet"})
        moved = panel.apply(step=1)
        self.assertEqual(moved.order, ["b", "a"])
        self.assertEqual(moved.colors, original)
        self.assertEqual(panel.load(panel.order_path()).colors, original)

    def test_migration_reserves_chosen_and_noncolliding_visible_colors(self):
        data = snapshot(dict.fromkeys("abc"), **dict.fromkeys("abc", "architect"))
        groups = panel.Groups(data, {"colors": {"b": "Blue"}})
        self.assertEqual(groups.colors, {"a": "Violet", "b": "Blue", "c": "Ochre"})
        groups.choose_colors({"c": "Blue"})
        self.assertEqual(groups.colors["b"], "Blue")
        self.assertEqual(groups.colors["c"], "Blue")
        self.assertEqual(groups.state()["chosen_colors"], ["b", "c"])

    def test_arrivals_use_free_colors_and_departures_release_them(self):
        keys = list("abcdefgh")
        full = panel.Groups(
            snapshot(dict.fromkeys(keys), **dict.fromkeys(keys, "architect")), {}
        )
        self.assertEqual(set(full.colors.values()), set(sidebar_rows.SWATCHES))
        keys.remove("b")
        keys.append("new")
        next_groups = panel.Groups(
            snapshot(dict.fromkeys(keys), **dict.fromkeys(keys, "architect")),
            full.state(),
        )
        expected = full.colors.copy()
        expected["new"] = expected.pop("b")
        self.assertEqual(next_groups.colors, expected)

    def test_overflow_uses_least_used_color_and_respects_coordinator(self):
        keys = [str(i) for i in range(2 * len(sidebar_rows.SWATCHES) - 1)]
        saved = {}
        for count in range(1, len(keys) + 1):
            spaces = dict.fromkeys(["top", *keys[:count]])
            data = snapshot(
                spaces, top="coordinator", **dict.fromkeys(keys[:count], "architect")
            )
            groups = panel.Groups(data, saved)
            usage = Counter(groups.colors.values())
            usage[sidebar_rows.swatch(groups, "top")] += 1
            counts = [usage[name] for name in sidebar_rows.SWATCHES]
            self.assertLessEqual(max(counts) - min(counts), 1)
            saved = groups.state()

    def test_popup_merges_color_edits_with_latest_saved_groups(self):
        popup = panel.apply()
        popup.choose_colors({"a": "Violet"})
        panel.apply(step=1)
        self.data["workspaces"].append({"workspace_id": "c"})
        self.data["panes"].append(dict(workspace_id="c", tokens=dict(role="architect")))
        current = panel.apply()
        current.choose_colors({"b": "Pink"})
        current = panel.apply(edited=current)
        result = panel.apply(edited=popup)
        self.assertEqual(result.order, ["b", "a", "c"])
        self.assertEqual(result.colors, {**current.colors, "a": "Violet"})
        self.assertEqual(result.state()["chosen_colors"], ["a", "b"])

    def test_second_save_does_not_replay_a_previous_color_edit(self):
        popup = panel.apply()
        popup.choose_colors({"a": "Pink"})
        popup = panel.apply(edited=popup)
        other = panel.load(panel.order_path())
        other.choose_colors({"a": "Green"})
        other.options["icons"] = "Off"
        panel.apply(edited=other)
        popup.options["bands"] = False
        merged = panel.apply(edited=popup)
        self.assertEqual(merged.colors["a"], "Green")
        self.assertEqual(merged.options["icons"], "Off")
        self.assertFalse(merged.options["bands"])

    def test_rejected_first_move_releases_view(self):
        self.rpc.side_effect = [{"snapshot": self.data}, {}, RuntimeError("closed"), {}]
        with self.assertRaises(RuntimeError):
            panel.apply()
        self.rpc.assert_called_with("agent.view.clear", source=panel.VIEW["source"])
        self.assertFalse(panel.order_path().exists())

    def test_owner_overrides_worktree_parent(self):
        data = snapshot(
            dict(main=None, other=None, linked=None),
            main="architect",
            other="architect",
        )
        for index in (0, 2):
            data["workspaces"][index]["worktree"] = dict(
                repo_key="demo", is_linked_worktree=index == 2
            )
        self.assertEqual(panel.Groups(data, {}).spaces(), ["main", "linked", "other"])
        data["workspaces"][2]["tokens"]["owner"] = "other"
        self.assertEqual(panel.Groups(data, {}).spaces(), ["main", "other", "linked"])

    def test_busy_sessions_skip_background_work(self):
        with panel.order_path().with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            panel.apply()
        self.rpc.assert_not_called()
