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


# The four-digit import and market lists use «из». Keep confirmed food/table branches
# separate from general household, toilet, purely decorative articles and other materials.
_TABLE_CERAMIC = ("691110", "69120021", "69120023", "69120025", "69120029")
_CHILD_CERAMIC = ("69120021", "69120025", "69120029")
_TABLE_GLASS = ("701310", "701322", "701328", "701333", "701337", "701341", "701342", "701349")
_HEAT_GLASS = ("701328", "701337", "701342", "701349")
TABLEWARE_FACTS = {
    "adult_ceramic_food": "48.1", "food_decorative_ceramic": "48.2", "adult_artistic_ceramic": "48.3",
    "heat_resistant_colorless_glass": "47.1", "glass_ceramic_cookware": "47.1",
}


# The three metal rows of the same national edition have different selectors.
# The adjacent ten-digit enameled cast-iron code is not in row 2.1.
_METAL_SELECTORS = {
    "7323 94 000 0": "2.1",
    "7323 93 000 0": "3.1",
    "7323 93 000 0 или из группы 82": "4.1",
}
ENAMEL_CODES = {"enameled_steel_household": "7323940000", "enameled_cast_iron_household": "7323920000"}

STAINLESS_USES = {
    "stainless_tableware": "3.1",
    "stainless_cutlery": "4.1",
    "stainless_mixed_plated_set": "4.1",
}
STAINLESS_CODES = {"7323930000", "8215201000", "8215991000", "8215103000"}


# ПП РФ № 642, row 4.1 (pp. 221–223), only covers the named goods within «из 82».
# These chapter-82 selectors have a disjoint name or material. The remaining
# leaves stay unresolved, including poultry shears (820150) and blades for
# kitchen appliances or food-processing machines (820830).
_CUTLERY_EXCLUDED_PREFIXES = (
    "820110", "820130", "820140", "820160", "820190",  # agricultural/forestry implements, p. 2
    "820220", "82023", "820240", "82029",  # saw blades and their parts, pp. 2–3
    "820310", "820330", "820340", "8204",  # files, metal shears, cutters and wrenches, p. 3
    "820510", "820520", "820530", "820540",  # drilling/threading, hammers, woodworking and screwdrivers, p. 4
    "820560", "820570",  # blow lamps, vices and clamps, p. 4
    "8207", "8209",  # interchangeable tool bits and unmounted cermet inserts, pp. 5–8
    "820810", "820820", "820840", "820890",  # machine blades outside the named kitchen/food subheading 820830, p. 8
    "821194", "821195", "8212", "821410", "821420",  # knife parts, razors, stationery and manicure, p. 9
)
_CUTLERY_EXCLUDED_CODES = {
    "8205510010", "8205591000", "8205598091", "8205901000",  # glass, construction, aircraft engines and anvils, pp. 4–5
    "8215108000", "8215209000", "8215999000",  # residual siblings of stainless steel, p. 10
}


def metal_tableware_position(row):
    if row["edition_id"] == "rf642.pdf":
        return _METAL_SELECTORS.get(row["code_expression"])
    return None


def tableware_code_agrees(code, use):
    if use in ENAMEL_CODES:
        return code == ENAMEL_CODES[use]
    if use == "stainless_tableware":
        return code == "7323930000"
    if use == "stainless_mixed_plated_set":
        return code == "8215103000"
    if use == "stainless_cutlery":
        return code in STAINLESS_CODES
    if use == "adult_ceramic_food":
        return code.startswith(("691110", "69120025", "69120029"))
    if use == "adult_artistic_ceramic":
        return code.startswith((*_TABLE_CERAMIC, "6914"))
    if use == "child_food_ceramic":
        return code.startswith(_CHILD_CERAMIC)
    if use == "child_food_glass":
        return code.startswith(_TABLE_GLASS)
    if use == "child_drinking_cup":
        return code == "7013371000"
    if use == "glass_ceramic_cookware":
        return code.startswith("701310")
    if use == "heat_resistant_colorless_glass":
        return code.startswith(_HEAT_GLASS)
    return True


def _in_tableware_facts(code, row, use, age):
    national = metal_tableware_position(row)
    if national:
        if national == "4.1" and (code in _CUTLERY_EXCLUDED_CODES or code.startswith(_CUTLERY_EXCLUDED_PREFIXES)):
            return False
        if age not in (None, "unknown", "adult"):
            return False
        if use in ENAMEL_CODES:
            return national == "2.1" and use == "enameled_steel_household"
        if use in STAINLESS_USES:
            if national != STAINLESS_USES[use]:
                return False
            # The studied profiles and the mixed plated set have exact selectors.
            # A generic utensil confirmation on another «из 82» candidate may
            # remain in the index. It does not create a product route there.
            return (use == "stainless_cutlery" and code.startswith("82")) or tableware_code_agrees(code, use)
        # The generic non-food flag alone does not rule out household utensils.
        return use in (None, "unknown", "non_food")
    position = row.get("tableware_position")
    if not position:
        return True
    if use in {"non_food", "other_household_item"}:
        return False
    if position in {"6", "6¹"}:
        return (use not in TABLEWARE_FACTS
                and (age in (None, "unknown") or age == row["tableware_age"]))
    if use in {"child_food_ceramic", "child_food_glass", "child_drinking_cup"}:
        return False
    if age not in (None, "unknown", "adult") and position in {"48.1", "48.3"}:
        return False
    return use not in TABLEWARE_FACTS or position == TABLEWARE_FACTS[use]


def _in_import_row_name(code, row):
    """Exclude disjoint names in whole-heading 'из' rows; preserve unresolved matches."""
    pos = row.get("tableware_position")
    if pos == "47.1":
        return code.startswith(("701310", *_HEAT_GLASS))
    if pos == "48.1":
        return code.startswith(_TABLE_CERAMIC)
    if pos in {"6", "6¹"}:
        if code.startswith("6912"):
            return code.startswith(_CHILD_CERAMIC)
        if code.startswith("7013"):
            return code.startswith(_TABLE_GLASS)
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
    if len(code) != 10 or not code.isascii() or not code.isdigit() or code[:2] not in {"61", "62", "63", "64"} or code.startswith("6303"):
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


_ELECTRICAL_KINDS = {
    "8471300000": "personal_computer", "8508110000": "household_vacuum", "8517620009": "network_router",
}
_RADIO_PROCEDURE = "https://eec.eaeunion.org/upload/medialibrary/794/vtlhhj3e8kox3rzx6gxxz3uue8ux8mos/PR15_68.pdf"
_CRYPTO_PROCEDURE = "https://eec.eaeunion.org/upload/medialibrary/299/6km9eqf2eu90b49t2r69612x2eean220/pr9_69.pdf"


def _electrical_row_agrees(code, rule, kind, scope, supply, radio, crypto):
    if code not in _ELECTRICAL_KINDS:
        return True
    if rule["family"] == "radio" and radio == "absent":
        return False
    if rule["family"] == "crypto":
        if crypto == "absent":
            return False
        if kind == "personal_computer" and rule.get("crypto_position") == 3:
            return False
    if rule.get("electrical_kind"):
        if kind not in {None, "unknown", rule["electrical_kind"]} or scope in {"used", "component", "special"}:
            return False
        if rule["edition_id"] == "29.pdf" and supply == "outside_range":
            return False
    return True


def _electrical_review(code, matches, direction, operation, kind, scope, supply, radio, crypto):
    if code not in _ELECTRICAL_KINDS:
        return None
    questions, routes = [], []
    limits = ["Сверка относится к опубликованным редакциям и торговле с третьими странами. Проверьте процедуру, редакцию на дату и модель. Документы конкретной поставки и записи реестров не проверены."]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits}
    if kind != _ELECTRICAL_KINDS[code]:
        questions.append("Уточните фактический вид изделия и сопоставьте его с выбранной конечной позицией.")
    if direction not in {"import", "export"}:
        questions.append("Уточните направление перемещения через границу ЕАЭС.")
    if not operation or operation > "2026-12-01":
        questions.append("Укажите дату операции в границах изученных источников по 01.12.2026. Для более поздней даты проверьте изменения.")
    if questions:
        return review
    if direction == "import":
        if scope != "new_finished":
            questions.append("Уточните новое самостоятельное потребительское назначение. Для бывшей в употреблении продукции, компонентов и специальных изделий проверьте исключения в примечании 2 каждого перечня.")
        elif operation < "2023-04-16":
            questions.append("До 16.04.2023 применялась другая редакция импортных перечней № 2 и № 91.")
        elif kind == "network_router":
            questions.append("Для маршрутизатора в этой выборке нет подтверждённой строки по ТР ТС 004/020. Уточните его назначение и состав поставки.")
        else:
            if supply == "outside_range":
                limits.append("Питание самого изделия вне диапазона ТР ТС 004/2011. Характеристики отдельного сетевого адаптера и его комплектность проверяются отдельно.")
            elif supply not in {"ac_in_range", "dc_in_range"}:
                questions.append("Каковы номинальное напряжение изделия и максимумы на всех входах и выходах? Для ТР ТС 004/2011 рабочие диапазоны 50–1000 В AC или 75–1500 В DC включительно. Сетевой адаптер проверяется отдельно.")
            for row in matches:
                if row.get("electrical_kind") != kind:
                    continue
                low = row["edition_id"] == "29.pdf"
                if low and supply not in {"ac_in_range", "dc_in_range"}:
                    continue
                regulation = "004/2011" if low else "020/2011"
                routes.append({"rule_id": row["id"], "label": f"ТР ТС {regulation} — сертификат соответствия",
                               "condition": row["description"] + ". " + row["conditions"] + " " + row["exceptions"],
                               "locator": row["locator"], "source_url": row["source_url"],
                               **({"regulation_url": "https://docs.eaeunion.org/documents/199/646/",
                                   "regulation_locator": "ТР ТС 004/2011, ст. 1 п. 1 и ст. 2 в редакции № 90"}
                                  if low else {})})
    else:
        limits.append("При вывозе импортные перечни по ТР и порядок ввоза РЭС не применяются к этому направлению. Раздел 2.19 предусматривает также вывоз.")
    if operation < "2025-08-09":
        questions.append("Для РЭС и шифрования требуется историческая сверка процедуры. Комплект с изменением № 68 к приложению 15 используется с 09.08.2025.")
        review["status"] = "CONDITIONAL_ROUTE" if routes else "EDITION_REVIEW"
        return review

    if direction == "import":
        if radio == "present":
            routes.append({"rule_id": "eec30-216-radio-module", "label": "РЭС — проверить порядок ввоза",
                           "condition": "Установите назначение и модель передающего или приёмного модуля. Примечание 2 охватывает встроенное РЭС независимо от кода готового товара. Сопоставьте диапазон, мощность и условия исключений приложения 2. Сведения в едином реестре РЭС, лицензия или заключение зависят от процедуры и параметров.",
                           "locator": "Раздел 2.16, поз. 2 и прим. 1–2; приложение 15 к № 30, пп. 3–10, приложение 2 в редакции № 68",
                           "source_url": "https://eec.eaeunion.org/upload/files/catr/EP.pdf/2.16.pdf",
                           "regulation_url": _RADIO_PROCEDURE, "regulation_locator": "Положение о ввозе РЭС и ВЧУ с изменением № 68"})
        elif radio != "absent":
            questions.append("Есть ли по документации радиоприёмник или передатчик, в том числе встроенный? Уточните модель, диапазон и мощность.")
    if crypto == "present":
        number = {"personal_computer": 4, "network_router": 9}.get(kind)
        row = next((r for r in matches if r.get("crypto_position") == number and number is not None), None)
        if row:
            routes.append({"rule_id": row["id"], "label": "Шифрование — проверить категорию и порядок оформления",
                           "condition": "Сопоставьте модель, функцию и категорию по приложению 9. Для предусмотренных им категорий проверяют сведения о зарегистрированной нотификации. В других случаях проверяют лицензию, заключение либо исключение по процедуре. Наличие функции не подтверждает регистрацию.",
                           "locator": row["locator"] + "; приложение 9 к № 30, пп. 3–8 и приложения 3–4",
                           "source_url": row["source_url"], "regulation_url": _CRYPTO_PROCEDURE,
                           "regulation_locator": "Положение о ввозе и вывозе шифровальных средств"})
        else:
            questions.append("У готового изделия в выбранной строке раздела 2.19 совпадения нет. Идентифицируйте компонент с шифрованием, его характеристики и соответствующую позицию.")
    elif crypto != "absent":
        questions.append("Указаны ли в документации функции шифрования? Для проверки нужны исполнение и назначение функции конкретной модели.")
    if direction == "import" and radio == "present" and crypto == "present":
        limits.append("При сочетании функций проверьте взаимосвязь приложения 9 п. 4 и приложения 15 п. 10. Конкретный порядок зависит от таможенной процедуры.")
    if routes:
        review["status"] = "CONDITIONAL_ROUTE"
    elif not questions:
        review["status"] = "NO_SELECTED_SOURCE_ROUTE"
        limits.append("По заданным характеристикам в предметной выборке маршрут не определён.")
    return review


