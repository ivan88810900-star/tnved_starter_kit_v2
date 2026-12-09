"""Offline rejection tests. No passwords, tokens or private records are created."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.local_pilot_profile import read_auth_file, restore_local_drafts


class ReviewedChapterEditionTests(unittest.TestCase):
    def test_detects_retired_missing_and_duplicate_codes(self):
        from app.local_pilot import file_identity, verify_reviewed_chapter

        with TemporaryDirectory() as temp, closing(sqlite3.connect(":memory:")) as catalog:
            catalog.execute("create table recovery_navigation(id, code, parent_id, kind, chapter)")
            current = ["2519901001", "2519901009"]
            catalog.executemany("insert into recovery_navigation values(?,?,null,'coded','25')",
                                [(code, code) for code in current])
            path = Path(temp) / "rates.sqlite"
            with closing(sqlite3.connect(path)) as part:
                part.execute("create table ett_normalization_results(hs_code)")
                for codes in (current, ["2519901000"], current[:1], current + current[1:]):
                    with self.subTest(codes=codes):
                        part.execute("delete from ett_normalization_results")
                        part.executemany("insert into ett_normalization_results values(?)", [(c,) for c in codes])
                        part.commit()
                        interval = [(codes[0], codes[-1], path, file_identity(path))]
                        if codes == current:
                            verify_reviewed_chapter(catalog, "25", interval)
                        else:
                            with self.assertRaises(ValueError):
                                verify_reviewed_chapter(catalog, "25", interval)
                        whole = [("2500000000", "2599999999", path, file_identity(path))]
                        if codes == current:
                            verify_reviewed_chapter(catalog, "25", whole, whole_chapter=True)
                            with self.assertRaises(ValueError):
                                verify_reviewed_chapter(catalog, "25", whole)
                        else:
                            with self.assertRaises(ValueError):
                                verify_reviewed_chapter(catalog, "25", whole, whole_chapter=True)


class LocalProfileTests(unittest.TestCase):
    def test_upgrade_keeps_old_drafts_and_new_clarifications(self):
        from app.services.local_pilot_invoice import PilotDrafts

        for width in (7, 8, 11, 12):
            with self.subTest(width=width), TemporaryDirectory(prefix="tariff-invoice-handoff-") as old, TemporaryDirectory() as fresh:
                before = PilotDrafts(Path(old))
                draft = before.create("declarant", [{"line": 1, "description": "Посуда", "quantity": 6, "unit": "шт"}])
                before.choose("declarant", draft["draft_id"], 1, "7323940000", "кухонная посуда")
                with closing(sqlite3.connect(before.path)) as db, db:
                    if width < 12:
                        db.execute("ALTER TABLE draft_lines DROP COLUMN quantity_confirmed_source")
                    else:
                        db.execute("UPDATE draft_lines SET quantity_confirmed_source=1")
                    if width < 11:
                        for field in ("unit_price", "line_total", "currency"):
                            db.execute(f"ALTER TABLE draft_lines DROP COLUMN {field}")
                    else:
                        db.execute("UPDATE draft_lines SET unit_price=?, line_total=?, currency=?", ("17.50", "105.00", "EUR"))
                    if width == 7:
                        db.execute("ALTER TABLE draft_lines DROP COLUMN clarification")
                after = PilotDrafts(Path(fresh))
                restore_local_drafts(before.path, after.path)
                line = after.read("declarant", draft["draft_id"])["lines"][0]
                self.assertEqual((line["quantity"], line["unit"], line["selected_code"]), (6, "шт", "7323940000"))
                self.assertEqual(line["clarification"], "" if width == 7 else "кухонная посуда")
                with closing(sqlite3.connect(after.path)) as db:
                    values = db.execute("SELECT unit_price, line_total, currency FROM draft_lines").fetchone()
                    self.assertEqual(values, ("17.50", "105.00", "EUR") if width >= 11 else (None, None, None))
                    flag, = db.execute("SELECT quantity_confirmed_source FROM draft_lines").fetchone()
                    self.assertEqual(flag, int(width == 12))
                with self.assertRaisesRegex(ValueError, "Fresh pilot"):
                    restore_local_drafts(before.path, after.path)

    def test_incomplete_handoff_keeps_the_destination_empty(self):
        from app.services.local_pilot_invoice import PilotDrafts

        with TemporaryDirectory(prefix="tariff-invoice-handoff-") as old, TemporaryDirectory() as fresh:
            before = PilotDrafts(Path(old))
            after = PilotDrafts(Path(fresh))
            before.create("declarant", [{"line": 1, "description": "Стакан", "quantity": 6, "unit": "шт"}])
            for suffix in ("-journal", "-wal", "-shm"):
                with self.subTest(suffix=suffix):
                    marker = Path(str(before.path) + suffix)
                    marker.touch()
                    with self.assertRaisesRegex(ValueError, "outstanding SQLite journal"):
                        restore_local_drafts(before.path, after.path)
                    marker.unlink()
            with closing(sqlite3.connect(before.path)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            with self.assertRaisesRegex(ValueError, "rollback-journal mode"):
                restore_local_drafts(before.path, after.path)
            with closing(sqlite3.connect(after.path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM draft_lines").fetchone(), (0,))

    def test_empty_owner_file_is_incomplete(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile"
            path.write_text("{}")
            path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "field set"):
                read_auth_file(path)

    def test_world_readable_file_is_rejected_before_parsing(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile"
            path.touch(mode=0o600)
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "owner-only"):
                read_auth_file(path)

    def test_git_worktree_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / ".git").touch()
            with self.assertRaisesRegex(ValueError, "outside Git"):
                read_auth_file(folder / "absent")

    def test_symlink_is_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile"
            original = path.with_suffix(".original")
            original.touch(mode=0o600)
            os.symlink(original, path)
            with self.assertRaises(OSError):
                read_auth_file(path)


class DurableInvoiceTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.private = self.enterContext(TemporaryDirectory())
        self.home = Path(self.private).resolve()
        self.enterContext(patch("app.local_pilot_profile.Path.home", return_value=self.home))
        parent = self.home / "Library" / "Application Support"
        parent.mkdir(parents=True)
        self.archive = parent / "training"
        self.key = os.urandom(32).hex()

    def working(self):
        from app.services.local_pilot_invoice import PilotDrafts
        return PilotDrafts(Path(self.enterContext(TemporaryDirectory())))

    def opened(self, working, create=False):
        from app.local_pilot_profile import LocalDraftBackup
        backup = LocalDraftBackup(self.archive, self.key, working.path, create=create)
        self.addCleanup(backup.close)
        working.backup = backup
        return backup

    def test_lost_temp_is_restored_with_all_fields_and_scoped_list(self):
        before = self.working()
        backup = self.opened(before, True)
        row = {"line": 1, "description": "Учебная строка", "quantity": 4.5, "unit": "кг",
               "unit_price": "7.00", "line_total": "31.50", "currency": "EUR", "quantity_confirmed_source": 1}
        first = before.create("declarant", [row])["draft_id"]
        chosen = before.choose("declarant", first, 1, "0409000000", "проверенный образец")
        other = before.create("other", [{**row, "description": "Другая учебная строка"}])
        backup.close()
        before.path.unlink()
        after = self.working()
        self.opened(after)
        self.assertEqual(after.read("declarant", first), chosen)
        self.assertEqual(after.saved("declarant", 0, 20)["items"],
                         [{"draft_id": first, "first_description": row["description"], "line_count": 1}])
        self.assertEqual(after.saved("other", 0, 20)["items"][0]["draft_id"], other["draft_id"])
        self.assertEqual(after.saved("absent", 0, 20)["items"], [])

    def test_invalid_or_missing_archive_does_not_start_and_another_writer_is_rejected(self):
        from app.local_pilot_profile import LocalDraftBackup
        current = self.working()
        handle = self.opened(current, True)
        with self.assertRaises(BlockingIOError):
            LocalDraftBackup(self.archive, self.key, self.working().path, create=False)
        handle.close()
        empty = self.working()
        self.opened(empty).close()
        self.assertEqual(empty.saved("declarant", 0, 20)["items"], [])
        with self.assertRaises(FileExistsError):
            self.opened(self.working(), True)
        handle.path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.opened(self.working())
        self.assertFalse(handle.path.exists())
        handle.path.touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "initialized"):
            self.opened(self.working())

    def test_changed_profile_changed_contents_and_wrong_directory_are_refused(self):
        from app.local_pilot_profile import LocalDraftBackup
        from shutil import copytree
        current = self.working()
        handle = self.opened(current, True)
        current.create("declarant", [{"line": 1, "description": "Пример", "quantity": 1, "unit": "шт"}])
        handle.close()
        for d, key in ((self.archive, self.key[::-1]), (self.archive.with_name("another"), self.key)):
            if d != self.archive:
                copytree(self.archive, d)
            with self.assertRaisesRegex(ValueError, "does not match"):
                LocalDraftBackup(d, key, self.working().path, create=False)
        with closing(sqlite3.connect(handle.path)) as db, db:
            db.execute("UPDATE draft_lines SET quantity=2")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.opened(self.working())
        with closing(sqlite3.connect(handle.path)) as db, db:
            db.execute("DELETE FROM draft_lines")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.opened(self.working())

    def test_failed_replication_rolls_back_both_local_copies(self):
        from fastapi import HTTPException
        current = self.working()
        backup = self.opened(current, True)
        initial = current.create("declarant", [{"line": 1, "description": "Пример", "quantity": 2, "unit": "шт"}])
        with closing(sqlite3.connect(backup.path)) as db, db:
            db.execute("DELETE FROM backup_seal")
        with self.assertRaises(HTTPException) as caught:
            current.choose("declarant", initial["draft_id"], 1, "0409000000", "")
        self.assertEqual(caught.exception.status_code, 503)
        with closing(sqlite3.connect(backup.path)) as db:
            self.assertIsNone(db.execute("SELECT selected_code FROM draft_lines").fetchone()[0])
        self.assertEqual(current.read("declarant", initial["draft_id"]), initial)

    def test_default_profile_stays_ephemeral_and_backup_permission_is_checked(self):
        from app.local_pilot_profile import LocalDraftBackup
        current = self.working()
        current.create("declarant", [{"line": 1, "description": "Пример", "quantity": 2, "unit": "шт"}])
        self.assertEqual(current.saved("declarant", 0, 20), {"items": [], "next_offset": None})
        protected = self.opened(self.working(), True)
        protected.close()
        protected.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "0600"):
            self.opened(self.working())
        with self.assertRaisesRegex(ValueError, "Application Support"):
            LocalDraftBackup(self.home / "outside", self.key, self.working().path, create=True)

    def test_concurrent_owners_keep_their_complete_draft_lists(self):
        from concurrent.futures import ThreadPoolExecutor
        working = self.working()
        handle = self.opened(working, True)

        def save(number):
            owner = f"synthetic-{number % 2}"
            draft = working.create(owner, [{"line": 1, "description": f"Образец {number}", "quantity": number, "unit": "шт"}])
            return owner, working.choose(owner, draft["draft_id"], 1, "0409000000", "")

        with ThreadPoolExecutor(max_workers=4) as pool:
            expected = list(pool.map(save, range(1, 9)))
        handle.close()
        fresh = self.working()
        self.opened(fresh)
        for owner, draft in expected:
            self.assertEqual(fresh.read(owner, draft["draft_id"]), draft)
        for owner in {"synthetic-0", "synthetic-1"}:
            first = fresh.saved(owner, 0, 2)
            self.assertEqual(first["next_offset"], 2)
            last = fresh.saved(owner, first["next_offset"], 2)
            self.assertIsNone(last["next_offset"])
            self.assertEqual({item["draft_id"] for item in first["items"] + last["items"]},
                             {draft["draft_id"] for subject, draft in expected if subject == owner})
