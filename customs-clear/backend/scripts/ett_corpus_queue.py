"""Capture the frozen ETT corpus into bounded, offline, unverified staging batches."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

CAP = 86
CHAPTERS = [f"{n:02}" for n in range(1, 98) if n != 77]
OFFLINE_ENGINE = {
    "staging_raw_ingest": "1d0c7ad544a7113167d5d05adda4debd9cdc1607854887c5522d2c64bc1d2889",
    "staging_ett_ingest": "2f7b88096d2459bac10ed1c15ed0bd96f395591d41a918b9facc3c5a0a3b532d",
    "staging_nsi_ingest": "cab4c7fab60bbe2777d108dd0d036547fa266a28b8060e04d1f4a5f2b88811c4",
}
ANCHOR = re.compile(r"^\s*([^\w\s]*?)\s*(\d{4})\s+(\d{2})\s+(\d{3})\s+(\d)(?=\s|$)")
PLAIN = re.compile(r"\d+(?:[,.]\d+)?")
CATALOG_SHA = "5970cdcf9a162417ea4264e3461accd64f1aeddf8e49ea137a3d8b29dedf5021"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def jsonl(path, records):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def load_engine(root):
    for name, wanted in OFFLINE_ENGINE.items():
        if file_sha(root / f"app/services/{name}.py") != wanted:
            raise ValueError(f"Frozen staging code changed: {name}")
    sys.path.insert(0, str(root))
    return [importlib.import_module("app.services." + name) for name in OFFLINE_ENGINE]


def frozen_nodes(catalog, chapter):
    with closing(sqlite3.connect(catalog.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        result = db.execute(
            "select n.code,n.label,n.source_order,s.raw_lines_json from recovery_navigation n "
            "join recovery_source_text s on n.id=s.node_id where n.chapter=? order by n.source_order",
            (chapter,),
        )
        return [(code, label, order, json.loads(lines)) for code, label, order, lines in result]


def raw_layout(text, parser):
    candidates = defaultdict(list)
    for page, contents in enumerate(text.split("\f"), 1):
        for line_no, line in enumerate(contents.splitlines(), 1):
            match = ANCHOR.match(line)
            if not match:
                continue
            code = "".join(match.groups()[1:])
            item = {"page":page,"line":line_no,"text":line,"sha256":digest(line.encode())}
            try:
                item["first_line_columns"] = {
                    k:v for k,v in parser.prepare_ett_staging_batch(
                        line.encode(), batch_size=1, allow_leading_plus=True
                    )["batch"]["rows"][0].items() if k in ("description","supplementary_unit","duty_text")
                }
            except parser.StagingRawIngestError as exc:
                item["first_line_limitation"] = str(exc)
            candidates[(code, page)].append(item)
    return candidates


def header_boxes(page):
    for table in page.find_tables():
        if len(table.columns) != 4:
            continue
        bounds = table.rows[0].bbox
        head = page.crop(bounds).extract_text() or ""
        if "пошлин" in head and "Наименование" in head:
            return bounds[3], [col.bbox[0] for col in table.columns]
    return None


def line_fragments(chars):
    groups = defaultdict(list)
    for char in chars:
        groups[round(char["bottom"], 1)].append(char)
    lines = []
    for baseline, group in sorted(groups.items()):
        group.sort(key=lambda c:c["x0"])
        text = []
        end = None
        for c in group:
            if end is not None and c["x0"] - end > 1.8 and text and not text[-1].isspace():
                text.append(" ")
            text.append(c["text"])
            end = c["x1"]
        rendered = "".join(text).strip()
        if rendered:
            lines.append({"baseline":baseline,"x":round(group[0]["x0"],2),
                          "size":round(group[0]["size"],2),"text":rendered})
    return lines


def geometry(pdf, nodes):
    """Use cell boundaries and all structural anchors, including unnumbered branches."""
    import pdfplumber
    anchors = defaultdict(list)
    result = defaultdict(lambda: defaultdict(list))
    unbound = []
    for code, _, order, lines in nodes:
        for line in lines:
            anchors[line["page"]].append((line["baseline"], order, code))
    with pdfplumber.open(pdf) as doc:
        for pg, page in enumerate(doc.pages, 1):
            if not anchors.get(pg):
                page.close()
                continue
            points = sorted(anchors[pg], key=lambda a:(a[0],a[1]))
            boundaries = [a[0] - 10.5 for a in points]
            header = header_boxes(page)
            if not header:
                unbound.append({"page":pg,"reason":"table_column_header_not_located"})
                page.close()
                continue
            top, xs = header
            columns = defaultdict(list)
            for c in page.chars:
                x = (c["x0"]+c["x1"])/2
                if c["top"] < top-0.7 or x < xs[2]:
                    continue
                columns["unit" if x < xs[3] else "duty"].append(c)
            for col, chars in columns.items():
                for fragment in line_fragments(chars):
                    y = fragment["baseline"]
                    idx = bisect_right(boundaries, y)-1
                    # Normal-height lines below a new 10-digit row must not drift to an earlier label.
                    if idx < 0 or not points[idx][2] or len(points[idx][2]) != 10:
                        unbound.append({"page":pg,"column":col,"reason":"outside_leaf","fragment":fragment})
                        continue
                    key = points[idx][2]
                    result[key][col].append({"page":pg,**fragment})
            page.close()
    return result, unbound


def capture(chapter, pdf, layout_bytes, nodes, parser):
    anchors = raw_layout(layout_bytes.decode("utf8"), parser)
    cells, unbound = geometry(pdf, nodes)
    records, issues = [], []
    used = set()
    for code, label, order, desc in nodes:
        if not code or len(code) != 10:
            continue
        page = desc[0]["page"] if desc else None
        # A ten-digit reference in the description column can repeat the real
        # code on the same page. The primary anchors live in the left column;
        # retain all other mentions with their original page, line and text.
        hits = [item for item in anchors.get((code,page),[])
                if len(item["text"]) - len(item["text"].lstrip()) <= 8]

        reasons = []
        unit = cells[code]["unit"]
        duty = cells[code]["duty"]
        if len(hits) != 1:
            reasons.append("missing_or_repeated_primary_anchor")
        else:
            used.add((code,page,hits[0]["line"]))
        first = hits[0] if len(hits)==1 else None
        if not duty or not unit:
            reasons.append("unit_or_duty_column_empty")
        literal = "\n".join(x["text"] for x in duty)
        unit_text = "\n".join(x["text"] for x in unit)
        if any(x["size"] < 10 for x in duty):
            reasons.append("superscript_or_small_type_needs_review")
        if len(duty)>1 or not PLAIN.fullmatch(literal):
            reasons.append("compound_or_qualified_rate_needs_review")
        if first and "first_line_limitation" in first:
            reasons.append("first_line_layout_needs_review")
        elif first and len(duty)==1 and first["first_line_columns"]["duty_text"] != literal:
            reasons.append("layout_geometry_disagreement")
        row = {"hs_code":code, "source_order":order, "status":"RAW_UNVERIFIED",
               "page":page, "anchor":first,"description":label,"source_description_lines":desc,
               "unit_fragments":unit,"duty_fragments":duty,"duty_text":literal,
               "supplementary_unit":unit_text,"limitations":reasons}
        records.append(row)
        if reasons:
            issues.append({"code":code,"page":page,"reasons":reasons,"anchor":first,"duty_fragments":duty,"unit_fragments":unit})
    references = [dict(code=code,**item) for (code,p),items in anchors.items() for item in items if (code,p,item["line"]) not in used]
    return records, issues, references, unbound


def stage_part(path, batch, first, source, pdf_bytes, adapter, scope):
    from sqlalchemy import create_engine, MetaData, text
    from sqlalchemy.orm import Session
    engine = create_engine("sqlite:///"+str(path))
    metadata = MetaData()
    adapter.ett_staging_tables(metadata,schema=None)
    metadata.create_all(engine)
    values = [adapter.EttCollectedRow(
        i,r["hs_code"],r["description"],r["supplementary_unit"],r["duty_text"],
        r["page"],r["anchor"]["line"],r["anchor"]["text"]
    ) for i,r in enumerate(batch,1)]
    with Session(engine) as session:
        args = dict(source=source,source_bytes=pdf_bytes,rows=values,
                    scope={**scope,"first":first+1,"last":first+len(batch)},schema=None,now=source.captured_at)
        initial = adapter.ingest_ett_rows(session,**args)
        session.commit()
        changes = session.execute(text("select total_changes()")).scalar_one()
        replay = adapter.ingest_ett_rows(session,**args)
        if initial.replayed or not replay.replayed or session.execute(text("select total_changes()")).scalar_one()!=changes:
            raise ValueError("Raw staging replay mutated the batch")
        session.commit()
    engine.dispose()


def stage_slices(folder, source, pdf_bytes, rows, adapter, scope):
    valid = [r for r in rows if r["anchor"]]
    parts, failures = [], []
    for first in range(0, len(valid), CAP):
        batch = valid[first:first + CAP]
        name = f"raw-{first + 1:04}-{first + len(batch):04}.sqlite"
        with tempfile.TemporaryDirectory(dir=folder) as work:
            path = Path(work) / name
            try:
                stage_part(path, batch, first, source, pdf_bytes, adapter, scope)
                part = {"file":name,"sha256":file_sha(path),"rows":len(batch),"replay_changes":0}
                path.rename(folder/name)
                parts.append(part)
            except Exception as exc:
                failures.append({"first":first+1,"last":first+len(batch),"codes":[r["hs_code"] for r in batch],
                                 "reason":f"{type(exc).__name__}: {exc}"})
    return parts, failures


def verified_checkpoint(path, expected):
    if not path.exists():
        return None
    meta = read(path/"checkpoint.json")
    if meta["identity"] != expected:
        raise ValueError("Checkpoint identity mismatch")
    for name, sha in meta["files"].items():
        if Path(name).name != name or file_sha(path/name) != sha:
            raise ValueError(f"Checkpoint content mismatch: {name}")
    return meta


def run_raw(ch, source, pdf, captured, args, engine, identity):
    raw, adapter, nsi = engine
    final = args.out/"checkpoints"/ch/source["sha256"]/identity["algorithm_sha256"]
    prior = verified_checkpoint(final, identity)
    if prior:
        return prior["result"], True
    nodes = frozen_nodes(args.catalog,ch)
    pdf_bytes = pdf.read_bytes()
    layout = subprocess.check_output([str(args.pdftotext),"-layout",str(pdf),"-"])
    retained = args.retained/f"chapter-{ch}.layout.txt"
    if identity["retained_source_same_revision"] and layout != retained.read_bytes():
        raise ValueError("Fresh PDF text differs from the independent retained layout")
    records, issues, references, unbound = capture(ch,pdf,layout,nodes,raw)
    final.parent.mkdir(parents=True,exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".capture-",dir=final.parent))
    try:
        (temp/"source.layout.txt").write_bytes(layout)
        jsonl(temp/"rows.jsonl",records)
        jsonl(temp/"priority-rows.jsonl",issues)
        jsonl(temp/"separate-code-mentions.jsonl",references)
        jsonl(temp/"unbound-cell-fragments.jsonl",unbound)
        source_obj = nsi.SourceObject(
            source_id="eec-ett:"+ch+":"+source["sha256"],authority="EEC",dataset="EEC-ETT",
            source_url=source["url"],source_revision=source["sha256"],object_bucket="official-originals",
            object_key=f"ett/chapter-{ch}/{source['sha256']}/original.pdf",
            sha256=source["sha256"],size_bytes=len(pdf_bytes),media_type="application/pdf",
            captured_at=datetime.fromisoformat(captured))
        parts, failures = stage_slices(temp,source_obj,pdf_bytes,records,adapter,{"chapter":ch,"phase":"RAW_UNVERIFIED"})
        result = {"chapter":ch,"status":"RAW_UNVERIFIED","source":source,"expected_codes":len(records),"full_layout_sha256":digest(layout),
                  "raw_rows":sum(p["rows"] for p in parts),"with_duty_and_unit":sum(bool(r["duty_text"] and r["supplementary_unit"]) for r in records),
                  "missing":[r["hs_code"] for r in records if not r["anchor"] or not r["duty_text"] or not r["supplementary_unit"]],
                  "priority_rows":len(issues),"priority_reasons":dict(Counter(s for r in issues for s in r["reasons"])),
                  "separate_code_mentions":len(references),"unbound_fragments":len(unbound),"parts":parts,"failed_parts":failures,
                  "normalized":0,"admitted":0,"verified":0,"connected":False,"checkpoint":str(final.relative_to(args.out))}
        if failures:
            result["status"] = "PARTIAL_RAW"
            final = args.out/"attempts"/ch/source["sha256"]/temp.name.removeprefix(".capture-")
            final.parent.mkdir(parents=True,exist_ok=True)
            result["checkpoint"] = str(final.relative_to(args.out))
        files = {p.name:file_sha(p) for p in sorted(temp.iterdir())}
        write_json(temp/"checkpoint.json",{"identity":identity,"files":files,"result":result})
        try:
            temp.rename(final)
        except OSError:
            if not final.is_dir():
                raise
            verified_checkpoint(final,identity)
        return result,False
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def existing(ch, source, args, pins, profile):
    if ch in pins["chapters"] or ch in pins["additional_chapters"]:
        extra = ch in pins["additional_chapters"]
        pin = pins["additional_chapters" if extra else "chapters"][ch]
        directory = args.project/profile["additional_rates" if extra else "catalog_and_rates"]
        parts = [{"file":ch+".sqlite","sha256":pin["sha256"]}]
    else:
        pin = pins["partitioned_chapters"].get(ch) or args.reviewed_data["chapters"][ch]
        directory = args.project/profile["partitioned_rates"] if int(ch)<53 else args.reviewed.parent/"data"
        parts = pin["parts"]
    stats = Counter()
    for part in parts:
        path = directory/part["file"]
        if file_sha(path) != part["sha256"]:
            raise ValueError(f"Changed prepared part {part['file']}")
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            if db.execute("select distinct sha256 from source_objects").fetchall() != [(source["sha256"],)]:
                raise ValueError(f"Prepared rate source differs: {ch}")
            stats["raw_rows"] += db.execute("select count(*) from ett_collected_rows").fetchone()[0]
            stats["normalized"] += db.execute("select count(*) from ett_normalization_results").fetchone()[0]
            for state,n in db.execute("select syntax_status,count(*) from ett_normalization_results group by syntax_status"):
                stats[state] += n
    expect = {c for c,_,_,_ in frozen_nodes(args.catalog,ch) if c and len(c)==10}
    emitted = set()
    for part in parts:
        with closing(sqlite3.connect((directory/part["file"]).resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            emitted.update(r[0] for r in db.execute("select hs_code from ett_collected_rows"))
    return {"chapter":ch,"status":"CONNECTED_LOCAL_UNVERIFIED" if int(ch)<=52 else "PREPARED_LOCAL_UNVERIFIED",
            "source":source,"parts":parts,"ZIP_sha256":pin["ZIP_sha256"],"expected_codes":len(expect),
            "missing":sorted(expect-emitted),"extra_codes":sorted(emitted-expect),"verified":0,"admitted":0,
            "priority_rows":stats["AMBIGUOUS"],"connected":int(ch)<=52,**stats}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project","catalog","current","retained","pins","profile","reviewed","engine","pdftotext","out"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--metrics",type=Path,required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    start = time.monotonic()
    if file_sha(args.catalog)!=CATALOG_SHA:
        raise ValueError("Unexpected independent reference catalog")
    engine = load_engine(args.engine)
    pins,profile = read(args.pins),read(args.profile)
    args.reviewed_data = read(args.reviewed) if args.reviewed.exists() else {"chapters":{}}
    saved_index = read(args.current/"manifest.json")
    index = {e["chapter"]:e for e in saved_index["chapters"]}
    with closing(sqlite3.connect(args.catalog.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        catalog_sources = {ch:(sha,url) for ch,sha,url in db.execute(
            "select distinct n.chapter,s.sha256,s.url from recovery_navigation n join recovery_sources s "
            "on n.source_id=s.id where length(n.code)=10")}
    algorithm = file_sha(Path(__file__))
    groups, resumed, reused = [],0,0
    for ch in CHAPTERS:
        try:
            detail = index[ch]
            source = {k:detail[k] for k in ("sha256","url","bytes")}
            pdf = args.current/f"chapter-{ch}.pdf"
            independent = read(args.retained/f"chapter-{ch}.provenance.json")
            retained_same = independent["sha256"]==source["sha256"] and independent["url"]==source["url"]
            if file_sha(pdf)!=source["sha256"] or catalog_sources[ch]!=(source["sha256"],source["url"]):
                raise ValueError("Frozen PDF, official index and capture provenance differ")
            if 30<=int(ch)<=54:
                result = existing(ch,source,args,pins,profile)
                reused += 1
            else:
                identity = {"source":source, "catalog_sha256":CATALOG_SHA,"algorithm_sha256":algorithm,
                            "retained_source_same_revision":retained_same,"previous_retained_pdf_sha256":independent["sha256"],
                            "retained_layout_sha256":file_sha(args.retained/f"chapter-{ch}.layout.txt"),
                            "engine":OFFLINE_ENGINE}
                captured = independent["retrievedAt"] if retained_same else saved_index["collected_at_utc"]
                result, skip = run_raw(ch,source,pdf,captured,args,engine,identity)
                resumed += skip
        except Exception as exc:
            result = {"chapter":ch,"status":"ERROR","reason":f"{type(exc).__name__}: {exc}"}
        groups.append(result)
        print(ch,result["status"],result.get("raw_rows",result.get("reason")),flush=True)
    registry = {"schema_version":1,"catalog_sha256":CATALOG_SHA,"algorithm_sha256":algorithm,
                "chapters":groups,"categories":dict(Counter(r["status"] for r in groups)),
                "verified":0,"admitted":0,"cap":CAP}
    out = args.out/"registry.json"
    with tempfile.NamedTemporaryFile(dir=args.out,delete=False) as tmp:
        candidate = Path(tmp.name)
    write_json(candidate,registry)
    if out.exists() and file_sha(out)==file_sha(candidate):
        candidate.unlink()
    else:
        os.replace(candidate,out)
    elapsed = time.monotonic()-start
    write_json(args.metrics,{"seconds":round(elapsed,3),"chapters":len(groups),"reused":reused,
                             "resumed_raw":resumed,"raw_created":registry["categories"].get("RAW_UNVERIFIED",0)-resumed,
                             "chapters_per_minute":round(60*len(groups)/elapsed,2),"registry_sha256":file_sha(out)})
    return int(any(r["status"] in ("ERROR","PARTIAL_RAW") for r in groups))


if __name__=="__main__":
    sys.exit(main())