# Identifiers of the original rows in Decision No 44. These name and code
# combinations were checked through the four published amendments for 9403500009.
_WARDROBE_ROWS = {
    "household_wardrobe": "5750f818f0712fd1ac39",  # cabinets, functional purpose
    "child_wardrobe": "aa987756ab13e46276cb",
    "preschool_wardrobe": "8713a539f194451aa8a2",
    "school_wardrobe": "57ff075e1be31c64235b",  # does not list 9403 50 000
}
_FURNITURE_REGULATION = "https://docs.eaeunion.org/documents/272/1201/"
_FURNITURE_AMENDMENT = "https://docs.eaeunion.org/documents/379/6341/"


def _wardrobe_source_agrees(code, rule, use, state):
    if code != "9403500009" or rule["edition_id"] != "furniture44.zip":
        return True
    if state in {"part", "used", "exhibition", "other"}:
        return False
    if use in {None, "unknown"}:
        return rule["id"] in _WARDROBE_ROWS.values()
    return rule["id"] == _WARDROBE_ROWS.get(use)


def _wardrobe_review(code, matches, direction, operation, use, state):
    if code != "9403500009":
        return None
    questions, routes = [], []
    limits = ["Перечень № 44, примечания 1–2. Сопоставьте код и наименование, условия таможенной процедуры и документы изготовителя. Документы и реестры конкретной поставки остаются непроверенными."]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits}
    if direction != "import":
        questions.append("Уточните направление. Перечень № 44 относится к представлению документа или сведений при ввозе в ЕАЭС.")
    if not operation or not "2022-01-01" <= operation <= "2026-12-01":
        questions.append("Уточните дату. Для этого кода проверена редакция перечня по отношениям с 01.01.2022 по дату сверки 01.12.2026. За пределами периода требуется проверка редакции и переходных правил.")
    if use not in _WARDROBE_ROWS:
        questions.append("Как изготовитель обозначил назначение деревянного шкафа для спальни в маркировке и техническом описании? Для детской мебели важны назначение и соответствие размеров, формы и конструкции возрасту и росту ребёнка.")
    if state == "used":
        questions.append("Уточните прежнюю эксплуатацию и ремонт. В ст. 2 п. 4 указана мебель, бывшая в употреблении и отремонтированная.")
    elif state == "exhibition":
        questions.append("Это образец для экспонирования на выставке или для рекламы? Подтвердите назначение. Эти образцы перечислены в ст. 2 п. 4.")
    elif state == "part":
        questions.append("Что фактически представлено — отдельная деталь или комплект шкафа для сборки? Для детали нужны самостоятельная идентификация и проверка кода.")
    elif state not in {"new_complete", "new_disassembled", "individual_order"}:
        questions.append("Уточните состояние и комплектность. Ст. 2 п. 4 также исключает антикварную, медицинскую мебель и мебель для воздушного, наземного и подземного транспорта.")
    if questions:
        return review
    limits.append("Префикс 9403 50 000 сверен в перечне № 44 с поправками № 50, 109, 54 и 191. № 191 вступило в силу 29.01.2022 и распространяется на правоотношения с 01.01.2022.")
    if state == "new_disassembled":
        limits.append("Для комплекта в разобранном виде проверьте приложенную инструкцию изготовителя по сборке, комплектовочную ведомость и схему монтажа (ст. 5 п. 6.2).")
    if use == "school_wardrobe":
        questions.append("Мебель для учебных заведений включена в ст. 6 п. 2 и в приложение 1 п. 1.2. В одноимённой строке перечня № 44 код 9403 50 000 отсутствует. Уточните эксплуатационное и функциональное назначение и код.")
        return review
    if state == "individual_order" and use != "household_wardrobe":
        questions.append("Сопоставьте ст. 6 п. 2 о сертификации детской или дошкольной мебели со ст. 6 п. 8.1 об индивидуальном заказе. Нужна проверка документов производителя и области оформления.")
        return review
    row = next((r for r in matches if r["id"] == _WARDROBE_ROWS[use]), None)
    if row is None:
        questions.append("Не установлено совместного совпадения кода и наименования в проверенных строках перечня.")
        return review
    if use == "household_wardrobe":
        locator = "ст. 6 пп. 2, 8.1, 8.3, 8.8; прил. 1 п. 2.5 и прил. 5"
        condition = ("Для бытового шкафа уточните серию или партию. Для серии предусмотрены схемы 3д или 6д, для партии — 4д. "
                     "Испытания проводят в аккредитованной лаборатории. Для 6д дополнительно требуется сертификация системы менеджмента качества.")
        if state == "individual_order":
            condition = ("Для единичного изделия по индивидуальному заказу проверьте эскизы и размеры и декларацию изготовителя "
                         "на аналогичную по конструкции и применённым материалам мебель по схеме 3д, 4д или 6д.")
    else:
        locator = "ст. 3, ст. 6 пп. 2, 7.2, 7.10; прил. 1 п. " + ("2.6" if use == "child_wardrobe" else "1.3") + " и прил. 4"
        condition = ("Сопоставьте материалы изготовителя с назначением детской мебели." if use == "child_wardrobe"
                     else "Проверьте назначение изготовителем для дошкольного учреждения.")
        condition += " Для серии предусмотрены 1с или 2с, для партии — 3с."
    routes.append({"rule_id": row["id"], "label": "ТР ТС 025/2012 — " + row["document_expression"],
                   "condition": condition + " Срок документа определяют по применимой процедуре в пределах пяти лет.",
                   "locator": row["locator"] + ", прим. 1–2, с изменениями по № 191 п. 1",
                   "source_url": row["source_url"], "amendment_url": _FURNITURE_AMENDMENT, "regulation_url": _FURNITURE_REGULATION,
                   "regulation_locator": "ТР ТС 025/2012, " + locator})
    review["status"] = "CONDITIONAL_ROUTE"
    return review


_VEHICLE_KINDS = {"8703221099": "m1_passenger", "8708705009": "replacement_wheel"}
_VEHICLE_REGULATION = "https://eec.eaeunion.org/comission/department/deptexreg/tr/bezopKolesnTrS.php"
_VEHICLE_AMENDMENT = "https://docs.eaeunion.org/documents/461/10604/"


def _seat_description_agrees(description, configuration):
    if configuration not in {"unknown", "complete", "integrated"}:
        return False
    if not description.strip():
        return True
    from .local_catalog_candidates import _invoice_seat_text, _normalize_title, _vehicle_seat_facts

    # Reuse the invoice's whole-description check. These modifiers are already established
    # by the two explicit choices; an unknown remainder still requires clarification.
    name = _normalize_title(description).strip(" .")
    if name == "сиденья автомобилей":
        return True
    name = re.sub(r"\b(?:новое|отдельное|сменное|запасное)\s+", "", name)
    name = name.replace("для эксплуатируемого автомобиля", "для автомобиля")
    # Only an explicit fact about the delivered item can resolve an extended
    # invoice description. Never copy the classification answer into this form.
    if configuration in {"complete", "integrated"}:
        if configuration == "complete":
            name = name.removesuffix(" без подголовника")
            if "подголовник" in name:
                return False
        answer = "встроенный подголовник" if configuration == "integrated" else ""
        name, _, question = _invoice_seat_text(name, answer)
        if question:
            return False
    facts = _vehicle_seat_facts(name, description=True)
    return facts is not None and facts[1] in (None, "replacement")


def _seat_operation_questions(direction, operation):
    questions = []
    if direction != "import":
        questions.append("Уточните направление. Проверенный перечень охватывает ввоз на таможенную территорию ЕАЭС.")
    if not operation:
        questions.append("Укажите дату операции для проверки редакции источника.")
    elif not "2026-10-08" <= operation <= "2026-12-01":
        questions.append("Дата операции вне периода сверки 08.10–01.12.2026. Проверьте редакцию на указанную дату.")
    return questions


def _seat_questions(description, direction, operation, kind, context, configuration, invoice_clarification=None):
    questions = _seat_operation_questions(direction, operation)
    if configuration == "separate":
        questions.append("Для отдельной детали или комплекта проверьте состав поставки и код каждой позиции. Условия для готового сиденья на них не распространяются автоматически.")
    elif kind == "vehicle_seat" and invoice_clarification is not None:
        from .local_catalog_candidates import invoice_replacement_seat

        saved = invoice_replacement_seat(description, invoice_clarification)
        if saved is None:
            questions.append("Строка инвойса не подтверждает поставку готового автомобильного сиденья для замены. Проверьте товар и назначение в инвойсе.")
        elif configuration not in {"complete", "integrated"}:
            questions.append("Подтвердите по документам изготовителя комплектность сиденья и наличие встроенного подголовника.")
        elif saved == "integrated" and configuration != "integrated":
            questions.append("В инвойсе указан встроенный подголовник. Сверьте комплектность по документам и исправьте расхождение.")
    elif kind == "vehicle_seat" and not _seat_description_agrees(description, configuration):
        if configuration == "unknown" and _seat_description_agrees(description, "complete"):
            questions.append("Уточните комплектность по документации изготовителя. Поставляется одно готовое сиденье или комплект отдельных изделий?")
        elif "подголовник" in description.casefold() and configuration != "integrated":
            questions.append("Подголовник встроен в сиденье или поставляется отдельно? Сверьте комплектность по документации изготовителя.")
        else:
            questions.append("Описание не подтверждает одно готовое автомобильное сиденье. Проверьте состав поставки, вид изделия и назначение.")
    elif kind != "vehicle_seat":
        questions.append("Подтвердите по описанию изготовителя, что это готовое автомобильное сиденье. Уточните, если поставляется часть, подголовник или детское удерживающее устройство.")
    if context == "assembly":
        questions.append("Уточните условия поставки на сборочное производство и предусмотрено ли подтверждение компонента как самостоятельного элемента по Правилам ООН (п. 81 и прим. 3 приложения 10).")
    elif context == "used_component":
        questions.append("Установите состояние, прежнее использование и восстановление изделия. Для такого компонента отдельно проверьте п. 81 ТР ТС 018/2011.")
    elif context != "replacement":
        questions.append("Это новое готовое сиденье поставляется отдельно для замены при ремонте эксплуатируемого автомобиля? Сверьте назначение и состояние по документам поставки.")
    return questions


