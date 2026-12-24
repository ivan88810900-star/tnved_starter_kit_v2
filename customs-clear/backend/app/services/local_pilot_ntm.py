"""Read-only evidence available to the local normative-block endpoint."""
import hashlib
import json
import os
from datetime import date
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from .local_ntm_rules import (
    ENAMEL_CODES, STAINLESS_CODES, STAINLESS_USES, TABLEWARE_FACTS,
    evaluate_local_rules, metal_tableware_position, tableware_code_agrees,
)
from .normative_requirements_block import build_normative_requirements_block
from .normative_store import lookup_tr_ts_acts_by_codes
from .tr_ts_catalog import get_tr_ts_requirements


# Only the checksum of the permitted local excerpt is part of the product.
_SGR_EXCERPT_SHA256 = "7b2072665d3200f5987571221ba6033ef907c313ae9d19d9c552f73010a0afa1"


def _product_documents(permits: list[dict] | None) -> dict:
    declared = [p for p in permits or [] if p.get("type", "").strip() and p.get("number", "").strip()]
    result = {
        "submitted_count": len(declared),
        "status": "SUBMITTED_UNVERIFIED" if declared else "NOT_PROVIDED",
        "registry_checked": False,
        "registry_matches": 0,
        "shipment_verified": False,
    }
    numbers = {
        p["number"].strip().upper() for p in declared
        if p["type"].strip().upper() in {"СГР", "SGR", "СВИДЕТЕЛЬСТВО О ГОСУДАРСТВЕННОЙ РЕГИСТРАЦИИ"}
    }
    if not numbers:
        return result
    path = os.getenv("TARIFF_PILOT_SGR_EVIDENCE")
    if not path:
        result["comparison"] = "EXCERPT_NOT_CONFIGURED"
        return result
    try:
        source = Path(path)
        if not source.is_file():
            raise ValueError("missing excerpt")
        with source.open("rb") as handle:
            raw = handle.read(16_385)
        if len(raw) > 16_384 or hashlib.sha256(raw).hexdigest() != _SGR_EXCERPT_SHA256:
            raise ValueError("unexpected excerpt")
        record = json.loads(raw)
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Требуется проверить локальный фрагмент реестра СГР.") from error
    result.update(
        registry_checked=True, comparison="NO_NUMBER_IN_LOCAL_EXCERPT",
        registry_scope="LOCAL_ONE_RECORD", snapshot_date=record["snapshot_date"],
    )
    if record["number"].upper() in numbers:
        result.update(
            registry_matches=1, comparison="NUMBER_MATCH_ONLY",
            registry_status=record["registry_status"], issued_on=record["issued_on"],
            registered_product=record["product"],
        )
    return result


def _cosmetics_review(description: str, country: str | None, permits: list[dict] | None) -> dict:
    decision = "https://docs.eaeunion.org/documents/435/9762/"
    questions = [
        "Каковы назначение и способ применения по этикетке? Есть ли исключение из статьи 1 пункта 3?",
        "Это готовая косметика, косметика на носителе или косметика, нанесённая на изделие? Для последней категории действуют особые условия статьи 1 пункта 2.",
        "Для какого возраста предназначен товар? Проверьте состав, назначение и все категории приложения 12.",
        "Когда продукцию выпускают в обращение и какая редакция действует на эту дату?",
    ]
    if not description.strip():
        questions.insert(0, "Как обозначены на этикетке изделие, изготовитель и артикул?")
    if not (country or "").strip():
        questions.append("Какова страна происхождения товара?")
    documents = _product_documents(permits)
    if documents["submitted_count"]:
        questions.append("Совпадают ли запись реестра, изготовитель, продукция, область и срок представленного документа?")
    else:
        questions.append("Есть ли документ на эту продукцию и запись о нём в официальном реестре?")

    return {
        "status": "NEEDS_CLARIFICATION",
        "questions": questions,
        "source_routes": [
            {
                "document_type": "Государственная регистрация",
                "condition": "Если к продукции применима статья 6 с учётом статьи 1 пунктов 2 и 3 и товар соответствует позиции приложения 12, включая детскую косметику.",
                "locator": "ТР ТС 009/2011, ст. 6 п. 2, приложение 12; решение № 114, приложение, пп. 6, 13",
                "source_url": decision,
            },
            {
                "document_type": "Декларация о соответствии",
                "condition": "Если к продукции применима статья 6 с учётом статьи 1 пунктов 2 и 3 и товар не входит ни в одну позицию приложения 12.",
                "locator": "ТР ТС 009/2011, ст. 6 п. 2; решение № 114, приложение, п. 6",
                "source_url": decision,
            },
        ],
        "product_documents": documents,
        "edition": {
            "status": "PARTIALLY_RECONSTRUCTED",
            "scope": {"locator": "Решение № 114, приложение, п. 2 → ст. 1, пп. 1–3", "source_url": decision},
            "scope_limit": "Для косметики, нанесённой на изделия и не относящейся к косметике на носителях, ст. 1 п. 2 предусматривает только перечисленные требования ст. 5.",
            "decisions": [
                {"number": 114, "general_effective_date": "2025-12-24", "source_url": decision},
                {"number": 24, "general_effective_date": "2025-12-24", "source_url": "https://docs.eaeunion.org/documents/446/9894/"},
                {"number": 74, "general_effective_date": "2026-10-28", "source_url": "https://docs.eaeunion.org/documents/447/10246/"},
                {"number": 31, "general_effective_date": "2026-10-28", "source_url": "https://docs.eaeunion.org/documents/463/10557/"},
            ],
            "limit": "Для отдельных положений сроки отличаются. Для ранее выданного документа сверяют п. 1 решений № 24 и № 31, в том числе исключение в подп. «д» решения № 31.",
        },
    }


