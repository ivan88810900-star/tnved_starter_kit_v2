"""Validate opt-in, hash-pinned local ETT display and package manifests."""
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

_SHA = re.compile(r"[0-9a-f]{64}")
_CODE = re.compile(r"[0-9]{10}")
_CHAPTER = re.compile(r"(?:0[1-9]|[1-8][0-9]|9[0-7])")


def _digest(value):
    if not isinstance(value,str) or not _SHA.fullmatch(value):
        raise ValueError("Invalid ETT SHA-256")
    return value


def _unique_object(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise ValueError("Duplicate ETT manifest key")
        obj[key] = value
    return obj


def _load(path, expected):
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != _digest(expected):
        raise ValueError("ETT manifest digest mismatch")
    doc = json.loads(data,object_pairs_hook=_unique_object)
    if type(doc.get("schema_version")) is not int or doc["schema_version"] != 1:
        raise ValueError("Unknown ETT manifest version")
    return doc


def _file(directory, name, suffix):
    if not isinstance(name,str) or Path(name).name!=name or not name.endswith(suffix):
        raise ValueError("Invalid ETT package filename")
    target = directory / name
    if target.is_symlink() or target.resolve().parent != directory.resolve():
        raise ValueError("Invalid ETT package location")
    return target


def _official(url):
    parts = urlsplit(url)
    if parts.scheme!="https" or parts.netloc!="eec.eaeunion.org" or not parts.path.lower().endswith(".pdf"):
        raise ValueError("Invalid ETT source URL")


def load_reviewed_packages(manifest_path, expected_sha256, part_directory):
    """Return only source-bound reviewed packages in a caller-authorized directory."""
    chapters = _load(manifest_path,expected_sha256)["chapters"]
    if not isinstance(chapters,dict) or not chapters:
        raise ValueError("Missing reviewed ETT packages")
    root = Path(part_directory)
    for ch, entry in chapters.items():
        if not _CHAPTER.fullmatch(ch) or ch=="77" or entry.get("state")!="reviewed_local":
            raise ValueError("Unreviewed ETT chapter")
        _file(root,entry["ZIP"],".zip")
        _digest(entry["ZIP_sha256"])
        _digest(entry["source"]["sha256"])
        _official(entry["source"]["url"])
        previous = ""
        if not entry["parts"]:
            raise ValueError("No reviewed ETT parts")
        for part in entry["parts"]:
            first, last = part["first"],part["last"]
            if not all(_CODE.fullmatch(c) and c.startswith(ch) for c in (first,last)) or not previous < first <= last:
                raise ValueError("Invalid ETT partition range")
            path = _file(root,part["file"],".sqlite")
            if any(Path(str(path)+s).exists() for s in ("-wal","-shm","-journal")):
                raise ValueError("Unexpected SQLite sidecar")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=_digest(part["sha256"]):
                    raise ValueError("ETT part digest mismatch")
            previous = last
    return chapters


def load_display_manifest(manifest_path, expected_sha256):
    """Return code-keyed display evidence for exactly the reviewed source/part set."""
    path = Path(manifest_path)
    manifest = _load(path,expected_sha256)
    ref = manifest["display"]
    sources = _load(_file(path.parent,ref["file"],".json"),ref["sha256"])["sources"]
    if set(sources) != {part["source"]["sha256"] for part in manifest["chapters"].values()}:
        raise ValueError("ETT display/source set mismatch")
    for sha, entry in sources.items():
        ch = entry["chapter"]
        package = manifest["chapters"][ch]
        if (package["state"]!="reviewed_local" or package["source"]!={"url":entry["source_url"],"sha256":sha}
                or len(entry["rates"])!=package["rows"]):
            raise ValueError("ETT display source mismatch")
        _official(entry["source_url"])
        for code,rate in entry["rates"].items():
            if (not _CODE.fullmatch(code) or not code.startswith(ch) or not isinstance(rate["raw"],str)
                    or (not rate["display"] and not rate["limitation"]) or not isinstance(rate["page"],int) or rate["page"]<1):
                raise ValueError("Invalid ETT display row")
            _digest(rate["source_line_sha256"])
            if "display_unit" in rate:
                # Keep the immutable raw typography for the SQLite identity check.
                # Join reviewed physical rows without changing their unit or multiplier.
                unit = rate["unit"]
                rendered_unit = {
                    "2\nм": "м²", "3\nм": "м³", "л\n100%\nспирта": "л 100% спирта",
                    "шт\n(колод)": "шт (колод)", "кг\nP O\n2 5": "кг P₂O₅",
                    "кг\nP2O5": "кг P₂O₅", "кг\nH2O2": "кг H₂O₂",
                    "кг\nNaOH": "кг NaOH", "кг\nKOH": "кг KOH",
                }.get(unit, unit)
                if isinstance(unit, str):
                    multiplier = re.fullmatch(r"([1-9][0-9]*)\n(шт|кВт·ч|3\nм)", unit)
                    if multiplier:
                        suffix = multiplier[2] if multiplier[2] != "3\nм" else "м³"
                        rendered_unit = f"{multiplier[1]} {suffix}"
                if rate["display_unit"] != rendered_unit:
                    raise ValueError("Rendered ETT unit differs from the source")
                _digest(rate["raw_row_sha256"])
        note_sources = entry.get("note_sources", {})
        for source_sha, source_url in note_sources.items():
            _digest(source_sha)
            _official(source_url)
            if "#" in source_url:
                raise ValueError("Invalid ETT note source fragment")
        reference_only = entry.get("reference_only_notes", [])
        if any(n.get("visible") is not False or n.get("prefixes") != [] or n.get("scope") != "scope_unchecked"
               or n.get("source_pdf_sha256") != sha for n in reference_only):
            raise ValueError("Invalid source-only ETT note")
        for note in [*entry["notes"], *reference_only]:
            referenced_sha = note.get("source_pdf_sha256", sha)
            origin = entry["source_url"] if referenced_sha == sha else note_sources.get(referenced_sha)
            if (not origin or note["scope"] not in ("code_prefixes","nomenclature","scope_unchecked")
                    or type(note["page"]) is not int or note["page"]<1
                    or note["source_url"]!=origin+"#page="+str(note["page"])):
                raise ValueError("Invalid ETT source note")
            if "source_pdf_sha256" in note:
                _digest(referenced_sha)
                lines = note.get("source_lines")
                if (not isinstance(lines, list) or not lines or lines[0].get("page") != note["page"]
                        or lines[-1].get("page") != note.get("last_page")
                        or any(type(row.get("page")) is not int or row["page"] < 1
                               or type(row.get("page_line")) is not int or row["page_line"] < 1
                               or not isinstance(row.get("text"), str) or not row["text"].strip() for row in lines)):
                    raise ValueError("Invalid ETT printed note lines")
                text = (json.dumps(lines, ensure_ascii=False, indent=2) + "\n").encode()
                if hashlib.sha256(text).hexdigest() != _digest(note.get("source_text_sha256")):
                    raise ValueError("ETT printed note text changed")
            if "display_table" in note:
                tab = note["display_table"]
                data = (json.dumps(tab, ensure_ascii=False, indent=2) + "\n").encode()
                if (not isinstance(tab, dict) or type(tab.get("page")) is not int
                        or not note["page"] <= tab["page"] <= note["last_page"]
                        or not tab.get("rows") or hashlib.sha256(data).hexdigest() != _digest(note.get("display_table_sha256"))):
                    raise ValueError("ETT printed note table changed")
            if note["scope"]=="code_prefixes" and (not note["prefixes"] or
                    any(not p.isascii() or not p.isdigit() or not 2<=len(p)<=10 for p in note["prefixes"])):
                raise ValueError("Invalid ETT source note scope")
    return sources




def load_recipient_notes(manifest_path, expected_sha256):
    """Read optional notes for other source PDFs without replacing a recipient's tariff package."""
    path = Path(manifest_path)
    manifest = _load(path, expected_sha256)
    ref = manifest.get("recipient_notes")
    if ref is None:
        return {}
    payload = _load(_file(path.parent, ref["file"], ".json"), ref["sha256"])
    displays = load_display_manifest(path, expected_sha256)
    recipients = {}
    for chapter, entry in payload["chapters"].items():
        if not _CHAPTER.fullmatch(chapter) or chapter == "77" or not entry["notes"]:
            raise ValueError("Invalid ETT note recipient")
        recipient = _digest(entry["pdf_sha256"])
        if recipient in recipients:
            raise ValueError("Repeated ETT note recipient")
        if chapter in manifest["chapters"] and recipient != manifest["chapters"][chapter]["source"]["sha256"]:
            raise ValueError("Mismatched ETT recipient PDF")
        notes = []
        for note in entry["notes"]:
            origin = displays.get(_digest(note["source_pdf_sha256"]))
            prefixes = note["prefixes"]
            if (not origin or origin["chapter"] == chapter or note["scope"] != "code_prefixes"
                    or not prefixes or any(not re.fullmatch(chapter + r"[0-9]{0,8}", p) for p in prefixes)):
                raise ValueError("Invalid ETT recipient note scope")
            lines = note["source_lines"]
            raw = (json.dumps(lines, ensure_ascii=False, indent=2) + "\n").encode()
            if (not lines or hashlib.sha256(raw).hexdigest() != _digest(note["source_text_sha256"])
                    or note["page"] != lines[0]["page"] or note["last_page"] != lines[-1]["page"]
                    or note["source_url"] != origin["source_url"] + "#page=" + str(note["page"])):
                raise ValueError("Changed ETT recipient note source")
            if not any(source.get("scope_key") == note["scope_key"]
                       and any(source["source_lines"][i:i+len(lines)] == lines
                               for i in range(len(source["source_lines"])-len(lines)+1))
                       for source in [*origin["notes"], *origin.get("reference_only_notes", [])]
                       if source.get("source_pdf_sha256") == note["source_pdf_sha256"]):
                raise ValueError("Recipient note is absent from its printed source")
            if note in notes:
                raise ValueError("Duplicate ETT recipient note")
            notes.append(note)
        recipients[recipient] = notes
    return recipients


def _write_new(path, data):
    """Keep an existing reviewed candidate immutable on accidental reruns."""
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"Different reviewed candidate already exists at {path.name}")
        return
    from tempfile import NamedTemporaryFile
    import os
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        try:
            os.link(temp, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError(f"Different reviewed candidate already exists at {path.name}")
    finally:
        temp.unlink()


def _write_json(path, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    _write_new(path, data)
    return hashlib.sha256(data).hexdigest()


def build_reviewed_manifests(candidate_dir, packages):
    """Build pinned display and SQLite manifests from explicitly reviewed local packages.

    Each package includes a proposed-pins file and an independently produced,
    hash-pinned review receipt identifying the same ZIP. Raw capture checkpoints
    do not have this package contract.
    """
    import zipfile

    out = Path(candidate_dir)
    data_dir = out / "data"
    data_dir.mkdir(exist_ok=True, parents=True)
    chapters, sources = {}, {}
    for package in packages:
        ch = package["chapter"]
        if not _CHAPTER.fullmatch(ch) or ch == "77" or ch in chapters:
            raise ValueError("Duplicate or unknown ETT chapter")
        descriptor = Path(package["proposed"])
        pin = json.loads(descriptor.read_bytes(), object_pairs_hook=_unique_object)
        reviewed = Path(package["review"]).read_bytes()
        if hashlib.sha256(reviewed).hexdigest() != _digest(package["review_sha256"]):
            raise ValueError("Independent ETT receipt changed")
        review = json.loads(reviewed)
        if (review.get("archive_sha256") or review.get("bundle")) != pin["ZIP_sha256"]:
            raise ValueError("Independent ETT receipt refers to another archive")
        archive = _file(descriptor.parent, pin["ZIP"], ".zip")
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != _digest(pin["ZIP_sha256"]):
                raise ValueError("Prepared ETT ZIP changed")
        with zipfile.ZipFile(archive) as z:
            root = f"chapter{ch}/"
            def read(name):
                return json.loads(z.read(root + name), object_pairs_hook=_unique_object)

            source = read(f"sources/chapter-{ch}.provenance.json")
            qa = read("qa.json")
            ledger = read("ledger.json")
            _official(source["url"])
            _digest(source["sha256"])
            for part, batch in zip(pin["parts"], qa["slices"], strict=True):
                if batch["count"] > 86:
                    raise ValueError("ETT package exceeds the bounded staging size")
                content = z.read(root + batch["name"] + "/run-1/simulation.sqlite")
                if hashlib.sha256(content).hexdigest() != _digest(part["sha256"]):
                    raise ValueError("ETT SQLite part changed")
                _write_new(_file(data_dir, part["file"], ".sqlite"), content)
            forms = {}
            for row in ledger:
                code = row["hs_code"]
                if code in forms or not _CODE.fullmatch(code) or not code.startswith(ch):
                    raise ValueError("Invalid or duplicate ETT display code")
                forms[code] = {
                    "raw":row["duty_text"], "display":row.get("display"), "marker":row.get("superscript") or None,
                    "unit":row["supplementary_unit"], "page":row["page_number"], "source_lines":row["rate_source_lines"],
                    "source_line_sha256":row["source_line_sha256"], "form":row["rate_form"],
                    "limitation":None if row.get("display") else "Проверенное представление ставки отсутствует.",
                }
            notes = []
            for n in read("notes.json"):
                targets = n.get("official_subsubheadings") or n.get("official_headings") or []
                if targets:
                    scope = "code_prefixes"
                elif n.get("scope_detail") == "nomenclature" or n.get("official_scope") == "nomenclature":
                    scope = "nomenclature"
                else:
                    scope = "scope_unchecked"
                page = n["source_lines"][0]["page"]
                notes.append({"number":n["number"], "scope":scope, "prefixes":targets, "page":page,
                              "label":f"Примечание {n['number']} к группе {ch}",
                              "source_url":source["url"] + f"#page={page}", "source_lines":n["source_lines"],
                              "original_scope":{k:v for k,v in n.items() if k not in ("lines","source_lines")},
                              "limitation":"Область применения не проверена." if scope=="scope_unchecked" else None})
            sources[source["sha256"]] = {"chapter":ch, "source_url":source["url"], "rates":forms, "notes":notes}
            chapters[ch] = {**pin, "state":"reviewed_local", "source":{"url":source["url"], "sha256":source["sha256"]},
                            "legal_status":"UNVERIFIED","rows":len(forms)}
    display_sha = _write_json(out/"display-manifest.json", {"schema_version":1, "sources":sources})
    manifest_path = out/"reviewed-packages.json"
    sha = _write_json(manifest_path, {"schema_version":1, "chapters":chapters,
                                      "display":{"file":"display-manifest.json","sha256":display_sha}})
    load_reviewed_packages(manifest_path,sha,data_dir)
    load_display_manifest(manifest_path,sha)
    return sha


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Build local manifests using frozen independent review receipts")
    parser.add_argument("--input",type=Path,required=True,help="JSON list of chapters, proposed package paths and independent review receipts")
    parser.add_argument("--out",type=Path,required=True)
    args = parser.parse_args()
    print(build_reviewed_manifests(args.out,json.loads(args.input.read_text())))