def _headrest_questions(description, direction, operation, context, category, configuration, invoice_clarification):
    questions = _seat_operation_questions(direction, operation)
    # The residual code also covers unrelated parts. Match the whole named article,
    # never a substring of a seat, set, cover or a conflicting supply description.
    name = " ".join(description.casefold().replace("ё", "е").split()).removesuffix(".")
    if invoice_clarification is not None:
        # An empty saved answer is still an invoice. Do not fall back to a
        # short title or infer the documentary choices from classification.
        from .local_catalog_candidates import _PART_HEAD, _normalize_title, _seat_part_material

        title = _normalize_title(description)
        named = bool(_PART_HEAD.match(title)) and _seat_part_material(
            title, _normalize_title(invoice_clarification)
        )[0] == "steel"
    else:
        named = re.fullmatch(
            r"(?:(?:нов|отдельн|сменн|готов|автомобильн)(?:ый|ые) ){0,5}"
            r"подголовники?(?: (?:автомобильный|автомобильные|автомобильного сиденья|автомобильных сидений|сиденья|сидений))?"
            r"(?: (?:для )?(?:легкового )?автомобиля(?: (?:категории )?[мm]1)?)?(?: для замены)?", name
        )
    if configuration != "unknown" or not named:
        questions.append("По описанию нельзя выделить отдельный подголовник сиденья. Уточните наименование и состав поставки. Встроенную часть проверяйте с сиденьем, комплект — по составу.")
    if category != "m1":
        questions.append("Уточните категорию автомобиля. Здесь рассмотрена только замена для легкового автомобиля M1.")
    if context == "assembly":
        questions.append("Для сборочного производства сверьте п. 81 и прим. 3 приложения 10. Проверьте, предусмотрено ли подтверждение отдельного компонента по Правилам ООН.")
    elif context == "used_component":
        questions.append("Для бывшего в употреблении или восстановленного компонента отдельно проверьте состояние и условия п. 81.")
    elif context != "replacement":
        questions.append("Это новый готовый подголовник, поставляемый отдельно для замены в эксплуатируемом автомобиле?")
    return questions


def _headrest_review(matches, questions):
    limits = ["Сверка за 08.10–01.12.2026 для M1. Уточните страну, процедуру и редакцию на дату. Документ, реестр и поставка не проверены."]
    row = next((r for r in matches if r.get("vehicle_kind") == "vehicle_headrest"), None)
    if not row:
        return {"status": "NEEDS_FACTS", "questions": questions or ["Сверьте позицию 33 перечня № 77 на дату ввоза."],
                "limitations": limits, "routes": []}
    route = {
        "rule_id": row["id"], "label": "Сертификат соответствия подголовника сиденья (сведения о документе)",
        "condition": ("Сверьте тип подголовника, изготовителя, маркировку и модель автомобиля. Проверьте область действия "
                      "документа, срок и связь с конкретной партией. В приложении 10 указаны 10с и 11с. Для партии "
                      "проверьте прим. 1 и п. 94, для срока по 10с — приложение 19. Схема по коду не определяется."),
        "source_url": row["original_source_url"],
        "locator": f"Перечень № 77, поз. 33, с. {row['original_source_page']}, прим. 1–2. Исходный код {row['original_code_expression']}",
        "amendment_url": row["source_url"],
        "amendment_locator": f"Решение № 192, приложение, п. 1 «б», с. {row['source_page']}. Код после замены {row['code_expression']}",
        "regulation_url": _VEHICLE_REGULATION,
        "regulation_locator": ("ТР ТС 018/2011, п. 81 и 94, прил. 10, поз. 32 (с. 384, Правила ЕЭК ООН № 25-04), "
                               "прим. 1 и 3 (с. 404), прил. 19 (с. 463–464)"),
    }
    return {"status": "CONDITIONAL_ROUTE", "questions": [], "limitations": limits, "routes": [route]}


def _vehicle_review(code, matches, direction, operation, kind, context, seat_questions):
    if code == "9401990009" and kind == "vehicle_headrest":
        return _headrest_review(matches, seat_questions)
    if code == "9401200009":
        limits = ["Окно сопоставления источников — 08.10–01.12.2026. Отдельно проверьте государство, процедуру, категорию ТС и редакцию на дату. "
                  "Примечание 2 перечня № 77 касается транспортных средств и шасси. Документы, реестр и соответствие поставки не проверены."]
        row = next((r for r in matches if r.get("vehicle_kind") == "vehicle_seat"), None)
        if not row:
            return {"status": "NEEDS_FACTS", "questions": seat_questions or ["Сверьте исходную строку перечня на дату операции."],
                    "limitations": limits, "routes": []}
        route = {
            "rule_id": row["id"], "label": "Сертификат соответствия автомобильного сиденья (сведения о документе)",
            "condition": ("Для нового сменного сиденья проверьте изготовителя, маркировку и тип, модель и категорию автомобиля, "
                          "происхождение, документы и идентификацию партии, область сертификата. Схему и срок проверяют по условиям выпуска "
                          "и документу. В приложении 10 указаны 10с и 11с; для партии есть отдельные условия в прим. 1. "
                          "В приложении 19 у схемы 10с есть особое условие о сроке."),
            "source_url": row["source_url"], "locator": row["locator"],
            "amendment_url": "https://docs.eaeunion.org/upload/iblock/a19/8j2y6lvgi7lae77sapznzenxydox6kn7/err_30122021_192_doc.pdf",
            "amendment_locator": "Решение № 192, приложение, п. 1, физ. с. 2–5: сведения о документе, в том числе в графе 3",
            "regulation_url": _VEHICLE_REGULATION,
            "regulation_locator": ("ТР ТС 018/2011, п. 81 (с. 49–50), прил. 1, табл. 4, поз. 31 (с. 82); "
                                   "прил. 10, поз. 31 (с. 383), прим. 1 и 3 (с. 404); прил. 19 (с. 460–465)"),
        }
        return {"status": "CONDITIONAL_ROUTE", "questions": [], "limitations": limits, "routes": [route]}

    if code not in _VEHICLE_KINDS:
        return None
    questions, routes = [], []
    limits = ["Сверены указанные позиции перечня № 77 с изменениями № 30 и № 192 и указанные пункты ТР ТС 018/2011. Уточните государство, процедуру, специальные национальные режимы и редакцию на дату. Документы, реестр и соответствие конкретной поставки не проверены."]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits}
    if direction != "import":
        questions.append("Уточните направление. Перечень № 77 охватывает ввоз на таможенную территорию ЕАЭС.")
    if not operation or not "2026-10-08" <= operation <= "2026-12-01":
        questions.append("Для этой проверки укажите дату с 08.10.2026 по 01.12.2026. Для другой даты нужна отдельная сверка редакции и переходных положений.")
    if kind != _VEHICLE_KINDS[code]:
        questions.append("Сверьте наименование с документами изготовителя. Это пассажирский автомобиль M1 или отдельно поставляемое алюминиевое колесо?")
    car = kind == "m1_passenger"
    if context == "temporary":
        questions.append("Проверьте срок до шести месяцев включительно и таможенную процедуру без возможности отчуждения. Исключение примечания 2 перечня касается транспортного средства и шасси. Для отдельной детали нужна своя проверка.")
    elif context == "assembly":
        questions.append("Уточните поставку на сборочное производство и условия п. 81 ТР. Отдельно проверьте компоненты, для которых Правила ООН предусматривают подтверждение в качестве самостоятельных элементов.")
    elif context == "used_component":
        questions.append("Уточните фактическое состояние. Пункт 81 выделяет бывшие в употреблении и восстановленные компоненты; для шин с восстановленным протектором предусмотрена оговорка.")
    elif context not in ({"series", "single"} if car else {"replacement"}):
        questions.append("Уточните типовой коммерческий выпуск, единичный автомобиль физлица для собственных нужд или поставку нового сменного колеса для эксплуатируемого автомобиля. Исключения п. 3 ТР и прим. 2 перечня проверяются по фактам.")
    if questions:
        return review
    row = next((r for r in matches if r.get("vehicle_kind") == kind), None)
    if not row:
        questions.append("В выбранном направлении и на указанную дату исходная строка не подтверждена.")
        return review
    if car and context == "series":
        label = "Одобрение типа транспортного средства (ОТТС)"
        condition = ("Для обычного серийного M1 проверьте тип и модификацию, минимум четыре колеса и до восьми пассажирских мест помимо водителя. "
                     "По п. 42 общий предел ОТТС — три года. Пункты 35, 36 и особые случаи п. 42 требуют отдельной проверки.")
        locator = "ТР ТС 018/2011, пп. 8, 23–25, 42; приложение 1, таблица 1"
    elif car:
        label = "Свидетельство о безопасности конструкции транспортного средства (СБКТС)"
        condition = ("Для выпуска единичного автомобиля физлица для собственных нужд проверьте идентификацию и оценку конструкции "
                     "аккредитованной лабораторией. По п. 68 проверке подлежат только комплектные транспортные средства. СБКТС оформляется на конкретное ТС. Действующее ОТТС соответствующего типа может служить основанием.")
        limits.append("При ввозе личного имущества физлица примечание 2 исключает предъявление по перечню № 77. СБКТС в этой ветви относится к выпуску в обращение. Число автомобилей в партии само по себе не определяет единичное ТС.")
        locator = "ТР ТС 018/2011, раздел II, п. 8 и пп. 68–71; приложение 17"
    else:
        label = "Сертификат соответствия сменного колеса"
        condition = ("Сопоставьте тип нового алюминиевого колеса с моделью и областью сертификата. По п. 94 общий срок сертификата — до четырёх лет. "
                     "Для конкретной идентифицированной партии срок не устанавливают. При неопределённых в договоре количестве и видах изделий возможен срок по договору до одного года.")
        locator = "ТР ТС 018/2011, пп. 8, 81–83, 94; приложение 1, таблица 4, поз. 19"
    routes.append({"rule_id": row["id"], "label": label, "condition": condition, "locator": row["locator"],
                   "source_url": row["source_url"], "regulation_url": _VEHICLE_REGULATION, "regulation_locator": locator,
                   "amendment_url": _VEHICLE_AMENDMENT,
                   "amendment_locator": "Решение Совета ЕЭК от 13.03.2026 № 37, п. 1 подп. «а»–«д», пп. 2–3"})
    review["status"] = "CONDITIONAL_ROUTE"
    return review