# Only the source rows examined in the official publication are projected here.
_TABLEWARE_SOURCE = "https://publication.pravo.gov.ru/document/0001202505150040"


def _unverified_submitted_documents(permits: list[dict] | None) -> dict:
    submitted = sum(1 for p in permits or [] if p.get("type", "").strip() and p.get("number", "").strip())
    return {
        "submitted_count": submitted,
        "status": "SUBMITTED_UNVERIFIED" if submitted else "NOT_PROVIDED",
        "registry_checked": False, "registry_matches": 0, "shipment_verified": False,
    }


def _tableware_review(permits: list[dict] | None) -> dict:
    questions = [
        "Каковы материал и покрытие по этикетке или паспорту изделия?",
        "Что это за изделие и для какого возраста оно предназначено? Для детской продукции отдельно проверьте область ТР ТС 007/2011.",
        "Когда и где товар выпускают в обращение? Проверьте применимость российских правил и переходных положений на эту дату.",
        "Есть ли протокол аккредитованной лаборатории и документ, охватывающий данный товар, изготовителя и партию или серию?",
    ]
    return {
        "family": "RF_TABLEWARE",
        "status": "NEEDS_CLARIFICATION",
        "questions": questions,
        "source_routes": [],
        "product_documents": _unverified_submitted_documents(permits),
        "edition": {
            "status": "PARTIALLY_RECONSTRUCTED",
            "review_date": "2026-11-25",
            "scope": {"locator": "ПП РФ № 2425, перечень декларирования, сноска 2 в редакции № 642",
                      "source_url": _TABLEWARE_SOURCE + "?index=670"},
            "scope_limit": (
                "Сноска 2 связывает декларацию с протоколом испытаний аккредитованной лаборатории. "
                "ПП № 63 перенесло возможность выбора эквивалентной схемы сертификации в заголовок графы «Наименование продукции». "
                "Для товара детского назначения отдельно проверяется союзный регламент."
            ),
            "decisions": [
                {"number": 642, "label": "ПП РФ № 642", "general_effective_date": "2025-09-01",
                 "source_url": _TABLEWARE_SOURCE},
                {"number": 1403, "label": "ПП РФ № 1403", "general_effective_date": "2025-09-11",
                 "source_url": "https://publication.pravo.gov.ru/document/0001202509110019"},
                {"number": 63, "label": "ПП РФ № 63", "general_effective_date": "2026-01-29",
                 "source_url": "https://publication.pravo.gov.ru/document/0001202601290022"},
                {"number": 797, "label": "Решение КТС № 797 о ТР ТС 007/2011",
                 "source_url": "https://docs.eaeunion.org/documents/201/670/"},
            ],
            "limit": (
                "№ 63 распространяется на отношения с 01.09.2025. Для охваченной № 1403 продукции "
                "с изменившимися стандартами предел действия старых документов — 01.09.2026. "
                "Заключение о поставке требует даты операции и проверки документа в реестре."
            ),
        },
    }


def _metal_tableware_gap(review, question):
    # A rejected or unresolved source row cannot supply a laboratory or document requirement.
    review["questions"] = [question]
    review["edition"] = {
        "status": "PARTIALLY_RECONSTRUCTED", "review_date": review["edition"]["review_date"],
        "decisions": [], "limit": "Для выбранных сведений документ по рассмотренной строке не установлен. "
                                 "Другие основания и фактические документы поставки требуют отдельной проверки.",
    }
    return review


# Source pages and follow-up questions are row-specific. The edition and footnote
# come from one common routine only after the corresponding corpus row matched.
_METAL_SOURCE_DETAILS = {
    "2.1": (219, "Есть ли у конкретной модели противопригарное покрытие? ПП № 642, PDF с. 219–221: ГОСТ 24788-2018; для посуды с противопригарным покрытием также перечислены ГОСТ Р 52223-2018 и ГОСТ 32584-2013."),
    "3.1": (221, "Какие требования раздела 5 и методы раздела 7 ГОСТ 27002-2020 из строки 3.1 относятся к этой модели посуды?"),
    "4.1": (221, "Какой из перечисленных стандартов охватывает конкретный прибор или принадлежность? Сверьте ГОСТ Р 51687-2021, ГОСТ 32583-2013 и ГОСТ ISO 8442-1-2013, включая указанные в строке разделы. ПП № 642, PDF с. 221–223."),
}


