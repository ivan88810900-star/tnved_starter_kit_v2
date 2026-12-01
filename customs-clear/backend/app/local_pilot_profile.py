"""Run the pinned reference pilot on loopback with an optional local login profile."""
import argparse
import fcntl
import hmac
import json
import os
from pathlib import Path
import sqlite3
import stat
from contextlib import closing
import sys

BACKEND = Path(__file__).resolve().parents[1]
AUTH_FIELDS = {"SECRET_KEY", "ADMIN_PASSWORD", "VIEWER_PASSWORD", "DECLARANT_PASSWORD"}
PATH_FIELDS = {
    "catalog_and_rates": "TARIFF_PILOT_DATA",
    "additional_rates": "TARIFF_PILOT_ADDITIONAL_RATES",
    "partitioned_rates": "TARIFF_PILOT_PARTITIONED_RATES",
    "frontend": "TNVED_RECOVERY_FRONTEND",
}


def read_auth_file(path: Path) -> dict[str, str]:
    # Only a separately provisioned local file can enable login.
    parent = path.parent.resolve(strict=True)
    if any((p / ".git").exists() for p in (parent, *parent.parents)):
        raise ValueError("The authentication file must be outside Git")
    fd = os.open(parent / path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 16384):
            raise ValueError("Expected an owner-only regular authentication file (0600)")
        values = json.load(stream)
    if not isinstance(values, dict) or set(values) != AUTH_FIELDS:
        raise ValueError("Incorrect authentication field set")
    if not all(isinstance(v, str) and v.strip() and v == v.strip() for v in values.values()):
        raise ValueError("Incomplete authentication profile")
    if len(values["SECRET_KEY"].encode()) < 32:
        raise ValueError("HS256 requires a signing key of at least 32 bytes")
    return values


