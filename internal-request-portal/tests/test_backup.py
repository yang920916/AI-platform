"""需求提報系統的每日備份與還原（backup.py）。

用真的 SQLite 檔、真的附件檔、真的 tar.gz：備份在系統寫入中也要得到一致的資料庫快照、備份出事不能清掉舊備份、
還原要先驗證再動現有資料。"""

import io
import json
import os
import sqlite3
import tarfile
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import backup


def utc_now():
    return datetime.now(timezone.utc)


class BackupTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.data = root / "data"
        self.uploads = root / "uploads"
        self.backups = root / "backups"
        self.data.mkdir()
        self.uploads.mkdir()
        self.db = self.data / "requests.db"
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE submissions (id INTEGER PRIMARY KEY, title TEXT)")
            conn.executemany("INSERT INTO submissions (title) VALUES (?)", [(f"需求 {n}",) for n in range(50)])
        self.write_upload("REQ-001", "spec.pdf", b"%PDF-" + b"a" * 2000)
        self.write_upload("REQ-001", "圖片.png", b"\x89PNG" + b"b" * 500)
        self.write_upload("REQ-002", "notes.txt", "補件說明".encode())

    def write_upload(self, request_no, name, content):
        path = self.uploads / request_no / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def backup(self, now=None, retention=14):
        return backup.run_backup(self.db, self.uploads, self.backups, retention, now or utc_now())

    def names(self, path):
        with tarfile.open(path, "r:gz") as archive:
            return set(archive.getnames())

    def read_rows(self, path):
        with sqlite3.connect(path) as conn:
            return [row[0] for row in conn.execute("SELECT title FROM submissions ORDER BY id")]


class BackupContentTests(BackupTestCase):
    def test_the_archive_has_the_database_the_attachments_and_a_summary(self):
        now = datetime(2026, 11, 18, 3, 0, 5, tzinfo=timezone.utc)

        result = self.backup(now)

        self.assertEqual(result.name, "request_data_20261118T030005Z.tar.gz")
        self.assertEqual(self.names(result), {"requests.db", "backup_info.json", "uploads/REQ-001/spec.pdf", "uploads/REQ-001/圖片.png", "uploads/REQ-002/notes.txt"})
        with tarfile.open(result, "r:gz") as archive:
            info = json.load(archive.extractfile("backup_info.json"))
            self.assertEqual(archive.extractfile("uploads/REQ-002/notes.txt").read(), "補件說明".encode())
            self.assertEqual(archive.extractfile("uploads/REQ-001/spec.pdf").read(), b"%PDF-" + b"a" * 2000)
        self.assertEqual((info["upload_files"], info["upload_skipped"]), (3, 0))
        self.assertEqual(info["upload_bytes"], 2005 + 504 + len("補件說明".encode()))
        self.assertGreater(info["database_bytes"], 0)

    def test_the_database_in_the_archive_opens_and_matches(self):
        result = self.backup()
        with tempfile.TemporaryDirectory() as out:
            with tarfile.open(result, "r:gz") as archive:
                archive.extractall(out)
            restored = Path(out) / "requests.db"
            self.assertEqual(self.read_rows(restored), [f"需求 {n}" for n in range(50)])
            with sqlite3.connect(restored) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_the_snapshot_stays_consistent_while_the_system_keeps_writing(self):
        stop = threading.Event()
        written = []

        def writer():
            conn = sqlite3.connect(self.db, timeout=15)
            try:
                number = 1000
                while not stop.is_set():
                    with conn:
                        conn.execute("INSERT INTO submissions (title) VALUES (?)", (f"寫入中 {number}",))
                        conn.execute("INSERT INTO submissions (title) VALUES (?)", (f"寫入中 {number + 1}",))
                    written.append(number)
                    number += 2
            finally:
                conn.close()

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            results = [self.backup(utc_now() + timedelta(seconds=n)) for n in range(5)]
        finally:
            stop.set()
            thread.join(timeout=20)

        self.assertTrue(all(results))
        self.assertGreater(len(written), 0)
        for result in results:
            with tempfile.TemporaryDirectory() as out:
                with tarfile.open(result, "r:gz") as archive:
                    archive.extractall(out)
                titles = self.read_rows(Path(out) / "requests.db")
            self.assertEqual(len(titles) % 2, 0)  # 每次寫入兩筆，快照不會落在兩筆中間（交易是整個進來或整個不進來）

    def test_works_when_the_data_folders_are_read_only(self):
        # 備份服務的資料夾在 compose 是 :ro 掛載。
        if os.geteuid() == 0:
            self.skipTest("root 不受唯讀權限限制")
        self.db.chmod(0o444)
        self.data.chmod(0o555)
        self.addCleanup(self.data.chmod, 0o755)
        self.assertIsNotNone(self.backup())

    def test_a_missing_attachment_folder_still_backs_up_the_database(self):
        import shutil
        shutil.rmtree(self.uploads)
        result = self.backup()
        self.assertEqual(self.names(result), {"requests.db", "backup_info.json"})

    def test_an_attachment_that_cannot_be_read_is_skipped_not_fatal(self):
        original = tarfile.TarFile.add

        def flaky(archive, name, arcname=None, *args, **kwargs):
            if arcname and "notes.txt" in arcname:
                raise OSError("simulated: file vanished")
            return original(archive, name, arcname, *args, **kwargs)

        with patch.object(tarfile.TarFile, "add", flaky):
            result = self.backup()

        self.assertIsNotNone(result)
        with tarfile.open(result, "r:gz") as archive:
            info = json.load(archive.extractfile("backup_info.json"))
        self.assertEqual((info["upload_files"], info["upload_skipped"]), (2, 1))  # 略過的有記下來，其他照常備份
        self.assertNotIn("uploads/REQ-002/notes.txt", self.names(result))