def _metal_tableware_review(code, use, age, direction, operation, permits, matches):
    review = _tableware_review(permits)
    review["edition"]["review_date"] = "2026-12-14"
    enamel = code in ENAMEL_CODES.values()
    if use == "other_household_item":
        question = "Изготовитель указал иное хозяйственное изделие. Уточните отдельное основание для такого товара."
    elif use in ENAMEL_CODES and not tableware_code_agrees(code, use) and enamel:
        question = "Материал и выбранный код расходятся. 7323940000 относится к эмалированным изделиям из чёрных металлов, кроме чугунного литья; 7323920000 — к эмалированному чугунному литью."
    elif code == ENAMEL_CODES["enameled_cast_iron_household"]:
        question = "7323920000 — эмалированное чугунное литьё. Пункт 2.1 указывает только 7323940000. Для чугунной посуды в рассмотренных строках отдельное основание не установлено."
    elif age not in (None, "unknown", "adult"):
        question = "Изделие предназначено для детей. Строки 2.1 и 3.1 называют посуду для взрослых, а 4.1 исключает изделия для детей. Проверьте отдельно ТР ТС 007/2011."
    elif enamel and use != "enameled_steel_household":
        question = "Уточните по маркировке или паспорту, что это хозяйственная посуда для взрослых из эмалированной стали. Одного кода или названия изделия недостаточно."
    elif not enamel and use not in STAINLESS_USES:
        question = "Уточните по документации изготовителя коррозионностойкую сталь и вид изделия: посуда, столовый прибор или кухонная принадлежность."
    elif not tableware_code_agrees(code, use):
        question = "Заявленные материал, вид изделия или состав набора расходятся с выбранной ветвью. Сверьте полное наименование в справочнике."
    elif code == "8215103000" and use != "stainless_mixed_plated_set":
        question = "Подтвердите состав набора: есть хотя бы одно изделие с гальваническим покрытием драгоценным металлом и хотя бы одно без такого покрытия."
    elif age != "adult":
        question = "Для этой предметной проверки подтвердите по маркировке или документации взрослое назначение изделия."
    elif direction != "import":
        question = "Подтвердите ввоз для выпуска в обращение в России. Вывоз и другие операции требуют отдельной проверки."
    elif not operation or not "2025-09-01" <= str(operation) <= review["edition"]["review_date"]:
        question = "Укажите дату ввоза. Рассмотрены строки с 01.09.2025 по дату просмотра сохранённых источников 14.12.2026."
    else:
        position = "2.1" if enamel else STAINLESS_USES[use]
        row = next((r for r in matches if metal_tableware_position(r) == position), None)
        if row:
            return _matched_metal_tableware(review, position, row)
        question = "Для даты и выбранных характеристик соответствующая строка в локальном корпусе не найдена."
    return _metal_tableware_gap(review, question)


def _matched_metal_tableware(review, position, row):
    page, product_question = _METAL_SOURCE_DETAILS[position]
    condition = row["description"] + ". При выпуске в обращение в России сверяют модель, применимые стандарты и протокол аккредитованной лаборатории."
    if position == "2.1":
        condition += " Для противопригарного покрытия в строке перечислены отдельные стандарты."
    review["source_routes"].append({
        "document_type": "Декларация о соответствии", "condition": condition,
        "locator": row["locator"], "source_url": f"{row['source_url']}?index={page}",
    })
    review["questions"] = [product_question, review["questions"][3]]
    review["edition"]["scope"]["locator"] = "ПП РФ № 642, подп. 65, сноска 2, PDF с. 670"
    review["edition"]["scope_limit"] = (
        f"Для строки {position} сноска 2 требует у изготовителя или продавца протокол исследований, испытаний и измерений "
        "лаборатории, аккредитованной в национальной системе. ПП РФ № 63, п. 1, изменило заголовок "
        "графы и исключило сноску 3. По желанию заявителя декларирование может заменяться сертификацией "
        "по эквивалентной схеме. Это отдельное основание."
    )
    review["edition"]["limit"] += " Сверены сохранённые тексты. Полнота редакции на дату операции требует проверки."
    return review


_CHILD_TR = "https://docs.eaeunion.org/documents/201/670/"
_CHILD_AMENDMENT = "https://docs.eaeunion.org/documents/317/3175/"


def _ceramics_glass_review(code, use, age, operation, direction, permits, matches):
    review = _tableware_review(permits)
    review["edition"]["review_date"] = "2026-12-01"
    review["questions"][0] = "Проверьте материал, контакт с пищей и назначение по маркировке и паспорту изготовителя."
    if use == "non_food":
        question = "Подтверждено непищевое назначение. Выбранные строки пищевой посуды не подходят."
    elif use not in TABLEWARE_FACTS:
        question = "Какой вид посуды и материал подтверждены? Для п. 47.1 существенны хозяйственное назначение и бесцветное жаростойкое стекло либо ситалл."
    elif not tableware_code_agrees(code, use):
        question = "Подтверждённое назначение и материал не согласуются с выбранной товарной ветвью. Сверьте наименование."
    elif age != "adult" and TABLEWARE_FACTS[use] in {"48.1", "48.3"}:
        question = "В выбранной строке прямо указано взрослое назначение. Сверьте возраст на маркировке и в документации изготовителя."
    elif age not in ("adult", None, "unknown"):
        question = "Для заявленного детского изделия отдельно проверьте область ТР ТС 007/2011 до выбора национального документа."
    elif direction != "import" or not operation or not "2025-09-01" <= str(operation) <= "2026-12-01":
        question = "Уточните дату ввоза и выпуск в обращение в России. Для другой операции или даты требуется отдельная редакция."
    else:
        rows = [r for r in matches if r.get("tableware_position") == TABLEWARE_FACTS[use]]
        for r in rows:
            review["source_routes"].append({
                "document_type": "Декларация о соответствии",
                "condition": r["description"] + ". При выпуске в обращение в РФ сверяют точное наименование, код, техническую документацию и протокол испытаний аккредитованной лаборатории.",
                "locator": r["locator"], "source_url": r["source_url"] + "?index=" + str(r["source_page"]),
            })
        if rows and age in (None, "unknown"):
            question = "В самой строке нет возрастной оговорки. До выбора документа уточните маркировку для детей и область ТР ТС 007/2011."
        else:
            question = ("Уточните, какие требования и методы испытаний перечислены для материала в выбранной строке."
                        if rows else "В перечне не подтверждено сочетание выбранного кода, материала и назначения.")
    review["questions"].insert(0, question)
    return review


