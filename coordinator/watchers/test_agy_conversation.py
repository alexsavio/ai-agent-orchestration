"""Conversation resolution from agy's local SQLite store."""

import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from test_support import IsolatedTestCase

import agy_conversation


class ConversationResolutionTests(IsolatedTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = self.root / "conversations"
        self.store.mkdir()

    def conversation(self, identifier, folder, metadata=None):
        database = self.store / f"{identifier}.db"
        connection = sqlite3.connect(database)
        try:
            connection.execute(
                "CREATE TABLE trajectory_metadata_blob (id TEXT PRIMARY KEY, data BLOB)"
            )
            connection.execute(
                "INSERT INTO trajectory_metadata_blob VALUES ('main', ?)",
                (metadata or self.metadata(f"file://{folder}".encode()),),
            )
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def metadata(uri):
        return b"\x0a" + ConversationResolutionTests.varint(len(uri)) + uri

    @staticmethod
    def varint(value):
        result = bytearray()
        while value > 127:
            result.append((value & 127) | 128)
            value >>= 7
        result.append(value)
        return bytes(result)

    def multi_field_metadata(self, uri):
        return (
            self.varint(16 << 3 | 0)
            + self.varint(1)
            + self.varint(2 << 3 | 1)
            + b"12345678"
            + self.varint(3 << 3 | 5)
            + b"1234"
            + self.varint(4 << 3 | 2)
            + self.varint(len(uri))
            + uri
        )

    def child_metadata(self, uri, parent, root=None):
        data = self.metadata(uri) + b"\x2a" + self.varint(len(parent)) + parent
        if root is not None:
            data += b"\x32" + self.varint(len(root)) + root
        return data

    def nested_metadata(self, uri):
        data = self.metadata(uri)
        for _ in range(agy_conversation.MAX_DEPTH + 1):
            data = b"\x0a" + self.varint(len(data)) + data
        return data

    def test_resolves_the_one_conversation_for_a_worktree(self):
        folder = self.root / "one"
        self.conversation("11111111-1111-1111-1111-111111111111", folder)

        self.assertEqual(
            agy_conversation.resolve(folder, self.store),
            "11111111-1111-1111-1111-111111111111",
        )

    def test_uses_the_panes_worktree_when_multiple_conversations_are_live(self):
        first = self.root / "first"
        second = self.root / "second"
        self.conversation("11111111-1111-1111-1111-111111111111", first)
        self.conversation("22222222-2222-2222-2222-222222222222", second)

        self.assertEqual(
            agy_conversation.resolve(second, self.store),
            "22222222-2222-2222-2222-222222222222",
        )

    def test_reads_a_uri_after_multibyte_and_fixed_width_fields(self):
        folder = self.root / "one"
        self.conversation(
            "11111111-1111-1111-1111-111111111111",
            folder,
            self.multi_field_metadata(f"file://{folder}".encode()),
        )
        self.assertEqual(
            agy_conversation.resolve(folder, self.store),
            "11111111-1111-1111-1111-111111111111",
        )

    def test_reads_a_uri_longer_than_one_byte_length(self):
        folder = self.root / ("long" * 40)
        self.conversation("11111111-1111-1111-1111-111111111111", folder)
        self.assertEqual(
            agy_conversation.resolve(folder, self.store),
            "11111111-1111-1111-1111-111111111111",
        )

    def test_returns_unknown_for_non_bytes_metadata(self):
        folder = self.root / "one"
        database = self.store / "11111111-1111-1111-1111-111111111111.db"
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE trajectory_metadata_blob (id TEXT, data)")
            connection.execute(
                "INSERT INTO trajectory_metadata_blob VALUES ('main', NULL)"
            )
        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_returns_unknown_when_no_conversation_matches_the_worktree(self):
        self.conversation("11111111-1111-1111-1111-111111111111", self.root / "other")

        self.assertIsNone(agy_conversation.resolve(self.root / "missing", self.store))

    def test_does_not_match_a_worktree_name_prefix(self):
        folder = self.root / "worktree"
        self.conversation(
            "11111111-1111-1111-1111-111111111111", self.root / "worktree-copy"
        )

        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_does_not_match_a_worktree_with_a_space_suffix(self):
        folder = self.root / "worktree"
        self.conversation(
            "11111111-1111-1111-1111-111111111111", self.root / "worktree copy"
        )

        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_does_not_match_a_worktree_with_a_plus_suffix(self):
        folder = self.root / "worktree"
        self.conversation(
            "11111111-1111-1111-1111-111111111111", self.root / "worktree+copy"
        )

        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_returns_unknown_when_a_conversation_database_is_unreadable(self):
        folder = self.root / "one"
        self.conversation("11111111-1111-1111-1111-111111111111", folder)
        (self.store / "22222222-2222-2222-2222-222222222222.db").write_bytes(
            b"not sqlite"
        )

        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_returns_unknown_when_multiple_conversations_match_the_worktree(self):
        folder = self.root / "shared"
        self.conversation("11111111-1111-1111-1111-111111111111", folder)
        self.conversation("22222222-2222-2222-2222-222222222222", folder)

        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_returns_unknown_when_a_second_matching_database_is_too_deep(self):
        folder = self.root / "shared"
        self.conversation("11111111-1111-1111-1111-111111111111", folder)
        self.conversation(
            "22222222-2222-2222-2222-222222222222",
            folder,
            self.nested_metadata(f"file://{folder}".encode()),
        )
        self.assertIsNone(agy_conversation.resolve(folder, self.store))

    def test_resolve_latest_picks_the_newest_matching_conversation(self):
        folder = self.root / "shared"
        older = "11111111-1111-1111-1111-111111111111"
        newer = "22222222-2222-2222-2222-222222222222"
        other = "33333333-3333-3333-3333-333333333333"
        self.conversation(older, folder)
        self.conversation(newer, folder)
        self.conversation(other, self.root / "other")
        os.utime(self.store / f"{older}.db", (100, 100))
        os.utime(self.store / f"{newer}.db", (200, 200))
        os.utime(self.store / f"{other}.db", (300, 300))

        self.assertIsNone(agy_conversation.resolve(folder, self.store))
        self.assertEqual(agy_conversation.resolve_latest(folder, self.store), newer)

    def test_resolve_latest_uses_wal_mtime_for_activity(self):
        folder = self.root / "shared"
        first = "11111111-1111-1111-1111-111111111111"
        second = "22222222-2222-2222-2222-222222222222"
        self.conversation(first, folder)
        self.conversation(second, folder)
        os.utime(self.store / f"{first}.db", (100, 100))
        os.utime(self.store / f"{second}.db", (200, 200))
        wal = self.store / f"{first}.db-wal"
        wal.write_bytes(b"")
        os.utime(wal, (300, 300))

        self.assertEqual(agy_conversation.resolve_latest(folder, self.store), first)

    def test_resolve_latest_returns_none_when_deadline_expired(self):
        folder = self.root / "one"
        self.conversation("11111111-1111-1111-1111-111111111111", folder)

        self.assertIsNone(
            agy_conversation.resolve_latest(
                folder, self.store, deadline=time.monotonic() - 1
            )
        )

    def test_resolve_latest_skips_unreadable_database(self):
        folder = self.root / "one"
        valid = "11111111-1111-1111-1111-111111111111"
        self.conversation(valid, folder)
        (self.store / "22222222-2222-2222-2222-222222222222.db").write_bytes(
            b"not sqlite"
        )

        self.assertEqual(agy_conversation.resolve_latest(folder, self.store), valid)

    def test_resolve_latest_excludes_child_conversations_when_child_wrote_later(self):
        folder = self.root / "shared"
        parent = "11111111-1111-1111-1111-111111111111"
        child = "22222222-2222-2222-2222-222222222222"
        self.conversation(parent, folder)
        self.conversation(
            child,
            folder,
            self.child_metadata(
                f"file://{folder}".encode(), parent.encode(), parent.encode()
            ),
        )
        os.utime(self.store / f"{parent}.db", (100, 100))
        os.utime(self.store / f"{child}.db", (200, 200))

        self.assertEqual(agy_conversation.resolve_latest(folder, self.store), parent)

    def test_resolve_latest_picks_most_recent_root_when_multiple_roots_remain(self):
        folder = self.root / "shared"
        older_root = "11111111-1111-1111-1111-111111111111"
        newer_root = "22222222-2222-2222-2222-222222222222"
        child = "33333333-3333-3333-3333-333333333333"
        self.conversation(older_root, folder)
        self.conversation(newer_root, folder)
        self.conversation(
            child,
            folder,
            self.child_metadata(f"file://{folder}".encode(), newer_root.encode()),
        )
        os.utime(self.store / f"{older_root}.db", (100, 100))
        os.utime(self.store / f"{newer_root}.db", (200, 200))
        os.utime(self.store / f"{child}.db", (300, 300))

        self.assertEqual(
            agy_conversation.resolve_latest(folder, self.store), newer_root
        )

    def test_resolve_latest_returns_none_when_only_child_conversations_match(self):
        folder = self.root / "shared"
        parent = "11111111-1111-1111-1111-111111111111"
        child = "22222222-2222-2222-2222-222222222222"
        self.conversation(
            child,
            folder,
            self.child_metadata(f"file://{folder}".encode(), parent.encode()),
        )

        self.assertIsNone(agy_conversation.resolve_latest(folder, self.store))


if __name__ == "__main__":
    unittest.main()
