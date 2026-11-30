"""Offline rejection tests. No passwords, tokens or private records are created."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.local_pilot_profile import read_auth_file, restore_local_drafts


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
