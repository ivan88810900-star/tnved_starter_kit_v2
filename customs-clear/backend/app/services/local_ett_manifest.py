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
        for note in entry["notes"]:
            if (note["scope"] not in ("code_prefixes","nomenclature","scope_unchecked") or note["page"]<1
                    or note["source_url"]!=entry["source_url"]+"#page="+str(note["page"])):
                raise ValueError("Invalid ETT source note")
            if note["scope"]=="code_prefixes" and (not note["prefixes"] or
                    any(not p.isascii() or not p.isdigit() or not 2<=len(p)<=10 for p in note["prefixes"])):
                raise ValueError("Invalid ETT source note scope")
    return sources