_FRUIT_FORMS = {
    "0805102000": "fresh_whole",
    "2007911000": "cooked_jam",
    "2008309009": "preserved_citrus",
}
_FRUIT_LIST = "https://eec.eaeunion.org/upload/medialibrary/361/y1yru07czknqvl34sy5ghlzgvopy61ew/Perechen-produktsii_v-red.-Resh.-_102.pdf"
_FRUIT_REQUIREMENTS = "https://eec.eaeunion.org/upload/medialibrary/be2/ton9hifq5plsupsttkk8vct5sz8ll47f/EKFT-v-red.-Resh.-_101.pdf"


def _fruit_review(code, direction, operation, form, consignment, origin, country):
    expected = _FRUIT_FORMS.get(code)
    if expected is None:
        return None
    questions, routes = [], []
    limits = ["Временные страновые ограничения, происхождение и документы конкретной партии требуют отдельной проверки. "
              "Пищевую безопасность и транспортную упаковку проверяют отдельно."]
    sources = [{"label": "Перечень № 318 в редакции № 102, разделы I и II, примечание и сноска *", "url": _FRUIT_LIST},
               {"label": "Единые требования № 157 в редакции № 101, пп. 6–10 и 36–38, таблица 4", "url": _FRUIT_REQUIREMENTS}]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits, "sources": sources}
    if expected == "preserved_citrus":
        limits.append("Для долек апельсина проверьте сахар по доп. прим. 2–3 группы 20. По прим. 3 показатель свыше 9 мас.% относит такие плоды к содержащим добавки сахара. Одного состава на этикетке недостаточно.")
        sources.append({"label": "ТН ВЭД ЕАЭС, группа 20, доп. прим. 2–3, физ. с. 2–3",
                        "url": "https://eec.eaeunion.org/comission/department/catr/ett/ru.2022/ru.20_2022_12.06.2025.pdf"})
    if direction != "import" or origin == "eaeu":
        questions.append("Уточните направление. Карточка охватывает прямой ввоз в Россию из третьей страны. "
                         "Для вывоза и перемещения между государствами ЕАЭС проверяют отдельный маршрут.")
    if not operation or not "2026-10-28" <= operation <= "2026-12-01":
        questions.append("Укажите дату. Редакции решений № 318 и № 157 сверены с 28.10.2026 по 01.12.2026.")
    if origin not in {"EG", "eaeu"}:
        questions.append("Уточните страну и место происхождения, страну отправления и реэкспорт. "
                         "Предметный пример проверен для прямой поставки из Египта в РФ.")
    if origin == "EG" and country and country.strip():
        declared_country = " ".join(re.findall(r"[^\W_]+", country.casefold()))
        egypt = {"eg", "egy", "818", "египет", "аре", "а р е", "арабская республика египет", "egypt",
                 "arab republic of egypt", "egypt arab rep", "египет eg", "egypt eg", "eg египет", "eg egypt"}
        if declared_country not in egypt:
            questions.append("Страна происхождения в отдельном поле расходится с выбранным маршрутом или не распознана. "
                             "Сверьте оба значения с документами партии.")
    if form != expected:
        details = {"fresh_whole": "Подтвердите, что это целые свежие сладкие апельсины. В строке 0805 перечня упомянуты также сушёные плоды, для них нужен свой конечный код и условия.",
                   "cooked_jam": "Подтвердите, что цитрусовый джем получен увариванием и содержание сахара превышает 30 мас.%.",
                   "preserved_citrus": "Уточните способ приготовления, состав и массу первичной упаковки. Для этого примера берут консервированные дольки апельсина без спиртовых добавок и добавок сахара, в первичной упаковке нетто менее 4,5 кг."}
        questions.append(details[expected])
    if consignment in {"passenger_baggage", "postal"}:
        questions.append("Уточните общий вес, состав груза и способ перемещения. Пункт 9 решения № 157 предусматривает условие до 5 кг включительно для указанных видов багажа, международной почты и экспресс-грузов с оговорками п. 10.")
    elif consignment != "commercial_food":
        questions.append("Уточните пищевое назначение и способ ввоза. Для коммерческого пути нужна обычная грузовая партия.")
    if questions:
        return review
    if expected != "fresh_whole":
        review["status"] = "SOURCE_BOUNDARY"
        limits.insert(0, "В разделах I и II проверенного перечня № 318 отсутствует позиция " + code[:4]
                      + ". Строка 0805 относится к свежим или сушёным цитрусовым. Основание требовать фитосанитарный сертификат для этого готового продукта по проверенному перечню не установлено.")
        return review
    review["status"] = "CONDITIONAL_ROUTE"
    routes.append({
        "rule_id": "phyto318-0805-fresh-citrus",
        "label": "Фитосанитарный сертификат для коммерческой партии свежих апельсинов",
        "condition": "По п. 6 сертификат выдаёт уполномоченный орган страны экспортёра и (или) реэкспортёра. "
                     "Сопоставьте партию с этим документом, маркировкой каждой упаковки, страной и местом происхождения и страной отправления. "
                     "Проверьте специальные условия для свежих плодов и необходимость записи в графе дополнительной декларации по п. 8.",
        "locator": "Перечень № 318, раздел I, 0805, физ. с. 2; примечание и сноска *, с. 9",
        "source_url": _FRUIT_LIST,
        "regulation_locator": "Решение № 157, пп. 6, 8–10, с. 3–4; пп. 36–38, с. 38; таблица 4, поз. 10 «из 0805», с. 41",
        "regulation_url": _FRUIT_REQUIREMENTS,
    })
    return review


_DAIRY_FORMS = {
    "0401209109": {"pasteurized_milk"},
    "0402101100": {"milk_powder"},
    "2105001000": {"dairy_ice_cream", "fruit_ice"},
}
_DAIRY_LIST = "https://eec.eaeunion.org/upload/medialibrary/89f/Pr.1-Edinyy-perechen-tov.pdf"
_DAIRY_MEASURES = "https://eec.eaeunion.org/comission/department/depsanmer/veterinarno-sanitarnye-mery/%D0%9F%D1%80%D0%B8%D0%BB%D0%BE%D0%B6%D0%B5%D0%BD%D0%B8%D0%B5%20%E2%84%96%201.pdf"
_DAIRY_FORM28 = "https://eec.eaeunion.org/upload/medialibrary/026/28-moloko.pdf"
_DAIRY_EXEMPTIONS = "https://eec.eaeunion.org/upload/medialibrary/ec5/t1cyibuo2dwiv78cmwf3irrm2jlf4e1z/Reshenie-810-s-izmeneniyami.pdf"
_DAIRY_COUNTRY = "https://www.gub.uy/ministerio-ganaderia-agricultura-pesca/datos-y-estadisticas/datos/situacion-requisitos-mercados-exportacion-lacteos"


def _dairy_review(code, direction, operation, form, consignment, route, animal_share, country):
    forms = _DAIRY_FORMS.get(code)
    if forms is None:
        return None
    frozen = code == "2105001000"
    questions, routes = [], []
    limits = ["Проверьте действующие временные ограничения и условия конкретной отгрузки. "
              "Документы предприятия и партии, право ввоза и регистрация изготовителя по этой карточке не устанавливаются."]
    sources = [{"label": "Единый перечень № 317, с. 3, 8 и примечания с. 12", "url": _DAIRY_LIST},
               {"label": "Приложение 1 к Единым ветеринарным требованиям, раздел II, графы 3–6", "url": _DAIRY_MEASURES}]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits, "sources": sources}
    if frozen:
        sources.append({"label": "Решение № 810, п. 1, приложение «из 2105 00», сноска *, с. 4–5", "url": _DAIRY_EXEMPTIONS})
    if operation != "2026-12-01":
        questions.append("Снимок источников проверен на 01.12.2026. Уточните редакцию на другую дату.")
    if direction != "import" or route != "third_country_to_ru":
        questions.append("Проверьте направление, государство назначения и страну отправления. Рассмотрен прямой ввоз из Уругвая в Россию.")
    origin = " ".join(re.findall(r"[^\W_]+", (country or "").casefold()))
    if origin not in {"уругвай", "uy", "ury", "858", "uruguay", "восточная республика уругвай", "уругвай uy", "uruguay uy"}:
        questions.append("Подтвердите Уругвай как страну происхождения. Для иной страны необходимы её собственные условия и согласованная форма документа.")
    if consignment == "personal_luggage":
        questions.append("Для физлица проверьте п. 10.1 Положения № 317. В нём отдельно указаны личное пользование, до 5 кг включительно на человека, заводская упаковка готовой продукции и условия для стран производителя и вывоза.")
    elif consignment != "commercial_food":
        questions.append("Уточните назначение и способ ввоза. Рассмотрена обычная коммерческая партия пищевой продукции.")
    if form not in forms:
        questions.append({"0401209109": "Сверьте, что это пастеризованное питьевое коровье молоко, несгущённое и без подсластителей. В примере 3,2% жира, первичный пакет 1 л. Сырое молоко относится к другой строке мер.",
                          "0402101100": "Подтвердите сухое коровье молоко без добавок сахара или других подсластителей. В примере 1,2% жира, первичный пакет нетто 1 кг.",
                          "2105001000": "Укажите основу продукта. Код допускает разные товары с молочным жиром менее 3% или без него. Уточните, это молочное мороженое либо фруктовый лёд без компонентов животного происхождения."}[code])
    if form == "dairy_ice_cream" and animal_share not in {"lt50", "ge50"}:
        questions.append("Установите по рецептуре суммарную долю компонентов животного происхождения. Порог 50% относится к их общей доле; молочный жир служит отдельным признаком кода.")
    if form == "fruit_ice" and animal_share == "ge50":
        questions.append("Перепроверьте состав. Заявлены фруктовый лёд без животных компонентов и одновременно не менее 50% таких компонентов.")
    if questions:
        return review
    if form == "fruit_ice":
        review["status"] = "SOURCE_BOUNDARY"
        limits.insert(0, "Фруктовый и пищевой лёд и мороженое на плодово-ягодной основе прямо исключены из строки «из 2105 00». Для заявленного фруктового льда эта строка не устанавливает ветеринарный документ.")
        return review
    sources.append({"label": "MGAP Уругвая, экспорт молочной продукции, 13.04.2026, Hoja1 строка 106 «Rusia»", "url": _DAIRY_COUNTRY})
    limits.append("Уругвайский MGAP для экспорта молочной продукции в Россию указывает регистрацию предприятия в стране назначения и официальный контроль отгрузки. Сведения конкретного предприятия следует сверить отдельно.")
    if frozen:
        limits.append("Проверьте сноску 4 к приложению 1 и сноску * к решению № 810. Для готовой продукции учитывают состав, упаковку в чистую тару, возможность хранения при комнатной температуре либо доведение до готовности или полную обработку при производстве. Нужны сведения изготовителя.")
        if animal_share == "lt50":
            review["status"] = "SOURCE_BOUNDARY"
            limits.insert(0, "Для ввоза в РФ графа 4 строки 80 исключает продукты с долей животных компонентов менее 50% из указанного требования о ветеринарном сертификате. Условия контроля и применимость сноски 4 оцениваются отдельно.")
            return review
        label = "Ветеринарный сертификат по строке 80 — при применимости меры"
        condition = ("Доля 50% или более не подпадает под исключение графы 4 для меньшей доли. До вывода о сертификате проверьте сноску 4 и решение № 810. "
                     "Для ввоза в РФ строка 80 не предусматривает разрешения по графе 5. Для охваченного товара в сертификате указывают номер и (или) наименование предприятия.")
        locator = "Приложение 1, раздел II, строка 80, физ. с. 27, сноска 4 на с. 43"
    else:
        label = "Ветеринарный сертификат и разрешение на ввоз"
        condition = ("По графам 4–6 для ввоза в РФ проверяют сертификат и разрешение. В обоих указывают номер и (или) название предприятия, выпустившего продукт в оборот. "
                     "В графе 6 для РФ указано, что включение в реестр предприятий третьих стран по этой мере не требуется. "
                     "Сверьте согласованную для страны форму и партию с маркировкой, упаковкой, датой производства, количеством мест и массой нетто. "
                     "Образец ЕАЭС для молока и молочной продукции — форма № 28.")
        locator = ("Приложение 1, раздел II, строка 26 «из 0401», физ. с. 5–6. Сырое молоко вынесено в строку 27." if form == "pasteurized_milk"
                   else "Приложение 1, раздел II, строка 28 «0402», физ. с. 6–7; сноска 1 на с. 43 — эпизоотическое благополучие.")
        sources.append({"label": "Единые ветеринарные требования, глава 27, физ. с. 41–42", "url": "https://eec.eaeunion.org/upload/medialibrary/951/cqsrc6lzkf0smu9703ncu7vlpdfco19r/Ed.vet.treb.-s-izmen.pdf"})
        sources.append({"label": "Форма № 28 к решению № 607, поля 1–3 и удостоверение, с. 1–2", "url": _DAIRY_FORM28})
    routes.append({"rule_id": "vet317-dairy-" + code, "label": label, "condition": condition,
                   "locator": locator, "source_url": _DAIRY_MEASURES})
    review["status"] = "CONDITIONAL_ROUTE"
    return review


