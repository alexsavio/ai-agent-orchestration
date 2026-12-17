import fcntl
import json
import os
import tempfile
from unittest.mock import patch

from test_support import IsolatedTestCase

import agent_order as panel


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
        panel.watch_pass()
        self.rpc.assert_called_with("workspace.move_block", workspace_ids=expected)

    def test_rejected_move_can_be_canceled(self):
        editor = panel.Editor(None)
        self.rpc.side_effect = [{"snapshot": self.data}, {}, RuntimeError("closed"), {}]
        editor.feed("j\r")
        self.assertFalse(editor.closing)
        self.rpc.assert_called_with("agent.view.clear", source=panel.VIEW["source"])
        editor.feed("q")
        self.assertFalse(panel.order_path().exists())

    def test_popup_cancel_and_save_with_new_arrival(self):
        editor = panel.Editor(None)
        editor.feed("jq")
        self.assertFalse(panel.order_path().exists())
        editor = panel.Editor(None)
        editor.feed("\x1b[Bk")
        self.data["workspaces"].append({"workspace_id": "c"})
        self.data["panes"].append(dict(workspace_id="c", tokens=dict(role="architect")))
        editor.feed("\r")
        self.assertEqual(
            json.loads(panel.order_path().read_text())["order"], ["b", "a", "c"]
        )

    def test_background_work_skips_inactive_and_busy_sessions(self):
        panel.watch_pass()
        panel.order_path().write_text("{}")
        with panel.order_path().with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            panel.watch_pass()
        self.rpc.assert_not_called()
