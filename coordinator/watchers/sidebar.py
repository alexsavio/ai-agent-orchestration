"""One renderer per Herdr socket."""

import fcntl
import os
import select
import signal
import subprocess
import sys
import time

import agent_order
import sidebar_layout
import sidebar_rows
import sidebar_tabbar
from sidebar_states import FRAME_SECONDS, Activity

REFRESH_SECONDS = 1
ORDER_SECONDS = 5
SOCKET_GRACE_SECONDS = 30
HANDOFF_SECONDS = 8
START_SECONDS = 5
POLL_SECONDS = 0.1
ERROR_LIMIT = 1024
WRITE_BUDGET = 64
SOURCE = agent_order.VIEW["source"]
STOP_ERRORS = ("plugin_disabled", "plugin_not_found", "server is shutting down")
LSOF = "/usr/sbin/lsof" if sys.platform == "darwin" else "lsof"


def patch(target, desired):
    current = {
        k: v for k, v in target.get("tokens", {}).items() if k.startswith("side_")
    }
    return {
        k: desired.get(k)
        for k in current.keys() | desired.keys()
        if current.get(k) != desired.get(k)
    }


class Renderer:
    def __init__(self):
        self.activity = {}
        self.next_order = 0
        self.cursor = 0
        self.next_refresh = 0

    def rows(self, snapshot, groups, options, now):
        tabs = {t["tab_id"]: t["label"] for t in snapshot["tabs"]}
        labels = {p["pane_id"]: p.get("label") for p in snapshot["panes"]}
        live = {}
        icons = {}
        seen = set()
        agents = snapshot["agents"]
        owners = [
            groups.owners.get(a["workspace_id"], a["workspace_id"]) for a in agents
        ]
        for index, agent in enumerate(agents):
            terminal = agent["terminal_id"]
            activity = live[terminal] = self.activity.get(terminal, Activity(now))
            status = activity.update(agent, now, options)
            key = agent["workspace_id"]
            owner = owners[index]
            gap = index + 1 < len(owners) and owners[index + 1] != owner
            first = owner not in seen
            tab = tabs.get(agent["tab_id"])
            row = sidebar_rows.tokens(
                agent,
                groups,
                tab,
                status,
                now,
                options,
                first,
                gap,
                labels.get(agent["pane_id"]),
            )
            seen.add(owner)
            icons.setdefault(key, {k: v for k, v in row.items() if k.endswith("_icon")})
            yield "pane", agent, row
        self.activity = live
        for space in snapshot["workspaces"]:
            yield "workspace", space, icons.get(space["workspace_id"], {})

    def paint(self, rows):
        rows = list(rows)
        if not rows:
            return
        sent = 0
        for _ in rows:
            kind, target, desired = rows[self.cursor % len(rows)]
            self.cursor = (self.cursor + 1) % len(rows)
            changes = patch(target, desired)
            if changes:
                field = kind + "_id"
                agent_order.call(
                    kind + ".report_metadata",
                    source=SOURCE,
                    tokens=changes,
                    **{field: target[field]},
                )
                sent += 1
                if sent >= WRITE_BUDGET:
                    break

    def tick(self, now):
        path = agent_order.order_path()
        if now >= self.next_order:
            agent_order.apply()
            self.next_order = now + ORDER_SECONDS
        snapshot = agent_order.call("session.snapshot")["snapshot"]
        groups = agent_order.Groups(snapshot, agent_order.read_state(path))
        options = sidebar_rows.settings(groups.options)
        self.paint(self.rows(snapshot, groups, options, now))
        if now >= self.next_refresh:
            self.next_refresh = now + REFRESH_SECONDS
            try:
                sidebar_tabbar.publish(
                    sidebar_tabbar.compose(snapshot["panes"], options)
                )
            except OSError as error:
                log_error(error)
        working = any(item.status == "working" for item in self.activity.values())
        return FRAME_SECONDS if working and options["animate"] else REFRESH_SECONDS


def refresh_layout(options):
    if sidebar_layout.configure(options):
        agent_order.call("server.reload_config")