_CURTAIN_CODES = {"6303929000": "finished_curtain", "5407613000": "finished_fabric_roll", "5903209000": "finished_fabric_roll"}
_CURTAIN_RULE = "ad766c7e28592c303254"
_DECORATIVE_RULE = "9b60e97c7b444be3bd40"
_CURTAIN_REGULATION = "https://eec.eaeunion.org/upload/medialibrary/e4f/TR-TS-ProduktLegProm.pdf"
_CURTAIN_LIST = "https://docs.eaeunion.org/upload/iblock/3f6/kniqrxmmu0e3ijx9crdghvydphiwyh3v/clcd_12112013_228_doc.pdf"
_CURTAIN_EDITION = "https://docs.eaeunion.org/documents/447/10247/"
_CURTAIN_TRANSITION = "https://docs.eaeunion.org/documents/463/10609/"


def _curtain_row_agrees(code, rule, use, stage):
    if code not in _CURTAIN_CODES or rule["edition_id"] != "textile.zip":
        return True
    if use in {"technical", "child"} or stage == "raw_for_finishing" and use == "adult_home_furnishing":
        return False
    if use == "adult_home_furnishing":
        expected = _CURTAIN_RULE if code == "6303929000" else _DECORATIVE_RULE
        return rule["id"] == expected and stage in {None, "unknown", _CURTAIN_CODES[code]}
    return True


def _curtain_review(code, matches, direction, operation, use, stage):
    if code not in _CURTAIN_CODES:
        return None
    finished = code == "6303929000"
    questions, routes = [], []
    review = {
        "status": "NEEDS_FACTS", "questions": questions, "routes": routes,
        "sources": [
            {"label": "ТР ТС 017/2011, ст. 1, ст. 9 и приложение 1", "url": _CURTAIN_REGULATION},
            {"label": "Перечень № 228, поз. 1, с. 5 и поз. 4, с. 11", "url": _CURTAIN_LIST},
            {"label": "Решение № 75, новая ст. 11, пп. 1–5, 9–11, 15", "url": _CURTAIN_EDITION},
            {"label": "Переходные положения, решение № 44, пп. 1–2", "url": _CURTAIN_TRANSITION},
        ],
        "limitations": [
            "Ранее принятый документ проверяется отдельно по решению № 44, его сроку и области действия. "
            "Сведения о регистрации документа и его связи с конкретной поставкой отсутствуют.",
            "Статья 1 п. 4 исключает, в частности, изделия бывшие в употреблении, индивидуальные заказы населения, "
            "продукцию для детей и подростков и материалы технического назначения.",
        ],
    }
    if direction != "import":
        questions.append("Укажите ввоз на таможенную территорию ЕАЭС. Для вывоза требуется отдельный источник.")
    if not operation or not "2026-04-26" <= operation <= "2026-12-07":
        questions.append("Уточните редакцию на дату операции. Для нового выпуска сверена ст. 11 с 26.04.2026 по 07.12.2026.")
    if use not in {"adult_home_furnishing", "technical", "child"}:
        questions.append("Что указывает изготовитель: готовая бытовая штора, материал для пошива штор или техническое назначение?")
    if stage not in {"finished_curtain", "finished_fabric_roll", "raw_for_finishing"}:
        questions.append("Проверьте стадию изделия: готовая тканая штора, отделанный рулон или суровый материал для дальнейшей заключительной обработки.")
    elif (finished and stage != "finished_curtain") or (not finished and stage == "finished_curtain"):
        questions.append("Выбранная стадия расходится с товарной позицией. Готовая штора и ткань в рулоне классифицируются раздельно.")
    elif stage == "raw_for_finishing":
        questions.append("Строка 1 перечня исключает суровые материалы для дальнейшей заключительной обработки. "
                         "Сверьте фактическую отделку и код: 5407613000 указывает окрашенную ткань, 5903209000 — ткань с покрытием.")
    if questions:
        return review
    if use in {"technical", "child"}:
        review["status"] = "SOURCE_BOUNDARY"
        questions.append("Для технического назначения установите функцию по паспорту изготовителя. Ст. 1 п. 4 исключает "
                         "такие материалы и изделия из них." if use == "technical" else
                         "Продукция для детей и подростков исключена из ТР ТС 017/2011. Требуется отдельная проверка.")
        return review
    wanted = _CURTAIN_RULE if finished else _DECORATIVE_RULE
    if not any(rule["id"] == wanted for rule in matches):
        questions.append("Не удалось подтвердить строку перечня для этой даты и операции.")
        return review
    locator = ("Перечень № 228, поз. 4 «Изделия текстильно-галантерейные», из 6303, физ. с. 11"
               if finished else "Перечень № 228, поз. 1 «Материалы текстильные», строка «декоративные», из 5407 и из 5903, физ. с. 5")
    routes.append({
        "rule_id": wanted, "label": "Декларация соответствия на партию или серию",
        "condition": "Для новой тканой бытовой шторы или тканого декоративного материала ст. 11 пп. 3–4 предусматривают "
                     "2д для партии, 1д для серии. Для партии срок декларации не устанавливается, для серии — не более 5 лет. "
                     "Для партии сопоставьте размер партии, договор и товаросопроводительные документы с заявлением и испытаниями.",
        "locator": locator + ". ТР ТС 017/2011, ст. 11 пп. 3–5 и 10.", "source_url": _CURTAIN_LIST,
    })
    routes.append({
        "rule_id": wanted, "label": "Замена формы по выбору заявителя",
        "condition": "Пункт 11 допускает взамен 1д/2д декларирование по 3д/4д/6д или сертификацию. "
                     "Для партии из альтернативных схем декларации предусмотрена 4д, для серии — 3д или 6д. "
                     "Только для 6д нужна копия сертификата системы менеджмента качества изготовителя, "
                     "охватывающего производство или проектирование и производство заявленной продукции.",
        "locator": "ТР ТС 017/2011 в редакции № 75, ст. 11 пп. 3, 5 подп. 8 и 11, физ. с. 7, 9 и 13.", "source_url": _CURTAIN_EDITION,
    })
    review["status"] = "CONDITIONAL_ROUTE"
    questions.append("Сопоставьте ярлык и паспорт с изделием: волокнистый состав и его доли, вид отделки при наличии, "
                     "символы ухода. Для текстильного полотна отдельно проверьте устойчивость окраски. Сверьте изготовителя и документ с партией.")
    return review


_BEVERAGE_FORMS = {"2009611007": {"ordinary_grape_juice", "specialized_juice"}, "2204219800": {"still_grape_wine"}}
_JUICE_RULE = "https://eec.eaeunion.org/upload/medialibrary/3fb/TR-TS-SokovayaProd.pdf"
_JUICE_LIST = "https://docs.eaeunion.org/documents/254/8561/"
_FOOD_RULE = "https://eec.eaeunion.org/upload/medialibrary/6ad/TR-TS-PishevayaProd.pdf"
_ALCOHOL_DATE = "https://docs.eaeunion.org/documents/461/10761/"
_ALCOHOL_TRANSITION = "https://docs.eaeunion.org/upload/iblock/850/0vy5dw2hppy2x2193xxcxrizcsfmb56t/err_30052024_52_doc.pdf"
_CHILE_WINE = "https://www.sag.gob.cl/ambitos-de-accion/solicitud-para-la-exportacion-de-vinos-y-piscos"


def beverage_excise_check(code: str, operation_date=None):
    """Return evidence for the tax basis for the two reviewed beverage codes."""
    if code not in _BEVERAGE_FORMS:
        return None
    basis = ("В сохранённом комплекте нет официального текста ст. 181 и 193 НК РФ в редакции на 09.12.2026. "
             "Область налога, исключения и ставка для этого кода требуют проверки.")
    if operation_date and str(operation_date) != "2026-12-09":
        basis += " Для указанной даты редакция отдельно не проверялась."
    question = ("Уточните категорию вина, фактическую крепость и объём готового напитка. "
                "Сверьте вид продукции, единицу налоговой базы и ставку на дату ввоза."
                if code == "2204219800" else
                "Уточните, является ли продукт соком, нектаром или иным напитком. "
                "Проверьте способ изготовления, подсластители, назначение и исключения в редакции на дату ввоза.")
    return {"key": "excise", "label": "Акциз РФ", "status": "SOURCE_GAP", "basis": basis, "next_question": question}


def _beverage_document_checks(code, operation, form):
    wine = code == "2204219800"
    license_question = ("Уточните вид операции и роль организации: ввоз для продажи, закупка, хранение или поставка. "
                        "Сверьте область и срок лицензии либо основание исключения."
                        if wine else "Подтвердите отсутствие брожения и добавленного спирта, назначение и категорию продукта. "
                        "При отличии от заявленного сока заново проверьте область лицензирования.")
    marking_question = ("Уточните тип продукции, объём потребительской тары, дату и режим ввоза. "
                        "Проверьте правила федеральных специальных марок и исключения для этой операции."
                        if wine else "Уточните вид сока, тару, объём, дату выпуска и ввода в оборот. "
                        "Проверьте товарный перечень и этап введения маркировки средствами идентификации.")
    if form == "specialized_juice" and not wine:
        marking_question += " Проверьте назначение специализированного продукта и применимые исключения."
    return [
        beverage_excise_check(code, operation),
        {"key": "license", "label": "Лицензирование в России", "status": "SOURCE_GAP",
         "basis": "Ссылка на 171-ФЗ в справочнике документов не содержит текста применимой российской редакции.",
         "next_question": license_question},
        {"key": "marking", "label": "Федеральные специальные марки" if wine else "Маркировка средствами идентификации",
         "status": "SOURCE_GAP",
         "basis": ("Порядок маркировки вин и исключения на дату ввоза в локальном комплекте не подтверждены."
                   if wine else "Карточка ПП РФ № 515 описывает общую систему. Отраслевой перечень соков, сроки и исключения на дату ввоза не подтверждены."),
         "next_question": marking_question},
    ]