def restore_local_drafts(previous: Path, current: Path) -> None:
    """Carry a stopped pilot's draft rows into its replacement before serving HTTP."""
    parent = previous.parent
    if (previous.name != "invoice-drafts.sqlite" or not parent.name.startswith("tariff-invoice-handoff-")
            or parent.is_symlink() or previous.is_symlink() or not previous.is_file()
            or parent.stat().st_uid != os.getuid() or stat.S_IMODE(parent.stat().st_mode) != 0o700
            or previous.stat().st_uid != os.getuid() or previous.samefile(current)):
        raise ValueError("Expected the private handoff of a stopped local pilot")
    # An immutable SQLite reader would ignore unapplied journal contents.
    if any(Path(str(previous) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("Draft handoff contains an outstanding SQLite journal")
    with previous.open("rb") as source:
        # Header bytes 18 and 19 are SQLite's write/read format versions.
        source.seek(18)
        if source.read(2) != bytes((1, 1)):
            raise ValueError("Draft handoff requires the pilot rollback-journal mode")
    base = ("owner", "draft_id", "line", "description", "quantity", "unit", "selected_code")
    with closing(sqlite3.connect(previous.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as src, closing(sqlite3.connect(current)) as dst:
        src.execute("PRAGMA trusted_schema=OFF")
        if src.execute("SELECT type FROM sqlite_schema WHERE name='draft_lines'").fetchall() != [("table",)]:
            raise ValueError("Unexpected draft table")
        columns = tuple(r[1] for r in src.execute("PRAGMA table_info(draft_lines)"))
        clarified = (*base, "clarification")
        priced = (*clarified, "unit_price", "line_total", "currency")
        if columns not in (base, clarified, priced, (*priced, "quantity_confirmed_source")) or src.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Unrecognized or damaged local drafts")
        if dst.execute("SELECT 1 FROM draft_lines LIMIT 1").fetchone():
            raise ValueError("Fresh pilot drafts expected")
        fields = ",".join(columns)
        with dst:
            dst.executemany(f"INSERT INTO draft_lines ({fields}) VALUES ({','.join('?' for _ in columns)})",
                            src.execute(f"SELECT {fields} FROM draft_lines"))


class LocalDraftBackup:
    """Owner-only recovery copy participating in the same transaction as the working draft."""

    filename = "draft-backup.sqlite"

    def __init__(self, directory: Path, key: str, current: Path, *, create: bool):
        support = Path.home() / "Library" / "Application Support"
        if (not directory.is_absolute() or directory == support or not directory.is_relative_to(support)
                or directory.resolve() != directory or not directory.parent.is_dir()
                or any((p / ".git").exists() for p in (directory, *directory.parents))):
            raise ValueError("Choose a private local directory under Library/Application Support")
        if create:
            directory.mkdir(mode=0o700)  # Exclusive: never initialize an existing profile.
        self.path = directory / self.filename
        self.key = hmac.digest(key.encode(), b"tariff-invoice-backup.v1\0" + os.fsencode(directory), "sha256")
        self.lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            private = os.fstat(self.lock)
            if private.st_uid != os.getuid() or stat.S_IMODE(private.st_mode) != 0o700:
                raise ValueError("Expected a private local backup directory (0700)")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if create:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
            self.identity = self._identity()
            # mode=rw rejects a missing file. Only initialization above may create one.
            with closing(sqlite3.connect(current)) as work, closing(sqlite3.connect(self._uri(), uri=True)) as backup:
                backup.execute("PRAGMA trusted_schema=OFF")
                if create:
                    work.backup(backup)
                    with backup:
                        backup.execute("CREATE TABLE backup_seal (id INTEGER PRIMARY KEY CHECK(id=1), digest BLOB NOT NULL)")
                        backup.execute("INSERT INTO backup_seal VALUES (1,?)", (self._digest(backup, "main"),))
                    os.fsync(self.lock)
                else:
                    schema = "SELECT type,name,sql FROM sqlite_schema WHERE name='draft_lines'"
                    actual = backup.execute(schema).fetchall()
                    unexpected = backup.execute("SELECT 1 FROM sqlite_schema WHERE name NOT IN "
                                                "('draft_lines','sqlite_autoindex_draft_lines_1','backup_seal') LIMIT 1").fetchone()
                    if (actual != work.execute(schema).fetchall() or unexpected
                            or backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                            or backup.execute("PRAGMA journal_mode").fetchone() != ("delete",)):
                        raise ValueError("Expected an initialized and intact invoice backup")
                    seal = backup.execute("SELECT digest FROM backup_seal WHERE id=1").fetchone()
                    if not seal or not hmac.compare_digest(self._digest(backup, "main"), seal[0]):
                        raise ValueError("Invoice backup does not match this profile or its contents")
                    if work.execute("SELECT 1 FROM draft_lines LIMIT 1").fetchone():
                        raise ValueError("Fresh local draft copy expected")
                    width = len(work.execute("PRAGMA table_info(draft_lines)").fetchall())
                    with work:
                        work.executemany("INSERT INTO draft_lines VALUES (" + ",".join("?" for _ in range(width)) + ")",
                                         backup.execute("SELECT * FROM draft_lines ORDER BY rowid"))
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None

    def _uri(self):
        return self.path.as_uri() + "?mode=rw"

    def _identity(self):
        info = self.path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Expected a private local backup file (0600)")
        return info.st_dev, info.st_ino

    def _digest(self, db, schema):
        digest = hmac.new(self.key, digestmod="sha256")
        for row in db.execute(f"SELECT * FROM {schema}.draft_lines ORDER BY owner,draft_id,line"):
            digest.update(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
            digest.update(b"\n")
        return digest.digest()

    def attach(self, db):
        if self.lock is None or self._identity() != self.identity:
            raise ValueError("The local backup file has changed")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("ATTACH DATABASE ? AS saved", (self._uri(),))
        # The two files participate in a single SQLite rollback-journal commit.
        if any(db.execute(f"PRAGMA {schema}.journal_mode").fetchone() != ("delete",) for schema in ("main", "saved")):
            raise ValueError("Rollback-journal mode required for both draft copies")
        db.execute("PRAGMA main.synchronous=EXTRA")
        db.execute("PRAGMA saved.synchronous=EXTRA")
        db.execute("PRAGMA fullfsync=ON")
        db.execute("BEGIN IMMEDIATE")

    def save(self, db, owner, draft_id):
        ids = (owner, draft_id)
        db.execute("DELETE FROM saved.draft_lines WHERE owner=? AND draft_id=?", ids)
        db.execute("INSERT INTO saved.draft_lines SELECT * FROM main.draft_lines WHERE owner=? AND draft_id=?", ids)
        digest = self._digest(db, "main")
        if not hmac.compare_digest(digest, self._digest(db, "saved")):
            raise ValueError("Local draft copies disagree")
        if db.execute("UPDATE saved.backup_seal SET digest=? WHERE id=1", (digest,)).rowcount != 1:
            raise ValueError("Missing local backup seal")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18017)
    parser.add_argument("--auth-file", type=Path)
    parser.add_argument("--sgr-evidence", type=Path, help="Pinned local public registry excerpt for the authenticated pilot")
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--init-local-draft-backup", type=Path, metavar="NEW_DIRECTORY",
                          help="Create an owner-only backup of future invoice drafts under Library/Application Support")
    recovery.add_argument("--open-local-draft-backup", type=Path, metavar="EXISTING_DIRECTORY",
                          help="Verify and restore an existing local invoice backup before serving")
    recovery.add_argument("--resume-local-drafts", type=Path, help="Private temporary handoff during an authenticated pilot update")
    args = parser.parse_args()
    if (args.resume_local_drafts or args.init_local_draft_backup or args.open_local_draft_backup) and not args.auth_file:
        parser.error("draft handoff requires the authenticated local profile")
    if args.sgr_evidence and not args.auth_file:
        parser.error("the optional local registry excerpt requires the authenticated profile")
    if not 1 <= args.port <= 65535:
        parser.error("invalid loopback port")
    config = json.loads(args.config.read_text())
    if set(config) - {"reviewed_packages"} != set(PATH_FIELDS) | {"partitioned_chapters"}:
        parser.error("unexpected pilot configuration")
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "PYTHONNOUSERSITE": "1",
    }
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    for field, variable in PATH_FIELDS.items():
        path = (args.root / config[field]).resolve(strict=True)
        if not path.is_dir():
            parser.error(f"expected a directory for {field}")
        env[variable] = str(path)
    if "reviewed_packages" in config:
        reviewed = config["reviewed_packages"]
        if set(reviewed) != {"directory", "manifest", "sha256"}:
            parser.error("invalid reviewed package configuration")
        env["TARIFF_PILOT_REVIEWED_DIRECTORY"] = str((args.root / reviewed["directory"]).resolve(strict=True))
        env["TARIFF_PILOT_REVIEWED_MANIFEST"] = str((args.root / reviewed["manifest"]).resolve(strict=True))
        env["TARIFF_PILOT_REVIEWED_SHA256"] = reviewed["sha256"]
    if not (Path(env["TNVED_RECOVERY_FRONTEND"]) / "index.html").is_file():
        parser.error("build the local pilot frontend first")
    env["TARIFF_PILOT_PARTITIONED_CHAPTERS"] = ",".join(config["partitioned_chapters"])
    if args.auth_file is not None:
        try:
            env.update(read_auth_file(args.auth_file))
        except (OSError, ValueError):
            parser.error("cannot load the private local authentication file")
        env.update(TARIFF_PILOT_LOGIN="1", AUTH_ACCESS_COOKIE_NAME="tariff_pilot_session",
                   AUTH_ACCESS_COOKIE_PATH="/api", AUTH_ACCESS_COOKIE_SAMESITE="strict")
    if args.sgr_evidence:
        path = args.sgr_evidence.resolve(strict=True)
        if not path.is_file():
            parser.error("expected a local registry evidence file")
        env["TARIFF_PILOT_SGR_EVIDENCE"] = str(path)
    if directory := args.init_local_draft_backup or args.open_local_draft_backup:
        env["TARIFF_PILOT_DRAFT_BACKUP_DIRECTORY"] = str(directory)
        env["TARIFF_PILOT_DRAFT_BACKUP_MODE"] = "create" if args.init_local_draft_backup else "open"
    if args.resume_local_drafts:
        env["TARIFF_PILOT_RESUME_DRAFTS"] = str(args.resume_local_drafts.absolute())
    os.execve(sys.executable, [
        sys.executable, "-B", "-m", "uvicorn", "app.local_pilot:create_app", "--factory",
        "--app-dir", str(BACKEND), "--host", "127.0.0.1", "--port", str(args.port),
        "--no-access-log",
    ], env)


if __name__ == "__main__":
    main()