def log_error(error):
    path = agent_order.order_path().with_suffix(".error")
    try:
        agent_order.atomic_write(path, f"{type(error).__name__}: {error}"[:ERROR_LIMIT])
    except OSError as failure:
        print(failure, file=sys.stderr)


def run(generation):
    ready = False
    disconnected = None
    renderer = Renderer()
    lock = agent_order.order_path().with_suffix(".renderer")
    while True:
        try:
            if lock.read_text() != generation:
                return
        except FileNotFoundError:
            return
        now = time.monotonic()
        try:
            delay = renderer.tick(now)
        except (FileNotFoundError, ConnectionRefusedError) as error:
            if disconnected is None:
                disconnected = now
                log_error(error)
            if now - disconnected >= SOCKET_GRACE_SECONDS:
                return
            delay = REFRESH_SECONDS
        except Exception as error:
            if isinstance(error, RuntimeError) and any(
                code in str(error) for code in STOP_ERRORS
            ):
                return
            log_error(error)
            delay = ORDER_SECONDS if ready else REFRESH_SECONDS
        else:
            disconnected = None
            if not ready:
                os.write(sys.stdout.fileno(), b"1")
                ready = True
        time.sleep(delay)


def retire_unmarked_renderer(path):
    # Only the same user's renderer holding this socket's unmarked lock qualifies.
    holders = subprocess.run(
        [LSOF, "-t", "-a", "-u", str(os.getuid()), str(path)],
        capture_output=True,
        text=True,
        timeout=1,
    )
    for value in holders.stdout.splitlines():
        pid = int(value)
        if pid <= 1 or pid == os.getpid():
            continue
        command = subprocess.run(
            ["ps", "-ww", "-p", value, "-o", "command="],
            capture_output=True,
            text=True,
            timeout=1,
        ).stdout.strip()
        if command.endswith("/coordinator/watchers/sidebar.py --render"):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            return


def try_lock(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def claim(lock):
    generation = os.urandom(16).hex()
    if not try_lock(lock):
        deadline = time.monotonic() + HANDOFF_SECONDS
        if os.fstat(lock.fileno()).st_size:
            os.pwrite(lock.fileno(), generation.encode(), 0)
        else:
            retire_unmarked_renderer(lock.name)
        while not try_lock(lock):
            if time.monotonic() >= deadline:
                raise TimeoutError("Sidebar renderer did not release its lock")
            time.sleep(POLL_SECONDS)
    os.pwrite(lock.fileno(), generation.encode(), 0)
    return generation


def configure():
    groups = agent_order.apply() or agent_order.load(agent_order.order_path())
    refresh_layout(sidebar_rows.settings(groups.options))


def recover():
    try:
        child = start(recovery=True)
        if child is not None:
            child.wait()
    except Exception as error:
        log_error(error)


def start(recovery=False):
    path = agent_order.order_path()
    with path.with_suffix(".start").open("a") as starter:
        if not try_lock(starter):
            raise RuntimeError("Sidebar startup already in progress")
        lease = path.with_suffix(".renderer")
        lease.touch(exist_ok=True)
        with lease.open("r+") as lock:
            if recovery:
                if not try_lock(lock):
                    return
                plugins = agent_order.call("plugin.list")["plugins"]
                if not any(
                    p["plugin_id"] == agent_order.PLUGIN and p["enabled"]
                    for p in plugins
                ):
                    return
            configure()
            generation = claim(lock)
            child = subprocess.Popen(
                [sys.executable, __file__, "--render", generation],
                pass_fds=(lock.fileno(),),
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            with child.stdout:
                readable, _, _ = select.select([child.stdout], [], [], START_SECONDS)
                if readable and child.stdout.read(1) == b"1" and child.poll() is None:
                    return child
            child.kill()
            child.wait()
            raise RuntimeError("Sidebar renderer did not complete its first frame")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--render"]:
        run(sys.argv[2])
    elif sys.argv[1:2] == ["--configure"]:
        configure()
    else:
        start()
