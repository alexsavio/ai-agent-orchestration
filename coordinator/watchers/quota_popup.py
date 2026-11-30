"""Trigger Herdr alerts for quota windows projected to run out before reset."""

import contextlib
import fcntl
import json
import os
import time
from pathlib import Path

import orch_settings
import todo_popup
import update_popup
import usage_data
from orch_settings import quota_state_path as state_path
from reminder_picker import remind_until

VIEW = Path(__file__).resolve().parent.parent / "quota-view.py"
PLUGIN = "combinaut.quota"
TOKEN_ENV = "ORCH_QUOTA_POPUP_TOKEN"
STEM = "quota-popup"
POLL_INTERVAL = 120
SETTING = "ORCH_HERDR_QUOTA_POPUP"


def configure_popup():
    todo_popup.configure(VIEW, PLUGIN, TOKEN_ENV, STEM, "quota alert")


@contextlib.contextmanager
def state_lock(env):
    path = state_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield path


def alert_settings(env):
    try:
        settings = orch_settings.resolved_global(orch_settings.config_path(env), env)
    except (orch_settings.ConfigError, OSError):
        return None
    return settings if settings[SETTING] != "0" else None


def window_ready(windows, key, now):
    if key not in windows:
        return True
    deadline = windows[key]["remind_at"]
    return deadline is not None and deadline <= now


def gemini_worker_groups(settings):
    groups = set()
    for setting in ("ORCH_GEMINI_WORKER_MODEL", "ORCH_GEMINI_SMART_MODEL"):
        model = settings[setting].lower()
        if model.startswith("gemini-"):
            groups.add(None)
        elif model.startswith(("claude-", "gpt-")):
            groups.add("Claude and GPT models")
    return groups


def worker_quota(provider, window, gemini_groups):
    return provider != "gemini" or window.quota_group in gemini_groups


def suggest_family(limits, enabled, provider, now, gemini_groups):
    headroom = {
        family: min(
            (
                100 - window.used
                for window in limits.get(family, ())
                if worker_quota(family, window, gemini_groups)
                and window.duration in (usage_data.WEEK, usage_data.FIVE_HOURS)
                and window.reset is not None
                and window.reset > now
                and window.used is not None
            ),
            default=0,
        )
        for family in enabled
        if family != provider
    }
    best = max(headroom, key=headroom.get, default=None)
    return best if best is not None and headroom[best] > 0 else None


def eligible_alert(limits, windows, now, enabled=(), *, gemini_groups=()):
    for provider in usage_data.PROVIDERS:
        for window in limits.get(provider, ()):
            if window.duration not in (usage_data.WEEK, usage_data.FIVE_HOURS):
                continue
            if window.used is None or 100 - window.used >= 25:
                continue
            pace, remaining = usage_data.pace(window, now)
            if pace != "short":
                continue
            key = json.dumps(
                [
                    provider,
                    int(window.duration),
                    window.bucket_id,
                    window.quota_group,
                    float(window.reset),
                ]
            )
            if not window_ready(windows, key, now):
                continue
            return {
                "key": key,
                "provider": provider,
                "suggestion": (
                    suggest_family(limits, enabled, provider, now, gemini_groups)
                    if worker_quota(provider, window, gemini_groups)
                    else None
                ),
                "label": window.label,
                "reset": window.reset,
                "left": 100 - window.used,
                "remaining": remaining,
                "at": now,
            }
    return None


def current_alert(env):
    state = update_popup.read_state(state_path(env))
    return state.get("active", {}).get(env.get("HERDR_SOCKET_PATH"))


def claim_alert(env, alert, now=None):
    now = time.time() if now is None else now
    with state_lock(env) as path:
        state = update_popup.read_state(path)
        active = state.get("active", {}).get(env["HERDR_SOCKET_PATH"])
        if active != alert or now >= alert["reset"]:
            return False
        key = alert["key"]
        windows = state["windows"]
        if not window_ready(windows, key, now):
            return False
        windows[key] = {"reset": alert["reset"], "remind_at": None}
        update_popup.write_state(path, state)
        return True


def respond(env, alert, action, now=None):
    now = time.time() if now is None else now
    with state_lock(env) as path:
        state = update_popup.read_state(path)
        active = state.get("active", {})
        socket = env["HERDR_SOCKET_PATH"]
        if active.get(socket) != alert:
            return False
        if action == "apply":
            avoidances = orch_settings.active_worker_avoidances(state, now)
            suggestion = alert.get("suggestion")
            if not suggestion or suggestion in avoidances or now >= alert["reset"]:
                return False
            family = alert["provider"]
            avoidances[family] = max(avoidances.get(family, 0), alert["reset"])
            state["worker_avoidances"] = avoidances
            state.pop("worker_preference", None)
        entry = state["windows"][alert["key"]]
        entry["remind_at"] = remind_until("1h", now) if action == "remind" else None
        active.pop(socket)
        update_popup.write_state(path, state)
        return True


def watch_pass(environ=None, now=None):
    env = dict(os.environ if environ is None else environ)
    if env.get("HERDR_ENV") != "1" or not env.get("HERDR_SOCKET_PATH"):
        return
    settings = alert_settings(env)
    if settings is None:
        return
    gemini_groups = gemini_worker_groups(settings)
    with state_lock(env) as path:
        stamp = time.time() if now is None else now
        state = update_popup.read_state(path)
        if 0 <= stamp - state.get("checked_at", -POLL_INTERVAL) < POLL_INTERVAL:
            return
        state["checked_at"] = stamp
        update_popup.write_state(path, state)

    home = Path(env.get("HOME") or Path.home())
    codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
    limits = usage_data.collect_limits(home, codex_home, lambda: False, stamp)
    now = time.time() if now is None else now
    with state_lock(env) as path:
        state = update_popup.read_state(path)
        windows = {
            key: entry
            for key, entry in state.get("windows", {}).items()
            if entry["reset"] > now
        }
        state["windows"] = windows
        active = state["active"] = {
            socket: queued
            for socket, queued in state.get("active", {}).items()
            if queued["reset"] > now
        }
        avoidances = orch_settings.active_worker_avoidances(state, now)
        enabled = [
            family
            for family in settings["ORCH_PROVIDERS"].split(",")
            if family not in avoidances
        ]
        alert = eligible_alert(
            limits, windows, now, enabled, gemini_groups=gemini_groups
        )
        if alert is None:
            update_popup.write_state(path, state)
            return
        socket = env["HERDR_SOCKET_PATH"]
        prior_alert = active.get(socket)
        active[socket] = alert
        update_popup.write_state(path, state)
        opened = False
        try:
            opened = (
                update_popup.open_if_free(env, configure=configure_popup)
                == update_popup.OPENED
            )
        finally:
            if not opened:
                if prior_alert is None:
                    active.pop(socket)
                else:
                    active[socket] = prior_alert
                update_popup.write_state(path, state)
