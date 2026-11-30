"""Project reviewed local ETT slices to a source-wide ordinal namespace in memory."""
import copy
import hashlib
import json
import re
from urllib.parse import urlsplit

CAP = 86
OLD_VERSION = "ett-duty-syntax-v1"
GLOBAL_VERSION = OLD_VERSION + "-global-ordinal-v1"
RAW_VERSION = "ett-immutable-group-pdf-staging-v1"
SHA = re.compile(r"[a-f0-9]{64}")
CODE = re.compile(r"[0-9]{10}")
TABLES = ("source_objects", "ingest_runs", "ett_collected_rows", "ett_normalization_results")
RAW_FIELDS = ("hs_code", "description", "supplementary_unit", "duty_text", "raw_line")
FLAGS = ("is_ambiguous", "verified", "admitted")
META = {"source_identity", "stage_counts", "row_provenance"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _decoded(value):
    return json.loads(value) if isinstance(value, str) else value


def _positive(value):
    return type(value) is int and value > 0


def _normalized_digest(row):
    material = {k: v for k, v in row.items() if k != "result_sha256"}
    for key in FLAGS:
        value = material[key]
        _require(type(value) in (int, bool) and value in (0, 1), "Invalid SQLite flag")
        # SQLite returns 0/1, while the retained writer hashed JSON booleans.
        material[key] = bool(value)
    return _hash(material)


def _part_digest(part):
    return _hash({t: sorted(part[t], key=_canonical) for t in TABLES})


def _envelope(chapter, part):
    _require(set(part) == set(TABLES) and all(isinstance(part[t], list) for t in TABLES), "Invalid ETT tables")
    _require(len(part["source_objects"]) == len(part["ingest_runs"]) == 1, "Expected one source and run per part")
    source = part["source_objects"][0]
    run = part["ingest_runs"][0]
    url = urlsplit(source["source_url"])
    _require(source["authority"] == "EEC" and source["dataset"] == "EEC-ETT"
             and source["status"] == "COLLECTED_UNVERIFIED" and source["media_type"] == "application/pdf"
             and SHA.fullmatch(source["sha256"]) and _positive(source["size_bytes"])
             and url.scheme == "https" and url.netloc == "eec.eaeunion.org" and url.path.lower().endswith(".pdf"),
             "Invalid unverified ETT source")
    _require(run["source_id"] == source["source_id"] and run["parser_version"] == RAW_VERSION
             and run["status"] == source["status"], "Invalid bounded ETT run")
    scope = _decoded(run["scope"])
    first, last, total = (scope[k] for k in ("global_ordinal_first", "global_ordinal_last", "full_source_count"))
    count = len(part["ett_collected_rows"])
    _require(all(map(_positive, (first, last, total))) and 1 <= count <= CAP
             and last - first + 1 == count and last <= total, "Invalid global slice bounds or size")
    _require(scope["chapter"] == chapter and scope["legal_admission"] is False
             and scope["effective_from"] is None and scope["effective_to"] is None
             and scope["stage_counts"] == {"normalized": 0, "verified": 0, "admitted": 0},
             "Invalid source scope or legal state")
    _require(SHA.fullmatch(scope["raw_layout_sha256"]) and len(scope["row_provenance"]) == count,
             "Missing bounded source provenance")
    _require(run["raw_count"] == run["unique_count"] == len(part["ett_normalization_results"]) == count
             and run["normalized_count"] == run["rejected_count"] == 0
             and _decoded(run["resume_cursor"]) == {"next_ordinal":count + 1, "raw_count":count, "complete":True},
             "Inconsistent local run counts or cursor")
    identity = {k: source[k] for k in ("source_id", "source_revision", "source_url", "object_bucket", "object_key")}
    identity.update(source_sha256=source["sha256"], source_size_bytes=source["size_bytes"],
                    parser_version=run["parser_version"], scope={k:v for k,v in scope.items() if k not in META})
    _require(identity == scope["source_identity"] and run["run_id"] == "ett:" + _hash(identity),
             "Run digest or source identity mismatch")
    return first, last, total, scope


def _local_rows(rows, count):
    _require(all(_positive(row["ordinal"]) for row in rows), "Non-positive local ordinal")
    ordered = sorted(rows, key=lambda row:row["ordinal"])
    _require([r["ordinal"] for r in ordered] == list(range(1, count + 1)), "Local ordinals must cover 1..N")
    return ordered


def _validate_row(chapter, source, raw, norm, origin):
    code = raw["hs_code"]
    _require(isinstance(code, str) and CODE.fullmatch(code) and code.startswith(chapter)
             and raw["status"] == "COLLECTED_UNVERIFIED" and raw["source_id"] == source["source_id"]
             and all(isinstance(raw[k], str) for k in RAW_FIELDS), "Invalid RAW row or source")
    _require(code == origin["hs_code"] and origin["row_sha256"] == raw["row_sha256"]
             and _positive(origin["page_number"]) and _positive(origin["line_number"]), "Broken source coordinates")
    material = {k:raw[k] for k in RAW_FIELDS}
    material.update(page_number=origin["page_number"], line_number=origin["line_number"])
    _require(_hash(material) == raw["row_sha256"], "Canonical RAW digest mismatch")
    _require(norm["source_id"] == source["source_id"] and norm["source_revision"] == source["source_revision"]
             and norm["raw_row_sha256"] == raw["row_sha256"] and norm["hs_code"] == code
             and norm["page_number"] == origin["page_number"] and norm["line_number"] == origin["line_number"]
             and all(norm["original_" + k] == raw[k] for k in RAW_FIELDS if k != "hs_code"),
             "Normalized provenance or original fields differ")
    _require(norm["parser_version"] == OLD_VERSION and norm["legal_status"] == "UNVERIFIED"
             and not norm["verified"] and not norm["admitted"], "Unknown normalization version or legal state")
    valid_syntax = (
        norm["syntax_status"] == "PARSED" and not norm["is_ambiguous"]
        and isinstance(norm["normalized_rate_text"], str) and norm["ambiguity_reason"] is None
    ) or (
        norm["syntax_status"] == "AMBIGUOUS" and norm["is_ambiguous"]
        and norm["normalized_rate_text"] is None and bool(norm["ambiguity_reason"])
    )
    _require(valid_syntax and norm["result_sha256"] == _normalized_digest(norm), "Invalid original normalized result")


def _project_chapter(chapter, parts):
    _require(isinstance(chapter, str) and re.fullmatch(r"[0-9]{2}", chapter)
             and 1 <= int(chapter) <= 97 and chapter != "77", "Unknown ETT chapter")
    _require(parts, "Missing ETT parts")
    bounded = [(_envelope(chapter, p), p) for p in parts]
    bounded.sort(key=lambda entry:entry[0][0])
    first_scope = bounded[0][0][3]
    common = {k:v for k,v in first_scope.items() if k not in META | {"global_ordinal_first", "global_ordinal_last"}}
    source = bounded[0][1]["source_objects"][0]
    total = first_scope["full_source_count"]
    next_ordinal = 1
    previous_position = (0, 0)
    seen_codes = set()
    seen_hashes = set()
    crosswalk, projected = [], []
    for number, ((first, last, _, scope), part) in enumerate(bounded, 1):
        current = {k:v for k,v in scope.items() if k not in META | {"global_ordinal_first", "global_ordinal_last"}}
        _require(first == next_ordinal and current == common and part["source_objects"][0] == source,
                 "Overlapping, missing or unrelated source slices")
        run = part["ingest_runs"][0]
        part_sha = _part_digest(part)
        fields = {"source_id":source["source_id"], "pdf_sha256":source["sha256"], "run_id":run["run_id"],
                  "part":number, "part_first":first, "part_last":last, "part_content_sha256":part_sha,
                  "old_parser_version":OLD_VERSION, "new_parser_version":GLOBAL_VERSION}
        output = {"source_objects":copy.deepcopy(part["source_objects"]), "ingest_runs":copy.deepcopy(part["ingest_runs"]),
                  "ett_collected_rows":[], "ett_normalization_results":[]}
        count = last - first + 1
        rows = _local_rows(part["ett_collected_rows"], count)
        normalized = _local_rows(part["ett_normalization_results"], count)
        origins = _local_rows(scope["row_provenance"], count)
        for raw, norm, origin in zip(rows, normalized, origins):
            _validate_row(chapter, source, raw, norm, origin)
            position = (origin["page_number"], origin["line_number"])
            _require(position > previous_position, "Source positions do not follow PDF order")
            previous_position = position
            code, raw_sha = raw["hs_code"], raw["row_sha256"]
            _require(code not in seen_codes and raw_sha not in seen_hashes, "Duplicate source code or RAW digest")
            seen_codes.add(code)
            seen_hashes.add(raw_sha)
            local = raw["ordinal"]
            global_ordinal = first + local - 1
            new_norm = {**norm, "ordinal":global_ordinal, "parser_version":GLOBAL_VERSION}
            new_norm["result_sha256"] = _normalized_digest(new_norm)
            output["ett_collected_rows"].append({**raw, "ordinal":global_ordinal})
            output["ett_normalization_results"].append(new_norm)
            crosswalk.append({**fields, "hs_code":code, "local_ordinal":local, "global_ordinal":global_ordinal,
                              "raw_row_sha256":raw_sha, "old_result_sha256":norm["result_sha256"],
                              "new_result_sha256":new_norm["result_sha256"]})
        projected.append(output)
        next_ordinal = last + 1
    _require(next_ordinal == total + 1, "Missing tail of source document")
    return projected, crosswalk


def project_chapter(ch, parts):
    """Project content-checked SQLite rows; the caller pins the input file digests.

    The original run records keep their local ordinal provenance. The crosswalk
    associates each globally numbered result with that immutable original run.
    No SQLite or remote database connection is opened here.
    """
    try:
        return _project_chapter(ch, parts)
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Malformed retained ETT record: {exc}") from exc
