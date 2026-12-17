"""Model and token readings for live Herdr workers."""

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import agy_conversation
from usage_records import array, mapping
from watcher_platform import herdr_bin
from watchers import architect_like

WORKERS_MAX = 100
AGY_METADATA_BYTES = 128 * 1024


@dataclass(frozen=True)
class Worker:
    provider: str
    name: str
    workspace: str
    model: str | None
    tokens: int | None


def _gemini_session_usage(store, session, deadline):
    if not session or time.monotonic() >= deadline:
        return None, None
    try:
        path = agy_conversation.database(session, store)
        if path.is_symlink() or not path.is_file():
            return None, None
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
        ) as db:
            rows = db.execute(
                "SELECT data FROM gen_metadata WHERE length(data) <= ? ORDER BY idx DESC LIMIT 5",
                (AGY_METADATA_BYTES,),
            ).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        return None, None
    fields = agy_conversation.protobuf_fields
    for (blob,) in rows:
        try:
            model = dict(fields(dict(fields(blob))[1]))
            name = (model.get(21) or model.get(19) or b"").decode() or None
            context = dict(fields(model.get(9, b""))).get(10, b"")
            tokens = dict(fields(context, wire_type=0)).get(1)
            if name is not None or tokens is not None:
                return name, tokens
        except (KeyError, ValueError):
            continue
    return None, None


def claude_worker(home, session):
    path = home / ".claude/context-usage" / session
    model = tokens = None
    try:
        model = mapping(json.loads(path.with_suffix(".usage").read_text())).get("model")
    except (OSError, ValueError):
        pass
    try:
        tokens = int(path.with_suffix(".tokens").read_text())
    except (OSError, ValueError):
        pass
    return model, tokens


def codex_workers(codex_home, sessions):
    if not sessions:
        return {}
    db = (codex_home / "state_5.sqlite").absolute().as_uri()
    slots = ", ".join("?" for _ in sessions)
    try:
        with closing(sqlite3.connect(db + "?mode=ro", uri=True, timeout=0.1)) as conn:
            return {
                id_: (model, tokens)
                for id_, model, tokens in conn.execute(
                    f"SELECT id, model, tokens_used FROM threads WHERE id IN ({slots})",
                    sessions,
                )
            }
    except sqlite3.Error:
        return {}


def live_workers(home, codex_home, query, cancelled):
    binary = herdr_bin()
    agents = mapping(mapping(query((binary, "agent", "list"))).get("result")).get(
        "agents"
    )
    if not isinstance(agents, list):
        return None
    active = []
    for row in agents:
        row = mapping(row)
        provider = "gemini" if row.get("agent") == "agy" else row.get("agent")
        if (
            provider in ("claude", "codex", "gemini")
            and row.get("agent_status") == "working"
            and not architect_like(row)
        ):
            session = mapping(row.get("agent_session")).get("value")
            session = (
                session
                if isinstance(session, str)
                and Path(session).name == session
                and session not in (".", "..")
                else None
            )
            active.append((row, provider, session))
    if not active:
        return []
    if len(active) > WORKERS_MAX:
        return None
    workspace_data = mapping(
        mapping(query((binary, "workspace", "list"))).get("result")
    )
    labels = {
        entry.get("workspace_id"): entry.get("label")
        for entry in array(workspace_data.get("workspaces"))
        if isinstance(entry, dict)
    }
    codex = codex_workers(
        codex_home,
        [session for _, provider, session in active if provider == "codex" and session],
    )
    workers = []
    gemini = {}
    claimed_gemini = {
        session for _, provider, session in active if provider == "gemini" and session
    }
    seen_gemini_folders = set()
    store = home / ".gemini/antigravity-cli/conversations"
    deadline = time.monotonic() + 2
    for row, provider, session in active:
        model, tokens = None, None
        if provider == "claude" and session:
            model, tokens = claude_worker(home, session)
        elif provider == "codex":
            model, tokens = codex.get(session, (None, None))
        elif provider == "gemini" and not cancelled() and time.monotonic() < deadline:
            if session:
                if session not in gemini:
                    gemini[session] = _gemini_session_usage(store, session, deadline)
                model, tokens = gemini[session]
            else:
                folder = row.get("foreground_cwd") or row.get("cwd")
                if folder and folder not in seen_gemini_folders:
                    seen_gemini_folders.add(folder)
                    resolved = agy_conversation.resolve_latest(
                        folder, store, deadline=deadline
                    )
                    if resolved and resolved not in claimed_gemini:
                        claimed_gemini.add(resolved)
                        model, tokens = _gemini_session_usage(store, resolved, deadline)
        workers.append(
            Worker(
                provider,
                row.get("name") or "unknown",
                labels.get(row.get("workspace_id")) or "unknown",
                model,
                tokens,
            )
        )
    return workers
