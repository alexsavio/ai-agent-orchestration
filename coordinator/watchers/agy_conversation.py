"""Resolve and read agy conversations."""

import os
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

STORE = Path.home() / ".gemini/antigravity-cli/conversations"
MAX_DEPTH = 32


def database(identifier, store=STORE):
    """The normalized conversation database path for ``identifier``."""
    return Path(store) / f"{uuid.UUID(identifier)}.db"


class TooDeep(Exception):
    """Raised when nested protobuf metadata exceeds the safe traversal bound."""


def workspace_paths(folder):
    path = Path(folder)
    return {os.path.normpath(os.fspath(path.absolute())), os.fspath(path.resolve())}


def varint(data, offset):
    """Return one protobuf varint and the following offset."""
    value = shift = 0
    for _ in range(10):
        if offset >= len(data):
            raise ValueError("truncated protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if not byte & 128:
            return value, offset
        shift += 7
    raise ValueError("oversized protobuf varint")


def protobuf_strings(data, depth=0):
    """Yield length-delimited values from agy's nested protobuf metadata."""
    if depth >= MAX_DEPTH:
        raise TooDeep("protobuf nesting exceeds limit")
    offset = 0
    while offset < len(data):
        key, offset = varint(data, offset)
        field, wire = key >> 3, key & 7
        if not field:
            raise ValueError("protobuf field number is zero")
        if wire == 0:
            _, offset = varint(data, offset)
        elif wire == 1:
            offset += 8
        elif wire == 2:
            length, offset = varint(data, offset)
            end = offset + length
            if end > len(data):
                raise ValueError("truncated protobuf value")
            value, offset = data[offset:end], end
            yield value
            if not value.startswith(b"file:"):
                try:
                    yield from protobuf_strings(value, depth + 1)
                except ValueError:
                    pass
        elif wire == 5:
            offset += 4
        else:
            raise ValueError("unsupported protobuf wire type")
        if offset > len(data):
            raise ValueError("truncated protobuf field")


def matches_workspace(data, paths):
    """Whether agy's metadata stores any workspace URI whose decoded path matches."""
    if not isinstance(data, bytes):
        raise TypeError("protobuf metadata must be bytes")
    for value in protobuf_strings(data):
        try:
            uri = urlsplit(value.decode())
        except UnicodeDecodeError:
            continue
        if uri.scheme == "file" and os.path.normpath(unquote(uri.path)) in paths:
            return True
    return False


def conversation_data(database):
    uri = database.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, timeout=0.1, uri=True)
    try:
        connection.set_progress_handler(lambda: 1, 1_000_000)
        return [
            row[0]
            for row in connection.execute("SELECT data FROM trajectory_metadata_blob")
        ]
    finally:
        connection.close()


def protobuf_fields(data, wire_type=2):
    """Yield varints (wire type 0) or length-delimited fields (wire type 2)."""
    if not isinstance(data, bytes):
        raise ValueError("step payload is not a blob")
    offset = 0
    while offset < len(data):
        key, offset = varint(data, offset)
        wire = key & 7
        if wire == 0:
            value, offset = varint(data, offset)
            if wire_type == 0:
                yield key >> 3, value
        elif wire == 1:
            offset += 8
        elif wire == 2:
            length, offset = varint(data, offset)
            end = offset + length
            if end > len(data):
                raise ValueError("truncated protobuf field")
            if wire_type == 2:
                yield key >> 3, data[offset:end]
            offset = end
        elif wire == 5:
            offset += 4
        else:
            raise ValueError("unsupported protobuf wire type")
        if offset > len(data):
            raise ValueError("truncated protobuf field")


def transcript(identifier, store=STORE):
    """Read agy's user and assistant messages and the step-zero system message."""
    try:
        conversation = database(identifier, store)
        if conversation.is_symlink() or not conversation.is_file():
            raise OSError("conversation database is unavailable")
        connection = sqlite3.connect(
            conversation.resolve().as_uri() + "?mode=ro", timeout=0.1, uri=True
        )
        try:
            rows = connection.execute(
                "SELECT idx, step_payload FROM steps ORDER BY idx"
            ).fetchall()
        finally:
            connection.close()
        messages = []
        for idx, payload in rows:
            for kind, body in protobuf_fields(payload):
                if kind == 19:
                    role, text_field = "user", 2
                elif kind == 20:
                    role, text_field = "assistant", 1
                elif kind == 114 and idx == 0:
                    role, text_field = "system", 1
                else:
                    continue
                text = dict(protobuf_fields(body)).get(text_field)
                if text is not None:
                    messages.append({"role": role, "content": text.decode()})
        if not messages:
            raise ValueError(
                "conversation has no user, assistant or initial system messages"
            )
        return messages
    except (OSError, sqlite3.Error, UnicodeError, ValueError) as error:
        raise ValueError(f"agy conversation cannot read: {error}") from error


def _activity_mtime(database):
    """Return the newest mtime_ns across ``database`` and its WAL file."""
    newest = database.stat().st_mtime_ns
    wal = database.with_name(f"{database.name}-wal")
    try:
        if not wal.is_symlink():
            newest = max(newest, wal.stat().st_mtime_ns)
    except OSError:
        pass
    return newest


def _has_parent(data, identifier):
    """Return whether ``data`` records a parent or distinct root conversation."""
    fields = dict(protobuf_fields(data))
    if fields.get(5):
        return True
    root = fields.get(6)
    if root:
        try:
            return str(uuid.UUID(root.decode())) != identifier
        except (UnicodeDecodeError, ValueError):
            return False
    return False


def resolve(folder, store=STORE, *, deadline=None):
    """Return the sole agy conversation for ``folder``, or ``None`` when unsure."""
    try:
        paths = workspace_paths(folder)
        matches = []
        for database in Path(store).glob("*.db"):
            if deadline is not None and time.monotonic() >= deadline:
                return None
            if database.is_symlink():
                continue
            try:
                identifier = str(uuid.UUID(database.stem))
                if any(
                    matches_workspace(data, paths)
                    for data in conversation_data(database)
                ):
                    matches.append(identifier)
                    if len(matches) > 1:
                        return None
            except (OSError, sqlite3.Error, TooDeep, TypeError, ValueError):
                return None
        return matches[0] if len(matches) == 1 else None
    except OSError:
        return None


def resolve_latest(folder, store=STORE, *, deadline=None):
    """Return the most recently active agy conversation for ``folder``, or ``None``."""
    try:
        paths = workspace_paths(folder)
        candidates = []
        for database in Path(store).glob("*.db"):
            if deadline is not None and time.monotonic() >= deadline:
                return None
            if database.is_symlink():
                continue
            try:
                identifier = str(uuid.UUID(database.stem))
                candidates.append((_activity_mtime(database), identifier, database))
            except (OSError, ValueError):
                continue
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, identifier, database in candidates:
            if deadline is not None and time.monotonic() >= deadline:
                return None
            try:
                rows = conversation_data(database)
                if any(matches_workspace(data, paths) for data in rows) and not any(
                    _has_parent(data, identifier) for data in rows
                ):
                    return identifier
            except (OSError, sqlite3.Error, TooDeep, TypeError, ValueError):
                continue
        return None
    except OSError:
        return None
