"""Conversation resolution from agy's local SQLite store."""

import sqlite3
import tempfile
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


if __name__ == "__main__":
    unittest.main()
