import os
import sqlite3
import unittest

from helpers import SANDBOX, FakeCursor

from chat_hygiene import compact, cursordb


def fill(world, rows=400, size=20000):
    conn = world.connect()
    for i in range(rows):
        conn.execute("INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)", (f"bulk:{i}", os.urandom(size)))
    conn.commit()
    conn.execute("DELETE FROM cursorDiskKV WHERE key LIKE 'bulk:%' AND CAST(substr(key, 6) AS INTEGER) % 4 != 0")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


class CompactTests(unittest.TestCase):
    def setUp(self):
        self.world = FakeCursor(self.id().split(".")[-1])
        compact.clear_pending()

    def test_swap_refused_while_file_is_open(self):
        fill(self.world)
        holder = sqlite3.connect(str(self.world.db))
        holder.execute("SELECT count(*) FROM cursorDiskKV").fetchone()
        try:
            result = compact.convert(self.world.db)
        finally:
            holder.close()
        self.assertEqual(result["state"], "postponed")
        self.assertEqual(compact.pending_state()["state"], "pending")
        self.assertEqual(cursordb.db_info(self.world.db)["auto_vacuum"], 0)

    def test_conversion_shrinks_and_keeps_rows(self):
        fill(self.world)
        before_size = cursordb.file_size(self.world.db)
        conn = self.world.connect()
        before = conn.execute("SELECT key, value FROM cursorDiskKV ORDER BY key").fetchall()
        conn.close()
        result = compact.convert(self.world.db)
        self.assertEqual(result["state"], "done", result)
        self.assertLess(cursordb.file_size(self.world.db), before_size)
        self.assertEqual(cursordb.db_info(self.world.db)["auto_vacuum"], 2)
        conn = self.world.connect()
        after = conn.execute("SELECT key, value FROM cursorDiskKV ORDER BY key").fetchall()
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.close()
        self.assertEqual(before, after)
        self.assertEqual(mode, "wal")
        self.assertTrue(os.path.exists(str(self.world.db) + compact.BACKUP_SUFFIX))
        verified = compact.verify_swap(self.world.db)
        self.assertEqual(verified["state"], "verified")
        self.assertFalse(os.path.exists(str(self.world.db) + compact.BACKUP_SUFFIX))

    def test_incremental_vacuum_shrinks_live(self):
        compact.convert(self.world.db)
        compact.verify_swap(self.world.db)
        conn = self.world.connect()
        for i in range(300):
            conn.execute("INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)", (f"bulk:{i}", os.urandom(20000)))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size_full = cursordb.file_size(self.world.db)
        conn.execute("DELETE FROM cursorDiskKV WHERE key LIKE 'bulk:%'")
        conn.commit()
        result = compact.incremental_vacuum(self.world.db)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        self.assertIsNotNone(result)
        self.assertLess(cursordb.file_size(self.world.db), size_full)


if __name__ == "__main__":
    unittest.main()