def _child_tableware_review(code: str, use: str | None, age: str | None, permits: list[dict] | None, *, operation=None, direction=None) -> dict:
    drinking_vessel = code == "7013371000"
    tableware = code in {"7013420000", "7013491000", "7013499100", "7013499900"}
    routes = []
    questions = [
        "Выпускается ли новая посуда в обращение в ЕАЭС? Проверьте этикетку и назначение для контакта с пищей. Изделия медицинского назначения, игрушки и изделия по индивидуальному заказу исключены из области регламента.",
        "Есть ли документ на это изделие и изготовителя в официальном реестре? Сверьте дату выпуска, партию или серию и срок документа.",
    ]
    ceramic = use == "child_food_ceramic"
    if direction == "export" or (operation and not "2023-03-26" <= str(operation) <= "2026-12-01"):
        questions.insert(0, "Проверьте направление ввоза и применимую к этой дате редакцию перечня.")
    elif ceramic and not tableware_code_agrees(code, use):
        questions.insert(0, "Перечень № 28 указывает отдельные виды пищевой керамики и «из 6912». Детский фарфор позиции 6911 этой строкой не подтверждён. Сверьте материал и назначение.")
    elif ceramic and (not operation or direction != "import"):
        questions.insert(0, "Для проверки пищевой керамической посуды укажите дату и направление ввоза.")
    elif not ceramic and not drinking_vessel and (not tableware or use == "child_drinking_cup"):
        questions.insert(0, "Указанный код выходит за проверенные позиции стеклянной столовой посуды. Сверьте материал, вид изделия и выбранный код.")
    elif drinking_vessel and use != "child_drinking_cup":
        questions.insert(0, "Обозначил ли изготовитель стакан для питья как детскую чашку, поильник или аналогичное по функции изделие? Проверьте маркировку или техническое описание.")
    elif not ceramic and not drinking_vessel and use != "child_food_glass":
        questions.insert(0, "Уточните материал и пищевое назначение посуды по маркировке изготовителя.")
    elif age in ("under_3", "over_3"):
        younger = age == "under_3"
        document = "Государственная регистрация с последующим декларированием соответствия" if younger else "Сертификат соответствия"
        category = "для детей до 3 лет" if younger else "для детей старше 3 лет и подростков"
        paragraph, amendment = ("2", "а") if younger else ("4", "в")
        product = "новую стеклянную пищевую посуду"
        locator = f"ТР ТС 007/2011, ст. 12 п. {paragraph}. Решение Совета ЕЭК № 51, приложение, п. 6 подп. «{amendment}»."
        source = _CHILD_AMENDMENT
        if ceramic:
            entry = "6" if younger else "6¹"
            product = "новую детскую пищевую посуду из фаянса, стеклокерамики, гончарной керамики или майолики"
            locator += f" Перечень № 28, раздел IV, поз. {entry}, «из 6912», поправка № 235."
            source = "https://docs.eaeunion.org/documents/335/4893/"
        elif drinking_vessel:
            product = "новую детскую стеклянную чашку, поильник или функционально аналогичный сосуд для питья"
            entry = "6" if younger else "6¹"
            locator += f" Перечень № 28, раздел IV, поз. {entry}, «из 7013», с изменениями № 235."
            source = "https://docs.eaeunion.org/documents/251/9400/" if younger else "https://docs.eaeunion.org/documents/335/4893/"
        routes.append({
            "document_type": document,
            "condition": f"Если изготовитель предназначил {product} {category} и выполнены условия статьи 1.",
            "locator": locator,
            "source_url": source,
        })
    elif age == "exactly_3":
        questions.insert(0, "Формулировки статьи 12 — «до 3 лет» и «старше 3 лет». Уточните у изготовителя полный возрастной диапазон: по одному указанию «3 года» форма документа не определена.")
    elif age == "adult":
        questions.insert(0, "Детское назначение и выбор возраста «для взрослых» противоречат друг другу. Сверьте маркировку изготовителя.")
    else:
        questions.insert(0, "Для какого возраста изготовитель предназначил эту посуду? Проверьте полный диапазон на маркировке.")
    return {
        "family": "EAEU_CHILD_CERAMIC_TABLEWARE" if ceramic else "EAEU_CHILD_GLASS_TABLEWARE",
        "status": "NEEDS_CLARIFICATION",
        "questions": questions,
        "source_routes": routes,
        "product_documents": _unverified_submitted_documents(permits),
        "edition": {
            "status": "PARTIALLY_RECONSTRUCTED",
            "review_date": "2026-12-01" if ceramic else "2026-11-25",
            "scope": {"locator": "ТР ТС 007/2011, ст. 1 п. 1, ст. 2, приложение № 1 (посуда), ст. 4 п. 4", "source_url": _CHILD_TR},
            "scope_limit": "Возраст определяется по назначению на маркировке изготовителя. Дети — до 14 лет, подростки — от 14 до 18 лет. Для горячей пищи и контактирующей с пищей поверхности стекла проверяют требования статьи 4 пункта 4.",
            "decisions": [
                {"number": 797, "label": "Решение КТС № 797 (начало действия ТР)", "general_effective_date": "2012-07-01", "source_url": _CHILD_TR},
                {"number": 51, "label": "Решение Совета ЕЭК № 51", "general_effective_date": "2018-09-25", "source_url": _CHILD_AMENDMENT},
                {"number": 195, "label": "Решение Коллегии ЕЭК № 195", "general_effective_date": "2023-01-15", "source_url": "https://docs.eaeunion.org/documents/399/7129/"},
                {"number": 147, "label": "Решение Совета ЕЭК № 147", "general_effective_date": "2023-03-26", "source_url": "https://docs.eaeunion.org/documents/401/6944/"},
            ],
            "limit": "Переход по № 195 касается продукции, затронутой № 147. Для её СГР, выданных до 26.03.2023, действует срок документа с пределом 25.03.2028 включительно. Охват конкретной поставки требует проверки.",
        },
    }


