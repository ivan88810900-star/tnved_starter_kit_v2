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


# Positive name bounds from the cited chapter PDFs. An «из» prefix in an import list
# can include different terminal names, exceptions or products with special purposes.
_SWIMWEAR = ("611231", "611239", "611241", "611249", "621111", "621112")
_BED_LINEN = ("630210", "630221", "630222", "630229", "630231", "630232", "630239")
_SPECIAL_SHOES = ("640212", "640219", "640312", "640319", "640411", "640110", "6402911000", "6402990500", "640340")
_OUTER_CLOTHING = ("6101", "6102", "6103", "6104", "6105", "6106", "6110",
                   "6201", "6202", "6203", "6204", "6205", "6206")


def _in_import_row_name(code, row):
    """Exclude disjoint names in whole-heading 'из' rows; preserve unresolved matches."""
    facts = row.get("apparel", {})
    kinds = facts.get("kinds", [])
    if "bed_linen" in kinds and code.startswith("6302"):
        return code.startswith(_BED_LINEN)
    if "outerwear" in kinds and code.startswith(_SWIMWEAR):
        return False
    if (row["edition_id"] == "136-2.zip" and row["description"].startswith("белье столовое")
            and code.startswith(_BED_LINEN)):
        return False
    return True


def _nomenclature_question(code, kind, audience):
    if kind in {"footwear", "coarse_felt_footwear"} and code.startswith(_SPECIAL_SHOES):
        return ("Тарифное наименование указывает спортивную обувь или защитный металлический подносок. "
                "Проверьте назначение, защитную функцию и специальный регламент по документам изготовителя.")
    if kind == "hosiery" and code.startswith("611510"):
        return "Код относится к изделиям с распределённым давлением. Уточните медицинское назначение и исключение из перечня."
    if kind == "coarse_felt_footwear" and not code.startswith(("640419", "640420", "640520")):
        return "По выбранной позиции не подтверждается верх из валяной грубой шерсти. Сверьте материал верха и подошвы."
    if audience == "adult" and code.startswith(("6111", "6209")):
        return "Товарная позиция предназначена для одежды маленьких детей. Сверьте возрастное назначение и код."
    if kind == "bed_linen" and not code.startswith(_BED_LINEN):
        return "Для постельного белья сверяются субпозиции 6302 10, 6302 21–29 и 6302 31–39. Выбранное наименование требует уточнения."
    if kind == "outerwear" and not code.startswith(_OUTER_CLOTHING):
        return "Сопоставьте точное наименование позиции с верхней одеждой. Эта ветвь не подтверждает маршрут обычной одежды второго или третьего слоя."
    if kind == "underwear" and not code.startswith(("61071", "61072", "61081", "61082", "61083", "6109",
                                                   "62071", "62072", "62081", "62082", *_SWIMWEAR)):
        return "Такая ветвь не подтверждает нательное или купальное бельё. Уточните вид изделия и исключения для халатов."
    return None


