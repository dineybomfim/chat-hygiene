import contextlib
import io
import shutil
import unittest
import zipfile
from unittest import mock

from helpers import SANDBOX, standard_world, uid

from chat_hygiene import cli, paths, worker


def add_transcript(chat_id, project="proj"):
    folder = paths.CURSOR_PROJECTS / project / "agent-transcripts" / chat_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{chat_id}.jsonl").write_text(
        '{"role":"user","message":{"content":[{"type":"text","text":"<user_query>hello</user_query>"}]}}\n',
        encoding="utf-8",
    )
    return folder


def run_cli(*argv):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        cli.main(list(argv))
    return out.getvalue()


class DeleteCommandTests(unittest.TestCase):
    def setUp(self):
        self.world = standard_world(self.id().split(".")[-1])
        self.folders = {n: add_transcript(uid(n)) for n in (1, 3, 4)}
        self.backups = SANDBOX / "home" / "Documents" / "chat-archives"
        shutil.rmtree(self.backups, ignore_errors=True)

    def test_plan_without_yes_changes_nothing(self):
        before = self.world.keys()
        text = run_cli("delete", uid(1), "--all")
        self.assertIn("plan only", text)
        self.assertEqual(self.world.keys(), before)
        self.assertTrue(self.folders[1].is_dir())

    def test_yes_deletes_files_and_rows_and_writes_undo_zip(self):
        text = run_cli("delete", uid(1), "--all", "--yes")
        keys = self.world.keys()
        self.assertFalse(any(uid(1) in k or uid(2) in k for k in keys))
        self.assertIn(f"composerData:{uid(3)}", keys)
        self.assertFalse(self.folders[1].exists())
        self.assertTrue(self.folders[3].is_dir())
        zips = list(self.backups.rglob("*-deleted.zip"))
        self.assertEqual(len(zips), 1)
        with zipfile.ZipFile(zips[0]) as zf:
            self.assertIn("db.sqlite", zf.namelist())
        self.assertIn("Deleted 1 chat(s), skipped 0", text)

    def test_undo_zip_restores_files_and_rows(self):
        run_cli("delete", uid(1), "--all", "--yes")
        zip_file = next(self.backups.rglob("*-deleted.zip"))
        run_cli("expand", "--zip", str(zip_file))
        self.assertTrue(self.folders[1].is_dir())
        keys = self.world.keys()
        self.assertIn(f"composerData:{uid(1)}", keys)
        self.assertIn(f"composerData:{uid(2)}", keys)

    def test_pinned_chat_is_skipped_unless_forced(self):
        text = run_cli("delete", uid(4), "--all", "--yes")
        self.assertIn("skipped", text)
        self.assertIn(f"composerData:{uid(4)}", self.world.keys())
        self.assertTrue(self.folders[4].is_dir())
        run_cli("delete", uid(4), "--all", "--yes", "--force")
        self.assertNotIn(f"composerData:{uid(4)}", self.world.keys())
        self.assertFalse(self.folders[4].exists())

    def test_no_backup_writes_no_zip(self):
        run_cli("delete", uid(3), "--all", "--yes", "--no-backup")
        self.assertEqual(list(self.backups.rglob("*-deleted.zip")), [])
        self.assertFalse(self.folders[3].exists())

    def test_chat_with_no_transcript_is_deleted_from_the_database(self):
        before = self.world.keys()
        text = run_cli("delete", uid(6), "--all", "--yes")
        keys = self.world.keys()
        self.assertTrue(any(uid(6) in k for k in before))
        self.assertFalse(any(uid(6) in k for k in keys))
        self.assertIn("Database only", text)
        self.assertEqual(len(list(self.backups.rglob("*-deleted.zip"))), 1)

    def test_unique_blobs_wait_for_cursor_to_close(self):
        guard = mock.Mock(return_value=lambda: "Cursor has the database open")
        with mock.patch.object(worker, "other_holder_guard", guard):
            text = run_cli("delete", uid(1), "--all", "--yes")
        keys = self.world.keys()
        self.assertNotIn(f"composerData:{uid(1)}", keys)
        self.assertIn(f"agentKv:blob:{self.world.blobs['old_root']}", keys)
        self.assertIn("until Cursor closes", text)
        self.assertIsNotNone(worker.blobs_pending())
        worker.clear_blobs_pending()

    def test_report_top_limits_rows(self):
        text = run_cli("report", "--all", "--top", "2")
        self.assertIn("Top 2 total", text)


if __name__ == "__main__":
    unittest.main()