_CHILD_BOOK_TYPES = {
    "4901990000": {"child_printed_book"},
    "4903000000": {"child_picture_book", "child_coloring_book"},
}
_CHILD_BOOK_LIST = "https://docs.eaeunion.org/documents/251/9400/"


def _child_publication_review(code: str, kind: str | None, age: int | None, permits: list[dict] | None) -> dict:
    routes = []
    questions = []
    if code not in _CHILD_BOOK_TYPES:
        questions.append("Выбранный код выходит за проверенные позиции детских печатных книг. Сверьте вид издания и код.")
    elif kind == "textbook":
        questions.append("Статья 1 п. 1 исключает учебники, учебные пособия и электронные учебные издания. Сверьте назначение по выходным сведениям издателя.")
    elif kind == "toy_book":
        questions.append("Самостоятельная игрушка исключена из ст. 1 п. 1. Если это печатное издание с игрушкой, отдельно проверьте его текст по ст. 8 п. 10 и характеристики вложения.")
    elif not kind or kind == "unknown":
        questions.append("Укажите вид нового бумажного издания по сведениям издателя: книга для чтения, книжка-картинка или раскраска.")
    elif kind not in _CHILD_BOOK_TYPES[code]:
        questions.append("Вид издания и выбранный код расходятся. Сверьте назначение текста и рисунков по экземпляру и выходным сведениям.")
    elif age is None or not 0 <= age < 18:
        questions.append("Уточните младшую возрастную группу по читательскому адресу издателя. Одна отметка о содержании «0+» или «18+» не определяет назначение издания.")
    else:
        routes = [
            {"document_type": "Декларация о соответствии",
             "condition": "Для новой бумажной книги детской литературы, охваченной ст. 1, применяются схемы 3д, 4д или 6д с участием аккредитованной испытательной лаборатории.",
             "locator": "ТР ТС 007/2011, ст. 12 п. 3, издательская книжная и журнальная продукция",
             "source_url": _CHILD_TR},
            {"document_type": "Сертификат соответствия по выбору заявителя",
             "condition": "Заявитель может заменить декларирование сертификацией. В строке 40 для «из 4901» и «из 4903 00 000 0» предусмотрена альтернатива.",
             "locator": "Перечень № 28, раздел XIV, поз. 40, PDF с. 13. ТР ТС 007/2011, ст. 12 п. 3",
             "source_url": _CHILD_BOOK_LIST},
        ]
        if kind == "child_coloring_book":
            paper = "Сверьте вид и массу бумаги раскраски по ст. 8 п. 4. При использовании предусмотренной этим пунктом бумаги для графитного карандаша рисунок размещают на одной стороне листа."
            if 3 <= age <= 6:
                paper += " Для дошкольной раскраски размер элементов рисунка — от 5 мм."
            questions.append(paper)
        if kind == "child_picture_book":
            questions.append("При печати текста на цветном или сером фоне либо на многокрасочных иллюстрациях проверьте оформление по ст. 8 п. 9 и приложению № 21.")
        if age >= 3:
            appendix = next(number for maximum, number in ((6, 16), (10, 17), (14, 18), (17, 19)) if age <= maximum)
            questions.append(f"Сверено ли шрифтовое оформление с приложением № {appendix} для возраста читателя (ст. 8 п. 7)?")
        medium = "модельной среде (дистиллированной воде)" if age <= 3 else "воздушной среде"
        questions.append(f"Проверьте данные испытаний по ст. 8 п. 12 для указанного возраста в {medium}.")
        questions.append("Сверены ли вид бумаги, оформление, область и срок документа, издатель и идентичность партии или серии?")
    return {
        "family": "EAEU_CHILD_PRINTED_PUBLICATION",
        "status": "NEEDS_CLARIFICATION",
        "questions": questions,
        "source_routes": routes,
        "product_documents": _unverified_submitted_documents(permits),
        "edition": {
            "status": "PARTIALLY_RECONSTRUCTED", "review_date": "2026-11-26",
            "scope": {"locator": "ТР ТС 007/2011, ст. 1, ст. 8, приложение № 1 (издательская продукция)", "source_url": _CHILD_TR},
            "scope_limit": "Для новой продукции на рынке ЕАЭС сверяют книжный формат и читательский адрес издателя. Для 2–3 возрастных групп ст. 8 п. 2 требует учитывать самую младшую. Примечание к перечню № 28 требует сверять название вместе с кодом.",
            "decisions": [
                {"number": 797, "label": "Решение КТС № 797 (начало действия ТР)", "general_effective_date": "2012-07-01", "source_url": _CHILD_TR},
                {"number": 51, "label": "Решение Совета ЕЭК № 51", "general_effective_date": "2018-09-25", "source_url": _CHILD_AMENDMENT},
                {"number": 235, "label": "Решение Коллегии ЕЭК № 235 (изменение перечня)", "general_effective_date": "2020-01-26", "source_url": "https://docs.eaeunion.org/documents/335/4893/"},
                {"number": 147, "label": "Решение Совета ЕЭК № 147", "general_effective_date": "2023-03-26", "source_url": "https://docs.eaeunion.org/documents/401/6944/"},
            ],
            "limit": "Форму и редакцию сверяют на дату выпуска продукции. Для старого документа проверяют срок, запись реестра и применимость переходных условий.",
        },
    }


_NOTEBOOK_CODES = {"4820200000", "4820103000"}
_NOTEBOOK_TYPES = {"school_exercise_book", "office_notepad", "printed_workbook"}
_NOTEBOOK_EXPLANATION = "https://eec.eaeunion.org/upload/files/catr/psn/psn48.pdf#page=34"