class BackupFailureTests(BackupTestCase):
    def old_backup(self, days):
        path = self.backups / f"request_data_old{days}.tar.gz"
        self.backups.mkdir(exist_ok=True)
        path.write_bytes(b"old backup")
        stamp = (utc_now() - timedelta(days=days)).timestamp()
        os.utime(path, (stamp, stamp))
        return path

    def test_a_missing_database_makes_no_backup_and_keeps_the_old_ones(self):
        old = self.old_backup(30)
        self.db.unlink()

        self.assertIsNone(self.backup())

        self.assertTrue(old.exists())  # 失敗不清舊備份
        self.assertEqual(sorted(p.name for p in self.backups.iterdir()), [old.name])  # 沒有留下暫存檔或空的壓縮包

    def test_a_corrupt_database_is_not_backed_up(self):
        old = self.old_backup(30)
        self.db.write_bytes(b"this is not a sqlite database" * 200)

        self.assertIsNone(self.backup())

        self.assertTrue(old.exists())
        self.assertEqual([p.name for p in self.backups.iterdir()], [old.name])

    def test_old_backups_are_removed_only_after_a_good_one(self):
        expired, recent = self.old_backup(20), self.old_backup(3)
        (self.backups / "notes.txt").write_text("不是備份")
        (self.backups / "meeting_data_20200101T000000Z.tar.gz").write_bytes(b"other system")

        result = self.backup()

        self.assertIsNotNone(result)
        self.assertFalse(expired.exists())
        self.assertTrue(recent.exists() and result.exists())
        self.assertTrue((self.backups / "notes.txt").exists())  # 只清自己的備份檔
        self.assertTrue((self.backups / "meeting_data_20200101T000000Z.tar.gz").exists())

    def test_leftovers_from_an_interrupted_run_are_cleared_after_a_day(self):
        self.backups.mkdir()
        stale = self.backups / "request_data_x.tar.gz.tmp"
        fresh = self.backups / "request_data_y.tar.gz.tmp"
        stale_dir = self.backups / ".work_abc"
        stale_dir.mkdir()
        (stale_dir / "requests.db").write_bytes(b"half")
        for path in (stale, fresh):
            path.write_bytes(b"partial")
        old = (utc_now() - timedelta(days=2)).timestamp()
        os.utime(stale, (old, old))
        os.utime(stale_dir, (old, old))

        self.assertIsNotNone(self.backup())

        self.assertFalse(stale.exists() or stale_dir.exists())
        self.assertTrue(fresh.exists())  # 一天內的可能是另一個還在做的，不動
        self.assertEqual([p.name for p in self.backups.glob(".work_*")], [])  # 自己的工作資料夾做完就清掉


