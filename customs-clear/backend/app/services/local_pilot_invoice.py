"""Invoice suggestions from the read-only recovered tree and private, disposable drafts."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
import unicodedata
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from fastapi import HTTPException

from .tnved_recovery_store import TnvedRecoveryStore
from .local_catalog_candidates import (context_only, exclude_unrelated_tyres, exclude_unrelated_cutlery_sets, exclude_unconfirmed_fixed_knives,
                                      _PART_QUESTIONS,
                                      exclude_unconfirmed_single_cutlery, exclude_unconfirmed_seat_floor, _FLOOR_KIND, _FLOOR_BACKING, _FLOOR_ARTICLE, _SEAT_SUBJECT, _SEAT_SUPPLY, _SEAT_CONTENTS, _SEAT_PART,
                                      _SINGLE_COATING, _SINGLE_MATERIAL, _SINGLE_SUPPLY, _SINGLE_TONGS_USE, _SINGLE_SET_SUPPLY,
                                      _KNIFE_MATERIAL, _KNIFE_BLADE, _MIXED_COMPOSITION, _MIXED_RATIO, _8215_COMPOSITION,
                                      _CUTLERY_COATING, _CUTLERY_MATERIAL, _CUTLERY_BASE,
                                      _CUTLERY_VERIFY_MATERIAL, _CUTLERY_DIFFERENT_METALS, _TYRE_QUESTIONS, _FOOD_PROCESS, _FOOD_PREPARATION, _FOOD_SUBJECT, _RUBBER_THREAD_QUESTION,
                                      _DAIRY_FORM, _DAIRY_COMPOSITION, _DAIRY_FAT, _DAIRY_SIZE, _TEXTILE_FORM, _TEXTILE_ROLL, _TEXTILE_COAT, _BEVERAGE_FORM, _JUICE_FACTS, _JUICE_NET_VALUE, _WINE_FACTS)


def _description_notice(description: str) -> str | None:
    # A simple word match cannot assign scope to a negation (material, use, etc.).
    if re.search(r"\b(без|не|нет|кроме|исключая|without|not|except|excluding)\b", description, re.I):
        return "В описании есть исключение. Укажите материал или назначение в положительной форме, чтобы подобрать кандидатов."
    return None


def _search_text(text: str) -> str:
    # The pinned PDF vocabulary uses е for ё. Keep document and source labels intact.
    return unicodedata.normalize("NFC", text).casefold().replace("ё", "е")


_SCOPE_TOKENS = re.compile(
    r"[()]|\b(?:кроме|исключая|за\s+исключением|не\s+(?:может|могут)\s+быть\s+идентифицирован[а-я]*\s+как)\b"
)


def _positive_label(label: str) -> str:
    """Use positive wording as evidence, while keeping the original label for display."""
    text = _search_text(label)
    positive = []
    depth = 0
    excluded_at = None
    start = 0
    for token in _SCOPE_TOKENS.finditer(text):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            if depth > 0 and excluded_at == depth:
                excluded_at = None
                start = token.end()
            depth = max(0, depth - 1)
        elif excluded_at is None:
            # A comma can introduce another excluded item. Only the end of this
            # label or of its enclosing parentheses reliably ends the exception.
            positive.append(text[start:token.start()])
            excluded_at = depth
    if excluded_at is None:
        positive.append(text[start:])
    return " ".join(positive)


def _terms(description: str) -> list[str]:
    words = re.findall(r"[а-яa-z]{3,}", _search_text(description))
    terms = []
    for word in words:
        if word in {"для", "или", "как", "при", "без", "with", "and", "the", "from"}:
            continue
        # Search word endings the same way as the catalog's Russian text search.
        stem = word.rstrip("аеёиоуыэюяйьъ")
        term = stem if len(stem) >= 3 else word
        if term not in terms:
            terms.append(term)
    return terms


PRODUCT_KIND_QUESTION = "Какой это вид изделия и для чего оно предназначено? Укажите общее название товара."


BOOK_FORM_QUESTION = (
    "Что составляет основное содержание детской книги — текст для чтения, картинки или рисунки для раскрашивания? "
    "Уточните вид по самому изданию, например «печатные книги сброшюрованные», "
    "«книги-картинки» или «книги для раскрашивания»."
)
NOTEBOOK_FORM_QUESTION = (
    "Что находится на страницах и для чего предназначено изделие? Уточните по экземпляру, "
    "например «только разлиновка для самостоятельных записей» или "
    "«сброшюрованное печатное пособие с текстовыми заданиями». Если основное содержание — "
    "изображения для детей, укажите «детская книга-картинка»."
)
COTTON_QUESTION = (
    "Укажите массовую долю хлопка, точную поверхностную плотность в г/м², отделку и переплетение. "
    "Например «хлопок 95%; 180 г/м²; окрашенная; 4-ниточная саржа». Для полотняной ткани укажите "
    "«полотняное переплетение»."
)
COTTON_SCOPE = (
    "Для этого состава, вида ткани или отделки локальный подбор требует сверки с полным деревом. "
    "Уточните характеристики по паспорту материала."
)
_COTTON_NOUN = r"(?:хлопчатобумажн[а-я]+|хлопков[а-я]+)"
_FABRIC_NOUN = r"ткан(?:ь|и|ей)"
_FABRIC_SUBJECT = re.compile(
    rf"\b(?:рулон[а-я]*\s+)?(?:{_COTTON_NOUN}\s+)?{_FABRIC_NOUN}\b"
)
_GOVERNED_FABRIC = re.compile(rf"\b(?:из|для|по|к|на|с|под|в)\s+(?:[а-я-]+\s+){{0,3}}?{_FABRIC_NOUN}\b")
_NUMBER = r"\d+(?:[,.]\d+)?"
_GSM = r"г\s*/\s*м(?:²|\^?2)"
_PCT = re.compile(
    rf"(?P<before>{_NUMBER})\s*(?:мас\.\s*)?%\s*хлоп(?:ок|ка)\b|"
    rf"\bхлоп(?:ок|ка)\s*[:–—-]?\s*(?P<after>{_NUMBER})\s*(?:мас\.\s*)?%"
)
_DENSITY = re.compile(rf"(?P<value>{_NUMBER})\s*{_GSM}")
_FINISHES = {"окрашенн": "окрашенные", "неотбеленн": "неотбеленные", "отбеленн": "отбеленные", "напечатанн": "напечатанные"}
_FINISH = re.compile(r"\b(" + "|".join(_FINISHES) + r")[а-я]*\b(?:\s+после ткачества)?")
_WEAVE = re.compile(r"\b(?:полотнян[а-я]+\s+переплетени[а-я]*|[34]\s*[-‑–]?\s*ниточн[а-я]+\s+сарж[а-я]*(?:\s+переплетени[а-я]*)?)\b")
_FABRIC_CONTEXT = re.compile(
    rf"\b(?:{_COTTON_NOUN}|{_FABRIC_NOUN}|рулон[а-я]*|хлоп(?:ок|ка)|"
    r"массовая доля|состав|с? ?поверхностн[а-я]+ плотност[а-яь]+|плотность|"
    r"для (?:пошива |изготовления )?(?:взрослой |детской )?одежды|из)\b"
)
_DENSITY_BOUND = re.compile(rf"\b(не более|более)\s+({_NUMBER})\s*{_GSM}")
_SHARE_BOUND = re.compile(rf"({_NUMBER})\s+мас\.%\s+или более хлопковых волокон")


def _within_density(weight: Decimal, comparison: str, limit: str) -> bool:
    bound = Decimal(limit.replace(",", "."))
    return weight <= bound if comparison == "не более" else weight > bound


def _cotton_candidates(store: TnvedRecoveryStore, text: str) -> tuple[list[dict], bool, str | None]:
    """Compare measured properties with the bounds in the official catalog path."""
    shares = {Decimal((m["before"] or m["after"]).replace(",", ".")) for m in _PCT.finditer(text)}
    weights = {Decimal(m["value"].replace(",", ".")) for m in _DENSITY.finditer(text)}
    finishes = {_FINISHES[m[1]] for m in _FINISH.finditer(text)}
    weaves = {"полотняное" if m[0].startswith("полотнян") else m[0][0] for m in _WEAVE.finditer(text)}
    if any(len(values) != 1 for values in (shares, weights, finishes, weaves)):
        return [], False, COTTON_QUESTION
    # Refuse unparsed qualifiers such as ranges, coatings, a second material,
    # or a special construction. Dropping them could change the heading.
    rest = text
    for pattern in (_PCT, _DENSITY, _FINISH, _WEAVE, _FABRIC_CONTEXT):
        rest = pattern.sub(" ", rest)
    share, weight = next(iter(shares)), next(iter(weights))
    if rest.strip(" \t\n.,;:()") or not 0 < share <= 100 or weight <= 0:
        return [], False, COTTON_SCOPE
    finish = next(iter(finishes))
    weave = "полотняного переплетения" if next(iter(weaves)) == "полотняное" else "3- или 4-ниточного саржевого переплетения"
    page = store.search_page("ткани хлопчатобумажные, содержащие", limit=200)
    matches = []
    for item in page["results"]:
        code = item.get("code") or ""
        if item["kind"] != "coded" or not re.fullmatch(r"\d{10}", code):
            continue
        path = [_search_text(label).strip(" :") for label in item["path"]]
        bounds = _SHARE_BOUND.search(" ".join(path))
        if not bounds or share < Decimal(bounds[1]) or finish not in path or not any(weave in label for label in path):
            continue
        limits = _DENSITY_BOUND.findall(" ".join(path))
        if not limits or any(not _within_density(weight, op, number) for op, number in limits):
            continue
        if not store.has_children(code):
            matches.append({"code": code, "label": item["label"], "path": item["path"]})
    if page["has_more"]:
        return [], True, COTTON_SCOPE
    return matches, False, None if matches else COTTON_SCOPE


PRODUCT_QUESTIONS = {_FLOOR_KIND, _FLOOR_BACKING, _FLOOR_ARTICLE, _SEAT_SUBJECT, _SEAT_SUPPLY, _SEAT_CONTENTS, _SEAT_PART, _SINGLE_COATING, _SINGLE_MATERIAL, _SINGLE_SUPPLY, _SINGLE_TONGS_USE, _SINGLE_SET_SUPPLY, _CUTLERY_COATING, _CUTLERY_MATERIAL, *_TYRE_QUESTIONS,_RUBBER_THREAD_QUESTION, _BEVERAGE_FORM, _JUICE_FACTS, _JUICE_NET_VALUE, _WINE_FACTS, _TEXTILE_FORM, _TEXTILE_ROLL, _TEXTILE_COAT, _DAIRY_FORM, _DAIRY_COMPOSITION, _DAIRY_FAT, _DAIRY_SIZE, _FOOD_PROCESS, _FOOD_PREPARATION, _FOOD_SUBJECT, PRODUCT_KIND_QUESTION, BOOK_FORM_QUESTION, NOTEBOOK_FORM_QUESTION, COTTON_QUESTION, COTTON_SCOPE}
PRODUCT_QUESTIONS.update(_PART_QUESTIONS)
_NOTEBOOK_NOUN = re.compile(r"\bтетрад(?:ь|и|ка|ки)\b")
PRODUCT_QUESTIONS.update({_KNIFE_MATERIAL, _KNIFE_BLADE, _MIXED_COMPOSITION, _MIXED_RATIO, _8215_COMPOSITION, _CUTLERY_BASE,
                          _CUTLERY_VERIFY_MATERIAL, _CUTLERY_DIFFERENT_METALS})
# In a phrase such as "обложка для школьной тетради", the noun names the
# intended use of another item. A leading "для занятий" describes context
# and does not govern the later "тетрадь".
_NOTEBOOK_MODIFIERS = r"(?:[а-я]+(?:ая|яя|ые|ие|ой|ей|ых|их|ую|юю|ого|его|ым|им)\s+)*"
_GOVERNED_NOTEBOOK = re.compile(
    rf"\b(?:для|к|об|о|из|от|у)\s+{_NOTEBOOK_MODIFIERS}тетрад(?:и|ей|ям|ях|ки|ок|кам|ках)\b|"
    rf"\b(?:на|под|в|про)\s+{_NOTEBOOK_MODIFIERS}тетрад(?:ь|и|ки|ку)\b"
)


def _names_notebook(text: str) -> bool:
    return bool(_NOTEBOOK_NOUN.search(_GOVERNED_NOTEBOOK.sub(" ", _search_text(text))))


def _cover_product_label(label: str) -> bool:
    # A dedicated heading may identify all of its children. A list naming
    # covers beside unrelated products does not identify each child as a cover.
    label = _search_text(label).strip(" :")
    return bool(re.fullmatch(r"обложк[а-я]*", label) or re.match(r"^обложк[а-я]*\s+для\b", label))


def _notebook_category(text: str) -> str | None:
    """Translate confirmed page characteristics into search words, never a tariff code."""
    normalized = _search_text(text)
    writing_pages = bool(re.search(r"\b(?:разлиновк|разлинован|чисты[ех]|пусты[ех]|в (?:линейку|клетку))", normalized))
    writing_use = bool(re.search(r"\b(?:запис|письм)", normalized))
    exercises = bool(re.search(r"\b(?:задани|упражнен)", normalized))
    printed = bool(re.search(r"\b(?:печатн|напечатан|типографск)", normalized))
    bound = bool(re.search(r"\b(?:сброшюр|брошюр|переплет)", normalized))
    publication = bool(re.search(r"\b(?:пособи|издани|книг|сборник|брошюр)", normalized))
    pictures = bool(re.search(r"\b(?:картинк|рисунк|иллюстрац)", normalized))
    if normalized in {"детская книга-картинка", "детские книги-картинки"}:
        return "книги-картинки"
    copied_letters = "образц" in normalized and "написани" in normalized and "копирован" in normalized
    if (writing_pages and writing_use or copied_letters) and not exercises and not pictures:
        return "тетради"
    if publication and printed and exercises and bound and not writing_pages and not pictures:
        return "печатные книги сброшюрованные"
    return None


def _needs_book_form(terms: list[str], description_terms: list[str]) -> bool:
    # Audience, medium and age alone do not distinguish a reading book from
    # a picture or coloring book. An explicit clarification can supply the form.
    book = {"книг", "книжк"}
    audience = {"дет", "детск", "детям", "детьм", "подростк", "подростков"}
    general = book | audience | {"бумажн", "печатн", "издан", "лет", "год", "возраст"}
    words = set(terms)
    return bool(book & words and audience.intersection([*terms, *description_terms]) and words <= general)


def _find_candidates(store: TnvedRecoveryStore, description: str, clarification: str = "", index=None) -> tuple[list[dict], bool, str | None]:
    if index is not None:
        # An explicit number may identify the same seat as a restored choice.
        # It is a proposal only, never proof of supply or intended use.
        if not clarification.strip() and re.fullmatch(r"[0-9]{4}\s?[0-9]{2}\s?[0-9]{3}\s?[0-9]", description.strip()):
            code = "".join(description.split())
            direct = [row for row in (*index.vehicle_seats, *index.seat_parts) if row["code"] == code]
            if len(direct) == 1 and (not index.sources or code in index.sources):
                return [{**direct[0], "needs_branch": True}], False, None
        seat_floor = index.seat_floor_candidates(description, clarification)
        if seat_floor is not None:
            matches, question = seat_floor
            return matches, False, question
        cutlery = index.cutlery_set_candidates(description, clarification)
        if cutlery is not None:
            matches, question = cutlery
            return matches, False, question
        single_cutlery = index.single_cutlery_candidates(description, clarification)
        if single_cutlery is not None:
            matches, question = single_cutlery
            return matches, False, question
        # Keep a separately documented composition attached to its own article.
        composition = index.invoice_composition(description, clarification)
        if composition is not None:
            matched, question = composition
            return matched, False, question
    if index is not None:
        tyre = index.tyre_candidates(description, clarification)
        if tyre is not None:
            rows, question = tyre
            return rows, False, question
    beverage = index.beverage_candidates(description, clarification) if index is not None else None
    if beverage is not None:
        matches, notice = beverage
        return matches, False, notice
    textile = index.textile_candidates(description, clarification) if index is not None else None
    if textile is not None:
        matches, notice = textile
        return matches, False, notice
    dairy = index.dairy_candidates(description, clarification) if index is not None else None
    if dairy is not None:
        matches, notice = dairy
        return matches, False, notice
    food = index.fruit_candidates(description, clarification) if index is not None else None
    if food is not None:
        matches, notice = food
        return matches, False, notice
    if _search_text(clarification).strip(" .") in {"ни одно", "ни одного", "ни одно изделие", "только часть", "все изделия"}:
        # These replies describe the scope within a set, not a new subject
        # to search for across the catalogue.
        return [], False, PRODUCT_KIND_QUESTION
    source_text = _search_text(description)
    fabric_text = source_text + " " + _search_text(clarification)
    if _FABRIC_SUBJECT.search(_GOVERNED_FABRIC.sub(" ", source_text)) and re.search(r"\bхлоп(?:чатобумажн|ков|ок\b|ка\b)", fabric_text):
        return _cotton_candidates(store, fabric_text)
    subject_text = _GOVERNED_NOTEBOOK.sub(" ", source_text)
    mentions_notebook_as_use = source_text != subject_text and not _names_notebook(description)
    source_terms = _terms(subject_text)
    # In a locative statement "X, used in Y", the product and the actual
    # relation "in Y" carry the classification facts. The source may say
    # "intended for installation in Y"; keep the locative check below.
    purpose_text = re.sub(r"\b(?:используем|применяем)[а-я]*\s+(?=в(?:о)?\s+)", "", _search_text(clarification))
    answer_terms = _terms(purpose_text)
    # A description of pages can settle the form of a notebook only
    # when the invoice itself identifies that article.
    is_notebook = _names_notebook(description)
    cover = ("обложк" in source_terms and mentions_notebook_as_use) or _cover_product_label(description)
    notice = _description_notice(description) or _description_notice(clarification)
    if notice:
        return [], False, notice
    notebook_category = None
    if is_notebook:
        notebook_category = _notebook_category(clarification or description)
        if not notebook_category:
            return [], False, NOTEBOOK_FORM_QUESTION
    category = _terms(notebook_category) if notebook_category else answer_terms
    # The original ambiguous noun also appears in lists of stationery. Once
    # the user identifies the form, search only for that form in the catalog.
    description_terms = [] if notebook_category else source_terms
    if _needs_book_form(category or description_terms, description_terms):
        return [], False, BOOK_FORM_QUESTION
    if not is_notebook and context_only(description) and (not clarification or context_only(clarification)):
        return [], False, PRODUCT_KIND_QUESTION
    if index is not None and not (is_notebook or cover or mentions_notebook_as_use):
        named_item = index.item_with_purpose(description, clarification)
        if named_item is not None:
            return named_item, False, None if named_item else PRODUCT_KIND_QUESTION
        branches = index.trade_candidates(description, clarification)
        if branches is not None:
            return branches, False, None if branches else PRODUCT_KIND_QUESTION
        if index.needs_product_name(description):
            if not clarification or index.needs_product_name(clarification):
                return [], False, PRODUCT_KIND_QUESTION
            matches, truncated = index.refine_product(clarification, description)
            return matches, truncated, None if matches else PRODUCT_KIND_QUESTION
        branch = index.confirmed_branch(description, clarification)
        if branch is not None:
            return branch, False, None if branch else PRODUCT_KIND_QUESTION
        if clarification:
            matches, truncated = index.refine_product(description, clarification)
            return matches, truncated, None if matches else PRODUCT_KIND_QUESTION
        matches, truncated = index.search(description, limit=len(index.rows))
        # An operation named in a single field is still not an article.
        # Keep proven catalogue synonyms, but never an inferred use alone.
        matches = [r for r in matches if index.names_article(description, r)]
        if matches:
            if index.needs_branch_choice(description, matches):
                matches = [{**m, "needs_branch": True} for m in matches]
            return matches, truncated, None
        return [], False, PRODUCT_KIND_QUESTION
    # A text-only reader can still resolve an explicitly supplied product
    # category. A modifier alone must keep the original words mandatory.
    if not notebook_category:
        if clarification and (context_only(clarification) or index is not None and not cover):
            if not description_terms:
                return [], False, PRODUCT_KIND_QUESTION
            category = list(dict.fromkeys([*description_terms, *category]))
    terms = list(dict.fromkeys([*category, *description_terms]))
    if not terms or len(category or terms) > 8 or (clarification and not category):
        return [], False, PRODUCT_KIND_QUESTION
    # A word missing from the tree may be the product itself, anywhere in the
    # description. Matching only known modifiers cannot establish its category.
    required = set(category or (terms if index is not None else []))
    # In a supplied clarification, "в переплёте" describes the product's form.
    # Matching the noun in a list of separate goods (e.g. "съёмные переплёты")
    # does not establish that form. Match the stated relation as well as the word.
    locative = [
        re.compile(r"\b(?:в|во)\s+" + re.escape(term))
        for word in re.findall(r"\b(?:в|во)\s+([а-яa-z]{3,})\b", _search_text(clarification))
        for term in _terms(word)
    ]
    pages = []
    for term in terms[:8]:
        page = store.search_page(term, limit=200)
        if not page["total"] and (not category or term in required):
            return [], False, PRODUCT_KIND_QUESTION
        pages.append((term, page))
    active_terms = [term for term, page in pages if page["total"]]
    scored = {}
    best = 0
    for _, page in pages:
        for item in page["results"]:
            code = item.get("code") or ""
            if item["kind"] != "coded" or not re.fullmatch(r"[0-9]{10}", code) or code in scored:
                continue
            # The first label is the chapter title. It can list unrelated kinds
            # of goods and cannot establish a characteristic of every leaf.
            # The actual notebook leaf bears this label. A heading listing
            # notebooks alongside pads and binders does not qualify its siblings.
            if notebook_category == "тетради" and _terms(item["label"]) != category:
                continue
            product_path = item["path"][1:] or [item["label"]]
            if cover and not any(_cover_product_label(label) for label in product_path):
                continue
            if mentions_notebook_as_use and _names_notebook(item["label"]):
                continue
            positive_path = " ".join(_positive_label(label) for label in product_path)
            if any(not phrase.search(positive_path) for phrase in locative):
                continue
            words = re.findall(r"[а-яa-z]+", positive_path)
            matched = {term for term in active_terms if any(word.startswith(term) for word in words)}
            if not matched or not required.issubset(matched) or store.has_children(code):
                continue
            score = len(matched)
            scored[code] = (score, {"code": code, "label": item["label"], "path": item["path"]})
            best = max(best, score)
    matches = [item for score, item in scored.values() if score == best]
    matches.sort(key=lambda row: row["code"])
    # Every candidate satisfies every explicit category term. One complete
    # category page covers the whole intersection, even if a modifier is common.
    complete = {term for term, page in pages if page["total"] and not page["has_more"]}
    omitted_pages = any(page["has_more"] for _, page in pages)
    all_best_covered = bool(complete & required) or (bool(complete) and best == len(active_terms))
    partial = omitted_pages and not all_best_covered
    limited = partial or len(matches) > 40 or len(terms) > 8
    return matches[:40], limited, None if matches else PRODUCT_KIND_QUESTION


def find_candidates(store: TnvedRecoveryStore, description: str, clarification: str = "", index=None):
    matches, limited, notice = _find_candidates(store, description, clarification, index)
    if matches:
        matches = exclude_unconfirmed_seat_floor(matches, description)
        matches = exclude_unrelated_tyres(matches, description, clarification)
        matches = exclude_unrelated_cutlery_sets(matches, description)
        matches = exclude_unconfirmed_single_cutlery(matches, description)
        matches = exclude_unconfirmed_fixed_knives(matches, description)
        if not matches:
            return [], limited, PRODUCT_KIND_QUESTION
    if index is not None:
        # Homonymous leaves in separate physical branches require an answer
        # about the parent even when the trade name is a verbatim leaf label.
        homonyms = {}
        for row in matches:
            name = row["label"].strip(" :").casefold()
            if name not in {"прочие", "прочий", "прочая", "прочее"}:
                homonyms.setdefault(name, set()).add(tuple(row["path"][:-1]))
        ambiguous = {name for name, parents in homonyms.items() if len(parents) > 1}
        if ambiguous:
            title = description.casefold().strip(" :")
            if title in ambiguous:
                matches = [row for row in matches if row["label"].casefold().strip(" :") == title]
            matches = [{**row, "needs_branch": True} for row in matches]
        matches = index.require_intended_use(matches, description, clarification)
    return matches, limited, notice


def _use_question(candidates, scope):
    if not candidates or any(row.get("intended_use") for row in candidates):
        return None
    pair = candidates[0].get("purpose_pair")
    if not pair or any(row.get("purpose_pair") != pair for row in candidates):
        return None
    listed, other, label = pair
    available = {row["code"] for row in candidates}
    choices = []
    for code, decision, text in ((listed, "listed", "Подтверждено указанное назначение"),
                                 (other, "other", "Подтверждено другое назначение"),
                                 (None, "unknown", "Назначение не установлено")):
        if code is None or code in available:
            value = hashlib.sha256(("intended-use:" + scope + ":" + listed + ":" + other + ":" + label + ":" + decision).encode()).hexdigest()[:24]
            choices.append({"code": code, "decision": decision, "value": value, "label": text})
    question = {"kind": "intended_use", "text": "Какое назначение подтверждено для этой строки инвойса?",
                "explanation": f"В официальной позиции указано «{label}». Сверьте назначение по документации изготовителя.",
                "options": [{"value": c["value"], "label": c["label"]} for c in choices]}
    return label, choices, question


def _groups(candidates: list[dict]) -> dict[str, list[dict]]:
    if len(candidates) == 1 and candidates[0].get("needs_branch"):
        path = " › ".join(candidates[0]["path"][1:])
        return {path: candidates}
    if len(candidates) < 2:
        return {}
    for depth in range(max(len(c["path"]) for c in candidates)):
        groups = {}
        for candidate in candidates:
            path = candidate["path"]
            label = path[depth] if depth < len(path) else path[-1]
            groups.setdefault(label, []).append(candidate)
        if len(groups) > 1:
            return groups
    return {}


def _option(label: str, codes: list[dict], scope: str) -> str:
    # Include the branch membership so an answer from a different question fails.
    signature = json.dumps([scope, label, [c["code"] for c in codes]], ensure_ascii=False)
    return hashlib.sha256(signature.encode()).hexdigest()[:24]


def narrow_candidates(candidates: list[dict], answers: list[str], *, purpose_scope: str = "") -> tuple[list[dict], dict | None]:
    groups = _groups(candidates)
    for i, answer in enumerate(answers):
        purpose = _use_question(candidates, purpose_scope)
        if purpose:
            label, choices, _ = purpose
            choice = next((c for c in choices if c["value"] == answer), None)
            if choice is None or i + 1 != len(answers):
                raise HTTPException(422, "Ответ не соответствует назначению этой позиции.")
            recorded = {"decision": choice["decision"], "source_label": label}
            if choice["code"] is None:
                return [], {"kind": "unresolved_use", "text": "Назначение не установлено. Код остаётся открытым.",
                            "options": [], "intended_use": recorded}
            picked = next(row for row in candidates if row["code"] == choice["code"])
            return [{**picked, "needs_branch": False, "intended_use": recorded}], None
        chosen = next((group for label, group in groups.items() if _option(label, group, purpose_scope) == answer), None)
        if chosen is None:
            raise HTTPException(422, "Ответ не соответствует текущей развилке справочника.")
        if len(candidates) == 1 and candidates[0].get("needs_branch"):
            # The final question quotes the entire source path, including any
            # conditions below the material branch and the purpose of the product.
            candidates = [{**chosen[0], "needs_branch": False}]
        else:
            candidates = chosen
        groups = _groups(candidates)
    purpose = _use_question(candidates, purpose_scope)
    if purpose:
        return candidates, purpose[2]
    question = None
    if groups:
        shared = []
        for labels in zip(*(candidate["path"] for candidate in candidates)):
            if len(set(labels)) != 1:
                break
            shared.append(labels[0])
        context = shared[-1].rstrip(":") if shared else ""
        prompt = f"Какое описание подходит внутри ветви «{context}»?" if context else "Какая ветвь справочника описывает товар?"
        question = {
            "text": ("Соответствует ли товар всем признакам этой позиции по сведениям изготовителя?"
                     if len(candidates) == 1 else prompt),
            "options": [{"value": _option(label, codes, purpose_scope), "label": label} for label, codes in groups.items()],
        }
        if len(candidates) == 1 and candidates[0].get("branch_explanation"):
            question["explanation"] = candidates[0]["branch_explanation"]
    return candidates, question


# Exact header aliases bind supplementary values to the same worksheet/row
# selected by the standard extractor. An ambiguous column supplies no value.
_INVOICE_HEADERS = {
    "quantity": {"количество", "кол-во", "qty", "qty.", "quantity", "order qty", "q'ty", "数量", "кол-во товара", "количество товара"},
    "unit": {"единица", "единица измерения", "ед. изм.", "unit", "uom", "ед", "ед.", "ед. изм", "单位", "單位", "计量单位", "unit of measure", "unit of measurement"},
    "unit_price": {"цена", "цена за единицу", "цена за ед.", "unit price", "u/price", "单价"},
    "line_total": {"сумма", "сумма строки", "стоимость строки", "line total", "amount", "total price", "金额"},
    "currency": {"валюта", "код валюты", "currency", "currency code", "币种"},
}


def _source_decimal(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    text = str(value).strip().replace(",", ".")
    if len(text) > 40 or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        return None
    return format(Decimal(text), "f")


def _source_quantity(value) -> float | None:
    number = _source_decimal(value)
    if number is None:
        return None
    exact = Decimal(number)
    if not 0 < exact <= 2**53 - 1:
        return None
    # SQLite REAL and browser numbers must round-trip to the same source value.
    parsed = float(exact)
    return parsed if Decimal(str(parsed)) == exact else None


def invoice_source_fields(file, line_numbers: set[int]) -> dict[int, dict]:
    """Recover only unambiguous source cells; formula and missing amounts stay unknown."""
    if not line_numbers:
        return {}
    book = load_workbook(file, read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.worksheets[0]
        rows = sheet.iter_rows(max_row=max(line_numbers) + 1, values_only=True)
        header = [" ".join(str(cell or "").lower().replace("_", " ").split()) for cell in next(rows, ())]
        columns = {}
        for key, names in _INVOICE_HEADERS.items():
            matches = [i for i, name in enumerate(header) if name in names]
            if matches:
                columns[key] = matches[0] if len(matches) == 1 else None
        records = {}
        for number, cells in enumerate(rows, 1):
            if number not in line_numbers:
                continue
            values = {k: cells[i] if i is not None and i < len(cells) else None for k, i in columns.items()}
            currency = values.get("currency")
            unit = values.get("unit")
            records[number] = {
                "unit_price": _source_decimal(values.get("unit_price")),
                "line_total": _source_decimal(values.get("line_total")),
                "currency": currency.strip().upper() if isinstance(currency, str) and re.fullmatch(r"[A-Za-z]{3}", currency.strip()) else None,
            }
            records[number]["quantity"] = _source_quantity(values.get("quantity"))
            records[number]["unit"] = unit.strip() if isinstance(unit, str) and not unit.startswith("=") else ""
            records[number]["quantity_confirmed_source"] = int(records[number]["quantity"] is not None)
        return records
    finally:
        book.close()


MAX_CLARIFICATION = 250
_USE_RECORD = "tariff.local-invoice-purpose.v1:"


_SELECTION_RECORD = "tariff.local-invoice-choice.v2:"


def _stored_detail(text, purpose, source=None, previous=None):
    if source or previous:
        metadata = {"clarification": text}
        if purpose:
            metadata["intended_use"] = purpose
        if source:
            metadata["selection_source"] = source
        if previous:
            metadata["previous_selection"] = previous
        return (_SELECTION_RECORD + json.dumps(metadata, ensure_ascii=False)).ljust(MAX_CLARIFICATION + 1)
    if not purpose:
        return text
    # Plain free text accepted by every historical invoice API is at most
    # 250 characters. Even a literal copy of the prefix and JSON cannot be
    # mistaken for a record. The same SQLite column remains covered by the seal.
    return (_USE_RECORD + json.dumps([text, purpose], ensure_ascii=False)).ljust(MAX_CLARIFICATION + 1)


def _read_detail(row):
    item = dict(row)
    text = item["clarification"]
    if len(text) > MAX_CLARIFICATION and text.startswith(_SELECTION_RECORD):
        item.update(json.loads(text[len(_SELECTION_RECORD):]))
    elif len(text) > MAX_CLARIFICATION and text.startswith(_USE_RECORD):
        item["clarification"], item["intended_use"] = json.loads(text[len(_USE_RECORD):])
    return item


class PilotDrafts:
    """One DB per pilot process, inside its TemporaryDirectory. No global product DB."""

    def __init__(self, scratch: Path):
        self.path = scratch / "invoice-drafts.sqlite"
        self.backup = None
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE draft_lines (
                owner TEXT NOT NULL, draft_id TEXT NOT NULL, line INTEGER NOT NULL,
                description TEXT NOT NULL, quantity REAL, unit TEXT NOT NULL,
                selected_code TEXT, clarification TEXT NOT NULL DEFAULT '',
                unit_price TEXT, line_total TEXT, currency TEXT, quantity_confirmed_source INTEGER NOT NULL DEFAULT 0
                CHECK(quantity_confirmed_source IN (0,1)), PRIMARY KEY (owner,draft_id,line))""")
            db.commit()

    @contextmanager
    def _write(self, owner, draft_id):
        try:
            with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
                if self.backup:
                    self.backup.attach(db)
                yield db
                if self.backup:
                    self.backup.save(db, owner, draft_id)
        except (sqlite3.Error, OSError, ValueError) as error:
            if self.backup:
                raise HTTPException(503, "Не удалось сохранить черновик с его локальной резервной копией.") from error
            raise

    def create(self, owner: str, rows: list[dict]) -> dict:
        if not rows:
            raise HTTPException(422, "В инвойсе не найдены строки с описанием товара.")
        if len(rows) > 200:
            raise HTTPException(422, "Локальный инвойс поддерживает до 200 товарных строк.")
        draft_id = uuid.uuid4().hex
        with self._write(owner, draft_id) as db:
            db.executemany("""INSERT INTO draft_lines
                (owner,draft_id,line,description,quantity,unit,unit_price,line_total,currency,quantity_confirmed_source)
                VALUES (?,?,?,?,?,?,?,?,?,?)""", (
                (owner, draft_id, r["line"], r["description"], r["quantity"], r["unit"],
                 r.get("unit_price"), r.get("line_total"), r.get("currency"), r.get("quantity_confirmed_source", 0)) for r in rows
            ))
        return self.read(owner, draft_id)

    def saved(self, owner: str, offset: int, limit: int) -> dict:
        if self.backup is None:
            return {"items": [], "next_offset": None}
        with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT d.draft_id, substr(d.description,1,140), grouped.lines
                                 FROM (SELECT MIN(rowid) AS first_row, COUNT(*) AS lines FROM draft_lines
                                       WHERE owner=? GROUP BY draft_id) AS grouped
                                 JOIN draft_lines d ON d.rowid=grouped.first_row
                                 ORDER BY d.rowid DESC LIMIT ? OFFSET ?""", (owner, limit + 1, offset)).fetchall()
        return {"items": [{"draft_id": key, "first_description": text, "line_count": n} for key, text, n in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None}

    def read(self, owner: str, draft_id: str) -> dict:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            lines = db.execute("""SELECT line,description,quantity,unit,selected_code,clarification,unit_price,line_total,currency,quantity_confirmed_source FROM draft_lines
                                  WHERE owner=? AND draft_id=? ORDER BY line""", (owner, draft_id)).fetchall()
        if not lines:
            raise HTTPException(404, "Черновик не найден в этом локальном запуске.")
        return {"draft_id": draft_id, "lines": [_read_detail(row) for row in lines]}

    def line(self, owner: str, draft_id: str, number: int) -> dict:
        for row in self.read(owner, draft_id)["lines"]:
            if row["line"] == number:
                return row
        raise HTTPException(404, "Строка инвойса не найдена.")

    def choose(self, owner: str, draft_id: str, number: int, code: str | None, clarification: str, intended_use=None, *, source=None, previous=None, expected=None) -> dict:
        with self._write(owner, draft_id) as db:
            if expected is not None:
                saved = db.execute("SELECT selected_code,clarification FROM draft_lines WHERE owner=? AND draft_id=? AND line=?",
                                   (owner, draft_id, number)).fetchone()
                if saved and saved != expected:
                    raise HTTPException(409, "Выбор строки уже изменился. Откройте инвойс ещё раз.")
            changed = db.execute("""UPDATE draft_lines SET selected_code=?,clarification=?
                                    WHERE owner=? AND draft_id=? AND line=?""", (code, _stored_detail(clarification, intended_use, source, previous), owner, draft_id, number))
            if not changed.rowcount:
                raise HTTPException(404, "Строка инвойса не найдена.")
        return self.read(owner, draft_id)