def _school_notebook_review(code: str, kind: str | None, age: int | None, permits: list[dict] | None) -> dict:
    routes = []
    questions = []
    if kind in ("printed_workbook", "textbook"):
        questions.append("Напечатаны учебные вопросы или упражнения? Сверьте образец и сведения издателя. В пояснениях ЕЭК такие текстовые учебные пособия отнесены к 4901, а детские издания преимущественно с картинками для упражнений — к 4903. Учебные пособия и учебники исключены из ст. 1 п. 1 ТР ТС 007/2011.")
    elif kind == "office_notepad":
        questions.append("Офисный блокнот для записей общего назначения не подтверждает детское назначение по позиции 41. Сверьте описание изготовителя, вид изделия и код.")
    elif code != "4820200000" and kind == "school_exercise_book":
        questions.append("Выбранный код расходится с проверенной позицией ученической тетради 4820 20 000 0. Сверьте образец и вид изделия.")
    elif kind != "school_exercise_book":
        questions.append("Что подтверждает изготовитель: ученическая тетрадь для самостоятельных записей, офисный блокнот или печатное издание с готовыми заданиями?")
    elif age is not None and not 0 <= age < 18:
        questions.append("Заявленный возраст расходится с детским назначением тетради. Сверьте возрастную группу по маркировке изготовителя.")
    else:
        routes = [
            {"document_type": "Декларация о соответствии",
             "condition": "Если новая тетрадь заявлена изготовителем для детей или подростков и выпускается в обращение в ЕАЭС, ст. 12 п. 3 предусматривает схемы 1д или 2д на собственных доказательствах. Срок декларации по этим схемам — не более 3 лет. Заявитель может выбрать декларирование с участием третьей стороны.",
             "locator": "ТР ТС 007/2011, ст. 12 п. 3, PDF с. 19–20",
             "source_url": _CHILD_TR},
            {"document_type": "Сертификат соответствия по выбору заявителя",
             "condition": "По желанию заявителя сертификация заменяет декларирование. В строке 41 тетради для детей и подростков указаны как «из 4820».",
             "locator": "Перечень № 28, раздел XV, поз. 41 и примечание, PDF с. 13; ТР ТС 007/2011, ст. 12 п. 3",
             "source_url": _CHILD_BOOK_LIST},
        ]
        if age is None:
            questions.append("Какую возрастную группу указал изготовитель? Для школьно-письменных принадлежностей строка 41 не делит формы документа по возрасту внутри детской группы.")
        questions.extend([
            "Проверьте внутренние листы: писчая или другая полиграфическая бумага массой не менее 60,0 ± 3,0 г/м², без глянца. Толщина линий строк и клеток — 0,1–0,4 мм в зависимости от линовки (ст. 8 п. 14).",
            "Есть ли доказательства химической безопасности по ст. 8 п. 13 и приложению № 22? Сверены ли в реестре документ, изготовитель, продукция и партия или серия?",
        ])
    return {
        "family": "EAEU_SCHOOL_NOTEBOOK", "status": "NEEDS_CLARIFICATION",
        "questions": questions, "source_routes": routes,
        "product_documents": _unverified_submitted_documents(permits),
        "edition": {
            "status": "PARTIALLY_RECONSTRUCTED", "review_date": "2026-11-30",
            "scope": {"locator": "Пояснения ЕЭК к 4820, п. (2), PDF с. 34", "source_url": _NOTEBOOK_EXPLANATION},
            "scope_limit": "Листы для самостоятельных записей могут содержать образцы письма для копирования. Готовые учебные задания требуют отдельной классификации. Для применения перечня сверяют наименование и код.",
            "decisions": [
                {"number": 797, "label": "Решение КТС № 797 (начало действия ТР)", "general_effective_date": "2012-07-01", "source_url": _CHILD_TR},
                {"number": 149, "label": "Решение Коллегии ЕЭК № 149 (поз. 41)", "general_effective_date": "2016-12-22", "source_url": "https://docs.eaeunion.org/documents/305/2605/"},
                {"number": 51, "label": "Решение Совета ЕЭК № 51", "general_effective_date": "2018-09-25", "source_url": _CHILD_AMENDMENT},
                {"number": 235, "label": "Решение Коллегии ЕЭК № 235", "general_effective_date": "2020-01-26", "source_url": "https://docs.eaeunion.org/documents/335/4893/"},
                {"number": 147, "label": "Решение Совета ЕЭК № 147", "general_effective_date": "2023-03-26", "source_url": "https://docs.eaeunion.org/documents/401/6944/"},
            ],
            "limit": "Редакцию, переходные условия и охват конкретного документа сверяют на дату выпуска партии.",
        },
    }


_TEXTILE_CODES = {"5208330000", "5209320000"}
_TEXTILE_REGULATION = "https://eec.eaeunion.org/comission/department/deptexreg/tr/bezopProductLegkProm.php"
_TEXTILE_LIST = "https://docs.eaeunion.org/documents/251/195/"
_TEXTILE_EDITION = "https://docs.eaeunion.org/documents/447/10247/"
_TEXTILE_TRANSITION = "https://docs.eaeunion.org/documents/463/10609/"
_TEXTILE_REVIEW_DATE = date(2026, 11, 30)


