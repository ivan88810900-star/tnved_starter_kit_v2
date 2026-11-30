"""Assemble reviewed, unmodified ETT slices for staging. No network or server driver."""
import argparse
import hashlib
import json
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

TABLES = ("source_objects", "ingest_runs", "ett_collected_rows", "ett_normalization_results")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def readonly(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1", uri=True))


def entries(db, table):
    db.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY 1,2")]


def sql_name(column):
    if not column.isidentifier():
        raise ValueError("invalid column")
    return '"' + column + '"'


def replay(db, payload, *, fault=False):
    db.execute("BEGIN IMMEDIATE")
    written = 0
    try:
        for table in TABLES:
            primary = sorted((r for r in db.execute(f"PRAGMA table_info({table})") if r[5]), key=lambda r: r[5])
            condition = " AND ".join(sql_name(r[1]) + "=?" for r in primary)
            for record in payload[table]:
                columns = ",".join(map(sql_name, record))
                values = tuple(record.values())
                key = tuple(record[r[1]] for r in primary)
                query = f"SELECT {columns} FROM {table} WHERE {condition}"
                found = db.execute(query, key).fetchone()
                if found is None:
                    bind = ",".join("?" for v in values)
                    db.execute(f"INSERT INTO {table} ({columns}) VALUES ({bind})", values)
                    written += 1
                    found = db.execute(query, key).fetchone()
                if tuple(found) != values:
                    raise ValueError(f"existing {table} key differs")
            if fault and table == "ett_collected_rows":
                raise InterruptedError("injected before normalization")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("broken foreign key")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return written


def assemble(index, output, *, project_ranges=False):
    payload = {t: [] for t in TABLES}
    source_digests = {}
    retained = {}
    quarantine = {}
    projected = {}
    crosswalk = []
    identities = []
    codes = set()
    schema = None
    groups = {}
    for spec in index:
        groups.setdefault(spec["chapter"], []).append(spec)
    for ch, specs in sorted(groups.items()):
        chapter = {t: [] for t in TABLES}
        source = None
        positions = set()
        collisions = 0
        originals = []
        slice_ids = {}
        for spec in specs:
            path = Path(spec["path"])
            blob = path.read_bytes()
            if digest(blob) != spec["sha256"]:
                raise ValueError(f"changed input {path.name}")
            retained[f"parts/{ch}/{path.name}"] = blob
            with readonly(path) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError(f"invalid source {path.name}")
                ddl = {t: db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()[0] for t in TABLES}
                if schema is None:
                    schema = ddl
                if schema != ddl:
                    raise ValueError("input schema changed")
                rows = {t: entries(db, t) for t in TABLES}
            originals.append(rows)
            run, = rows["ingest_runs"]
            if run["run_id"] in slice_ids:
                raise ValueError("duplicate slice identity")
            slice_ids[run["run_id"]] = {"input_file": path.name, "input_sha256": spec["sha256"]}
            sole, = rows["source_objects"]
            if source and source != sole:
                raise ValueError(f"source collision in {ch}")
            source = sole
            raw = {r["row_sha256"]: r for r in rows["ett_collected_rows"]}
            if len(raw) != len(rows["ett_normalization_results"]):
                raise ValueError("RAW/normalization cardinality mismatch")
            for n in rows["ett_normalization_results"]:
                r = raw.pop(n["raw_row_sha256"])
                c = n["hs_code"]
                if (r["hs_code"] != c or c in codes or not c.startswith(ch)
                        or n["legal_status"] != "UNVERIFIED" or n["verified"] or n["admitted"]
                        or r["source_id"] != source["source_id"] or n["source_id"] != r["source_id"]):
                    raise ValueError(f"invalid row {c}")
                codes.add(c)
                position = (n["source_id"], n["ordinal"], n["parser_version"])
                collisions += position in positions
                positions.add(position)
            for t in TABLES[1:]:
                chapter[t].extend(rows[t])
            identities.append({k: v for k, v in spec.items() if k != "path"} | {"file": path.name, "rows": len(rows[TABLES[-1]])})
        chapter["source_objects"] = [source]
        source_digests[ch] = source["sha256"]
        if collisions and project_ranges:
            from ett_source_ordinals import project_chapter

            slices, links = project_chapter(ch, originals)
            if len(links) != len(chapter[TABLES[-1]]) or len(slices) != len(originals):
                raise ValueError("source projection lost rows")
            for link in links:
                crosswalk.append(link | slice_ids[link["run_id"]])
            for name in TABLES[1:]:
                chapter[name] = [row for part in slices for row in part[name]]
            projected[ch] = {"rows": len(links), "parts": len(slices), "resolved_ordinal_conflicts": collisions}
        if collisions and not project_ranges:
            quarantine[ch] = {"overlapping_normalization_keys": collisions, "rows": len(chapter[TABLES[-1]]),
                              "constraint": "uq_ett_normalization_source_ordinal_version"}
        else:
            for t in TABLES:
                payload[t].extend(chapter[t])
    if not payload[TABLES[-1]]:
        raise ValueError("no compatible group")
    with tempfile.TemporaryDirectory() as tmp:
        with closing(sqlite3.connect(Path(tmp)/"trial.sqlite")) as db, closing(sqlite3.connect(":memory:")) as backup:
            db.execute("PRAGMA foreign_keys=ON")
            for t in TABLES:
                db.execute(schema[t])
            db.backup(backup)
            try:
                replay(db, payload, fault=True)
            except InterruptedError:
                pass
            if any(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES):
                raise AssertionError("partial transaction")
            inserted = replay(db, payload)
            if replay(db, payload) != 0:
                raise AssertionError("replay wrote data")
            before = {t: digest(encode(entries(db,t))) for t in TABLES}
            conflict = dict(payload)
            conflict["source_objects"] = [dict(payload["source_objects"][0], authority="changed")]
            try:
                replay(db, conflict)
            except ValueError:
                pass
            else:
                raise AssertionError("conflict accepted")
            backup.backup(db)
            if any(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES):
                raise AssertionError("backup restore failed")
            if replay(db, payload) != inserted or before != {t: digest(encode(entries(db,t))) for t in TABLES}:
                raise AssertionError("post-restore readback mismatch")
    if project_ranges:
        retained["ett_source_ordinals.py"] = Path(__file__).with_name("ett_source_ordinals.py").read_bytes()
        retained["source-ordinal-crosswalk.json"] = encode(crosswalk)
    retained["ready.json"] = encode(payload)
    retained["assemble.py"] = Path(__file__).read_bytes()
    manifest = {"target": "tariff_staging.tariff_ingest", "scope": "UNVERIFIED", "sources": source_digests,
                "input_parts": identities, "input_rows": len(codes), "quarantine": quarantine, "source_ordinal_projections": projected,
                "compatible_counts": {t:len(payload[t]) for t in TABLES}, "readback_sha256": before,
                "tested": {"engine":"SQLite","inserted":inserted,"replay_changes":0,"interrupted_rollback":True,
                           "conflict_rejected":True,"restored_and_replayed":True}, "target_overlap":"NOT_OBSERVED_DB_HOLD",
                "sha256": {k:digest(v) for k,v in retained.items()}}
    retained["manifest.json"] = encode(manifest)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(retained.items()):
            info = zipfile.ZipInfo(name)
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    print(json.dumps({"sha256":digest(output.read_bytes()),"chapters":len(groups),"parts":len(index),
                      "input_rows":len(codes),"held":quarantine,"ready":manifest["compatible_counts"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("index", type=Path, help="JSON list of chapter, path and verified sha256")
    parser.add_argument("new_zip", type=Path)
    parser.add_argument("--source-ordinals", action="store_true", help="Validate and project partitioned sources to a versioned whole-document ordinal sequence")
    args = parser.parse_args()
    assemble(json.loads(args.index.read_bytes()), args.new_zip, project_ranges=args.source_ordinals)
