"""Background trigger, persisted state and doctor advisor lookup for the update popup."""

import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import question_remind
import todo_popup
import update_check

WATCHERS = Path(__file__).resolve().parent
ROOT = WATCHERS.parents[1]
VIEW = WATCHERS.parent / "update-view.py"
PLUGIN = "combinaut.update"
TOKEN_ENV = "ORCH_UPDATE_POPUP_TOKEN"
STEM = "update-popup"
NAME = "update popup"
CHECK_INTERVAL_S = 900
ADVISOR_FRESH_S = 120
OPEN_RETRY_S = 300
DOCTOR_S = 20
OPENED = question_remind.OPENED
ALREADY_OPEN = question_remind.ALREADY_OPEN
BUSY = 75


def configure_popup(view=VIEW):
    todo_popup.configure(view, PLUGIN, TOKEN_ENV, STEM, NAME)


def state_dir(environ=None):
    env = os.environ if environ is None else environ
    if env.get("ORCH_UPDATE_POPUP_DIR"):
        return Path(env["ORCH_UPDATE_POPUP_DIR"]).expanduser()
    home = Path(env.get("HOME") or Path.home())
    return home / ".claude/coordinator/update-popup"


def state_path(environ=None):
    return state_dir(environ) / "update.json"


@contextlib.contextmanager
def state_lock(environ=None):
    folder = state_dir(environ)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "update.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield folder / "update.json"


def read_state(path):
    try:
        data = json.loads(Path(path).read_text())
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def write_state(path, data):
    question_remind.atomic_write(path, json.dumps(data, sort_keys=True))


def dismiss(sha, environ=None):
    if not sha:
        return
    with state_lock(environ) as path:
        data = read_state(path)
        data["dismissed_sha"] = sha
        data["shown_sha"] = sha
        write_state(path, data)
        question_remind.remind_path(path).unlink(missing_ok=True)


def schedule_remind(sha, until, environ=None):
    with state_lock(environ) as path:
        data = read_state(path)
        data["remind_seq"] = int(data.get("remind_seq") or 0) + 1
        data.pop("open_failed_at", None)
        if sha:
            data["shown_sha"] = sha
            if data.get("dismissed_sha") == sha:
                data["dismissed_sha"] = ""
        write_state(path, data)
        question_remind.write_remind(path, until)


def clear_remind(environ=None):
    with state_lock(environ) as path:
        question_remind.remind_path(path).unlink(missing_ok=True)


def mark_shown(sha, environ=None):
    if not sha:
        return
    with state_lock(environ) as path:
        data = read_state(path)
        if data.get("shown_sha") != sha:
            data["shown_sha"] = sha
            write_state(path, data)


def update_note_line(version, count, now=None):
    now = time.time() if now is None else now
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    noun = "change" if count == 1 else "changes"
    return f"- {stamp}: orch updated to {version}: {count} {noun}"


