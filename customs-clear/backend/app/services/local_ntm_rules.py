"""Read-only matches from public source editions. A match opens a question, never a clearance."""
import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

_DATA = Path(__file__).resolve().parents[2] / "data" / "local_ntm_rules.json"


@lru_cache(maxsize=1)
def _corpus():
    data = json.loads(_DATA.read_bytes())
    if data["schema_version"] != 1:
        raise ValueError("Неизвестная версия локального корпуса правил.")
    return data



@lru_cache(maxsize=1)
def _source_journals():
    path = _DATA.with_name("local_ntm_editions.json")
    document = json.loads(path.read_bytes())
    if document["schema_version"] != 1:
        raise ValueError("Неизвестная версия журнала официальных источников.")
    return document["families"]


def _journal_date_status(entry, operation):
    if operation is None:
        return "DATE_UNKNOWN"
    if entry.get("observed_on"):
        if operation == entry["observed_on"]:
            return "ON_SNAPSHOT"
        return "BEFORE_SNAPSHOT" if operation < entry["observed_on"] else "AFTER_SNAPSHOT"
    if operation < entry["published"]:
        return "BEFORE_PUBLICATION"
    if entry["effective_from"]:
        return "PENDING_EFFECT" if operation < entry["effective_from"] else "WITHIN_SOURCE_WINDOW"
    if operation < entry["calendar_day_90"]:
        return "PENDING_EFFECT"
    if operation == entry["calendar_day_90"]:
        return "BOUNDARY_REQUIRES_CONFIRMATION"
    return "WITHIN_SOURCE_WINDOW"


def _families_with_journals(families, operation):
    journals = _source_journals()
    result = []
    for family in families:
        journal = journals.get(family["id"])
        if journal:
            entries = [{**event, "operation_date_status": _journal_date_status(event, operation)}
                       for event in journal["entries"]]
            family = {**family, "source_journal": {**journal, "entries": entries}}
        result.append(family)
    return result


def _in_scope(code: str, intervals: list[list[str]]) -> bool:
    return any(start <= code <= end for start, end in intervals)


def _iso_date(value):
    if isinstance(value, date):
        return value.isoformat()
    if value:
        return date.fromisoformat(value).isoformat()
    return None


def _words(text):
    return {word for word in re.findall(r"[а-яa-z]{3,}", text.casefold().replace("ё", "е"))
            if word not in {"для", "или", "под", "при", "изделие", "изделия", "товар", "товары", "прочие"}}


def evaluate_local_rules(code: str, description: str = "", *, direction: str | None = None, operation_date=None, document_count: int = 0):
    data = _corpus()
    operation = _iso_date(operation_date)
    matches = []
    words = _words(description)
    if len(code) == 10 and code.isascii() and code.isdigit():
        for rule in data["rules"]:
            if not _in_scope(code, rule["included"]) or _in_scope(code, rule["excluded"]):
                continue
            if direction in {"import", "export"} and direction not in rule["directions"]:
                continue
            edition = data["editions"][rule["edition_id"]]
            act = data["acts"][edition["act_id"]]
            if operation and operation < act["adopted"]:
                continue
            since = rule["valid_from"] or edition["effective_from"]
            until = rule["valid_to"]
            if operation and ((since and operation < since) or (until and operation > until)):
                continue
            matches.append({
                **{key: rule[key] for key in ("id", "family", "description", "code_expression", "conditions",
                                               "exceptions", "document_types", "document_expression", "locator", "directions")},
                "direction": rule["direction"], "act_title": act["title"], "edition": edition["label"],
                "act_id": edition["act_id"], "edition_id": rule["edition_id"], "source_url": edition["source_url"],
                "source_sha256": edition["sha256"], "valid_from": since, "valid_to": until,
                "description_terms": sorted(words & _words(rule["description"])),
                "date_status": "EDITION_AT_OPERATION_UNVERIFIED" if operation else "OPERATION_DATE_UNKNOWN",
                "status": "CONDITIONAL_SOURCE_MATCH",
            })
    matches.sort(key=lambda row: -len(row["description_terms"]))
    return {
        "status": "PARTIAL_SOURCE_COVERAGE", "as_of": data["observed_on"],
        "match_count": len(matches), "matches": matches, "families": _families_with_journals(data["families"], operation),
        "document_registries": data["document_registries"],
        "shipment_evidence": {"submitted_document_count": document_count, "registry_verified": False,
                              "shipment_verified": False},
        "operation_direction": direction or "unknown", "operation_date": operation,
    }
