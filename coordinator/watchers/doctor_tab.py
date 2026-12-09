"""Doctor popup state, and the independent process that installs a confirmed batch."""

import concurrent.futures
import fcntl
import json
import os
import queue
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import update_check


def run_batch(commands):
    failed = False
    for command in commands:
        print("$ " + shlex.join(command), flush=True)
        try:
            proc = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, start_new_session=True
            )
            try:
                code = proc.wait(timeout=600)
                print(f"[exit {code}]", flush=True)
                failed |= code != 0
            except subprocess.TimeoutExpired:
                update_check.end_group(proc)
                print("[timed out after 600 seconds]", flush=True)
                failed = True
        except OSError as error:
            print(f"[failed to start: {error.strerror}]", flush=True)
            failed = True
    print("Updates finished.", flush=True)
    return int(failed)


def start_batch(folder, commands):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "updates.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryFile(mode="w+") as plan:
            json.dump(commands, plan)
            plan.seek(0)
            fd = os.open(
                folder / "updates.log", os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600
            )
            with os.fdopen(fd, "w") as log:
                return subprocess.Popen(
                    [sys.executable, __file__],
                    pass_fds=(lock.fileno(),),
                    stdin=plan,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )


if __name__ == "__main__":
    sys.exit(run_batch(json.load(sys.stdin)))

import orch_doctor as doctor  # noqa: E402


def state_folder(environ):
    return (
        Path(
            environ.get("XDG_STATE_HOME")
            or Path(environ.get("HOME") or Path.home()) / ".local/state"
        )
        / "orch-doctor"
    )


class DoctorTab:
    def __init__(self, environ):
        self.env = environ
        self.runs = update_check.Runs()
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.events = queue.SimpleQueue()
        self.results = {}
        self.advice = ""
        self.notice = ""
        self.mode = ""
        self.index = 0
        self.scroll = 0
        self.process = None
        self.folder = state_folder(environ)
        self.log = ""
        self.ctx = None
        self.asking = False

    def open(self):
        self.mode = ""
        self.scroll = 0
        self.poll()
        if self.job or self.process:
            return
        self.asking = False
        self.ctx = doctor.Context(self.env, self.runs)
        self.results = {}
        self.advice = self.notice = ""
        self.job = self.pool.submit(
            doctor.inspect, self.ctx, lambda n, r: self.events.put((n, r))
        )

    def close(self):
        self.runs.close()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def poll(self):
        changed = False
        while not self.events.empty():
            name, result = self.events.get()
            self.results[name] = result
            changed = True
        if self.job and self.job.done():
            try:
                found = self.job.result()
                if isinstance(found, doctor.Result):
                    self.advice = found.message
                else:
                    self.results = found[0]
            except Exception as error:
                self.notice = f"Doctor failed ({type(error).__name__})."
            self.job = None
            changed = True
        if self.process and self.process.poll() is not None:
            self.process = None
            self.notice = "Update batch finished. Reopen Doctor to check versions."
            changed = True
        if self.ctx:
            try:
                with (self.folder / "updates.log").open("rb") as stream:
                    stream.seek(max(0, stream.seek(0, os.SEEK_END) - 32768))
                    log = stream.read().decode(errors="replace")
            except FileNotFoundError:
                log = ""
            except OSError:
                log = "Cannot read the tool update log."
            changed |= log != self.log
            self.log = log
        return changed

    def changes(self):
        return [c for r in self.results.values() for c in r.changes]

    def commands(self):
        return [r.command for r in self.results.values() if r.command]

    def lines(self):
        if self.mode == "update":
            lines = ["Run all pending tool updates in this order:", ""]
            for command in self.commands():
                lines.append("$ " + shlex.join(command))
                if "--handoff" in command:
                    agents = self.results.get("Herdr")
                    lines.append(
                        "Herdr will hand off the running session. "
                        + (
                            agents.message
                            if agents and agents.ok
                            else "Agents may be live."
                        )
                    )
            return lines
        if self.mode == "models":
            return ["Choose one model change:", ""] + [
                ("> " if n == self.index else "  ")
                + f"{c['key']}: {c['current']} → {c['model']}"
                for n, c in enumerate(self.changes())
            ]
        if self.mode == "log":
            return self.log.splitlines() or ["Waiting for tool output…"]
        lines = []
        for name, result in self.results.items():
            lines.append(
                f"{'ok' if result.ok else 'problem'}  {name}: {result.message}"
            )
            if result.command:
                lines.append("    " + shlex.join(result.command))
        if self.job:
            lines.append(
                "Asking Claude…" if self.results and self.asking else "Checking…"
            )
        if self.advice:
            lines += ["", "AI suggestions", *self.advice.splitlines()]
        if self.notice:
            lines += ["", self.notice]
        return lines or ["Checking…"]

    def hint(self):
        if self.mode == "update":
            return "Enter run all · Esc back · ↑↓ scroll"
        if self.mode == "models":
            return "↑↓ choose · Enter confirm · Esc back"
        if self.mode == "log":
            return "↑↓ scroll · Esc back"
        actions = []
        if self.ctx and doctor.ai_enabled(self.ctx):
            actions.append("i Ask AI")
        if self.changes():
            actions.append("m models")
        if self.commands():
            actions.append("u preview updates")
        if self.log:
            actions.append("l update log")
        actions.append("a Apply")
        return " · ".join([*actions, "↑↓ scroll", "←→ tabs", "q close"])

    def escape(self):
        if self.mode:
            self.mode = ""
            self.scroll = 0
            return True
        return False

    def key(self, key, app):
        if key in ("up", "down"):
            step = 1 if key == "down" else -1
            if self.mode == "models":
                self.index = min(max(0, self.index + step), len(self.changes()) - 1)
            else:
                self.scroll = max(0, self.scroll + step)
            return True
        if self.mode == "update" and key in ("\r", "\n"):
            try:
                self.process = start_batch(self.folder, self.commands())
                for result in self.results.values():
                    result.command = []
                self.mode = "log"
            except OSError as error:
                self.notice = (
                    "Another update batch is running."
                    if isinstance(error, BlockingIOError)
                    else f"Could not start updates: {error.strerror}"
                )
                self.mode = ""
            self.scroll = 0
        elif self.mode == "models" and key in ("\r", "\n"):
            change = self.changes()[self.index]
            setting = doctor.settings.BY_KEY[change["key"]]
            app.load()
            current = doctor.Context(self.env).values.get(setting.env)
            if current == change["current"]:
                self.notice = app.save(setting, change["model"], app.value(setting))
                if not self.notice and setting in app.pending:
                    app.status = (
                        f"{setting.key} is ready to apply. {app.status}".rstrip()
                    )
            else:
                self.notice = "Model changed since diagnosis. Reopen Doctor."
            self.mode = ""
            self.scroll = 0
        elif self.mode:
            return key != "q"
        elif key == "i" and not self.job and self.ctx and doctor.ai_enabled(self.ctx):
            self.ctx = doctor.Context(self.env, self.runs)
            self.asking = True
            self.job = self.pool.submit(doctor.ask_ai, self.ctx, dict(self.results))
        elif key == "m" and not self.job and self.changes():
            self.mode, self.index, self.scroll = "models", 0, 0
        elif key == "u" and not self.job and self.commands() and not self.process:
            self.mode, self.scroll = "update", 0
        elif key == "l" and self.log:
            self.mode, self.scroll = "log", 0
        else:
            return False
        return True