def _cotton_textile_review(code: str, use: str | None, stage: str | None,
                          released: date | None, permits: list[dict] | None) -> dict:
    routes = []
    questions = []
    if code not in _TEXTILE_CODES:
        questions.append("Сверьте код и описание. Закреплённые примеры относятся к двум позициям окрашенной хлопчатобумажной саржи.")
    elif stage == "greige_for_finishing":
        questions.append("В строке одежных материалов перечня № 228 исключена суровая ткань для дальнейшей заключительной обработки, например крашения. Сверьте технологическую карту и код: обе выбранные тарифные позиции описывают уже окрашенную ткань.")
    elif stage == "raw_fibre":
        questions.append("Хлопковое волокно ещё не образует ткань. Сверьте стадию производства и классификацию исходного сырья.")
    elif stage == "finished_article":
        questions.append("Готовое изделие оценивают по его виду, назначению и слою одежды. Уточните его код и маркировку изготовителя.")
    elif stage != "finished_fabric_roll":
        questions.append("На какой стадии товар поступает в обращение: отделанная ткань в рулоне, суровая ткань под отделку, волокно или готовое изделие?")
    elif use == "technical":
        questions.append("Статья 1 п. 4 исключает материалы и изделия технического назначения. Подтвердите техническую функцию по спецификации изготовителя. Поставка на швейную фабрику сама по себе такой функции не устанавливает.")
    elif use == "child_clothing":
        questions.append("Продукция для детей и подростков исключена из ст. 1 п. 4 ТР ТС 017/2011. Уточните назначение самой ткани по документам изготовителя и отдельно проверьте область детского регламента для конкретного продукта.")
    elif use != "adult_clothing":
        questions.append("Для какого изделия изготовитель предназначил ткань? Проверьте одежное назначение в спецификации и отсутствие специального или технического назначения.")
    elif released is None:
        questions.append("Укажите дату выпуска ткани в обращение в ЕАЭС, чтобы выбрать проверенную редакцию.")
    elif released < date(2026, 4, 26):
        questions.append("Дата выпуска предшествует вступлению в силу решения № 75. Требуется сверка прежней редакции и документа, действовавшего на дату выпуска.")
    elif released > _TEXTILE_REVIEW_DATE:
        questions.append("Дата выпуска позже даты проверки источников. Проверьте действующую на дату выпуска редакцию.")
    else:
        routes = [
            {"document_type": "Декларация о соответствии",
             "condition": "Для готовой одежной ткани, выпускаемой в обращение в ЕАЭС, предусмотрены схемы 3д, 4д и 6д с аккредитованной испытательной лабораторией. Для партии проверяют схему 4д, для серии — 3д или 6д. Для 6д дополнительно нужна копия сертификата системы менеджмента качества изготовителя, охватывающего производство либо проектирование и производство заявленной продукции. Срок декларации для серии — до 5 лет, для партии срок не устанавливается.",
             "locator": "ТР ТС 017/2011, ст. 11 пп. 3–5, 7–10 в редакции решения № 75",
             "source_url": _TEXTILE_EDITION},
            {"document_type": "Сертификат соответствия по выбору заявителя",
             "condition": "Заявитель может заменить декларирование сертификацией. Для одежных материалов строка 1 перечня указывает декларацию или сертификат при совпадении наименования и кода.",
             "locator": "ТР ТС 017/2011, ст. 11 п. 11. Перечень № 228, поз. 1, строка «одежные», графы 2–4",
             "source_url": _TEXTILE_LIST},
        ]
        questions.extend([
            "Сверьте паспорт ткани и этикетку рулона: волокнистый состав, вид отделки, переплетение, массу и одежное назначение. Какие слой одежды и контакт с кожей предусмотрены для проверки показателей безопасности и устойчивости окраски по ст. 5?",
            "Выпускается серия или отдельная партия? Сверьте изготовителя, область документа, испытания, регистрационную запись и идентичность ткани.",
        ])
    return {
        "family": "EAEU_COTTON_CLOTHING_FABRIC", "status": "NEEDS_CLARIFICATION",
        "questions": questions, "source_routes": routes,
        "product_documents": _unverified_submitted_documents(permits),
        "edition": {
            "status": "PARTIALLY_RECONSTRUCTED", "review_date": _TEXTILE_REVIEW_DATE.isoformat(),
            "scope": {"locator": "ТР ТС 017/2011, ст. 1 пп. 1–4, приложение 1, строка «Материалы текстильные — одежные»", "source_url": _TEXTILE_REGULATION},
            "scope_limit": "Перечень № 228, поз. 1, включает отдельные одежные материалы из 5208 и 5209. Отделка, назначение и выпуск на рынок ЕАЭС устанавливаются по документам на сам рулон.",
            "decisions": [
                {"number": 876, "label": "Решение КТС № 876 (начало действия ТР)", "general_effective_date": "2012-07-01", "source_url": "https://docs.eaeunion.org/documents/202/658/"},
                {"number": 75, "label": "Решение Совета ЕЭК № 75", "general_effective_date": "2026-04-26", "source_url": _TEXTILE_EDITION},
                {"number": 44, "label": "Решение Коллегии ЕЭК № 44 от 07.04.2026", "general_effective_date": "2026-05-10", "source_url": _TEXTILE_TRANSITION},
            ],
            "limit": "Решение Коллегии № 44 применяется к правоотношениям с 26.04.2026. Документы, выданные или принятые ранее этой даты, сохраняют силу до окончания своего срока. При наличии такого документа выпуск возможен до окончания его срока. Сверьте реквизиты, область и срок конкретного документа.",
        },
    }