def append_update_note(line, environ=None):
    env = os.environ if environ is None else environ
    home = Path(env.get("HOME") or Path.home())
    notes = home / ".claude/coordinator/notes.md"
    notes.parent.mkdir(parents=True, exist_ok=True)
    with (notes.parent / "notes.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prefix = ""
        try:
            existing = notes.read_bytes()
            if existing and not existing.endswith(b"\n"):
                prefix = "\n"
        except FileNotFoundError:
            pass
        fd = os.open(notes, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            data = (prefix + line + "\n").encode()
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)


def notify_coordinator(line, environ=None):
    import peer_binding

    env = os.environ if environ is None else environ
    home = Path(env.get("HOME") or Path.home())
    target = home / ".claude/coordinator/watchers/bindings/coordinator.json"
    try:
        with _patched_environ(dict(env)):
            sock_path, token = peer_binding.binding(target)
            peer_binding.send_to_socket(sock_path, token, line)
        return True
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(
            f"update-popup: coordinator delivery failed: {type(error).__name__}",
            file=sys.stderr,
            flush=True,
        )
        return False


def record_completed_update(repo, count, environ=None, now=None):
    version = update_check.git(repo, "describe", "--tags", "--always")
    line = update_note_line(version, count, now=now)
    append_update_note(line, environ=environ)
    notify_coordinator(line, environ=environ)
    return line


def cached_advice(environ=None, sha="", now=None, clone=None):
    if not sha:
        return None
    now = time.time() if now is None else now
    advisor = read_state(state_path(environ)).get("advisor")
    saved_clone = advisor.get("clone") if isinstance(advisor, dict) else None
    if (
        isinstance(advisor, dict)
        and advisor.get("sha") == sha
        and (clone is None or not saved_clone or saved_clone == str(clone))
        and isinstance(advisor.get("at"), (int, float))
        and now - advisor["at"] <= ADVISOR_FRESH_S
        and isinstance(advisor.get("models"), list)
        and isinstance(advisor.get("tools"), list)
    ):
        return {"models": list(advisor["models"]), "tools": list(advisor["tools"])}
    return None


def parse_doctor_json(raw):
    try:
        checks = json.loads(raw).get("checks")
    except ValueError:
        return {"models": [], "tools": []}
    if not isinstance(checks, dict):
        return {"models": [], "tools": []}
    models, tools = [], []
    for name, item in checks.items():
        if not isinstance(item, dict):
            continue
        if name.endswith(" models"):
            seen = set()
            message = str(item.get("message") or "")
            reasons = {
                (m[1], m[2]): m[3]
                for m in re.finditer(
                    r"([a-z0-9_.]+)\s*→\s*(\S+?)\s*\(([^()]+)\)", message
                )
            }
            for change in item.get("changes") or ():
                if (
                    isinstance(change, dict)
                    and change.get("key")
                    and change.get("current")
                    and change.get("model")
                ):
                    key = str(change["key"])
                    target = str(change["model"])
                    seen.add((key, target))
                    why = (
                        f" ({reasons[(key, target)]})"
                        if (key, target) in reasons
                        else ""
                    )
                    models.append(f"{key}: {change['current']} → {target}{why}")
            for match in re.finditer(
                r"([a-z0-9_.]+)\s*→\s*(\S+?)(?:\s*\(([^()]+)\))?(?:\.(?=\s|$)|$)",
                message,
            ):
                pair = (match[1], match[2])
                if pair not in seen:
                    seen.add(pair)
                    why = f" ({match[3]})" if match[3] else ""
                    models.append(f"{match[1]} → {match[2]}{why}")
        command = item.get("command")
        if (
            isinstance(command, list)
            and command
            and all(isinstance(x, str) for x in command)
        ):
            tools.append(
                {
                    "tool": name.removesuffix(" version"),
                    "message": str(item.get("message") or "").rstrip("."),
                    "command": command,
                }
            )
    return {"models": models, "tools": tools}


def doctor_advice(environ=None, runs=None, timeout=DOCTOR_S):
    env = dict(os.environ if environ is None else environ)
    runs = runs or update_check.Runs()
    try:
        proc = runs.start(
            [sys.executable, str(ROOT / "orch-doctor"), "--json", "--advisor"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            env=env,
            start_new_session=True,
        )
    except (OSError, RuntimeError):
        return {"models": [], "tools": []}
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        update_check.end_group(proc)
        proc.stdout.close()
        return {"models": [], "tools": []}
    except BaseException:
        update_check.end_group(proc)
        proc.stdout.close()
        raise
    finally:
        runs.done(proc)
    return parse_doctor_json(out)


def resolve_settings(environ):
    lib_dir = str(ROOT / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    import orch_settings

    try:
        values = orch_settings.resolved_global(
            orch_settings.config_path(environ), environ
        )
    except (orch_settings.ConfigError, OSError):
        if "ORCH_REPO_PATH" not in environ:
            return None, False
        values = {}
    enabled = environ.get(
        "ORCH_HERDR_UPDATE_POPUP", values.get("ORCH_HERDR_UPDATE_POPUP", "1")
    )
    repo = environ.get("ORCH_REPO_PATH") or values.get("ORCH_REPO_PATH") or ""
    home = Path(environ.get("HOME") or Path.home())
    clone = Path(repo).expanduser() if repo else home / ".claude/ai-agent-orchestration"
    return clone, enabled != "0"


def process_signature(pid):
    try:
        result = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "lstart=", "-o", "command="],
            capture_output=True,
            text=True,
            timeout=1,
        )
        parts = result.stdout.strip().split(maxsplit=5)
        if len(parts) != 6:
            return None
        return {"started": " ".join(parts[:5]), "command": parts[5]}
    except (OSError, subprocess.TimeoutExpired):
        return None


def record_live(record):
    return (
        record is not None
        and isinstance(record.get("identity"), dict)
        and process_signature(record["pid"]) == record["identity"]
    )


def own_popup_open(own_paths):
    return any(
        record_live(todo_popup.read_record(candidate)) for candidate in own_paths
    )


def other_popup_candidates(own_paths):
    seen = set(own_paths)
    for own_path in own_paths:
        suffix = own_path.name.removeprefix(todo_popup.STEM)
        patterns = [(own_path.parent, f"*-popup{suffix}")]
        if own_path.parent.name == todo_popup.PLUGIN:
            patterns.append((own_path.parent.parent, f"*/*-popup{suffix}"))
        for base, pattern in patterns:
            if not base.is_dir():
                continue
            for candidate in base.glob(pattern):
                if candidate not in seen:
                    seen.add(candidate)
                    yield candidate


def other_popup_open(own_paths):
    if any(
        record_live(todo_popup.read_record(candidate))
        for candidate in other_popup_candidates(own_paths)
    ):
        return True
    try:
        panes = todo_popup.rpc("pane.list", {}).get("result", {}).get("panes", [])
    except (OSError, ValueError, KeyError):
        return False
    return any(
        isinstance(row, dict)
        and (row.get("placement") in ("popup", "overlay") or bool(row.get("is_popup")))
        for row in panes
    )


def open_if_free(environ=None, *, configure=configure_popup):
    env = dict(os.environ if environ is None else environ)
    with contextlib.ExitStack() as stack:
        if environ is not None:
            stack.enter_context(_patched_environ(env))
        configure()
        own_paths = todo_popup.pidfiles()
        path = todo_popup.pidfile()
        with path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return BUSY
            if own_popup_open(own_paths):
                return ALREADY_OPEN
            if other_popup_open(own_paths):
                return BUSY
            token = uuid.uuid4().hex
            command = [
                os.environ.get("HERDR_BIN_PATH", "herdr"),
                "plugin",
                "pane",
                "open",
                "--plugin",
                todo_popup.PLUGIN,
                "--entrypoint",
                "view",
                "--env",
                f"{todo_popup.TOKEN_ENV}={token}",
            ]
            opened_at = time.time()
            while True:
                try:
                    result = subprocess.run(
                        command, capture_output=True, text=True, timeout=5, check=False
                    )
                except (OSError, subprocess.SubprocessError):
                    return 1
                try:
                    error = json.loads(result.stdout or result.stderr or "{}").get(
                        "error", {}
                    )
                except ValueError:
                    error = {}
                message = (result.stdout + result.stderr).lower()
                if (
                    (result.returncode or error)
                    and "--env" in command
                    and (
                        "env" in message
                        or re.search(
                            r"unknown[ _]+(?:parameter|field|option|argument)", message
                        )
                    )
                ):
                    command = command[:-2]
                    continue
                if error.get("code") == "ui_busy":
                    return BUSY
                if result.returncode or error:
                    return result.returncode or 1
                break
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                for candidate in own_paths:
                    record = todo_popup.read_record(candidate)
                    if record and (
                        record.get("token") == token
                        or todo_popup.registered_after(record, opened_at)
                    ):
                        return OPENED
                time.sleep(0.05)
            return 1


@contextlib.contextmanager
def _patched_environ(environ):
    before = os.environ.copy()
    os.environ.clear()
    os.environ.update(environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


def popup_state(environ):
    env = dict(os.environ if environ is None else environ)
    with _patched_environ(env):
        configure_popup()
        own_paths = todo_popup.pidfiles()
        if own_popup_open(own_paths):
            return "own"
        if other_popup_open(own_paths):
            return "other"
        return "free"


def watch_pass(environ=None, now=None, check_interval=CHECK_INTERVAL_S):
    env = dict(os.environ if environ is None else environ)
    if env.get("HERDR_ENV") != "1" or not env.get("HERDR_SOCKET_PATH"):
        return
    clone, enabled = resolve_settings(env)
    if not enabled or clone is None:
        return
    now = time.time() if now is None else float(now)
    with state_lock(env) as path:
        data = read_state(path)
        checked_at = data.get("checked_at")
        current_range = data.get("current_range")
        need_fetch = not isinstance(checked_at, (int, float)) or (
            now - checked_at >= check_interval
        )
    if need_fetch:
        fetched = update_check.inspect_clone(
            clone,
            fetch=True,
            shown=update_check.POPUP_SHOWN,
            current_range=current_range,
            environ=env,
        )
        with state_lock(env) as path:
            data = read_state(path)
            data["checked_at"] = now
            if fetched["offer"]:
                data["available_sha"] = fetched["update_sha"]
                data.pop("current_range", None)
            elif fetched["current"]:
                data["available_sha"] = ""
                data["current_range"] = fetched["current_range"]
                question_remind.remind_path(path).unlink(missing_ok=True)
            write_state(path, data)
    with state_lock(env) as path:
        data = read_state(path)
        available = str(data.get("available_sha") or "")
    if not available:
        return
    local = update_check.inspect_clone(
        clone, fetch=False, shown=update_check.POPUP_SHOWN, environ=env
    )
    if not local["offer"]:
        if local["current"]:
            with state_lock(env) as path:
                data = read_state(path)
                data["available_sha"] = ""
                data["current_range"] = local["current_range"]
                write_state(path, data)
                question_remind.remind_path(path).unlink(missing_ok=True)
        return
    available = local["update_sha"]
    with state_lock(env) as path:
        data = read_state(path)
        if data.get("available_sha") != available:
            data["available_sha"] = available
            write_state(path, data)
        shown = str(data.get("shown_sha") or "")
        dismissed = str(data.get("dismissed_sha") or "")
        failed_at = data.get("open_failed_at")
        seq_before = data.get("remind_seq")
    open_backed_off = (
        isinstance(failed_at, (int, float)) and 0 <= now - failed_at < OPEN_RETRY_S
    )
    if available == dismissed:
        return
    if available != shown:
        if open_backed_off or popup_state(env) != "free":
            return
        advice = cached_advice(env, available, now, clone)
        if advice is None:
            advice = doctor_advice(env)
            with state_lock(env) as path:
                data = read_state(path)
                data["advisor"] = {
                    "clone": str(clone),
                    "sha": available,
                    "at": now,
                    **advice,
                }
                write_state(path, data)
        try:
            status = open_if_free(env)
        except (OSError, subprocess.SubprocessError):
            status = 1
        with state_lock(env) as path:
            data = read_state(path)
            if status == OPENED:
                data["shown_sha"] = available
                data.pop("open_failed_at", None)
                write_state(path, data)
                if data.get("remind_seq") == seq_before:
                    question_remind.remind_path(path).unlink(missing_ok=True)
            elif status != ALREADY_OPEN:
                data["open_failed_at"] = now
                write_state(path, data)
        return
    if open_backed_off or not question_remind.remind_path(state_path(env)).is_file():
        return

    def opener(_slug, _target):
        with state_lock(env) as locked:
            remind_file = question_remind.remind_path(locked)
            try:
                due_until = float(remind_file.read_text())
            except (OSError, ValueError):
                remind_file.unlink(missing_ok=True)
                return OPENED
            if due_until > now:
                return OPENED
            due_seq = read_state(locked).get("remind_seq")
        state = popup_state(env)
        if state == "other":
            return BUSY
        if state == "free":
            advice = cached_advice(env, available, now, clone)
            if advice is None:
                advice = doctor_advice(env)
                with state_lock(env) as locked:
                    current = read_state(locked)
                    current["advisor"] = {
                        "clone": str(clone),
                        "sha": available,
                        "at": now,
                        **advice,
                    }
                    write_state(locked, current)
        try:
            status = open_if_free(env)
        except (OSError, subprocess.SubprocessError):
            status = 1
        with state_lock(env) as locked:
            current = read_state(locked)
            remind_file = question_remind.remind_path(locked)
            if status in (OPENED, ALREADY_OPEN):
                if "open_failed_at" in current:
                    current.pop("open_failed_at", None)
                    write_state(locked, current)
                if current.get("remind_seq") == due_seq:
                    remind_file.unlink(missing_ok=True)
            else:
                current["open_failed_at"] = now
                write_state(locked, current)
        return status

    question_remind.reopen_due(state_dir(env), now, opener, suffix=".json")
