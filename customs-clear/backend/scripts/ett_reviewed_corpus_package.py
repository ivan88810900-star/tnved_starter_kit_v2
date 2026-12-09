"""Package complete, independently checked ETT chapters and their printed notes offline."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.local_ett_manifest import load_display_manifest, load_recipient_notes, load_reviewed_packages

NUMBERED = re.compile(r"^\s*(\d{1,2})\.\s+")
DIGIT_MARKER = re.compile(r"\d{1,2}[А-ЯA-Z]?\)")
NOTE_TYPES = {
    "примечание:":"ordinary", "примечания:":"ordinary",
    "примечание к субпозиции:":"subheading", "примечание к субпозициям:":"subheading", "примечания к субпозициям:":"subheading",
    "дополнительное примечание:":"additional", "дополнительные примечания:":"additional",
    "дополнительные примечания евразийского экономического союза:":"union",
    "дополнительное примечание евразийского экономического союза:":"union",
}
LABEL = {"ordinary":"Примечание", "subheading":"Примечание к субпозициям",
         "additional":"Дополнительное примечание", "union":"Дополнительное примечание ЕАЭС"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def pinned_json(path, sha):
    contents = path.read_bytes()
    require(digest(contents) == sha, f"Changed ETT input: {path.name}")
    return json.loads(contents)


def read_sql(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        require(db.execute("pragma integrity_check").fetchone()[0] == "ok", "SQLite integrity check failed")
        require(not db.execute("pragma foreign_key_check").fetchone(), "Broken ETT foreign key")
        return [dict(r) for r in db.execute(
            "select n.*, s.sha256 pdf_sha256,s.source_url, r.raw_line, r.row_sha256, r.status "
            "from ett_normalization_results n join source_objects s on n.source_id=s.source_id "
            "join ett_collected_rows r on n.source_id=r.source_id and n.raw_row_sha256=r.row_sha256 order by n.ordinal"
        )]


def line_map(layout):
    rows = []
    for page, text in enumerate(layout.split("\f"), 1):
        for line, raw in enumerate(text.splitlines(), 1):
            rows.append({"global_line":len(rows)+1, "page":page, "page_line":line, "text":raw})
    return rows


def note_groups(rows):
    """Keep the original printed lines, including continuations across a page."""
    result = []
    group = None
    for row in rows:
        raw = row["text"].strip()
        if not raw:
            continue
        header = NOTE_TYPES.get(" ".join(raw.casefold().split()))
        if header:
            group = header
            continue
        number = NUMBERED.match(raw)
        if group is not None and number:
            result.append({"group":group, "number":int(number.group(1)), "source_lines":[row]})
        elif group is not None:
            require(result and result[-1]["group"] == group, "Unnumbered or incomplete printed note")
            result[-1]["source_lines"].append(row)
        elif raw.casefold().startswith(("примечани", "дополнительн")):
            raise ValueError(f"Unknown printed note group: {raw}")
    return result


def read_document(chapter, source, current, poppler):
    pdf = current / f"chapter-{chapter}.pdf"
    require(file_sha(pdf) == source["sha256"], f"Incorrect source PDF for chapter {chapter}")
    layout = subprocess.check_output([str(poppler), "-layout", str(pdf), "-"]).decode("utf-8")
    rows = line_map(layout)
    ch_head = next(i for i,r in enumerate(rows) if r["text"].strip() == "ГРУППА " + chapter)
    table = next(i for i,r in enumerate(rows) if r["text"].strip() == "Ставка ввозной")
    require(ch_head < table, "Unexpected chapter/table order")
    return {"pdf":pdf, "layout_sha256":digest(layout.encode()), "rows":rows,
            "chapter":note_groups(rows[ch_head+1:table]), "section":note_groups(rows[:ch_head])}


def format_notes(kind, source_ch, section, groups, policy, note_rules, source, ch):
    expected = [(g, i) for g, scopes in note_rules.items() for i in range(1, len(scopes)+1)]
    found = [(n["group"], n["number"]) for n in groups]
    require(found == expected, f"Printed {kind} notes differ from the scoped source table: {source_ch}")
    result, inventory = [], []
    for n in groups:
        group, number = n["group"], n["number"]
        targets = note_rules[group][number-1]
        where = f"раздела {section}" if kind == "section" else f"группы {ch}"
        lines = n["source_lines"]
        page, last_page = lines[0]["page"], lines[-1]["page"]
        key = f"{kind}.{source_ch}.{group}.{number}"
        limitation = policy["limitations"].get(key)
        note = {"label":f"{LABEL[group]} {number} {where}", "number":number, "scope":"code_prefixes" if targets else "scope_unchecked",
                "prefixes":targets or [], "page":page, "last_page":last_page,
                "source_url":source["url"] + f"#page={page}", "source_pdf_sha256":source["sha256"],
                "source_lines":lines, "source_text_sha256":digest(encoded(lines)), "printed_group":group,
                "scope_key":key, "limitation":limitation}
        inventory.append({"visible":targets != [], **note})
        if targets == []:
            continue
        require(targets or limitation, "Unresolved scope requires an explicit source limitation")
        require(all(prefix.startswith(ch) for prefix in (targets or [])), "Unrelated ETT note scope")
        result.append(note)
    return result, inventory


def inline_description_kind(word, left, baseline_delta, preceding=""):
    """Use a directly adjacent full-size character to distinguish indices from references."""
    if left.isalpha() and word.isdigit() and 0.5 < baseline_delta < 3:
        return "subscript"
    if left.isdigit() and re.fullmatch(r"[−–-]\d+", word) and -9 < baseline_delta < -2:
        return "superscript"
    if left in {"м", "m"} and word in {"2", "3"} and -9 < baseline_delta < -2:
        return "superscript"
    # Some original PDFs put a smaller numeral on the full-size baseline.
    # Preserve the reduced type, without inferring a subscript from its meaning.
    if word.isascii() and word.isdigit() and abs(baseline_delta) < .2:
        if left in {"H", "O", "C", "С", "В", "B"} or preceding + left in {"Fe", "Fе"}:
            return "reduced_inline"
        if left == "Q" and word == "10":
            return "reduced_inline"
    return None


def printed_unit_power(glyph, characters):
    """Return a measurement unit only for an exponent physically attached to its letters."""
    if glyph["text"] not in {"2", "3"}:
        return None
    for m in characters:
        if not (m["text"] == "м" and m["size"] >= 10 and
                -.5 <= glyph["x0"] - m["x1"] <= 1 and
                2 < m["bottom"] - glyph["bottom"] < 9):
            continue
        immediately_before = [c["text"] for c in characters if c["size"] >= 10
                              and -.5 <= m["x0"] - c["x1"] <= 1
                              and abs(c["bottom"] - m["bottom"]) < .3 and c["text"].isalpha()]
        if glyph["text"] == "3" and immediately_before == ["с"]:
            return "см³"
        if glyph["text"] == "2" and not immediately_before:
            return "м²"
    return None


def branch_references(catalog, ch, pdf_hash):
    """Collect marked physical lines of uncoded ancestors and their exact leaf descendants."""
    found = defaultdict(list)
    with closing(sqlite3.connect(catalog.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = db.execute("""select n.id,n.label,t.raw_lines_json,s.sha256
            from recovery_navigation n join recovery_source_text t on t.node_id=n.id
            join recovery_sources s on s.id=n.source_id where n.chapter=? and n.kind='codeless'
            and t.raw_label like '%)%' """, (ch,))
        for node_id, label, raw, digest_value in rows:
            for line in json.loads(raw):
                if not DIGIT_MARKER.search(line["text"]):
                    continue
                require(digest_value == pdf_hash, "Branch reference uses another PDF")
                leaves = db.execute("""with recursive subtree(id,code) as (
                    select id,code from recovery_navigation where parent_id=?
                    union all select n.id,n.code from recovery_navigation n join subtree t on n.parent_id=t.id)
                    select code from subtree where length(code)=10 order by code""", (node_id,)).fetchall()
                require(leaves, "Printed branch reference has no leaf")
                found[line["page"]].append({"node":node_id,"label":label,"line":line,
                                           "codes":[r[0] for r in leaves]})
    return found


def checked_print_columns(pdf, chapter_rows, reviewed_rates=None, branches=None):
    """Check the complete rate column and distinguish raised print in the description."""
    import pdfplumber

    by_page = defaultdict(list)
    for r in chapter_rows.values():
        for desc in r["source_description_lines"]:
            by_page[desc["page"]].append((r["hs_code"], desc["baseline"]))
    index_groups, inline = [], []
    with pdfplumber.open(pdf) as doc:
        for page in doc.pages:
            tables = [t for t in page.find_tables() if len(t.columns) == 4 and
                      "пошлин" in (page.crop(t.rows[0].bbox).extract_text() or "")]
            if not tables:
                require(page.page_number not in by_page, "Printed code page has no table header")
                page.close()
                continue
            table = tables[0]
            bottom = table.rows[0].bbox[3]
            desc_left, unit_left, rate_left = [col.bbox[0] for col in table.columns[1:]]
            lower = [c for c in page.chars if c["top"] >= bottom - .5 and c["text"].strip()]
            rate = [c for c in lower if rate_left <= (c["x0"]+c["x1"])/2 <= table.bbox[2]]
            exponents = []
            printed_marks = defaultdict(list)
            for c in rate:
                unit = printed_unit_power(c, rate) if c["size"] < 10 else None
                if unit:
                    exponents.append((round(c["bottom"], 1), round(c["x0"], 2), unit))
                elif c["size"] < 10:
                    printed_marks[round(c["bottom"], 1)].append(c)
            actual_marks = [(y, "".join(c["text"] for c in sorted(group, key=lambda x: x["x0"])))
                            for y, group in sorted(printed_marks.items())]
            expected_marks = []
            expected_exponents = []
            if reviewed_rates is not None:
                for code, raw in chapter_rows.items():
                    marker = reviewed_rates[code]["marker"]
                    fragments = [f for f in raw["duty_fragments"] if f["page"] == page.page_number and f["size"] < 10]
                    for f in fragments:
                        unit = {"2": "м²", "3": "см³"}.get(f["text"])
                        if unit:
                            require(unit in reviewed_rates[code]["display"], "Missing printed rate denominator")
                            expected_exponents.append((f["baseline"], f["x"], unit))
                    if marker and raw["page"] == page.page_number:
                        evidence = [f for f in fragments if f["text"] == marker]
                        require(len(evidence) == 1 and evidence[0]["text"] == marker,
                                "Reviewed reference differs from the retained fee cell")
                        expected_marks.append((evidence[0]["baseline"], marker))
            require(sorted(exponents) == sorted(expected_exponents), "Unbound rate-unit exponent")
            require(actual_marks == sorted(expected_marks), "Unbound or changed duty-column reference")
            raised = defaultdict(list)
            for c in lower:
                if desc_left <= (c["x0"]+c["x1"])/2 < unit_left and c["size"] < 10:
                    raised[round(c["bottom"], 1)].append(c)
            for y, glyphs in sorted(raised.items()):
                clusters = []
                for glyph in sorted(glyphs, key=lambda g:g["x0"]):
                    if not clusters or glyph["x0"] - clusters[-1][-1]["x1"] > 1:
                        clusters.append([])
                    clusters[-1].append(glyph)
                for group in clusters:
                    text = "".join(g["text"] for g in group)
                    trace = [{"text":g["text"], "x":round(g["x0"],3), "top":round(g["top"],3),
                              "size":round(g["size"],3)} for g in group]
                    if DIGIT_MARKER.fullmatch(text):
                        matches = {code for code, base in by_page[page.page_number] if 1 < base-y < 10}
                        parents = [b for b in (branches or {}).get(page.page_number, [])
                                   if 1 < b["line"]["baseline"]-y < 10 and text in b["line"]["text"]]
                        require(len(matches) + len(parents) == 1,
                                "Description reference has ambiguous vertical binding")
                        attachment = {"page":page.page_number, "marker":text, "glyphs":trace}
                        if parents:
                            parent = parents[0]
                            require(set(parent["codes"]) <= chapter_rows.keys(), "Branch descendants outside chapter")
                            attachment.update(parent_node=parent["node"], parent_label=parent["label"],
                                              parent_line=parent["line"], descendants=parent["codes"])
                        else:
                            code = matches.pop()
                            require(text in chapter_rows[code]["description"], "Description marker differs from catalog")
                            attachment["code"] = code
                        index_groups.append(attachment)
                        continue
                    # Only classify reduced type when its neighbouring normal-type glyph
                    # on the same baseline establishes the physical attachment.
                    attachments = []
                    for g in lower:
                        if g["size"] < 10 or not (-.5 <= group[0]["x0"] - g["x1"] <= 1):
                            continue
                        preceding = ""
                        if g["text"] in {"е", "e"}:
                            before = [v["text"] for v in lower if v["size"] >= 10
                                      and -.5 <= g["x0"] - v["x1"] <= 1
                                      and abs(v["bottom"] - g["bottom"]) < .2]
                            if len(before) == 1:
                                preceding = before[0]
                        kind = inline_description_kind(text, g["text"], group[0]["bottom"] - g["bottom"], preceding)
                        if kind:
                            attachments.append((kind, g))
                    require(len(attachments) == 1,
                            f"Unbound small description glyphs on p.{page.page_number}: {text}")
                    kind, neighbor = attachments[0]
                    inline.append({"page":page.page_number, "kind":kind, "text":text, "glyphs":trace,
                                   "left_glyph":neighbor["text"], "left_x":round(neighbor["x0"],3),
                                   "left_baseline":round(neighbor["bottom"],3)})
            page.close()
    return index_groups, inline


def bundle(path, files):
    with zipfile.ZipFile(path, "w") as z:
        checks = {}
        for name, value in sorted(files.items()):
            data = value.read_bytes() if isinstance(value, Path) else value
            checks[name] = digest(data)
            info = zipfile.ZipInfo(name, (2026,11,30,0,0,0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
        info = zipfile.ZipInfo("MANIFEST.json", (2026,11,30,0,0,0))
        z.writestr(info, encoded(checks))
    with zipfile.ZipFile(path) as z:
        require(not z.testzip(), "Invalid ETT archive")


def external_notes(ch, policy, docs):
    """Bind a full printed note or selected lettered paragraphs to documented recipient prefixes."""
    notes, pdfs = [], {}
    for ref in policy.get("external_notes", {}).get(ch, []):
        origin = ref["source"]
        source = policy["sources"][origin]
        kind = ref.get("kind", "chapter")
        if kind == "section":
            rule = policy["referenced_sections"][origin]
            printed, _ = format_notes(kind, origin, rule["section"], docs[origin][kind],
                                      policy, rule["notes"], source, origin)
        else:
            settings = policy["chapters"][origin]
            printed, _ = format_notes("chapter", origin, settings["section"], docs[origin]["chapter"],
                                      policy, settings["notes"], source, origin)
        matches = [n for n in printed if (n["printed_group"], n["number"]) == (ref["group"], ref["number"])]
        require(len(matches) == 1 and ref["prefixes"] and
                all(prefix.startswith(ch) for prefix in ref["prefixes"]), "Invalid cross-chapter note")
        note = {**matches[0], "prefixes":ref["prefixes"], "scope":"code_prefixes"}
        if "paragraphs" in ref:
            wanted = ref["paragraphs"]
            selected = []
            found = []
            active = False
            for row in note["source_lines"]:
                mark = re.match(r"^\(([а-я])\)\s", row["text"].strip())
                if mark:
                    active = mark[1] in wanted
                    if active:
                        found.append(mark[1])
                if active:
                    selected.append(row)
            require(found == wanted and selected, "Printed cross-reference paragraphs changed")
            note.update(source_lines=selected, source_text_sha256=digest(encoded(selected)),
                        page=selected[0]["page"], last_page=selected[-1]["page"],
                        source_url=source["url"] + f"#page={selected[0]['page']}",
                        label=note["label"].replace(f"Примечание {note['number']} ",
                                                    f"Примечание {note['number']} ({', '.join(found)}) ", 1),
                        source_paragraphs=found)
        if "limitation" in ref:
            note["limitation"] = ref["limitation"]
        notes.append(note)
        pdfs["source/referenced-chapter-"+origin+".pdf"] = docs[origin]["pdf"]
    return notes, pdfs


def printed_note_table(pdf, page_number, expected_markers, columns=2):
    """Read physical cells, including merged headings, without flattening their numeric columns."""
    import pdfplumber
    from statistics import median

    with pdfplumber.open(pdf) as document:
        page = document.pages[page_number-1]
        tables = [t for t in page.find_tables() if len(t.columns) == columns]
        require(len(tables) == 1, "No unique note composition table")
        table = tables[0]
        # Extract uncropped words. A raised footnote may straddle a ruled cell edge.
        words = [w for w in page.extract_words(x_tolerance=2, y_tolerance=3, extra_attrs=["size"])
                 if table.bbox[0]-.5 <= w["x0"] and w["x1"] <= table.bbox[2]+.5
                 and table.bbox[1] <= (w["top"]+w["bottom"])/2 <= table.bbox[3]]
        ordinary_size = median(w["size"] for w in words)
        normal = [w for w in words if w["size"] >= ordinary_size*.8]
        small = [w for w in words if w["size"] < ordinary_size*.8]
        superscripts = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
        markers = []
        for mark in small:
            require(mark["text"].isascii() and mark["text"].isdigit(), "Unknown reduced table glyph")
            nearby = [w for w in normal if 2 < w["bottom"]-mark["bottom"] < 10]
            left = [w for w in nearby if -.5 <= mark["x0"]-w["x1"] <= 1.5]
            right = [w for w in nearby if -.5 <= w["x0"]-mark["x1"] <= 12]
            if len(left) == 1:
                anchor, role = left[0], "reference"
            else:
                require(not left and len(right) == 1 and abs(mark["x0"]-table.bbox[0]) < 2,
                        "Ambiguous raised table reference or definition")
                anchor, role = right[0], "definition"
            glyph = mark["text"].translate(superscripts)
            anchor["presentation"] = anchor["text"]+glyph if role=="reference" else glyph+" "+anchor["text"]
            markers.append({"marker":mark["text"],"role":role,"anchor":anchor["text"],
                            "x":round(mark["x0"],3),"top":round(mark["top"],3),"size":round(mark["size"],3)})
        require([(m["role"],m["marker"],m["anchor"]) for m in markers] == [tuple(e) for e in expected_markers],
                "Raised table glyphs differ from reviewed source")
        rows = []
        for row in table.rows:
            cells = []
            for bounds in row.cells:
                if bounds is None:
                    continue
                lines = []
                cell_words = [w for w in normal if bounds[0] <= (w["x0"]+w["x1"])/2 < bounds[2]
                              and bounds[1] <= (w["top"]+w["bottom"])/2 < bounds[3]]
                for word in sorted(cell_words,key=lambda w:(round(w["bottom"],1),w["x0"])):
                    if not lines or abs(word["bottom"]-lines[-1][0]["bottom"])>1:
                        lines.append([])
                    lines[-1].append(word)
                cells.append({"bounds":[round(n,3) for n in bounds],
                              "lines":[" ".join(w.get("presentation",w["text"]) for w in sorted(line,key=lambda x:x["x0"]))
                                       for line in lines]})
            rows.append(cells)
        require(sum(len(cell["lines"]) for row in rows for cell in row)>0, "Empty printed note table")
        return {"page":page_number,"rows":rows,"raised_markers":markers}





def supplement_notes(ch, package, display, archives, policy, docs):
    """Create a successor ZIP from a pinned former package; all its rate parts stay identical."""
    notes, documents = external_notes(ch, policy, docs)
    require(notes and all(any(code.startswith(prefix) for code in display["rates"])
                          for note in notes for prefix in note["prefixes"]), "Missing cross-reference recipient")
    original = archives / package["ZIP"]
    require(file_sha(original) == package["ZIP_sha256"], "Earlier note package changed")
    with zipfile.ZipFile(original) as z:
        checks = json.loads(z.read("MANIFEST.json"))
        require(set(z.namelist()) == set(checks) | {"MANIFEST.json"}, "Unexpected prior ZIP members")
        files = {k:z.read(k) for k in checks}
        require(all(digest(v) == checks[k] for k,v in files.items()), "Changed prior ZIP member")
    require(json.loads(files["display.json"]) == display, "Earlier ZIP/display mismatch")
    for note in notes:
        require(note not in display["notes"], "Duplicate supplemented note")
        display["notes"].append(note)
        display.setdefault("note_sources", {})[note["source_pdf_sha256"]] = note["source_url"].split("#")[0]
    inventory = json.loads(files["note-inventory.json"])
    files["note-inventory.json"] = encoded(inventory + [{"visible":True, **n} for n in notes])
    files["display.json"] = encoded(display)
    existing_pdf_shas = {v for k,v in checks.items() if k.endswith(".pdf")}
    for name,path in documents.items():
        if file_sha(path) not in existing_pdf_shas:
            require(name not in files, "Conflicting referenced PDF name")
            files[name] = path
    successor = archives / (original.stem + "-notes-" + digest(encoded(notes))[:12] + ".zip")
    bundle(successor, files)
    return {**package, "ZIP":successor.name, "ZIP_sha256":file_sha(successor)}


def build(project, out, policy_path, poppler):
    from app.services.local_ett_manifest import _write_json

    p = json.loads(policy_path.read_bytes())
    source_root = project / "local-data/fidelity-sources/current"
    evidence = project / "evidence/2026-11-30-parallel/r489"
    base = evidence / "ett"
    registry = pinned_json(base/"corpus/registry.json", p["registry_sha256"])
    current = {c["chapter"]:c for c in registry["chapters"]}
    numeric = pinned_json(base/"technical-normalization-v2/normalization.json", p["normalization_sha256"])
    normalized = {c["chapter"]:c for c in numeric["chapters"]}
    reviewed = pinned_json(evidence/"ntm/review-normalization.json", p["independent_review_sha256"])
    require(reviewed["norm_sha256"] == p["normalization_sha256"] and reviewed["registry_sha256"] == p["registry_sha256"]
            and not reviewed["mismatches"], "Independent review is not bound to the candidate")
    prepared = None
    prepared_folder = None
    if "assembled_inputs" in p:
        ref = p["assembled_inputs"]
        prepared_folder = policy_path.parent / ref["folder"]
        prepared = pinned_json(prepared_folder / "inputs.json", ref["sha256"])
        require(set(prepared["chapters"]) == set(p["chapters"])
                and prepared["source_registry_sha256"] == p["registry_sha256"]
                and prepared["simple_review_sha256"] == p["independent_review_sha256"],
                "Prepared source parts or independent numeric review changed")
    else:
        require(set(p["chapters"]) <= set(numeric["all_plain_chapters"]), "Unreviewed or partial numeric chapter")
    previous = project / p["previous_manifest"] if "previous_manifest" in p else base / "reviewed-packages.json"
    chapters = load_reviewed_packages(previous, p["base_manifest_sha256"], previous.parent/"data")
    displays = load_display_manifest(previous, p["base_manifest_sha256"])
    old_manifest = pinned_json(previous, p["base_manifest_sha256"])
    require(not (chapters.keys() & p["chapters"].keys()), "Cannot replace an earlier reviewed chapter")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp)/"candidate"
        data = stage/"data"
        archives = stage/"bundles"
        data.mkdir(parents=True)
        archives.mkdir()
        for ch, original in chapters.items():
            for part in original["parts"]:
                shutil.copyfile(previous.parent/"data"/part["file"], data/part["file"])
            # The historical archive remains available with the candidate.
            archived = (previous.parent / "bundles" / original["ZIP"] if "previous_manifest" in p else
                        evidence.parent / "r488" / "ett" / f"ch{ch}" / original["ZIP"])
            require(file_sha(archived) == original["ZIP_sha256"], "Earlier reviewed archive changed")
            shutil.copyfile(archived, archives/original["ZIP"])
        docs = {}
        for ch, source in p["sources"].items():
            require(current[ch]["source"]["sha256"] == source["sha256"] and current[ch]["source"]["url"] == source["url"],
                    "Note policy does not match frozen source revision")
            docs[ch] = read_document(ch, source, source_root, poppler)
        catalog = None
        if "catalog_snapshot" in p:
            catalog = project / p["catalog_snapshot"]["path"]
            require(file_sha(catalog) == p["catalog_snapshot"]["sha256"], "Changed structural catalog snapshot")
        summary = []
        for ch, settings in p["chapters"].items():
            source = p["sources"][ch]
            c = current[ch]
            part_info = prepared["chapters"][ch] if prepared is not None else normalized[ch]
            reviewed_rates = part_info.get("forms")
            if reviewed_rates is None:
                review = reviewed["chapters"][ch]
                require(part_info["complete_plain_chapter"] and not part_info["deferred"]
                        and review["source"] == source["sha256"]
                        and review["normalized"] == c["expected_codes"] == part_info["rows"],
                        "Incomplete independent numeric scope")
            else:
                require(len(reviewed_rates) == c["expected_codes"] == part_info["rows"],
                        "Incomplete reviewed display scope")
            folder = base/"corpus"/c["checkpoint"]
            checkpoint = json.loads((folder/"checkpoint.json").read_bytes())
            require(docs[ch]["layout_sha256"] == c["full_layout_sha256"] and
                    file_sha(folder/"rows.jsonl") == checkpoint["files"]["rows.jsonl"], "Source ledger digest mismatch")
            rows = {r["hs_code"]:r for r in map(json.loads, (folder/"rows.jsonl").read_text().splitlines())}
            require(len(rows) == c["expected_codes"], "Unexpected RAW code population")
            sec = settings["section_source"]
            note_sources = {}
            notes, inventory = [], []
            for kind, origin, rules in (("chapter",ch,settings["notes"]), ("section",sec,p["section_notes"][settings.get("section_rule", sec)])):
                refs, recorded = format_notes(kind, origin, settings["section"], docs[origin][kind], p, rules, p["sources"][origin], ch)
                notes.extend(refs)
                inventory.extend(recorded)
                if refs:
                    note_sources[p["sources"][origin]["sha256"]] = p["sources"][origin]["url"]
            for split in p.get("note_scopes", {}).get(ch, []):
                selected = [n for n in notes if n["scope_key"] == split["note"]]
                require(len(selected) == 1, "Missing printed note for alternative scopes")
                original_note = selected[0]
                covered = {code for code in rows if any(code.startswith(t) for t in original_note["prefixes"])}
                projections, seen = [], set()
                for variant in split["variants"]:
                    targets = variant["prefixes"]
                    codes = {code for code in rows if any(code.startswith(t) for t in targets)}
                    require(codes and not seen.intersection(codes), "Overlapping or empty alternative note scopes")
                    seen.update(codes)
                    projections.append({**original_note, "prefixes":targets,
                                        "label":original_note["label"] + " · " + variant["label"],
                                        "limitation":variant["limitation"]})
                require(seen == covered, "Incomplete alternative note scopes")
                position = notes.index(original_note)
                notes[position:position+1] = projections
                position = next(i for i,n in enumerate(inventory) if n["scope_key"] == split["note"])
                inventory[position:position+1] = [{"visible":True, **n} for n in projections]
            for ref in p.get("note_tables", {}).get(ch, []):
                selected = [n for n in notes if n["scope_key"] == ref["note"]]
                require(len(selected) == 1, "Missing printed note for composition table")
                note = selected[0]
                require(note["page"] <= ref["page"] <= note["last_page"], "Table is outside its note")
                presentation = printed_note_table(docs[ch]["pdf"], ref["page"], ref["raised_markers"], ref.get("columns", 2))
                note["display_table"] = presentation
                note["display_table_sha256"] = digest(encoded(presentation))
                for item in inventory:
                    if item["scope_key"] == ref["note"]:
                        item.update(display_table=presentation, display_table_sha256=note["display_table_sha256"])
            related, related_pdfs = external_notes(ch, p, docs)
            notes.extend(related)
            inventory.extend({"visible":True, **n} for n in related)
            for n in related:
                note_sources[n["source_pdf_sha256"]] = n["source_url"].split("#")[0]
            branches = branch_references(catalog, ch, source["sha256"]) if catalog else {}
            description_marks, inline = checked_print_columns(docs[ch]["pdf"], rows, reviewed_rates, branches)
            anchors = sorted((row["page"], row["anchor"]["line"]) for row in rows.values())
            for mark in description_marks:
                page, marker = mark["page"], mark["marker"]
                if "parent_node" in mark:
                    targets = mark["descendants"]
                    end = min((rows[code]["page"], rows[code]["anchor"]["line"]) for code in targets)
                    origin = max((a for a in anchors if a < end), default=(0, 0))
                    source_lines = [mark["parent_line"]]
                    label = f"Ссылка {marker} в вышестоящем наименовании «{mark['parent_label']}»"
                else:
                    code = mark["code"]
                    targets = [code]
                    origin = (rows[code]["page"], rows[code]["anchor"]["line"])
                    end = next((candidate for candidate in anchors if candidate > origin), (float("inf"), 0))
                    source_lines = rows[code]["source_description_lines"]
                    label = f"Ссылка {marker} в наименовании {code}"
                lines = [l for l in docs[ch]["rows"] if origin <= (l["page"], l["page_line"]) < end
                         and l["page"] == page and marker in l["text"]
                         and any(marker in d["text"] and d["text"].replace(" ","") in l["text"].replace(" ","")
                                 for d in source_lines)]
                require(len(lines) == 1, "No unique printed text for description reference")
                note = {"label":label, "number":marker, "scope":"code_prefixes",
                        "prefixes":targets, "page":page, "last_page":page, "source_lines":lines,
                        "source_url":source["url"]+f"#page={page}", "source_pdf_sha256":source["sha256"],
                        "source_text_sha256":digest(encoded(lines)), "printed_group":"description_reference",
                        "limitation":"Индекс напечатан у наименования. Содержание отсылки в этом PDF не раскрыто."}
                notes.append(note)
                inventory.append({"visible":True, **note})
                note_sources[source["sha256"]] = source["url"]
            source_positions = {(r["page"],r["page_line"]):r for r in docs[ch]["rows"]}
            forms, parts = {}, []
            files = {"source/chapter-"+ch+".pdf":docs[ch]["pdf"], "note-inventory.json":encoded(inventory),
                     "description-references.json":encoded(description_marks)}
            files.update(related_pdfs)
            if "qualified_rows_sha256" in part_info:
                ledger_file = prepared_folder / ch / "qualified-source-rows.jsonl"
                require(file_sha(ledger_file) == part_info["qualified_rows_sha256"], "Changed reviewed source operands")
                files["qualified-source-rows.jsonl"] = ledger_file
            if inline:
                files["description-inline-glyphs.json"] = encoded(inline)
            if sec != ch and (docs[sec]["section"] or settings.get("include_section_title")):
                files["source/section-"+settings["section"]+".pdf"] = docs[sec]["pdf"]
            for part in part_info["parts"]:
                src = ((prepared_folder if prepared is not None else base/"technical-normalization-v2") / ch / part["file"])
                require(file_sha(src) == part["sha256"], "Approved technical SQLite changed")
                table = read_sql(src)
                require(0 < len(table) == part["rows"] <= 86 and part["replay_changes"] == 0, "Invalid candidate slice")
                for r in table:
                    code = r["hs_code"]
                    raw = rows[code]
                    require(code not in forms and r["pdf_sha256"] == source["sha256"] and r["source_url"] == source["url"]
                            and r["status"] == "COLLECTED_UNVERIFIED" and r["legal_status"] == "UNVERIFIED"
                            and not r["admitted"] and not r["verified"] and r["original_duty_text"] == raw["duty_text"]
                            and r["original_supplementary_unit"] == raw["supplementary_unit"]
                            and r["raw_line"] == raw["anchor"]["text"] and digest(r["raw_line"].encode()) == raw["anchor"]["sha256"]
                            and r["page_number"] == raw["page"] and r["line_number"] == raw["anchor"]["line"],
                            f"Incomplete or changed rate evidence for {code}")
                    printed = source_positions.get((r["page_number"], r["line_number"]))
                    require(printed and printed["text"] == r["raw_line"], "Physical source line differs from SQLite")
                    if reviewed_rates is None:
                        require(r["syntax_status"] == "PARSED" and not raw["limitations"]
                                and len(raw["duty_fragments"]) == 1 and raw["duty_fragments"][0]["text"] == raw["duty_text"],
                                "This simple rate needs a separately reviewed printed form")
                        style = {"raw":raw["duty_text"], "display":raw["duty_text"]+" %", "marker":None,
                                 "unit":raw["supplementary_unit"], "page":raw["page"],
                                 "source_line_sha256":raw["anchor"]["sha256"], "form":"percent", "limitation":None}
                    else:
                        style = reviewed_rates[code]
                        require((style["raw"],style["unit"],style["page"],style["source_line_sha256"],style["raw_row_sha256"])
                                == (r["original_duty_text"],r["original_supplementary_unit"],r["page_number"],
                                    raw["anchor"]["sha256"],r["row_sha256"])
                                and r["syntax_status"] in ("PARSED","AMBIGUOUS"),
                                "Reviewed display differs from source SQLite")
                    forms[code] = {**style, "source_lines":[printed["global_line"]]}
                name = Path(part["file"]).name
                require(name == part["file"] and not (data/name).exists(), "Invalid or duplicate part filename")
                shutil.copyfile(src, data/name)
                codes = [r["hs_code"] for r in table]
                parts.append({"first":min(codes),"last":max(codes),"file":name,"sha256":part["sha256"]})
                files["parts/"+name] = src
            require(set(rows) == set(forms), "Missing or unexpected packaged codes")
            for n in notes:
                require(not n["prefixes"] or all(any(c.startswith(prefix) for c in forms) for prefix in n["prefixes"]),
                        "An approved note code prefix is absent from this chapter")
            displays[source["sha256"]] = {"chapter":ch,"source_url":source["url"],"rates":forms,
                                         "notes":notes,"note_sources":note_sources}
            # A section note may name another recipient and have no local code.
            # Retain that source for grounding cross-references without showing it on local cards.
            cross_keys = {(r.get("kind", "chapter"), r["group"], r["number"])
                          for refs in p.get("external_notes", {}).values() for r in refs if r["source"] == ch}
            reference_only = [n for n in inventory if not n["visible"] and n["source_pdf_sha256"] == source["sha256"]
                              and (n["scope_key"].split(".")[0], n["printed_group"], n["number"]) in cross_keys]
            if reference_only:
                displays[source["sha256"]]["reference_only_notes"] = reference_only
            files["display.json"] = encoded(displays[source["sha256"]])
            files["source-identity.json"] = encoded(source)
            archive = archives/f"Tariff-ETT-{ch}-reviewed-local.zip"
            bundle(archive, files)
            chapters[ch] = {"ZIP":archive.name,"ZIP_sha256":file_sha(archive),"parts":parts,"state":"reviewed_local",
                            "source":source,"legal_status":"UNVERIFIED","rows":len(forms)}
            summary.append({"chapter":ch,"rows":len(forms),"parts":len(parts),"source":source,
                            "visible_notes":len(notes),"printed_notes":len(inventory),"description_markers":description_marks,
                            "rate_markers":sum(bool(v["marker"]) for v in forms.values()),"units":dict(Counter(x["unit"] for x in forms.values()))})
        supplements = {}
        recipient_chapters = p.get("separate_note_recipients", [])
        require(set(recipient_chapters) <= set(p.get("external_notes", {})), "No notes for declared recipient")
        require(set(p.get("external_notes", {})) <= set(chapters) | set(recipient_chapters), "Unknown cross-reference chapter")
        # The sources' published notes can also apply to existing immutable legacy packages.
        # Preserve their prior notes, even when the current policy only adds other chapters.
        inherited = load_recipient_notes(previous, p["base_manifest_sha256"])
        recipient_overlay = {ch: {"pdf_sha256":row["source"]["sha256"], "notes":inherited[row["source"]["sha256"]]}
                             for ch,row in current.items() if row["source"]["sha256"] in inherited}
        require(len(recipient_overlay) == len(inherited), "Previous note recipient disappeared")
        for ch in p.get("external_notes", {}):
            if ch in p["chapters"]:
                continue
            if ch in recipient_chapters:
                refs, _ = external_notes(ch, p, docs)
                target = current[ch]
                require(catalog is not None, "Missing pinned catalog for legacy note recipient")
                with closing(sqlite3.connect(catalog.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                    codes = [r[0] for r in db.execute(
                        "select n.code from recovery_navigation n join recovery_sources s on n.source_id=s.id "
                        "where n.chapter=? and length(n.code)=10 and s.sha256=?",
                        (ch, target["source"]["sha256"]))]
                require(len(codes) == target["expected_codes"] and all(any(code.startswith(prefix) for code in codes)
                        for note in refs for prefix in note["prefixes"]), "Missing recipient note code")
                entry = recipient_overlay.setdefault(ch, {"pdf_sha256":target["source"]["sha256"], "notes":[]})
                for note in refs:
                    require(note not in entry["notes"], "Duplicate supplemented legacy note")
                    entry["notes"].append(note)
                continue
            old = chapters[ch]
            chapters[ch] = supplement_notes(ch, old, displays[old["source"]["sha256"]], archives, p, docs)
            supplements[ch] = {"previous_ZIP_sha256":old["ZIP_sha256"], "ZIP_sha256":chapters[ch]["ZIP_sha256"],
                               "added_note_count":len(p["external_notes"][ch])}
        display_sha = _write_json(stage/"display-manifest.json", {"schema_version":1,"sources":displays})
        manifest = {"schema_version":1,"chapters":chapters,"display":{"file":"display-manifest.json","sha256":display_sha}}
        if recipient_overlay:
            filename = "recipient-notes.json"
            fingerprint = _write_json(stage/filename, {"schema_version":1,"chapters":recipient_overlay})
            manifest["recipient_notes"] = {"file":filename,"sha256":fingerprint}
        sha = _write_json(stage/"reviewed-packages.json", manifest)
        load_reviewed_packages(stage/"reviewed-packages.json", sha, data)
        load_display_manifest(stage/"reviewed-packages.json", sha)
        load_recipient_notes(stage/"reviewed-packages.json", sha)
        result = {"manifest_sha256":sha,"display_sha256":display_sha,"previous_sha256":p["base_manifest_sha256"],
                  "previous_display_sha256":old_manifest["display"]["sha256"], "chapters":summary,
                  "new_rows":sum(r["rows"] for r in summary),"combined_rows":sum(c["rows"] for c in chapters.values()),
                  "scope_policy_sha256":file_sha(policy_path),"verified":0,"admitted":0}
        if supplements:
            result["supplemented_notes"] = supplements
        _write_json(stage/"result.json", result)
        if not out.exists():
            os.rename(stage, out)
        else:
            expected = {f.relative_to(stage):file_sha(f) for f in stage.rglob("*") if f.is_file()}
            actual = {f.relative_to(out):file_sha(f) for f in out.rglob("*") if f.is_file()}
            require(actual == expected, "Existing ETT candidate differs from deterministic build")
        return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("project","out","policy","pdftotext"):
        cli.add_argument("--"+name, required=True, type=Path)
    args = cli.parse_args()
    print(json.dumps(build(args.project, args.out, args.policy, args.pdftotext), ensure_ascii=False))