def archive_normative_block(
    code: str, description: str, *, country: str | None = None, permits: list[dict] | None = None,
    tableware_use: str | None = None, tableware_age: str | None = None,
    publication_kind: str | None = None, reader_age_years: int | None = None,
    textile_use: str | None = None, textile_stage: str | None = None, textile_release_date: date | str | None = None,
    operation_direction: str | None = None, operation_date: date | str | None = None,
    apparel_audience: str | None = None, apparel_kind: str | None = None,
    apparel_layer: str | None = None, apparel_age_months: int | None = None,
    electrical_kind: str | None = None, electrical_scope: str | None = None, electrical_supply: str | None = None,
    electrical_radio: str | None = None, electrical_crypto: str | None = None,
    furniture_use: str | None = None, furniture_state: str | None = None,
    vehicle_kind: str | None = None, vehicle_context: str | None = None,
    seat_configuration: str = "unknown", headrest_category: str = "unknown",
    invoice_clarification: str | None = None,
    fruit_form: str | None = None, fruit_consignment: str | None = None, fruit_origin: str | None = None,
    beverage_form: str | None = None, beverage_route: str | None = None,
    toothbrush_use: str | None = None, toothbrush_supply: str | None = None, toothbrush_age_years: int | None = None,
    care_use: str | None = None, care_material: str | None = None, care_supply: str | None = None, child_care_age_months: int | None = None,
    dairy_form: str | None = None, dairy_consignment: str | None = None, dairy_route: str | None = None, dairy_animal_share: str | None = None,
) -> dict:
    # The catalog prefixes are lookup hints. Only cards present in the pinned
    # registry may be displayed, and none of them establish applicability.
    references = get_tr_ts_requirements(code)
    try:
        acts = lookup_tr_ts_acts_by_codes([row["tr_ts"] for row in references])
    except SQLAlchemyError as error:
        raise HTTPException(503, "Архивные карточки регламентов недоступны.") from error

    result = {"status": "WARNING", "hs_code": code, "description": description}
    block = build_normative_requirements_block(result)
    block.update(
        assessment="INSUFFICIENT_EVIDENCE",
        empty_message="Недостаточно данных для вывода об обязательных документах.",
        notes=["Для проверки нужны характеристики товара, действующая редакция нормы и документ с областью действия на этот товар."],
        archive_acts=[
            {key: act[key] for key in ("act_code", "short_name", "source_revision", "source_url")}
            for act in acts if act["in_registry"]
        ],
    )
    block["rule_corpus"] = evaluate_local_rules(
        code, description, direction=operation_direction, operation_date=operation_date,
        tableware_use=tableware_use, tableware_age=tableware_age,
        apparel_audience=apparel_audience, apparel_kind=apparel_kind, apparel_layer=apparel_layer,
        electrical_kind=electrical_kind, electrical_scope=electrical_scope, electrical_supply=electrical_supply,
        electrical_radio=electrical_radio, electrical_crypto=electrical_crypto,
        furniture_use=furniture_use, furniture_state=furniture_state, vehicle_kind=vehicle_kind, vehicle_context=vehicle_context,
        seat_configuration=seat_configuration, headrest_category=headrest_category,
        invoice_clarification=invoice_clarification,
        textile_use=textile_use, textile_stage=textile_stage,
        fruit_form=fruit_form, fruit_consignment=fruit_consignment, fruit_origin=fruit_origin, country=country,
        beverage_form=beverage_form, beverage_route=beverage_route,
        toothbrush_use=toothbrush_use, toothbrush_supply=toothbrush_supply, toothbrush_age_years=toothbrush_age_years,
        care_use=care_use, care_material=care_material, care_supply=care_supply, child_care_age_months=child_care_age_months,
        dairy_form=dairy_form, dairy_consignment=dairy_consignment, dairy_route=dairy_route, dairy_animal_share=dairy_animal_share,
        apparel_age_months=apparel_age_months, document_count=_unverified_submitted_documents(permits)["submitted_count"],
    )
    child_age_given = tableware_age in {"under_3", "exactly_3", "over_3"}
    textile_facts_given = (
        textile_use not in (None, "unknown")
        or textile_stage not in (None, "unknown")
        or textile_release_date is not None
    )
    if code in _TEXTILE_CODES or (code.startswith("52") and textile_facts_given):
        if isinstance(textile_release_date, str):
            try:
                textile_release_date = date.fromisoformat(textile_release_date)
            except ValueError:
                textile_release_date = None
        block["product_review"] = _cotton_textile_review(code, textile_use, textile_stage, textile_release_date, permits)
    elif code in _NOTEBOOK_CODES or publication_kind in _NOTEBOOK_TYPES:
        block["product_review"] = _school_notebook_review(code, publication_kind, reader_age_years, permits)
    elif code in _CHILD_BOOK_TYPES or publication_kind not in (None, "unknown"):
        block["product_review"] = _child_publication_review(code, publication_kind, reader_age_years, permits)
    elif tableware_use in {"child_food_glass", "child_drinking_cup", "child_food_ceramic"} or (
        code.startswith("7013") and child_age_given and tableware_use in {None, "unknown"}
    ):
        block["product_review"] = _child_tableware_review(code, tableware_use, tableware_age, permits,
                                                        operation=operation_date, direction=operation_direction)
    elif code in ENAMEL_CODES.values() or code in STAINLESS_CODES:
        block["product_review"] = _metal_tableware_review(code, tableware_use, tableware_age, operation_direction,
                                                         operation_date, permits, block["rule_corpus"]["matches"])
    elif code.startswith(("6911", "6912", "6913", "6914", "7013")):
        block["product_review"] = _ceramics_glass_review(code, tableware_use, tableware_age, operation_date,
                                                       operation_direction, permits, block["rule_corpus"]["matches"])
    elif any(act["act_code"] == "009/2011" for act in block["archive_acts"]):
        block["product_review"] = _cosmetics_review(description, country, permits)
    return {**result, "normative_block": block}