def _beverage_review(code, direction, operation, form, route, country):
    forms = _BEVERAGE_FORMS.get(code)
    if forms is None:
        return None
    wine = code == "2204219800"
    questions, routes = [], []
    sources = ([{"label": "ТР ТС 021/2011, ст. 4, 21–23", "url": _FOOD_RULE},
                {"label": "Решение Совета ЕЭК № 62 от 20.05.2026", "url": _ALCOHOL_DATE},
                {"label": "Решение Совета ЕЭК № 52, п. 3, с. 2", "url": _ALCOHOL_TRANSITION},
                {"label": "SAG Чили, документы для экспорта вина", "url": _CHILE_WINE}] if wine else
               [{"label": "ТР ТС 023/2011, ст. 1–2, 4 и 8", "url": _JUICE_RULE},
                {"label": "Решение Коллегии ЕЭК № 76 от 26.05.2014, приложение, с. 2", "url": _JUICE_LIST}])
    limits = ["Сверьте наименование, маркировку, объём, производителя, доказательства состава и идентичность партии "
              "по документам. Регистрационная запись и документы конкретной поставки не проверялись."]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits, "sources": sources}
    checks = _beverage_document_checks(code, operation, form)
    review["document_checks"] = checks
    if direction != "import" or route != "commercial_chile_to_ru":
        questions.append("Уточните направление и назначение. Рассмотрен коммерческий ввоз из Чили в Россию для выпуска в обращение.")
    origin = " ".join(re.findall(r"[^\W_]+", (country or "").casefold()))
    if origin not in {"чили", "республика чили", "chile", "cl", "chl", "152", "чили cl", "chile cl"}:
        questions.append("Подтвердите чилийское происхождение. Для другой страны условия и документы экспортёра проверяются отдельно.")
    if operation != "2026-12-09":
        questions.append("Доступный срез источников датирован 09.12.2026. Уточните редакцию на дату вашей операции.")
    if form not in forms:
        questions.append("Уточните способ изготовления, состав и назначение. Для вина нужны данные о брожении, крепости, цвете, "
                         "давлении, таре и категории. Для сока — подтверждение прямого отжима или восстановления, отсутствия "
                         "брожения и добавок спирта, обычного или специального назначения.")
    if questions:
        dated_gap = bool(operation and operation != "2026-12-09")
        checks.append({"key": "eaeu_route", "label": "Условия подтверждения соответствия ЕАЭС",
                       "status": "SOURCE_GAP" if dated_gap else "NEEDS_FACTS",
                       "basis": ("Редакция для выбранной даты не проверена." if dated_gap else
                                 "Для сопоставления с официальным перечнем нужны факты об операции и самом напитке."),
                       "next_question": " ".join(questions)})
        return review
    if wine:
        limits.extend([
            "На 09.12.2026 ТР ЕАЭС 047/2018 ещё не вступил в силу. Решение № 62 действует с 10.07.2026 и "
            "перенесло вступление регламента на 01.01.2027. До этой даты решение № 52 отсылает к законодательству "
            "государств-членов или актам ЕЭК по п. 3 ст. 53 Договора о ЕАЭС.",
            "Остаётся отдельная проверка российских условий оборота алкоголя, лицензии импортёра, федеральных специальных "
            "марок и возможных исключений. По этому комплекту их применимость к конкретной отгрузке не установлена.",
        ])
        routes.append({"rule_id": "food021-ordinary-wine", "label": "Декларация на обычную пищевую продукцию",
                       "condition": "Определение пищевой продукции охватывает алкогольные напитки. При выпуске обычного "
                                    "промышленного вина для продажи проверьте декларацию и доказательства по общему пищевому "
                                    "регламенту. Сопоставьте сведения изготовителя, фактическую крепость и состав с партией.",
                       "locator": "ТР ТС 021/2011, ст. 4, физ. с. 9; ст. 21–23, с. 32–34", "source_url": _FOOD_RULE})
        questions.append("Для розничной бутылки SAG Чили указывает регистрацию экспортёра и продукта, а также протокол анализа "
                         "лаборатории SAG или аккредитованной лаборатории. Проверьте документ по стране назначения. Форма VI-1 "
                         "отнесена к поставкам в ЕС. Доказательства происхождения для специальных обозначений нужны при их использовании.")
    elif form == "specialized_juice":
        routes.append({"rule_id": "juice023-specialized", "label": "Проверка сведений о государственной регистрации",
                       "condition": "Для специализированного сока и сока нового вида перечень предусматривает сведения "
                                    "соответствующего единого реестра. При их наличии предъявлять декларацию по этой строке не требуется. "
                                    "Уточните категорию, маркировку и область свидетельства. Детская упаковка до 0,35 л имеет отдельную тарифную ветвь.",
                       "locator": "Перечень № 76, первая строка, примечание, физ. с. 2; ТР ТС 023/2011, ст. 8 ч. 9–11, с. 29",
                       "source_url": _JUICE_LIST})
    else:
        routes.append({"rule_id": "juice023-ordinary", "label": "Декларация соответствия на обычный виноградный сок",
                       "condition": "Сок по ст. 2 является несброженным продуктом. Для обычного сока прямого отжима "
                                    "проверьте доказательства, заявителя и декларацию с идентификацией партии. "
                                    "Ст. 8 ч. 6 допускает схемы 1Д, 2Д, 3Д и 4Д. Для партии срок декларации соответствует сроку годности, для серии — до пяти лет.",
                       "locator": "Перечень № 76, первая строка «из 2009», физ. с. 2; ТР ТС 023/2011, ст. 8 ч. 2–8, с. 28–29",
                       "source_url": _JUICE_LIST})
    source_rule = routes[0]
    checks.append({"key": "eaeu_route", "label": source_rule["label"], "status": "SOURCE_CONFIRMED",
                   "basis": source_rule["locator"], "source_url": source_rule["source_url"],
                   "next_question": "Проверьте совпадение изготовителя, категории и продукции с областью документа."})
    checks.append({"key": "consignment", "label": "Документы конкретной партии", "status": "NEEDS_FACTS",
                   "basis": "Товарный пример и сохранённый текст нормы не подтверждают документацию поставки.",
                   "next_question": ("Сопоставьте категорию, сведения о регистрации и маркировку специализированного сока."
                                     if form == "specialized_juice" else
                                     "Сопоставьте идентификацию и срок действия документа с документами партии.")})
    review["status"] = "CONDITIONAL_ROUTE"
    return review


_TOOTHBRUSH_REGULATION = "https://docs.eaeunion.org/upload/iblock/9ab/p22voidwny9icgqbd3z3ealmrpl2bnd0/cuc_30092011_797_att.pdf"
_TOOTHBRUSH_LIST = "https://docs.eaeunion.org/upload/iblock/cd9/201c78c92y9srtcb85n9159dx800pma6/clcd_06032013_28_att.pdf"
_TOOTHBRUSH_LIST_AMENDMENT = "https://docs.eaeunion.org/documents/335/4893/"


def _child_registration_scheme(supply):
    if supply == "series":
        return ("Для серийного выпуска схема 3д предусматривает испытания в аккредитованной лаборатории "
                  "и производственный контроль изготовителя. Проверьте полномочия изготовителя или его представителя. "
                  "Срок декларации по 3д — не более 5 лет.")
    elif supply == "batch":
        return ("Для партии или единичного изделия схема 4д предусматривает испытания в аккредитованной лаборатории. "
                  "Проверьте полномочия изготовителя, продавца или лица, выполняющего функции иностранного изготовителя. "
                  "Срок декларации партии устанавливает заявитель с учётом срока годности (хранения), но не более 1 года.")
    else:
        return "Уточните, выпускается ли изделие серийно или проверяется конкретная партия либо единичное изделие."


_CHILD_RUBBER_AMENDMENT = "https://docs.eaeunion.org/upload/iblock/890/kuyd86f0jkcpqu45c9277fmhoeiiu7qt/clcd_02092015_109_doc.pdf#page=5"
_CHILD_CODE_AMENDMENT = "https://docs.eaeunion.org/upload/iblock/7ac/8p4jiqon0np7a732ticbkor6jdwj5epy/clcd_18052017_54_doc.pdf#page=13"