class RestoreTests(BackupTestCase):
    def test_restore_brings_back_the_database_and_attachments_and_keeps_the_old_database(self):
        result = self.backup()
        with sqlite3.connect(self.db) as conn:
            conn.execute("DELETE FROM submissions WHERE id <= 40")
        (self.uploads / "REQ-001" / "spec.pdf").unlink()
        (self.uploads / "REQ-002" / "notes.txt").write_bytes(b"changed after the backup")
        newer = self.write_upload("REQ-003", "newer.txt", b"added after the backup")
        restore_time = datetime(2026, 11, 20, 9, 30, tzinfo=timezone.utc)

        outcome = backup.restore(result, self.db, self.uploads, now=restore_time)

        self.assertEqual(self.read_rows(self.db), [f"需求 {n}" for n in range(50)])
        self.assertEqual(outcome["uploads_restored"], 3)
        self.assertEqual((self.uploads / "REQ-001" / "spec.pdf").read_bytes(), b"%PDF-" + b"a" * 2000)
        self.assertEqual((self.uploads / "REQ-002" / "notes.txt").read_bytes(), "補件說明".encode())  # 同名檔案被備份的版本蓋回去
        self.assertEqual(newer.read_bytes(), b"added after the backup")  # 備份之後才多出來的檔案不刪
        kept = self.data / "requests.db.before-restore-20261120T093000Z"
        self.assertEqual(outcome["previous_database"], str(kept))
        self.assertEqual(len(self.read_rows(kept)), 10)  # 還原前的資料庫留著，萬一還原錯了還救得回來
        self.assertEqual([p.name for p in self.data.iterdir() if p.name.startswith(".restore_")], [])

    def test_restore_refuses_an_archive_without_a_database_and_touches_nothing(self):
        bad = Path(self.tmp.name) / "nodb.tar.gz"
        with tarfile.open(bad, "w:gz") as archive:
            info = tarfile.TarInfo("uploads/REQ-9/x.txt")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        before = self.db.read_bytes()

        with self.assertRaisesRegex(backup.BackupError, "沒有資料庫"):
            backup.restore(bad, self.db, self.uploads)

        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse((self.uploads / "REQ-9").exists())

    def test_restore_refuses_a_corrupt_database_and_touches_nothing(self):
        bad = Path(self.tmp.name) / "corrupt.tar.gz"
        junk = b"not a database" * 300
        with tarfile.open(bad, "w:gz") as archive:
            info = tarfile.TarInfo("requests.db")
            info.size = len(junk)
            archive.addfile(info, io.BytesIO(junk))
        before = self.db.read_bytes()

        with self.assertRaises(backup.BackupError):
            backup.restore(bad, self.db, self.uploads)

        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual([p.name for p in self.data.iterdir()], ["requests.db"])

    def test_restore_refuses_paths_that_escape_the_target_folders(self):
        result = self.backup()
        evil = Path(self.tmp.name) / "evil.tar.gz"
        with tarfile.open(result, "r:gz") as source, tarfile.open(evil, "w:gz") as target:
            for member in source.getmembers():
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
            escape = tarfile.TarInfo("uploads/../../escaped.txt")
            escape.size = 1
            target.addfile(escape, io.BytesIO(b"x"))

        with self.assertRaisesRegex(backup.BackupError, "不安全"):
            backup.restore(evil, self.db, self.uploads)
        self.assertFalse((Path(self.tmp.name) / "escaped.txt").exists())

        strange = Path(self.tmp.name) / "strange.tar.gz"
        with tarfile.open(result, "r:gz") as source, tarfile.open(strange, "w:gz") as target:
            for member in source.getmembers():
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
            extra = tarfile.TarInfo("etc/passwd")
            extra.size = 1
            target.addfile(extra, io.BytesIO(b"x"))
        with self.assertRaisesRegex(backup.BackupError, "不認得"):
            backup.restore(strange, self.db, self.uploads)

    def test_restore_refuses_a_missing_file(self):
        with self.assertRaisesRegex(backup.BackupError, "找不到備份檔"):
            backup.restore(Path(self.tmp.name) / "nope.tar.gz", self.db, self.uploads)


class CommandLineTests(BackupTestCase):
    def env(self):
        return patch.dict(os.environ, {
            "REQUEST_SYSTEM_DB": str(self.db), "REQUEST_SYSTEM_UPLOADS": str(self.uploads), "BACKUP_DIR": str(self.backups),
            "BACKUP_RETENTION_DAYS": "14", "BACKUP_INTERVAL_SECONDS": "7",
        })

    def test_once_returns_zero_on_success_and_one_on_failure(self):
        with self.env():
            self.assertEqual(backup.main(["--once"]), 0)
            self.assertEqual(len(list(self.backups.glob("request_data_*.tar.gz"))), 1)
            self.db.unlink()
            self.assertEqual(backup.main(["--once"]), 1)

    def test_the_service_loop_backs_up_immediately_then_waits_for_the_interval(self):
        class Stop(Exception):
            pass

        with self.env(), patch.object(backup.time, "sleep", side_effect=Stop) as sleeper:
            with self.assertRaises(Stop):
                backup.main([])

        sleeper.assert_called_once_with(7)
        self.assertEqual(len(list(self.backups.glob("request_data_*.tar.gz"))), 1)  # 啟動就先備份一次，不是先睡一天

    def test_restore_asks_for_confirmation_unless_told_not_to(self):
        result = self.backup()
        with sqlite3.connect(self.db) as conn:
            conn.execute("DELETE FROM submissions")
        with self.env():
            with patch("builtins.input", return_value="no"):
                self.assertEqual(backup.main(["--restore", str(result)]), 1)
            self.assertEqual(self.read_rows(self.db), [])  # 沒確認就不動
            with patch("builtins.input", return_value="yes"):
                self.assertEqual(backup.main(["--restore", str(result)]), 0)
            self.assertEqual(len(self.read_rows(self.db)), 50)
            self.assertEqual(backup.main(["--restore", str(self.backups / "missing.tar.gz"), "--yes"]), 1)


if __name__ == "__main__":
    unittest.main()