def _apparel_review(code, matches, direction, operation, audience, kind, layer, age, observed):
    if len(code) != 10 or not code.isascii() or not code.isdigit() or code[:2] not in {"61", "62", "63", "64"}:
        return None
    questions = []
    review = {
        "status": "NEEDS_FACTS", "questions": questions, "routes": [],
        "limitations": ["Сопоставьте точное наименование в строке перечня, маркировку изготовителя и выбранный код. "
                        "Таможенная процедура, применимые исключения, переходные положения и документ на поставку требуют проверки."],
    }
    if direction == "export":
        review["status"] = "OUTSIDE_IMPORT_REVIEW"
        questions.append("Выбран вывоз. Для него требуется отдельная проверка.")
        return review
    if direction != "import":
        questions.append("Уточните направление операции.")
    if audience not in {"adult", "child"}:
        questions.append("Для какого возраста изделие предназначено по маркировке изготовителя?")
    if kind == "special":
        review["status"] = "SPECIAL_PURPOSE_REVIEW"
        questions.append("Уточните функцию специального, защитного, спортивного или ортопедического изделия и его регламент.")
        return review
    if kind not in {"underwear", "hosiery", "outerwear", "footwear", "coarse_felt_footwear", "bed_linen"}:
        questions.append("Уточните вид готового изделия по наименованию изготовителя. Для иных изделий проверьте свою строку перечня.")
    wears = kind in {"underwear", "hosiery", "outerwear"}
    if wears and layer not in {"first", "second", "third"}:
        questions.append("Какой слой подтверждён по контакту с телом, конструкции и подкладке?")
    if not wears and kind in {"footwear", "coarse_felt_footwear", "bed_linen"} and layer not in {None, "unknown"}:
        questions.append("Слой одежды не определяет вид обуви или белья постельного. Уточните характеристики.")
    if audience == "child" and (type(age) is not int or not 0 <= age < 216):
        questions.append("Укажите возраст по маркировке в полных месяцах до 18 лет.")
    if audience == "adult" and age is not None:
        questions.append("Сверьте противоречие между взрослым назначением и детским возрастом.")
    earliest = {"adult": "2026-04-26", "child": "2023-03-26"}.get(audience)
    if not operation:
        questions.append("На какую дату проверяется ввоз?")
    elif operation > observed or (earliest and operation < earliest):
        review["status"] = "EDITION_REVIEW"
        questions.append("Сверьте редакцию регламента и импортного перечня на выбранную дату.")
    if question := _nomenclature_question(code, kind, audience):
        questions.append(question)
    if questions:
        return review

    for row in matches:
        facts = row.get("apparel")
        if not facts or facts["audience"] != audience or kind not in facts["kinds"]:
            continue
        if facts["layers"] and layer not in facts["layers"]:
            continue
        if audience == "child" and not facts["min_months"] <= age <= facts["max_months"]:
            continue
        label = row["document_expression"]
        if audience == "adult":
            locator = "ТР ТС 017/2011, ст. 11 пп. 4, 11, 15, редакция № 75 с 26.04.2026"
            url = "https://docs.eaeunion.org/documents/447/10247/"
            if kind == "coarse_felt_footwear":
                detail = "Валяная обувь исключена из группы обуви для схем 3д/4д/6д. Для иной продукции в области регламента действуют 1д/2д с вариантами замены по п. 11."
            elif label.startswith("декларация"):
                detail = "Основные схемы 3д/4д/6д. Заявитель вправе заменить декларирование сертификацией."
            else:
                detail = "Сверьте отнесение к продукции, для которой п. 15 предусматривает сертификацию."
        else:
            locator = "ТР ТС 007/2011, ст. 5, 6 и 12 пп. 2–4, с изменениями № 51 и № 147"
            url = "https://docs.eaeunion.org/documents/317/3175/"
            if "государственной регистрации" in label:
                detail = "Государственная регистрация с последующим декларированием."
            elif label.startswith("декларация"):
                detail = "Декларирование по схемам 3д/4д/6д с участием аккредитованной лаборатории. По выбору заявителя возможна сертификация."
            else:
                detail = "Пункт 4 статьи 12 предусматривает сертификацию для указанного вида продукции."
        condition = row["description"] + ". " + detail
        if row["exceptions"]:
            condition += " Оговорка перечня: " + row["exceptions"]
        review["routes"].append({"label": label, "condition": condition, "locator": row["locator"],
                                 "source_url": row["source_url"], "regulation_locator": locator,
                                 "regulation_url": url, "rule_id": row["id"]})
    if not review["routes"]:
        if audience == "child" and ((age == 12 and kind == "outerwear" and layer == "third")
                                    or (age == 36 and kind in {"underwear", "hosiery"} and layer == "first")):
            questions.append("В строках разграничены «до» и «старше». Для возраста в пограничном месяце проверьте точный возраст и область документа.")
        else:
            questions.append("Сочетание кода, вида, слоя и возраста не подтверждено выбранными строками. Сверьте характеристики и код.")
        return review
    review["status"] = "CONDITIONAL_ROUTE"
    if audience == "child" and kind in {"footwear", "coarse_felt_footwear"}:
        review["limitations"].append("Раздел X перечня № 28 исключает спортивную, национальную и ортопедическую обувь. "
                                     "№ 147, п. 8 подп. «в», отдельно изменил заголовок позиции 10 приложения 1 к ТР. "
                                     "Для спортивного назначения сверяют фактическую функцию и статью 1.")
    return review


def evaluate_local_rules(code: str, description: str = "", *, direction: str | None = None, operation_date=None,
                         document_count: int = 0, apparel_audience=None, apparel_kind=None, apparel_layer=None,
                         apparel_age_months=None):
    data = _corpus()
    operation = _iso_date(operation_date)
    matches = []
    words = _words(description)
    if len(code) == 10 and code.isascii() and code.isdigit():
        for rule in data["rules"]:
            if not _in_scope(code, rule["included"]) or _in_scope(code, rule["excluded"]):
                continue
            if not _in_import_row_name(code, rule):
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
                **({"apparel": rule["apparel"]} if "apparel" in rule else {}),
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
        "apparel_review": _apparel_review(code, matches, direction, operation, apparel_audience, apparel_kind,
                                          apparel_layer, apparel_age_months, data["observed_on"]),
        "operation_direction": direction or "unknown", "operation_date": operation,
    }