def _child_care_review(code, direction, operation, use, material, supply, age_months):
    if code not in {"4014900000", "3926909707"}:
        return None
    optical = code == "3926909707"
    limits = ["Проверен локальный срез на 09.12.2026. Архивная позиция 1 перечня № 28, с. 1, содержит «из» "
              "и требует совпадения кода и описания."]
    if optical:
        limits.append("В действующем тарифном справочнике 3926909707 — цилиндры для производства очковых линз.")
    else:
        limits.append("В принятой группе 40 код 4014900000 означает прочие гигиенические или фармацевтические изделия "
                      "из вулканизованной резины, кроме твёрдой. В строке 1 первоначально напечатан 4014900001. Решение № 109 с 02.10.2015 заменило его на «из 4014 90 000 0».")
    checks = [{"key": "import_list", "label": "Строка 1 перечня при ввозе", "status": "NEEDS_FACTS",
               "basis": "С 02.10.2015 в строке для детских сосок действует замена на «из 4014 90 000 0» "
                        "по № 109, приложение 1 п. 4а. Требуется совпадение изделия с описанием строки.",
               "source_url": _CHILD_RUBBER_AMENDMENT,
               "next_question": "Сопоставьте дату и направление ввоза, маркировку, назначение и материал изделия."}]
    questions, routes = [], []
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits,
              "document_checks": checks, "sources": [
                  {"label": "ТР ТС 007/2011, ст. 1, ст. 4 п. 2, ст. 9 п. 5, ст. 12 п. 2", "url": _TOOTHBRUSH_REGULATION},
                  {"label": "Архивная позиция 1 перечня № 28, физ. с. 1", "url": _TOOTHBRUSH_LIST},
                  {"label": "Решение Коллегии ЕЭК № 109, приложение 1 п. 4а, физ. с. 5, действует с 02.10.2015", "url": _CHILD_RUBBER_AMENDMENT},
                  {"label": "Решение Коллегии ЕЭК № 54, приложение п. 6, физ. с. 13 (с. 12 приложения)", "url": _CHILD_CODE_AMENDMENT},
                  {"label": "Решение Коллегии ЕЭК № 149, п. 4 подп. в, действует с 22.12.2016", "url": "https://docs.eaeunion.org/documents/305/2605/"},
              ]}
    if optical:
        confirmed = operation is not None and operation >= "2017-06-17"
        checks[0] = {
            "key": "import_list", "status": "SOURCE_CONFIRMED" if confirmed else "NEEDS_FACTS",
            "label": "Замена кода пластмассовых изделий в строках 1, 3 и 7",
            "basis": "В приложении к решению № 54, п. 6, с 17.06.2017 в этих строках «из 3926 90 970 7» "
                     "заменено на «из 3926 90 970 9». Здесь подтверждена эта датированная замена.",
            "next_question": "Сопоставьте дату, материал и назначение изделия с описанием актуальной товарной строки.",
            "source_url": _CHILD_CODE_AMENDMENT,
        }
        questions.append("По маркировке и конструкции уточните товар и выберите соответствующую позицию. "
                         "Совпадение цифр с архивной строкой для сосок не устанавливает детское назначение оптической заготовки.")
        return review
    if direction != "import" or operation != "2026-12-09":
        questions.append("Подтвердите ввоз новой продукции в ЕАЭС и редакцию на дату операции. Проверен срез 09.12.2026.")
    if use not in {"feeding_teat", "soother"}:
        questions.append("Изготовитель указал новую молочную соску для кормления или детскую соску-пустышку? "
                         "Уточните назначение. Медицинские изделия, индивидуальные заказы и бывшие в эксплуатации "
                         "не подпадают под рассмотренный предметный маршрут.")
    if material not in {"vulcanized_rubber", "rubber_latex"}:
        questions.append("Подтвердите вулканизованную резину, кроме твёрдой, в том числе латексную резину. "
                         "Силиконовая соска названа в ТР, но силикон сам по себе не подтверждает эту резиновую товарную позицию.")
    if not isinstance(age_months, int) or isinstance(age_months, bool) or not 0 <= age_months < 216:
        questions.append("Какой возраст пользователя указал изготовитель? Подтвердите детское назначение. "
                         "Отдельного предела до трёх лет для сосок строка и ст. 12 п. 2 не устанавливают.")
    if questions:
        if operation and operation != "2026-12-09":
            checks[0]["status"] = "SOURCE_GAP"
            checks[0]["next_question"] = "Сопоставьте редакцию полного перечня и описание продукции на выбранную дату."
        return review
    checks[0]["status"] = "SOURCE_CONFIRMED"
    checks[0]["next_question"] = "Сопоставьте сведения о регистрации и декларации с этой продукцией и поставкой."
    questions.append("Проверьте маркировку на закрытой упаковке: гарантийный срок службы и инструкцию по использованию, "
                     "хранению и гигиеническому уходу. Сверьте материал и протоколы химической и механической безопасности.")
    if use == "soother":
        questions.append("Проверьте наличие шайбы (щитка) и прочность соединения кольца с баллончиком пустышки: не менее 40 Н.")
    else:
        questions.append("Проверьте гладкость и отсутствие швов на обеих поверхностях молочной соски. После пятикратного кипячения поверхности не должны слипаться.")
    routes.append({"rule_id": "child-rubber-teat-product", "label": "По виду изделия: государственная регистрация, затем декларация",
                   "condition": _child_registration_scheme(supply), "locator": "ТР ТС 007/2011, ст. 12 п. 2, физ. с. 17–19",
                   "source_url": _TOOTHBRUSH_REGULATION})
    checks.extend([
        {"key": "product_regulation", "label": "Требование к изделию по назначению и материалу", "status": "SOURCE_CONFIRMED",
         "basis": "Молочные соски и пустышки из латекса, резины или силикона прямо названы в ст. 12 п. 2 ТР ТС 007/2011.",
         "next_question": "Сопоставьте маркировку, свидетельство, декларацию и протоколы с вашей продукцией.",
         "source_url": _TOOTHBRUSH_REGULATION},
        {"key": "consignment", "label": "Подтверждение документов на партию", "status": "NEEDS_FACTS",
         "basis": "Фактическое свидетельство и декларация на эту поставку не проверялись.",
         "next_question": "Установите изготовителя, заявителя, область, дату и срок документов."},
    ])
    review["status"] = "CONDITIONAL_ROUTE"
    return review


_HYGIENE_CODES = {
    "3922100000": ("child_bath", "polypropylene"),
    "3924900009": ("child_potty", "polypropylene"),
    "7324290000": ("child_bath", "pressed_steel"),
}
_HYGIENE_FORM = {"child_bath", "child_potty"}


def _child_hygiene_review(code, matches, direction, operation, use, material, supply, age_months):
    if code not in _HYGIENE_CODES:
        return None
    expected_use, expected_material = _HYGIENE_CODES[code]
    steel = expected_material == "pressed_steel"
    checked_date, display_date = ("2026-12-10", "10.12.2026") if steel else ("2026-12-09", "09.12.2026")
    questions, routes = [], []
    checks = [{"key": "import_list", "label": "Товар и код в строке 2 перечня № 28", "status": "NEEDS_FACTS",
               "basis": ("В металлической строке «из 7324» охватывает перечисленные изделия для ухода за детьми, "
                         "включая ванну и тазик. Для готовой ванны из штампованной стали сопоставьте материал "
                         "и конструкцию с ветвью 7324 «ванны», 7324 29 «прочие»." if steel else
                         "В строке для пластмасс перечислены детская ванночка, туалетный горшок и другие изделия "
                         "для выполнения туалета. Перед кодами стоит «из»."),
               "next_question": "Сопоставьте описание изготовителя, материал и конструкцию с выбранным кодом.",
               "source_url": _TOOTHBRUSH_LIST + ("#page=2" if steel else "#page=1")}]
    if steel:
        edition_limit = ("Срез сохранённых источников на 10.12.2026. ТР ТС 007/2011 действует с 01.07.2012. "
                         "Условия строки 2 для металла приведены на физ. с. 2 исходного перечня № 28. "
                         "Поправки № 109 и № 149 к строке 2 не заменяли эту металлическую строку.")
        material_sources = [
            {"label": "ТН ВЭД ЕАЭС, группа 73, ванны позиции 7324, физ. с. 36",
             "url": "https://eec.eaeunion.org/comission/department/catr/ett/ru.2022/ru.73_2022_08.03.2026.pdf#page=36"},
            {"label": "ТР ТС 007/2011, ст. 4 п. 5, требования к металлу, физ. с. 7",
             "url": _TOOTHBRUSH_REGULATION + "#page=7"},
        ]
    else:
        edition_limit = ("Срез сохранённых источников на 09.12.2026. ТР ТС 007/2011 действует с 01.07.2012. "
                         "В п. 2 перечня решение № 109 изменило коды пластмасс с 02.10.2015, а № 149 с 22.12.2016 "
                         "вновь указало «из 3924 90 000 1» и «из 3924 90 000 9» и исключило слово «стульчик». "
                         "Код «из 3922 10 000 0» приведён в исходной строке.")
        material_sources = [
            {"label": "№ 109, приложение 1 п. 4б, физ. с. 5–6", "url": _CHILD_RUBBER_AMENDMENT},
            {"label": "№ 149, приложение п. 4г, физ. с. 4", "url": "https://docs.eaeunion.org/upload/iblock/fc2/pp3xsfb898sz8v3ntpot2liyg2kzbw4x/clcd_22112016_149_doc.pdf#page=4"},
            {"label": "ТР ТС 007/2011, ст. 4 п. 6, физ. с. 7", "url": _TOOTHBRUSH_REGULATION + "#page=7"},
        ]
    review = {
        "status": "NEEDS_FACTS", "questions": questions, "routes": routes, "document_checks": checks,
        "limitations": [edition_limit,
                        "Для конкретного сертификата отдельно проверяются заявитель, орган, область и срок действия. "
                        "Числовые требования к изделию проверяются по протоколам."],
        "sources": [
            {"label": "Исходный перечень № 28, строка 2, физ. с. 1–2", "url": _TOOTHBRUSH_LIST + "#page=1"},
            *material_sources,
            {"label": "ТР ТС 007/2011, ст. 12 пп. 4–7, физ. с. 20–22", "url": _TOOTHBRUSH_REGULATION + "#page=20"},
            {"label": "№ 51, приложение п. 6в, в силе с 25.09.2018", "url": "https://docs.eaeunion.org/documents/317/3175/"},
        ],
    }
    if direction != "import":
        questions.append("Уточните коммерческий ввоз нового изделия в ЕАЭС.")
    if operation != checked_date:
        questions.append(f"Для предметного маршрута сверьте дату ввоза с проверенной редакцией на {display_date}.")
        if operation:
            checks[0]["status"] = "SOURCE_GAP"
    if use != expected_use:
        questions.append(("Подтвердите по маркировке изготовителя, что это новая готовая детская ванна для купания. "
                          "Универсальный хозяйственный таз или умывальник требуют отдельной классификации. "
                          if steel else "Какое назначение указал изготовитель? Сверьте ванну для купания с позицией ванн, "
                          "а отдельно стоящий переносной детский горшок — с позицией бытовых предметов. ")
                         + "Проверьте отдельно медицинское назначение, индивидуальный заказ и бывшее употребление.")
    if material != expected_material:
        questions.append("Указывает ли спецификация штампованный стальной лист? Сведения о покрытии сами по себе "
                         "не устанавливают материал основы. Чугунная ванна выделена в 7324 21 000 0, "
                         "для алюминиевого изделия проверьте группу 76." if steel else
                         "Подтвердите полипропилен. Для металлического изделия и изделий из иных материалов "
                         "нужна соответствующая товарная позиция и отдельная проверка требований.")
    if type(age_months) is int and 168 <= age_months < 216:
        questions.append("Изготовитель указывает также пользователей младше 14 лет? Статья 2 ТР относит "
                         "14–17-летних к подросткам. В строке 2 перечня указаны изделия «для ухода за детьми». "
                         "При маркировке только для подростков отдельно проверьте основание по регламенту.")
    elif type(age_months) is not int or not 0 <= age_months < 168:
        questions.append("Какой возраст указал изготовитель? Подтвердите назначение для детей до 14 лет "
                         "по маркировке или инструкции (ст. 2 ТР и строка 2 перечня).")
    if questions:
        return review
    edition = "child28.pdf" if steel else "child-list-149.zip"
    row = next((r for r in matches if r.get("child_list_position") == 2 and r["edition_id"] == edition), None)
    if row is None:
        checks[0]["status"] = "SOURCE_GAP"
        questions.append("Проверьте источник строки 2 перечня для выбранных кода, материала и даты.")
        return review
    checks[0]["status"] = "SOURCE_CONFIRMED"
    questions.append("Сопоставьте фактическое обозначение материала и инструкцию по эксплуатации и уходу с маркировкой (ст. 9 п. 7, физ. с. 16).")
    scheme = ("В сертификате для серии проверьте модель, изготовителя и указанную схему."
              if supply == "series" else "Для партии сверяются количество, состав и документы именно этой партии."
              if supply == "batch" else "Уточните, проверяется ли конкретная партия или серийный выпуск.")
    routes.append({"rule_id": row["id"], "label": "Сертификат соответствия ТР ТС 007/2011",
                   "condition": scheme + " Статья 12 п. 4 перечисляет схемы 1с, 2с, 3с и 4с с участием аккредитованных "
                                "органа и лаборатории. Для продавца или изготовителя/уполномоченного лица срок ограничен "
                                "тремя годами, для изготовителя/уполномоченного лица с сертифицированной СМК — пятью годами.",
                   "locator": row["locator"] + "; ТР ТС 007/2011, ст. 12 п. 4, физ. с. 20",
                   "source_url": _TOOTHBRUSH_REGULATION + "#page=20"})
    if steel:
        questions.append("Проверьте протокол по ст. 4 п. 5. Пределы выделения веществ из изделия в мг/дм³: "
                         "железо — 0,3, алюминий — 0,5, свинец — 0,03. Сверьте стойкость к коррозии "
                         "и прочность крепления ручек, декоративных элементов, арматуры и покрытий при их наличии.")
    else:
        questions.append("Проверьте протокол по ст. 4 п. 6: внешний вид, окраску, отсутствие деформации и трещин при "
                         "воздействии воды 65–75 °C и отсутствие стирания красителя. Для ручек проверьте статическую нагрузку не менее двукратной вмещаемой массы.")
        if use == "child_bath":
            questions.append("Для ванночки проверьте деформацию по ширине: не более 1,5 % при заполнении водой на три четверти высоты.")
    checks.append({"key": "consignment", "status": "NEEDS_FACTS", "label": "Сертификат и протоколы этой продукции",
                   "basis": "Статья 12 пп. 5–7 предусматривает идентификацию продукции и испытания. "
                            "Сведения о сертификате и протоколах поставки пока не проверены.",
                   "next_question": "Сверьте маркировку, модель, изготовителя, заявителя и область сертификата; для продавца — "
                                    "происхождение товара, договор и товарно-транспортные документы.",
                   "source_url": _TOOTHBRUSH_REGULATION + "#page=21"})
    review["status"] = "CONDITIONAL_ROUTE"
    return review


def _toothbrush_review(code, direction, operation, use, supply, age):
    if code != "9603210000":
        return None
    questions, routes, limits = [], [], [
        "Срез сохранённых актов на 09.12.2026. Оригинал ТР ТС 007/2011 действует с 01.07.2012. "
        "Для щёток возрастной предел в ст. 12 снят решением № 51 с 25.09.2018, в перечне № 28 — решением № 235 с 26.01.2020.",
        "Уточнённые требования приложения 7 действуют по решению № 147 с 26.03.2023. "
        "Актуальность записи, срок конкретного документа и его связь с поставкой проверяются отдельно.",
    ]
    sources = [
        {"label": "ТР ТС 007/2011, ст. 1, 2, 4 и 12, с. 3–4, 8, 17–19", "url": _TOOTHBRUSH_REGULATION},
        {"label": "Решение Совета ЕЭК № 51, приложение, пп. 5 и 6", "url": "https://docs.eaeunion.org/documents/317/3175/"},
        {"label": "Решение Коллегии ЕЭК № 195, п. 1 подп. а–б", "url": "https://docs.eaeunion.org/documents/399/7129/"},
        {"label": "Решение Совета ЕЭК № 147, приложение, п. 9", "url": "https://docs.eaeunion.org/documents/401/6944/"},
        {"label": "Решение Коллегии ЕЭК № 235, приложение, п. 2 подп. д", "url": _TOOTHBRUSH_LIST_AMENDMENT},
    ]
    review = {"status": "NEEDS_FACTS", "questions": questions, "routes": routes, "limitations": limits, "sources": sources}
    if direction != "import" or operation != "2026-12-09":
        questions.append("Подтвердите ввоз на территорию ЕАЭС и редакцию документов на дату операции. Проверена дата 09.12.2026.")
    if use != "child_manual":
        questions.append("По маркировке изготовителя уточните, новая ли это обычная ручная зубная щётка для детей "
                         "или подростков. Код включает и щётки для протезов. Для взрослого, медицинского изделия, "
                         "индивидуального заказа либо другого применения требуется отдельная проверка.")
    if not isinstance(age, int) or isinstance(age, bool) or not 0 <= age < 18:
        questions.append("Какой детский возраст указал изготовитель? ТР охватывает детей до 14 лет и подростков от 14 до 18 лет.")
    if questions:
        return review
    limits.append("Для продукции, затронутой решением № 147, проверьте дату старого документа: по № 195 "
                  "документы об оценке, выданные или принятые до 26.03.2023, действуют до истечения их срока. "
                  "Для прежнего свидетельства о госрегистрации действует также предел 25.03.2028 включительно.")
    if age == 12:
        questions.append("Для ровно 12 лет формулировки ст. 4 п. 7 «до 12 лет» и «старше 12 лет» "
                         "не дают однозначной категории жёсткости. Уточните применяемое основание.")
    else:
        stiffness = "мягкая" if age < 12 else "средней жёсткости"
        questions.append(f"Проверьте жёсткость по возрасту: {stiffness} щётка. Для синтетической щетины степень "
                         "жёсткости должна быть в маркировке (ст. 9 п. 13 в редакции № 51).")
    scheme = _child_registration_scheme(supply)
    routes.append({"rule_id": "child-manual-toothbrush", "label": "Государственная регистрация, затем декларация о соответствии",
                   "condition": "Сверьте свидетельство и протоколы испытаний, в том числе для государственной регистрации. " + scheme,
                   "locator": "Перечень № 28, раздел V, позиция 7 «из 9603 21 000 0», с. 4",
                   "source_url": _TOOTHBRUSH_LIST, "amendment_url": _TOOTHBRUSH_LIST_AMENDMENT,
                   "amendment_locator": "Решение № 235, п. 2 подп. д, назначение для детей и подростков",
                   "regulation_url": _TOOTHBRUSH_REGULATION, "regulation_locator": "ТР ТС 007/2011, ст. 12 п. 2, с. 17–19"})
    review["status"] = "CONDITIONAL_ROUTE"
    return review


def evaluate_local_rules(code: str, description: str = "", *, direction: str | None = None, operation_date=None,
                         document_count: int = 0, apparel_audience=None, apparel_kind=None, apparel_layer=None,
                         apparel_age_months=None, tableware_use=None, tableware_age=None,
                         electrical_kind=None, electrical_scope=None, electrical_supply=None, electrical_radio=None, electrical_crypto=None,
                         furniture_use=None, furniture_state=None, vehicle_kind=None, vehicle_context=None,
                         seat_configuration="unknown", headrest_category="unknown", invoice_clarification=None,
                         fruit_form=None, fruit_consignment=None, fruit_origin=None, country=None,
                         dairy_form=None, dairy_consignment=None, dairy_route=None, dairy_animal_share=None,
                         textile_use=None, textile_stage=None, beverage_form=None, beverage_route=None,
                         toothbrush_use=None, toothbrush_supply=None, toothbrush_age_years=None,
                         care_use=None, care_material=None, care_supply=None, child_care_age_months=None):
    data = _corpus()
    operation = _iso_date(operation_date)
    matches = []
    words = _words(description)
    seat_questions = _seat_questions(description, direction, operation, vehicle_kind, vehicle_context,
                                     seat_configuration, invoice_clarification) if code == "9401200009" else []
    headrest = code == "9401990009" and vehicle_kind == "vehicle_headrest"
    if headrest:
        seat_questions = _headrest_questions(description, direction, operation, vehicle_context,
                                              headrest_category, seat_configuration, invoice_clarification)
    if len(code) == 10 and code.isascii() and code.isdigit():
        for rule in data["rules"]:
            if not _in_scope(code, rule["included"]) or _in_scope(code, rule["excluded"]):
                continue
            child_position = rule.get("child_list_position")
            if child_position == 2 and care_use in {"adult", "medical", "used", "custom", "household_basin"}:
                continue
            if child_position and code in _HYGIENE_CODES:
                if care_use in {"adult", "medical", "used", "custom"}:
                    continue
                expected_use, expected_material = _HYGIENE_CODES[code]
                material_conflicts = (care_material not in {None, "unknown", expected_material}
                                      and not (expected_material == "pressed_steel" and care_material == "metal"))
                if care_use in _HYGIENE_FORM and (
                    child_position != 2 or care_use != expected_use or material_conflicts
                    or (type(child_care_age_months) is int and child_care_age_months >= 168)
                ):
                    continue
            if code == "4014900000" and child_position in {1, 2, 7}:
                if care_use in {"adult", "medical", "used", "custom"}:
                    continue
                if care_use in {"feeding_teat", "soother"} and (child_position != 1 or care_material in {"silicone", "other"}):
                    continue
                if child_position == 1 and type(child_care_age_months) is int and child_care_age_months >= 216:
                    continue
            if code == "9603210000" and child_position == 7:
                if toothbrush_use in {"adult", "denture", "medical", "used", "custom", "electric"}:
                    continue
                age_limit = rule["child_max_age_years_exclusive"]
                if isinstance(toothbrush_age_years, int) and toothbrush_age_years >= age_limit:
                    continue
            if not _curtain_row_agrees(code, rule, textile_use, textile_stage):
                continue
            if code == "2105001000" and dairy_form == "fruit_ice" and rule["family"] == "vet" and rule["code_expression"] == "из 2105 00":
                continue
            if rule.get("vehicle_kind") == "vehicle_seat" and seat_questions:
                continue
            if rule.get("vehicle_kind") == "vehicle_headrest" and (not headrest or seat_questions):
                continue
            if rule.get("vehicle_kind") and vehicle_kind not in {None, "unknown", rule["vehicle_kind"]}:
                continue
            if not _wardrobe_source_agrees(code, rule, furniture_use, furniture_state):
                continue
            if not _electrical_row_agrees(code, rule, electrical_kind, electrical_scope, electrical_supply, electrical_radio, electrical_crypto):
                continue
            if not _in_import_row_name(code, rule) or not _in_tableware_facts(code, rule, tableware_use, tableware_age):
                continue
            if rule.get("tableware_position") and not tableware_code_agrees(code, tableware_use):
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
                **({**{key: rule[key] for key in ("original_edition_id", "original_source_page", "original_code_expression")},
                    "original_source_url": data["editions"][rule["original_edition_id"]]["source_url"],
                    "original_source_sha256": data["editions"][rule["original_edition_id"]]["sha256"]}
                   if "original_edition_id" in rule else {}),
                **{k: rule[k] for k in ("child_list_position", "tableware_position", "tableware_age", "source_page", "electrical_kind", "crypto_position", "vehicle_kind") if k in rule},
                **({"tableware_reviewed_on": "2026-12-01"} if rule.get("tableware_position") else {}),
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
        "curtain_review": _curtain_review(code, matches, direction, operation, textile_use, textile_stage),
        "child_hygiene_review": _child_hygiene_review(code, matches, direction, operation, care_use, care_material, care_supply, child_care_age_months),
        "child_care_review": _child_care_review(code, direction, operation, care_use, care_material, care_supply, child_care_age_months),
        "toothbrush_review": _toothbrush_review(code, direction, operation, toothbrush_use, toothbrush_supply, toothbrush_age_years),
        "beverage_review": _beverage_review(code, direction, operation, beverage_form, beverage_route, country),
        "dairy_review": _dairy_review(code, direction, operation, dairy_form, dairy_consignment, dairy_route, dairy_animal_share, country),
        "fruit_review": _fruit_review(code, direction, operation, fruit_form, fruit_consignment, fruit_origin, country),
        "vehicle_review": _vehicle_review(code, matches, direction, operation, vehicle_kind, vehicle_context, seat_questions),
        "furniture_review": _wardrobe_review(code, matches, direction, operation, furniture_use, furniture_state),
        "electrical_review": _electrical_review(code, matches, direction, operation, electrical_kind, electrical_scope,
                                                electrical_supply, electrical_radio, electrical_crypto),
        "operation_direction": direction or "unknown", "operation_date": operation,
    }
