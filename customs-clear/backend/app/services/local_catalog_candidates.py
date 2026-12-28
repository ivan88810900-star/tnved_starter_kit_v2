"""Read-only lexical retrieval across the accepted navigation paths."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3

from .normative_store import _SYNONYM_MAP


_STOP = frozenset("в во на по из к у с со от и для или при для the of with and".split())
_WORD = re.compile(r"[a-zа-яё]+", re.I)
_ENDING = re.compile(r"(иями|ями|ами|ого|его|ому|ему|ыми|ими|ая|яя|ое|ее|ые|ие|ый|ий|ой|их|ых|ую|юю|ую|ам|ям|ах|ях|ом|ем|ов|ев|ей|ы|и|у|ю|а|я|о|е|ь)$")
_GENERIC = frozenset("оборудование изделие товар материал образец комплект прибор набор деталь партия аппарат часть модель".split())
_IDENTIFIERS = re.compile(r"\b(?:арт(?:икул)?\.?|модель)\s*[:№#-]?\s*(?=[a-zа-я\d_-]*\d)[a-zа-я\d_-]+", re.I)
_NEGATION = re.compile(r"\b(?:не|нет|без|кроме|исключая|not|without|except)\b", re.I)


# A genitive adjective and an inflected property name describe a value, such
# as a weave or density. Neither supplies the noun that the value qualifies.
_PROPERTY_PHRASE = re.compile(
    r"(?:[а-я-]+(?:ого|его|ой|ей|ых|их)\s+)+"
    r"[а-я-]+(?:ения|ания|ости|ести|ины|оты|изны)$"
)
_ADJECTIVE = re.compile(r"(?:ая|ое|ые|ий|ый|ой|яя|ее|ие)$")


def _normalize_title(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split()).strip(" :")


_CUTLERY_SET = re.compile(
    r"(?:набор(?:ы)?|комплект(?:ы)?) (?:кухонных(?: или столовых)?|столовых(?: или кухонных)?) приборов\b"
)
_CUTLERY_STEEL = re.compile(r"(?:из )?(?:коррозионностойкой|нержавеющей) стали\b")
_SET_METAL = re.compile(
    r"(?:все (?:приборы|изделия) )?(?:(?P<steel>(?:из )?(?:коррозионностойкой|нержавеющей) стали)|"
    r"(?P<aluminium>из алюминия))\b"
)
_UNKNOWN_SET_COATING = re.compile(r"\bпокрытие (?:неизвестно|не указано)\.?$")
_CUTLERY_COATING = (
    "Какие изделия в наборе покрыты драгоценным металлом гальваническим способом "
    "по документам изготовителя: ни одно, только часть или все изделия? Сохраните в том же поле "
    "введённые сведения о составе и материале. Допишите ответ о покрытии или замените слова «покрытие неизвестно»."
)
_CUTLERY_MATERIAL = ("Укажите материал всех приборов и какие из них покрыты драгоценным металлом "
                     "гальваническим способом. Например: «все приборы из алюминия, без покрытия» "
                     "или «из коррозионностойкой стали, только часть».")
_CUTLERY_BASE = ("Из какого материала изготовлены сами приборы под покрытием? "
                 "Сохраните сведения о покрытии в том же уточнении, например «все приборы из алюминия, все изделия».")
_CUTLERY_VERIFY_MATERIAL = ("Уточните материал всех приборов по документам изготовителя. "
                            "Сохраните состав и уже указанное покрытие в том же поле. "
                            "Если материал одинаковый, укажите его для всего набора.")
_CUTLERY_DIFFERENT_METALS = ("В описании указаны разные материалы приборов. Требуется отдельная проверка "
                             "классификации набора по документам на его изделия. Сохраните указанный состав.")
_PRECIOUS_PLATING = r"драгоценным металлом гальваническим способом"
_8215_COMPOSITION = ("Подтвердите, какие приборы и в каком количестве поставляются одним набором. "
                     "Например: «один набор, 1 нож для масла и 1 нож для рыбы, все приборы из алюминия, без покрытия».")
_MIXED_COMPOSITION = ("Подтвердите поставку одним набором. Укажите число столовых ножей и количество "
                      "целых приборов каждого другого вида в одном наборе. "
                      "Например: «один набор, 1 столовый нож и 1 половник, "
                      "из нержавеющей стали, без покрытия».")
_MIXED_RATIO = ("Других приборов позиции 8215 в этом наборе меньше, чем столовых ножей позиции 8211. "
                "Условие примечания 3 к группе 82 не выполнено. Требуется отдельная проверка состава и поставки.")
_MIXED_SET = re.compile(r"(?:(?:один |смешанный )?набор(?: столовых приборов)?|комплект столовых приборов)\b")
_MIXED_COUNT = {"один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
                "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10}
_KNIFE_NOUN = r"нож(?:а|ей|и)?"
_SKIMMER_NOUN = r"шумов(?:ка|ки|ок)"
_SERVER_NOUN = r"лопат(?:ка|ки|ок|очка|очки|очек)"
_CAKE_SERVER_NOUN = _SERVER_NOUN + r" для торт(?:а|ов)"
_TONGS_NOUN = r"щипц(?:ы|ов)"
_SUGAR_TONGS_NOUN = _TONGS_NOUN + r" для сахара"
_MIXED_ARTICLES = (
    rf"(?P<table_knife>столов(?:ый|ых|ые) {_KNIFE_NOUN}|{_KNIFE_NOUN} столов(?:ый|ых|ые))|"
    rf"(?P<butter_knife>{_KNIFE_NOUN} для (?:сливочного )?масла)|(?P<fish_knife>{_KNIFE_NOUN} для рыбы)|"
    r"(?P<ladle>половник(?:а|и|ов)?)|(?P<spoon>лож(?:ка|ки|ек))|(?P<fork>вил(?:ка|ки|ок))|"
    rf"(?P<skimmer>{_SKIMMER_NOUN})|(?P<cake_server>{_CAKE_SERVER_NOUN})|"
    rf"(?P<sugar_tongs>(?:пар(?:а|ы)? щипцов для сахара|{_SUGAR_TONGS_NOUN}))"
)
_MIXED_QUANTITY = r"[1-9][0-9]{0,4}|" + "|".join(_MIXED_COUNT)
# Collective numerals describe whole sugar tongs. Keep them attached to
# that noun so they cannot supply a count for a different article.
_TONG_COUNTS = {"одни": 1, "двое": 2, "трое": 3, "четверо": 4}
_MIXED_ITEM_COUNT = _MIXED_QUANTITY + "|(?:" + "|".join(_TONG_COUNTS) + rf")(?= {_SUGAR_TONGS_NOUN}\b)"
_MIXED_ITEM = re.compile(r"(?:(?P<count>" + _MIXED_ITEM_COUNT + r") )?(?:" + _MIXED_ARTICLES + r")\b")
_COUNTED_UNSPECIFIED_ARTICLE = re.compile(
    rf"\b(?:{_MIXED_ITEM_COUNT}) (?:неизвестн(?:ый|ых|ые) )?(?:(?:прибор|предмет)(?:а|ов|ы)?|"
    rf"{_SERVER_NOUN}\b(?! для торт(?:а|ов)\b)|(?:пар(?:а|ы)? )?{_TONGS_NOUN}\b(?! для сахара\b))"
)
_MIXED_SUBJECT = re.compile(r"\b(?:" + _MIXED_ARTICLES + rf"|(?P<unspecified>{_KNIFE_NOUN}))\b")
# Consume at most one separator at a known boundary. A comma directly before
# a digit may begin a fractional count, so only spaced commas delimit such items.
_MIXED_SEPARATOR = re.compile(r"\s*(?:[:;]|,(?!\d))\s*|\s+")


def _set_item_count(item):
    count = item["count"]
    if not count:
        return None
    if count.isdecimal():
        return int(count)
    return _MIXED_COUNT.get(count) or _TONG_COUNTS.get(count)


def _cutlery_article_kinds(text):
    return [match.lastgroup for match in _MIXED_SUBJECT.finditer(text)]


def _mixed_facts(text, *, answer):
    """Consume the complete list; numbers apply to articles in one set only."""
    text = text.removesuffix(".").rstrip()
    joint = _MIXED_SET.match(text)
    remaining = text[joint.end():] if joint else text
    items = {}
    last_material = last_coating = None
    need_separator = joint is not None
    while remaining:
        if need_separator:
            sep = _MIXED_SEPARATOR.match(remaining)
            if sep is None:
                return None
            remaining = remaining[sep.end():]
        if remaining.startswith("и ") and items:
            remaining = remaining[2:]
            if not _MIXED_ITEM.match(remaining):
                return None
        if not remaining or not remaining[0].isalnum():
            return None
        match = _MIXED_ITEM.match(remaining)
        if match is None:
            if items and sep[0].isspace() and not remaining.startswith(("все ", "ни одно ", "часть ")):
                # An immediately attached property only describes this article.
                # It may contradict an explicit assertion about the whole set.
                last_material, last_coating, valid = _single_article_facts(remaining)
                if not valid or not (last_material or last_coating):
                    return None
                if last_material:
                    named_metal = _SET_METAL.match(remaining)
                    last_material = named_metal.lastgroup if named_metal else "unsupported"
                remaining = ""
            break
        kind = match.lastgroup
        if kind in items:
            return None
        items[kind] = _set_item_count(match)
        remaining = remaining[match.end():]
        need_separator = True
    material, coating, supported = _cutlery_facts(remaining, answer=answer)
    if not supported or (remaining and not (material or coating or _UNKNOWN_SET_COATING.fullmatch(remaining))):
        return None
    return bool(joint), items, material, coating, last_material, last_coating


def _unresolved_set_material(text, *, answer):
    """Keep composition and plating separate from ambiguous or component-specific metals."""
    text = text.removesuffix(".").rstrip()
    generic = re.search(r"(?:^|[,;]\s*)(?:все (?:изделия|приборы) )?"
                        r"(?:из металла|материал (?:неизвестен|не указан))(?=$|[,;])", text)
    if generic:
        facts = _mixed_facts(text[:generic.start()], answer=answer)
        suffix = text[generic.end():].lstrip(" ,;")
        metal, coating, valid = _cutlery_facts(suffix, answer=answer)
        if facts is not None and valid and not metal:
            packed, items, known_metal, known_coating, last_metal, last_coating = facts
            if known_metal or (known_coating and coating and known_coating != coating):
                return None
            return (packed, items, None, known_coating or coating, last_metal, last_coating), _CUTLERY_VERIFY_MATERIAL, set()
    joint = _MIXED_SET.match(text)
    body = text[joint.end():] if joint else text
    if joint:
        separator = _MIXED_SEPARATOR.match(body)
        if not separator:
            return None
        body = body[separator.end():]
    clauses = re.split(r"\s*(?:;|,(?!\d))\s*| и ", body)
    metals = {}
    counts = {}
    coating = None
    for i, clause in enumerate(clauses):
        item = _MIXED_ITEM.match(clause)
        if not item:
            _, coating, valid = _cutlery_facts(clause, answer=answer)
            if i == len(clauses) - 1 and valid and coating:
                break
            return None
        metal = _SET_METAL.fullmatch(clause[item.end():].strip())
        if item.lastgroup in metals or not metal:
            return None
        metals[item.lastgroup] = metal.lastgroup
        counts[item.lastgroup] = _set_item_count(item)
    if len(set(metals.values())) > 1:
        # Counts must agree with the other field. Uncounted article-level
        # specifications identify components, but never establish composition.
        items = counts if any(value is not None for value in counts.values()) else {}
        return (bool(joint), items, None, coating, None, None), _CUTLERY_DIFFERENT_METALS, set(metals)
    return None


_SINGLE_COUNT = _MIXED_QUANTITY + "|(?:" + "|".join(_TONG_COUNTS) + rf")(?= {_TONGS_NOUN}\b)"
_SINGLE_PREFIX = (rf"(?:(?P<count>{_SINGLE_COUNT}) (?:шт\.? )?)?"
                  r"(?:(?:отдельн(?:ый|ая|ые)|столов(?:ый|ая|ые)|чайная|десертная|кухонный) )*")
_SINGLE_ARTICLE = re.compile(_SINGLE_PREFIX + r"(?:" + _MIXED_ARTICLES + r")\b")
_UNQUALIFIED_TONGS = re.compile(_SINGLE_PREFIX + rf"(?P<tongs>(?:пар(?:а|ы)? )?{_TONGS_NOUN})\b")
_SUGAR_USE = re.compile(r"(?:щипцы )?для сахара(?=$|[,;:]| из | без )")
_ONE_ARTICLE_NOUN = re.compile(
    r"(?:ложка|вилка|половник|шумовка|лопат(?:ка|очка) для торт(?:а|ов)|нож для (?:рыбы|(?:сливочного )?масла))"
)
_SEPARATE_SUPPLY = re.compile(r"(?:отдельные (?:приборы|изделия)|поставляются отдельно)(?=$|[ ,;:])")


def _single_article_needs_supply(match):
    stated_count = _set_item_count(match)
    if stated_count is not None:
        return stated_count > 1
    noun = match[match.lastgroup]
    if match.lastgroup in {"tongs", "sugar_tongs"}:
        # The plural-only name refers to one implement, as does one pair.
        return noun.startswith(("пары ", "пар "))
    return not _ONE_ARTICLE_NOUN.fullmatch(noun)


def _stated_piece_count(facts):
    match = re.fullmatch(r"([1-9][0-9]{0,4}) шт\.?(?:[,;]\s*(.+))?", facts)
    return (int(match[1]), match[2] or "") if match else (None, facts)


_TABLE_KNIFE = re.compile(r"(?:(?:отдельный|один) )?(?:столовый нож|нож столовый)\b")
_FIXED_BLADE = re.compile(r"с фиксированным (?:режущим )?лезвием\b")
_KNIFE_BLADE = ("Уточните конструкцию столового ножа по документам. Для фиксированного лезвия "
                "укажите в одном ответе «с фиксированным лезвием» и материалы ручки и лезвия.")
_KNIFE_MATERIAL = ("Из чего изготовлены ручка и лезвие столового ножа? Например: "
                   "«ручка и лезвие из коррозионностойкой стали» или «ручка из дерева, лезвие из коррозионностойкой стали».")
_KNIFE_COMPONENT = re.compile(r"(ручка и лезвие|ручка|лезвие) из "
                             r"(нержавеющей стали|коррозионностойкой стали|дерева|пластмассы|пластика|углеродистой стали)")


def _knife_materials(text):
    parts = {}
    text = text.strip(" ,;:.")
    if not text:
        return parts
    clauses = [text] if _KNIFE_COMPONENT.fullmatch(text) else re.split(r"[,;]\s*| и (?=(?:ручка|лезвие) из )", text)
    for clause in clauses:
        match = _KNIFE_COMPONENT.fullmatch(clause.strip())
        if not match:
            return None
        for component in match[1].split(" и "):
            material = "stainless" if _CUTLERY_STEEL.fullmatch(match[2]) else match[2]
            if component in parts and parts[component] != material:
                return None
            parts[component] = material
    return parts


_SINGLE_COATING = ("Уточните покрытие самого отдельного прибора: «без покрытия» или "
                   "«покрыт драгоценным металлом гальваническим способом».")
_SINGLE_MATERIAL = ("Укажите в одном ответе материал самого прибора и его покрытие, "
                    "например «из коррозионностойкой стали, без покрытия».")
_SINGLE_SUPPLY = ("Как поставляются приборы: как отдельные изделия или как один набор? "
                  "Сохраните сведения о виде, материале и покрытии в том же поле. "
                  "Для отдельных изделий укажите, например, «отдельные приборы из алюминия, без покрытия».")
_SINGLE_SET_SUPPLY = ("Уточните состав одного набора по документам изготовителя: "
                      "какие изделия и в каком количестве поставляются вместе, их материал и покрытие.")
_SINGLE_TONGS_USE = ("Уточните назначение щипцов по документам изготовителя. Для сахарных щипцов "
                     "укажите «для сахара» и сохраните в том же поле материал и покрытие.")
_SINGLE_OTHER_METAL = re.compile(r"из (?:алюминия|алюминиевого сплава|латуни|меди)\b")


def _single_article_facts(text):
    text = text.strip(" ,;:–—.")
    material = None
    for pattern, kind in ((_CUTLERY_STEEL, "stainless"), (_SINGLE_OTHER_METAL, "other")):
        match = pattern.match(text)
        if match:
            # Different named metals may share a leaf, but contradict each
            # other if the invoice and its clarification identify different ones.
            material = match[0] if kind == "other" else kind
            text = text[match.end():].strip(" ,;:–—.")
            break
    if not text or text in {"покрытие неизвестно", "покрытие не указано", "неизвестно"}:
        return material, None, True
    if text in {"без покрытия", "без гальванического покрытия драгоценным металлом"} or re.fullmatch(
        rf"не покрыт[аоы]? {_PRECIOUS_PLATING}", text
    ):
        return material, "none", True
    if re.fullmatch(rf"покрыт[аоы]? {_PRECIOUS_PLATING}", text):
        return material, "plated", True
    return material, None, False


def _cutlery_facts(text, *, answer):
    """Only consume an asserted material and plating of the articles themselves."""
    text = text.strip(" ,;:–—.")
    stated = _SET_METAL.match(text)
    material = stated.lastgroup if stated else None
    if stated:
        text = text[stated.end():].strip(" ,;:–—.")
    if not text or text in {"неизвестно", "покрытие неизвестно", "покрытие не указано"}:
        return material, None, True
    if answer:
        short = {"ни одно": "none", "ни одного": "none", "ни одно изделие": "none",
                 "только часть": "some", "часть": "some", "часть изделий": "some",
                 "все": "all", "все изделия": "all"}
        if text in short:
            return material, short[text], True
    if text in {"без покрытия", "все изделия без покрытия", "все приборы без покрытия"} or re.fullmatch(
        rf"ни одно изделие не покрыто {_PRECIOUS_PLATING}", text
    ):
        return material, "none", True
    if re.fullmatch(rf"(?:только )?часть (?:изделий|приборов) покрыта {_PRECIOUS_PLATING}", text):
        return material, "some", True
    if re.fullmatch(rf"все (?:изделия|приборы) покрыты {_PRECIOUS_PLATING}", text):
        return material, "all", True
    return material, None, False


def _cutlery_set_path(row):
    path = row["path"]
    return len(path) >= 4 and path[2].casefold().startswith("наборы кухонных или столовых приборов")


def _fixed_knife_path(row):
    return (row["code"].startswith("8211") and len(row["path"]) >= 4
            and _normalize_title(row["path"][-2]) == "столовые ножи с фиксированными лезвиями")


def exclude_unrelated_cutlery_sets(rows, description):
    original = _normalize_title(description)
    if _CUTLERY_SET.match(original) or any(r.get("mixed_set_confirmed") for r in rows):
        return rows
    # General retrieval can match «сталь» through the material of a set.
    # An answer about plating cannot turn a single article into a set.
    explicit_code = re.sub(r"\s+", "", original)
    return [row for row in rows if not _cutlery_set_path(row) or row["code"] == explicit_code]


def exclude_unconfirmed_single_cutlery(rows, description):
    # A heading mentioning many articles can score well for one word («щипцы»)
    # even when the purpose, metal or plating of this product is unestablished.
    code = re.sub(r"\s+", "", description)
    return [row for row in rows if not row["code"].startswith("8215") or _cutlery_set_path(row)
            or row["code"] == code or row.get("single_cutlery_confirmed")]


def exclude_unconfirmed_fixed_knives(rows, description):
    code = re.sub(r"\s+", "", description)
    return [r for r in rows if not _fixed_knife_path(r) or r["code"] == code or r.get("fixed_blade_confirmed")]


def _composition_fact(text):
    normalized = _normalize_title(text.strip(" ."))
    parsed = re.fullmatch(r"(.+?)\s*[—–:=]\s*(\d{1,3}(?:[.,]\d+)?)\s*мас\.?\s*%", normalized)
    if parsed:
        return parsed[1].strip(), Decimal(parsed[2].replace(",", "."))
    return None


def _qualifier(normalized: str) -> bool:
    words = _words(normalized)
    return bool(
        _PROPERTY_PHRASE.fullmatch(normalized)
        or (":" not in normalized and re.match(r"^(?:из|для|с|со|без)\s+", normalized))
        or (len(words) >= 2 and all(_ADJECTIVE.search(word) for word in words))
    )


_CONTEXT_START = re.compile(
    r"^(?:для|при|из|без|с|со|в|во|на|под|к|по|от|путем|методом|способом|"
    r"назначение|применение|использование|материал(?=\s*[:—–-])|предназначен[а-я]*|используем[а-я]*|применяем[а-я]*|for|with|made of)\b"
)


def context_only(text: str) -> bool:
    """A standalone use, material or property cannot introduce a product."""
    name = _normalize_title(text).strip(" ,.;:-")
    return bool(_CONTEXT_START.match(name) or _qualifier(name))


def _product_words(text):
    name = _normalize_title(_IDENTIFIERS.sub(" ", text))
    if context_only(name):
        return []
    head = re.split(r"[,;()]|\b(?:для|из|при|на|под|от|в|во|с|со|по|к|for|with)\b", name, maxsplit=1)[0]
    return [w for w in _words(head) if w not in _GENERIC]


def _specific_title(text: str) -> str | None:
    """An official title can anchor a product; a bare qualifier cannot."""
    normalized = _normalize_title(text)
    words = _words(normalized)
    if len(words) < 2 or re.match(r"^(?:из|для|в|с|со|без|кроме|прочие)\b", normalized):
        return None
    if _qualifier(normalized) or all(word in _GENERIC for word in words):
        return None
    return normalized


def _stem(word: str) -> str:
    word = word.casefold().replace("ё", "е")
    stem = _ENDING.sub("", word)
    return stem if len(stem) >= 3 else word


def _words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.casefold().replace("ё", "е")) if w not in _STOP and len(w) >= 2]


_MATERIAL_ROLE = re.compile(r"(?:\bс\s+([а-яё-]+)\s+и\s+(?:с\s+)?)?\b([а-яё-]+)\s+из\s+", re.I)


def _material_roles(label: str):
    """Bind material terms to their named component within the same clause."""
    matches = list(_MATERIAL_ROLE.finditer(label))
    roles = {}
    for pos, match in enumerate(matches):
        end = matches[pos + 1].start() if pos + 1 < len(matches) else len(label)
        tail = label[match.end():end].split(";")[0]
        material = {_stem(w) for w in _words(tail)}
        for role in filter(None, match.groups()):
            roles.setdefault(_stem(role), set()).update(material)
    return roles


_USE_CLAUSE = re.compile(r",?\s+(?:используем[а-я]*|применяем[а-я]*|предназначенн[а-я]* для установки)\s+(?=во?\s)")


def _word_forms(word: str) -> set[str]:
    stem = _stem(word)
    forms = {stem}
    # Inflection can drop a fleeting vowel, and a noun can become a
    # relational adjective: замок/замки, мебель/мебельный, кухня/кухонный.
    if len(stem) >= 4 and stem.endswith(("ок", "ек", "ец")):
        forms.add(stem[:-2] + stem[-1])
    if stem.endswith("ьн"):
        forms.add(stem[:-2])
    if stem.endswith("онн"):
        forms.add(stem[:-3] + "н")
    return forms


def _subject_words(phrase: str) -> list[str]:
    main = re.split(r"[(),;]|\b(?:для|из|в|во|на|с|со|от|под)\b", phrase.casefold(), maxsplit=1)[0]
    return [w for w in _words(main) if not _ADJECTIVE.search(w)]


_FOOD_NOTE_SHA = "0d766331e83704cdaf0b260c4968e8e10cb2ee122261a1be1bacec4b8d332a37"
_FOOD_PROCESS = "Как обработаны плоды по сведениям изготовителя: свежие, сушёные или консервированные? Укажите также вид плода или сорт, если он известен."
_FOOD_PREPARATION = "Укажите заливку, добавки сахара и спирта, нетто-массу первичной упаковки и подтверждённое содержание сахара по дополнительному примечанию 2 к группе 20. Например: «сахар по доп. прим. 2: 8%»."
_FOOD_SUBJECT = "Уточните состав и вид самого продукта по документации изготовителя. Для смеси, сока, кожуры или другой переработки требуется собственная товарная позиция."
_FOOD_STATES = {k: re.compile(r"\b" + v) for k, v in {
    "fresh": "свеж", "dried": "сушен", "preserved": "консервирован"}.items()}
_FOOD_TRAITS = ("сладк", "столов", "султан", "коринк")
_FOOD_SUGAR = re.compile(r"\b(?:содержание\s+)?сахар(?:а)?\s+по\s+доп(?:олнительному)?\.?\s+прим(?:ечанию)?\.?\s*2(?:\s*\(а\))?\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*(?:мас\.?\s*)?%")
_FOOD_COMPOSITION = re.compile(r"\b(?:сахар|спирт)")
_FOOD_PACK = re.compile(r"\b(?:первичн[а-я]+\s+упаковк[а-я]*[\s,]*(?:нетто(?:[- ]масс[а-я]*)?|масс[а-я]*\s+нетто)\s*[:=]?\s*)(\d+(?:[,.]\d+)?)\s*(кг|г)\b")
_FOOD_FACTS = re.compile(
    r"\b(?:без\s+(?:добавок\s+сахара|спиртовых\s+добавок)|со?\s+(?:добавками\s+сахара|спиртовыми\s+добавками)|в\s+воде)\b"
    r"|\b(?:свеж[а-я]*|сушен[а-я]*|консервирован[а-я]*|сладк[а-я]*|столов[а-я]*|султан[а-я]*|коринк[а-я]*|сорт[а-я]*|целые|целый|целиком|дольк[а-я]*|плоды|плод|плодов)\b"
    r"|" + _FOOD_PACK.pattern)
_FOOD_EMPTY_NAMES = {"прочий", "прочие", "прочая", "прочее", "фрукты", "плоды", "ягоды", "плод", "скорлупе", "или"}


def _food_names(label: str) -> set[str]:
    clean = re.sub(r"\([^()]*\)", "", label.casefold())
    clean = re.sub(r"\b(?:включая|аналогичные|прочие аналогичные)\b.*", "", clean)
    terms = set()
    for part in re.split(r"[,;:]|\b(?:или|и)\b", clean):
        words = _words(part.strip())
        if words and words[0] not in _FOOD_EMPTY_NAMES and (not _ADJECTIVE.search(words[0]) or words[0] == "цитрусовые"):
            terms.add(_stem(words[0]))
    return terms


def _food_composition(rows, text, name):
    # Chapter 20, additional notes 2(a) and 3. Use a documented value
    # already expressed as sucrose by the prescribed method, never a label
    # claim or an unconverted reading. An actual addition is a separate fact.
    measures = list(_FOOD_SUGAR.finditer(text))
    if len(measures) != 1:
        return None
    sugar = Decimal(measures[0][1].replace(",", "."))
    if not 0 <= sugar <= 100:
        return None
    text = _FOOD_SUGAR.sub(" ", text)
    # The scope is in subheading ranges of the note, not the whole chapter.
    rows = [r for r in rows if "200820" <= r["code"][:6] <= "200880"
            or r["code"][:6] in {"200893", "200897", "200899"}]
    exceeds = sugar > (13 if name in {"ананас", "виноград"} else 9)
    # Keep sugar and alcohol independent. Unknown facts stay as questions
    # in the physical tree; conflicting declarations cannot select a leaf.
    for allowed, present, absent in (
        ("сахар", "с добавками сахара", "без добавок сахара"),
        ("спирт", "со спиртовыми добавками", "без спиртовых добавок"),
    ):
        yes = present in text or (allowed == "спирт" and "с спиртовыми добавками" in text)
        no = absent in text
        if yes and no:
            return None
        if allowed == "сахар":
            if exceeds:
                yes, no = True, False
            elif not (yes or no):
                return None
        if yes or no:
            found = []
            for row in rows:
                for level in row["path"][2:]:
                    clause = _normalize_title(level)
                    if not re.search(r"\b"+allowed, clause) or not re.search(r"содержащ|добавк", clause):
                        continue
                    if bool(re.search(r"\b(?:не содержащ|без\b)", clause)) == no:
                        found.append(row)
                    break
            rows = found
    quantities = list(_FOOD_PACK.finditer(text))
    if len(quantities) > 1:
        return None
    if not quantities:
        return None if re.search(r"\d|\b(?:нетто|упаковк|банка)", text) else rows
    q = quantities[0]
    if re.search(r"\d", text[:q.start()]+text[q.end():]):
        return None
    kg = Decimal(q[1].replace(",", ".")) / (1000 if q[2] == "г" else 1)
    if kg <= 0:
        return None
    found = []
    for row in rows:
        levels = " ".join(row["path"][2:]).casefold()
        boundary = re.search(r"(не более|не менее|более|менее)\s+(\d+(?:,\d+)?)\s*кг|\b(\d+(?:,\d+)?)\s*кг\s+или\s+(более|менее)", levels)
        if boundary:
            threshold = Decimal((boundary[2] or boundary[3]).replace(",", "."))
            relation = boundary[1] or ("не менее" if boundary[4]=="более" else "не более")
            if not {"не более":kg <= threshold, "не менее":kg >= threshold, "более":kg > threshold, "менее":kg < threshold}[relation]:
                continue
        found.append(row)
    return found


_DAIRY_FORM = "Уточните сам товар и приготовление: несгущённое питьевое молоко, сухое молоко в порошке или готовое мороженое. Для смеси укажите компоненты и их назначение."
_DAIRY_COMPOSITION = "Проверьте состав по документации изготовителя: молоко, замена молочных компонентов, добавление сахара и других подсластителей. Для детского питания уточните назначение отдельно."
_DAIRY_FAT = "Укажите одну подтверждённую массовую долю жира в готовом продукте, например «жирность 3,2%». Для мороженого укажите именно долю молочного жира."
_DAIRY_SIZE = "Укажите нетто-объём первичной упаковки жидкого молока или нетто-массу первичной упаковки порошка. Количество товара в строке инвойса — отдельное поле."

_FAT_VALUE = re.compile(r"\b(массовая\s+доля\s+(?:молочного\s+)?жира|(?:содержание|доля)\s+(?:молочного\s+)?жира|молочный\s+жир|жирность)\s*[:=]?\s*(\d+(?:[,.]\d+)?)\s*(?:мас\.?\s*)?%")
_DAIRY_PACKAGE = re.compile(r"\bпервичн[а-я]+\s+упаковк[а-я]*[,\s]*(?:нетто(?:[- ](?P<after>масс[а-я]*|объем[а-я]*))?|(?P<before>масс[а-я]*|объем[а-я]*)\s+нетто)\s*[:=]?\s*(?P<value>\d+(?:[,.]\d+)?)\s*(?P<unit>мл|л|кг|г)\b")
_DAIRY_ADDITIVES = re.compile(r"\b(без|с|со)\s+(?:добавлени[а-я]+\s+|добавк[а-я]+\s+)?сахар[а-я]*\s+(?:и|или)\s+(?:иных\s+|других\s+)?(?:подсластител[а-я]*|подслащивающих\s+веществ)\b")
_DAIRY_DESSERT = re.compile(r"\b(?:морожено[его]+|(?:фруктов|пищев)[а-я]+\s+лед)\b")
_DAIRY_MILK = re.compile(r"\bмолок[оауе]\b")
_DAIRY_POWDER = re.compile(r"\b(?:сух[а-я]*|порош(?:ок|ке|ка)|порошкообразн[а-я]*)\b")
_DAIRY_LIQUID = re.compile(r"\b(?:питьев[а-я]*|жидк[а-я]*|несгущенн[а-я]*)\b")
_DAIRY_LANGUAGE = re.compile(r"\b(?:молок[оауе]|молочн[а-я]*|коровь[а-я]*|питьев[а-я]*|жидк[а-я]*|несгущенн[а-я]*|пастеризованн[а-я]*|стерилизованн[а-я]*|ультрапастеризованн[а-я]*|сух[а-я]*|порош(?:ок|ке|ка)|порошкообразн[а-я]*|морожено[его]+|(?:фруктов|пищев)[а-я]+\s+лед|без\s+молочных\s+ингредиентов|обычн[а-я]*\s+назначения|(?:для\s+)?детского\s+питания|обычн[а-я]*|только)\b")
_DAIRY_BOUNDARY = re.compile(r"(не более|не менее|более|менее)\s+(\d+(?:,\d+)?)\s*(мас\.?\s*%|кг|г|л)(?![а-я])|\b(\d+(?:,\d+)?)\s*(мас\.?\s*%|кг|г|л)\s+или\s+(более|менее)")


def _dairy_value(value, unit):
    return Decimal(value.replace(",", ".")) / (1000 if unit in {"мл","г"} else 1)


def _dairy_fits(label, fat, size, sugar, child):
    """Evaluate every explicit condition on one actual navigation edge."""
    child_only = bool(re.search(r"детского питания|грудных детей", label))
    if "без добавления сахара" in label and sugar:
        return False
    limits = list(_DAIRY_BOUNDARY.finditer(label))
    if not limits and not (child_only or "без добавления сахара" in label or "содержащие молочные жиры" in label):
        return None
    for edge in limits:
        if edge[1]:
            op, amount, unit = edge[1], edge[2], edge[3]
        else:
            op, amount, unit = ("не менее" if edge[6]=="более" else "не более"), edge[4], edge[5]
        value = fat if "%" in unit else size
        limit = _dairy_value(amount, unit)
        if value is None or not {"более":value>limit, "менее":value<limit,
                                 "не более":value<=limit, "не менее":value>=limit}[op]:
            return False
    return child if child_only else True


def _dairy_branch(rows, level, fat, size, sugar, child):
    if not rows or all(len(r["path"])<=level for r in rows):
        return rows
    groups = defaultdict(list)
    for r in rows:
        if level < len(r["path"]):
            groups[_normalize_title(r["path"][level])].append(r)
    branches, residual = [], []
    for label, group in groups.items():
        if label in {"прочие","прочий","прочая","прочее"}:
            residual = group
            continue
        valid = _dairy_fits(label, fat, size, sugar, child)
        if valid is None:
            return []
        if valid:
            branches.append(group)
    if not branches and residual:
        branches.append(residual)
    return [row for group in branches for row in _dairy_branch(group, level+1, fat, size, sugar, child)]


_CURTAIN_SUBJECT = re.compile(r"\b(?:штор[ауы]?|портьер[ауы]?|занавес[ьи])\b")
_CLOTH_SUBJECT = re.compile(r"\b(?:ткань|ткани|полотно|материал)\b")
_TEXTILE_FORM = "Что поставляется: готовая внутренняя штора или ткань для её изготовления? Укажите обработку краёв, способ изготовления и состав."
_TEXTILE_ROLL = "Укажите ширину, наличие покрытия, вид и прочность нитей, массовую долю нетекстурированных полиэфирных комплексных нитей и отделку ткани."
_TEXTILE_COAT = "Укажите текстильную основу, полимер, пропитку или покрытие, видимость и стороны покрытия. Сверьте изгиб и исключения в примечании 2 к группе 59."
_TEXTILE_NOTES = {
    _TEXTILE_FORM: ("50", "bbf3618a251f6f77ba04ae264c655f195650c8fe1935c7a891e3a16738c89b96", 5, "Раздел XI · готовые изделия, примечание 7"),
    _TEXTILE_COAT: ("59", "9515bd420c1a050cbe436401d46c59e9e986ce2869af75ff3d917ebb46f9b0d4", 1, "Группа 59 · покрытие, примечания 1–3"),
}


_TYRE_STATE = ("Уточните по документам, в каком состоянии поставляется пневматическая резиновая шина: "
               "новая, восстановленная или бывшая в употреблении. Сам факт эксплуатации не подтверждает восстановление.")
_TYRE_USE = ("Для какого транспорта изготовлена шина? Укажите легковой автомобиль, автобус, "
             "грузовой автомобиль или другой конкретный вид транспорта.")
_TYRE_CONFLICT = "Уточните противоречащие друг другу характеристики шины по исходным документам."
_TYRE_SHAPE = "Уточните, является ли товар готовой пневматической резиновой шиной. Для деталей и других конструкций применяются другие ветви."
_TYRE_SIZE = "Уточните один типоразмер поставляемой шины по маркировке или документам."
_TYRE_LOAD = ("Какой один индекс нагрузки указан для поставляемой шины? Введите, например, "
              "«индекс нагрузки 121» по маркировке или документам. Для двойного обозначения "
              "уточните применимое значение у изготовителя.")
_TYRE_QUESTIONS = {_TYRE_STATE, _TYRE_USE, _TYRE_CONFLICT, _TYRE_SHAPE, _TYRE_SIZE, _TYRE_LOAD}
# A metric radial marking specifies section width, aspect ratio and nominal
# rim diameter in inches. It says nothing about condition, vehicle or load.
_TYRE_SIZE_PATTERN = re.compile(
    r"(?<![\w/.,+–—-])(?:(?:типоразмер|размер)\s*[:=]?\s*)?"
    r"(?P<width>[1-9][0-9]{2})\s*/\s*(?P<aspect>[1-9][0-9])\s*[rр]\s*"
    r"(?P<rim>[1-9][0-9](?:[.,][0-9])?)(?![\w/%+–—-]|[.,][0-9])"
)
_TYRE_RIM_LIMIT = re.compile(r"с посадочным диаметром не более (\d+(?:[.,]\d+)?) дюймов")
_TYRE_LOAD_LABEL = r"\b(?:с\s+индексом|индекс)\s+нагрузки\b"
# Accept a conservative subset of explicitly labelled whole-number markings.
# Wider or composite designations require the manufacturer's clarification.
_TYRE_LOAD_MARK = re.compile(_TYRE_LOAD_LABEL + r"\s*[:=]?\s*(0|[1-9][0-9]?|1[0-9]{2})"
                             r"(?![\w/%+–—-]|[.,]\s*[0-9])")
_TYRE_LOAD_UNKNOWN = re.compile(_TYRE_LOAD_LABEL + r"\s*[:=]?\s*(?:неизвестен|не указан|не установлен)\b")
_TYRE_SPEED = re.compile(r"\bиндекс\s+скорости\s*[:=]?\s*[a-z]\b")
_TYRE_LOAD_LIMIT = re.compile(r"с индексом нагрузки (не более|более) ([0-9]+)")
_TYRE_NOUN = re.compile(r"\b(?:автошин[ауы]?|шин[ауы]|покрышк[аиу])\b")
_TYRE_STATES = {
    "new": r"\bнов(?:ая|ые|ую|ых)\b",
    "retreaded": r"\bвосстановленн[а-я]*\b|\bпосле восстановления\b|\bвосстановлен(?:а|ы)\b",
    "used": r"\bб[ /.-]*у\b|\b(?:бывш[а-я]*|был[аи]?) в (?:употреблении|эксплуатации)\b",
}
_TYRE_USES = {
    "passenger": r"\b(?:легков[а-я]* (?:автомобил|машин|шин|покрышк)[а-я]*|легковуш[а-я]*|"
                 r"спортивн[а-я]* автомобил[а-я]*|грузопассажирск[а-я]* (?:автомобил[а-я]*[- ]+)?фургон[а-я]*)\b",
    "commercial": r"\b(?:автобус[а-я]*|грузовик[а-я]*|грузов[а-я]* (?:автомобил|транспорт|машин|шин|покрышк)[а-я]*|перевозк[аиу] грузов)\b",
    "aircraft": r"\b(?:авиационн[а-я]*|воздушн[а-я]* суд[а-я]*|самолет[а-я]*|вертолет[а-я]*)\b",
    "motorcycle": r"\bмотоцикл[а-я]*\b",
    "bicycle": r"\bвелосипед[а-я]*\b",
}
_TYRE_LABELS = {"passenger": "для легковых автомобилей", "commercial": "для автобусов",
                "aircraft": "для использования на воздушных судах", "motorcycle": "для мотоциклов",
                "bicycle": "для велосипедов"}
_TYRE_HOMONYM = re.compile(r"\b(?:электрическ|электротехнич|токопровод|распределительн|медицинск|"
                           r"ортопедическ|стоматолог|иммобилизац|интерфейс|компьютерн|медн|железнодорожн)")
# A naked word match does not prove that a vehicle is the destination of the
# tyre. Consume the supported product, condition and intended-use phrases.
# Other content can describe a different article, an intermediary or a doubt.
_TYRE_DESCRIPTION_WORDS = re.compile(
    r"\b(?:пневматическ|резинов|автомобильн|зимн|летн|всесезонн)[а-я]*\b|"
    r"\b(?:для|из|и|или|городского|городских|затем|впоследствии)\b")
_TYRE_NEGATIVE = re.compile(r"\b(?:невосстановленн[а-я]*|не восстановлен[а-я]*|без восстановления)\b")
_TYRE_UNKNOWN = re.compile(r"\b(?:назначение|состояние|восстановление|способ обработки) "
                           r"(?:неизвест[а-я]*|не (?:подтвержден[а-я]*|установлен[а-я]*))\b")


def _tyre_size_facts(text):
    sizes = {(m["width"], m["aspect"], Decimal(m["rim"].replace(",", ".")))
             for m in _TYRE_SIZE_PATTERN.finditer(text)}
    return _TYRE_SIZE_PATTERN.sub(" ", text), sizes


def _tyre_load_facts(text):
    text = _TYRE_SPEED.sub(" ", text)
    unknown = bool(_TYRE_LOAD_UNKNOWN.search(text))
    text = _TYRE_LOAD_UNKNOWN.sub(" ", text)
    values = {int(match[1]) for match in _TYRE_LOAD_MARK.finditer(text)}
    return _TYRE_LOAD_MARK.sub(" ", text), values, unknown


def _tyre_load_branch(rows, load_index):
    if len(rows) != 2 or rows[0]["path"][:-1] != rows[1]["path"][:-1]:
        return rows
    bounds = {}
    for row in rows:
        match = _TYRE_LOAD_LIMIT.fullmatch(row["label"])
        if not match:
            return rows
        bounds[match[1]] = (int(match[2]), row)
    if set(bounds) != {"не более", "более"} or bounds["не более"][0] != bounds["более"][0]:
        return rows
    return [bounds["не более" if load_index <= bounds["не более"][0] else "более"][1]]


def _tyre_rim_branch(rows, rim):
    # Apply a diameter only where the complete sibling pair is actually
    # distinguished by the diameter in this edition of the catalog.
    if len(rows) == 2 and rows[0]["path"][:-1] == rows[1]["path"][:-1]:
        for limited, other in (rows, reversed(rows)):
            limit = _TYRE_RIM_LIMIT.fullmatch(limited["label"])
            if limit and other["label"] == "прочие":
                return [limited if rim <= Decimal(limit[1].replace(",", ".")) else other]
    return rows


def _tyre_supported(text):
    for pattern in (_TYRE_NOUN, _TYRE_UNKNOWN, _TYRE_NEGATIVE, *_TYRE_STATES.values(),
                    *_TYRE_USES.values(), _TYRE_DESCRIPTION_WORDS):
        text = re.sub(pattern, " ", text)
    return not re.search(r"[\w]", text)


def _tyre_article(text):
    noun = _TYRE_NOUN.search(text)
    if not noun:
        return False
    # Only descriptors of the shipped article may precede its name. A wheel,
    # cover, pump or inner tube "for a tyre" remains a different article.
    prefix = text[:noun.start()]
    prefix = re.sub(r"^для [а-я -]+:\s*", "", prefix)
    words = re.findall(r"[а-я]+", prefix)
    return all(re.fullmatch(r"(?:автомобильн|автобусн|легков|грузов|пневматическ|резинов|"
                            r"зимн|летн|всесезонн|восстановленн|нов|подержанн)[а-я]*", w)
               for w in words)


def _is_finished_tyre(row):
    path = row["path"]
    if len(path) < 3 or not row["code"].startswith(("4011", "4012")):
        return False
    return (path[1].startswith("Шины и покрышки пневматические резиновые новые")
            or path[2].startswith(("шины и покрышки восстановленные",
                                   "шины и покрышки пневматические, бывшие в употреблении"))
            or path[-1].startswith("шины и покрышки массивные"))


def exclude_unrelated_tyres(rows, description, clarification):
    # The common search can match a vehicle mentioned in a clarification
    # even when the invoiced article is a valve, rim or other accessory.
    # Keep all non-tyre results, including treads under the same heading.
    if not any(_is_finished_tyre(row) for row in rows):
        return rows
    subject, sizes = _tyre_size_facts(_normalize_title(description))
    if _tyre_article(subject):
        return rows
    detail, more_sizes = _tyre_size_facts(_normalize_title(clarification))
    states, uses, _ = _tyre_facts(subject + " " + detail)
    if sizes or more_sizes or _TYRE_NOUN.search(subject) or (states and uses):
        return [row for row in rows if not _is_finished_tyre(row)]
    return rows


def _tyre_facts(text):
    # An explicit negative state is stronger evidence than a word match.
    not_retreaded = bool(_TYRE_NEGATIVE.search(text))
    affirmative = _TYRE_NEGATIVE.sub("", _TYRE_UNKNOWN.sub("", text))
    states = {k for k, rx in _TYRE_STATES.items() if re.search(rx, affirmative)}
    uses = {k for k, rx in _TYRE_USES.items() if re.search(rx, text)}
    # A previously used casing can have been retreaded. An explicit chronology
    # distinguishes that case from two contradictory current states.
    if states == {"used", "retreaded"} and re.search(r"(?:затем|впоследствии) восстановлен", affirmative):
        states = {"retreaded"}
    return states, uses, not_retreaded


_RUBBER_THREAD_QUESTION = (
    "Уточните, из чего состоят сердечник и покрытие. Для цельной нити укажите "
    "вулканизацию и размер поперечного сечения. Свыше 5 мм важны форма и пористость резины."
)
_RUBBER_NOTE_SOURCES = {
    "57bced8470cc8bbd88d79038374015bdba68c35d5592166002c5ac9115eddbb1",
    "e93095d798b00ce4d98abd6e977c028259bfca2cc2386d53e4c20547cf57a1f5",
}
_RUBBER_THREAD_SUBJECT = re.compile(
    r"^(?:(?:вулканизованн[а-я]*|резинов[а-я]*)\s+){0,2}(нить|нити|корд|шнур)\b")
_SECTION_NAME = r"\b(?:диаметр|размер поперечного сечения)\b"
_CROSS_SECTION = re.compile(_SECTION_NAME + r"(?: нити| шнура| корда)?"
                            r"\s*[:=–—]?\s*(\d+(?:[.,]\d+)?)\s*(мм|см)\b")


def _thread_size_mm(text):
    sizes = _CROSS_SECTION.findall(text)
    if not sizes or len(sizes) != len(re.findall(_SECTION_NAME, text)):
        return None
    measures = {Decimal(n.replace(",", ".")) * (10 if u == "см" else 1) for n, u in sizes}
    return measures.pop() if len(measures) == 1 else None


def _rubber_thread_rows(index, description, clarification):
    subject = _normalize_title(description)
    match = _RUBBER_THREAD_SUBJECT.match(subject)
    text = _normalize_title(description + " " + clarification)
    if not match or not re.search(r"\b(?:резин|каучук)", text):
        return None
    pending = ([], _RUBBER_THREAD_QUESTION)
    if (re.search(r"\b(?:не|без|нет|около|более|менее|или)\b|"
                  r"\b(?:невулканиз|отсутств|неизвест|предполож|примерн|бобин|упаковк)|"
                  r"\bот\s+\d|\d\s*[-–—]\s*\d|\bдо\s+\d", text)
            or re.search(r"\b(?:нить|нити|корд|шнур) для резинов", subject)):
        return pending
    homogeneous = re.search(r"\b(?:целиком|полностью) (?:состоящ[а-я]* )?из вулканизованной резины\b", text)
    covered = re.search(r"\b(?:текстильн[а-я]* (?:покрыти|оплетк)|"
                        r"(?:покрыти[а-я]*|оплетк[а-я]*) из (?:хлопка|полиэфира|текстиля))", text)
    core = re.search(r"\b(?:сердечник из (?:вулканизованной )?резины|резиновый сердечник)\b", text)
    if re.search(r"текстильный сердечник|покрыти[а-я]* из резины|покрыт[а-я]* резиной", text):
        return pending
    if covered and core and not homogeneous:
        rows = [r for r in index.thread_paths if r["code"].startswith("5604")
                and "с текстильным покрытием" in r["label"].casefold()]
    elif homogeneous and match[1] in ("нить", "нити"):
        if re.search(r"покрыти|оплетк|оболочк|армир|текстильн|плетен|кручен|тверд", text):
            return pending
        size = _thread_size_mm(text)
        if size is None or size <= 0:
            return pending
        if index.sources and _RUBBER_THREAD_QUESTION not in index.note_sources:
            return [], "Сверьте размер поперечного сечения с примечанием 7 к группе 40 в редакции этого справочника."
        if size <= 5:
            rows = [r for r in index.thread_paths if r["code"].startswith("4007")
                    and "вулканизованные резиновые нити" in r["label"].casefold()]
        else:
            pores = set(re.findall(r"\b(непористой|пористой)\b", text))
            if (len(pores) != 1 or "пруток круглого сечения" not in text or "мягкой резины" not in text
                    or re.search(r"\b(?:пластин|лист|лент|полос|вырез|сверлен|перфор)", text)):
                return pending
            parent = "из " + pores.pop() + " резины:"
            rows = [r for r in index.thread_paths if r["code"].startswith("4008")
                    and r["label"].casefold() == "прочие" and r["path"][-2:-1] == [parent]]
    else:
        return pending
    if len(rows) != 1:
        return pending
    evidence = [description, clarification] if clarification else [description]
    return [{**rows[0], "needs_branch": True, "evidence": evidence}], None


def _cloth_subject(description):
    # The article shipped is distinct from the fabric used in it or the
    # article to be sewn from a roll. Ignore governed material/use mentions.
    subject = re.split(r"\b(?:из|для|к|под|на)\s+", description, maxsplit=1)[0]
    if re.search(r"\b(?:карниз|крюч|кольц|крепеж|фурнитур|образец|детал|пробник|пленк|чехол)", subject):
        return None
    if _CURTAIN_SUBJECT.search(subject):
        return "curtain"
    if _CLOTH_SUBJECT.search(subject):
        return "cloth"
    return None


def _curtain_rows(rows, text):
    made = (re.search(r"\bготов[а-я]*\b", text) and
            re.search(r"подшит|подрублен|с подогнут|готов[а-я]* к навешиванию", text))
    if not (made and "внутренн" in text) or re.search(r"не готов|не подшит|наружн|требу[а-я]*(?: еще)? (?:пошив|обработк|доработк|подгиб|подшив|подруб|установк[иу] петель)|предстоит (?:сшить|подшить|подогнуть)|в рулоне|без подшив", text):
        return []
    methods = [pattern for pattern in (r"\bткан(?:ая|ые|ое)\b", r"\bнеткан", r"\bтрикотаж") if re.search(pattern,text)]
    if len(methods) != 1 or re.search(r"\b(?:не|без|кроме)\b|смес|фурнитур|детал|карниз|жалюзи|рулонн",text):
        return []
    composition = re.findall(r"(?<![\d,.])(\d+(?:[.,]\d+)?)\s*%\s*(?:массы\s+)?(полиэстер|полиэфир|полиамид|хлоп)",text)
    if len(composition) != 1 or Decimal(composition[0][0].replace(",",".")) != 100:
        return []
    synthetic = not composition[0][1].startswith("хлоп")
    knit = methods[0] == r"\bтрикотаж"
    nonwoven = methods[0] == r"\bнеткан"
    result = []
    for row in rows:
        path = [s.lower().strip(":") for s in row["path"]]
        if len(path) < 5 or ("трикотажные" in path[3]) != knit:
            continue
        if synthetic != ("из синтетических нитей" in path) or (not synthetic and not knit and "из хлопчатобумажной пряжи" not in path):
            continue
        if (path[-1] == "из нетканых материалов") == nonwoven:
            result.append(row)
    return result


def _roll_rows(rows, text):
    # These facts anchor the residual woven-fabric branch and distinguish
    # cloth dyed after weaving from cloth woven with yarns of different colours.
    widths = re.findall(r"\bширин[а-я]*\s+(\d+(?:[.,]\d+)?)\s*см\b", text)
    shares = re.findall(r"(?<![\d,.])(\d+(?:[.,]\d+)?)\s*(?:мас\.?\s*)?%\s*нетекстурированн[а-я]+\s+полиэфирн[а-я]+\s+комплексн[а-я]+\s+нит",text)
    if (len(widths) != 1 or Decimal(widths[0].replace(",",".")) <= 30 or len(shares) != 1 or
            not 85 <= Decimal(shares[0].replace(",",".")) <= 100 or "без покрытия" not in text or
            not re.search(r"\bобычн[а-я]* (?:прочност|нит)",text) or
            re.search(r"высокопрочн|высок[а-я]* прочност|плоск[а-я]* нит|склеен|штапель|кордн|трикотаж|неткан|крепов|двухслойн|(?:с|под) покрытием|пропитан|\bне\s|\b(?:менее|более|около|от|до)\s+\d|[<>±–]",text)):
        return []
    finishes = [leaf for pattern,leaf in [(r"окраш[а-я]* (?:после ткачества|в полотне)", "окрашенные"),
                                           (r"из нитей различных цветов", "из нитей различных цветов"),
                                           (r"\b(?:неотбелен|отбелен)","неотбеленные или отбеленные"),
                                           (r"\b(?:напечатан|набивн)", "напечатанные")] if re.search(pattern,text)]
    if len(finishes) != 1:
        return []
    return [r for r in rows if r["label"].casefold() == finishes[0] and
            any("85 мас.% или более нетекстурированных полиэфирных нитей" in level.casefold() for level in r["path"])]


def _coated_rows(rows, text):
    # Chapter 59, note 2(a). Only an ordinary woven base with a visible,
    # continuous single-sided coating is addressed here. Lamination and
    # concealed or discontinuous treatments require their own facts.
    required = (r"\bткан[а-я]* основ",r"\bсплошн",r"\bвидим",r"\bодносторонн",
                r"\bпокрыти",r"\bне кордн",r"\bгибк[а-я]* (?:на|вокруг) цилиндр[а-я]* (?:диаметром )?7 мм",
                r"\bбез стежки")
    temperatures = re.findall(r"\bпри\s+([+-]?\d+(?:[.,]\d+)?)\s*°\s*[сc]\b", text)
    if not all(re.search(p,text) for p in required) or len(temperatures) != 1 or not 15 <= Decimal(temperatures[0].replace(",",".")) <= 30:
        return []
    if re.search(r"невидим|не вид|только по цвету|двусторон|двух сторон|обеих сторон|с обеих|частич|рисун|армир|полностью заделан|пропитан|порист|стеган|дублирован|негибк|не гибк|не сгиб|не гнет|ломается|с изломом|растрескив", text):
        return []
    # The resin must modify the coating itself, not a shipping wrapper or
    # another component mentioned in the same manufacturer's description.
    polyurethane = re.search(r"\b(?:покрыти[а-я]*\s+(?:из\s+полиуретана|полиуретаном)|"
                             r"полиуретанов[а-я]*\s+покрыти[а-я]*)\b", text)
    contradiction = re.search(r"поливинил|пвх|полипропилен|полиэтилен|акрил|резин|"
                              r"(?:без|исключая|кроме) полиуретан|полиуретан[а-я]* (?:отсутству|не примен|не использу)|"
                              r"полиуретанов[а-я]* покрыти[а-я]* (?:нет|отсутству)", text)
    if not polyurethane or contradiction:
        return []
    return [r for r in rows if r["label"].casefold() == "с покрытием или дублированные" and
            any(s.casefold().strip(":") == "полиуретаном" for s in r["path"])]



_BEVERAGE_FORM = "Что поставляется: однокомпонентный сок без добавленного спирта или вино из свежего винограда? Уточните сырьё, завершённость брожения и фактическую концентрацию спирта при 20 °C."
_JUICE_FACTS = "Для сока прямого отжима укажите число Брикса при 20 °C, стоимость в евро за 100 кг нетто, назначение и объём одной первичной упаковки."
_JUICE_NET_VALUE = "Какова стоимость сока в евро за 100 кг нетто-массы? Сверьте стоимость и массу нетто по документам на эту партию."
_WINE_FACTS = "Укажите страну производства, цвет, сортовое и защищённое обозначения, сухой экстракт, укупорку, избыточное давление CO₂ при 20 °C и ёмкость одного сосуда."
_BEVERAGE_NOTES = {
    _JUICE_NET_VALUE: ("20", _FOOD_NOTE_SHA, 32, "Группа 20 · позиция 2009 61 · стоимость за 100 кг нетто-массы"),
    _BEVERAGE_FORM: ("20", _FOOD_NOTE_SHA, 1, "Группа 20 · примечание 6 о соках"),
    _JUICE_FACTS: ("20", _FOOD_NOTE_SHA, 3, "Группа 20 · число Брикса и добавленный сахар"),
    _WINE_FACTS: ("22", "d36ff91756bda80cf54895843e8c5fca75897b26d6e77596f29a885f06b375d7", 2, "Группа 22 · сухой экстракт и концентрация спирта"),
}
_BEVERAGE_NOUN = re.compile(r"\b(?:сок(?:и)?|вин[оа]|напит(?:ок|ки))\b")
_NUMBER = r"(?P<number>\d+(?:[,.]\d+)?)"
_AT_TWENTY = r"\s+при\s+20\s*°\s*[сc]\b"
_ALCOHOL = re.compile(r"\b(?:спирт|фактическая концентрация спирта)\s+" + _NUMBER + r"\s*об\.?\s*%" + _AT_TWENTY)
_BRIX = re.compile(r"\b(?:число\s+)?брикса?\s+" + _NUMBER + _AT_TWENTY)
_JUICE_VALUE = re.compile(r"\bстоимость(?:ю)?\s+" + _NUMBER + r"\s*(?:евро|eur|€)\s+(?:за|/)\s*100\s*кг\s+нетто(?:-массы)?\b")
_VOLUME = re.compile(r"\b(?:бутылк[аи]|сосуд|первичная упаковка|пакет|канистра)\s+(?:(?:емкостью|объемом)\s+)?" + _NUMBER + r"\s*(?P<unit>мл|л)\b")
_EXTRACT = re.compile(r"\bобщий сухой экстракт\s+" + _NUMBER + r"\s*г\s*/\s*л\b")
_CO2 = re.compile(r"\b(?:избыточное|изб\.) давление (?:co2|со2|co₂|со₂)\s+" + _NUMBER + r"\s*бар" + _AT_TWENTY)
_JUICE_LANGUAGE = re.compile(r"\b(?:несброженн[а-я]*|виноградн[а-я]*|сок[иа]?|напиток|прямого отжима|"
                            r"без добав(?:ки|ок|ления) спирта|для взрослых|для детского питания)\b")
_WINE_LANGUAGE = re.compile(r"\b(?:вин[ао]|виноградн[а-я]*|напиток|из свежего винограда|брожение завершено|"
                            r"без добав(?:ки|ок|ления) спирта|сух[а-я]*|красн[а-я]*|бел[а-я]*|купажн[а-я]*|"
                            r"без сортового обозначения и pdo/pgi|произведено в чили|производство вне ес|"
                            r"обычн[а-я]* пробк[аи]|винтов[а-я]* (?:крышк[аи]|пробк[аи]))\b")


def _beverage_measure(text, pattern):
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        return None, text
    match = matches[0]
    value = Decimal(match["number"].replace(",", "."))
    if match.groupdict().get("unit") == "мл":
        value /= 1000
    return value, text[:match.start()] + " " + text[match.end():]


def _grape_juice(rows, text):
    brix, tail = _beverage_measure(text, _BRIX)
    price, tail = _beverage_measure(tail, _JUICE_VALUE)
    volume, tail = _beverage_measure(tail, _VOLUME)
    child, adult = "для детского питания" in tail, "для взрослых" in tail
    if (brix is None or not 0 < brix <= 30 or price is None or price <= 0 or volume is None or volume <= 0
            or adult == child or "прямого отжима" not in tail or "несброженн" not in tail):
        return []
    if _JUICE_LANGUAGE.sub("", tail).strip(" ,;:."):
        return []
    selected = []
    for row in rows:
        path = row["path"]
        if len(path) < 5 or "виноградный сок" not in path[2].lower() or "не более 30" not in path[3]:
            continue
        if price <= 18:
            matches = "не превышающей 18 евро" in row["label"]
        elif child and volume <= Decimal("0.35"):
            matches = "превышающей 18 евро" in path[4] and "для детского питания" in row["label"]
        else:
            matches = "превышающей 18 евро" in path[4] and [s.strip(":") for s in path[5:]] == ["прочий", "прочий"]
        if matches:
            selected.append(row)
    return selected


def _grape_wine(rows, text, alcohol):
    volume, tail = _beverage_measure(text, _VOLUME)
    pressure, tail = _beverage_measure(tail, _CO2)
    extract, tail = _beverage_measure(tail, _EXTRACT)
    white, red = "бел" in tail, "красн" in tail
    # The ordinary still-wine path excludes the secured mushroom stopper
    # and the pressure ranges described separately in the heading.
    required = ("из свежего винограда", "брожение завершено", "без сортового обозначения и pdo/pgi", "купажн")
    if (not all(token in tail for token in required) or not re.search(r"\b(?:произведено в чили|производство вне ес)\b", tail)
            or not re.search(r"\b(?:обычн[а-я]* пробк|винтов[а-я]* (?:крышк|пробк))", tail)
            or white == red or volume is None or not 0 < volume <= 10 or pressure is None or not 0 <= pressure < 1
            or not Decimal("0.5") < alcohol <= 13 or extract is None or not 0 < extract <= 90):
        return []
    if _WINE_LANGUAGE.sub("", tail).strip(" ,;:."):
        return []
    container = "в сосудах емкостью 2 л или менее" if volume <= 2 else "в сосудах емкостью более 2 л, но не более 10 л"
    return [row for row in rows if len(row["path"]) == 8 and row["path"][3].strip(":") == container
            and [s.strip(":") for s in row["path"][4:7]] == ["прочие"] * 3
            and row["label"] == ("белые" if white else "прочие")]



_SEAT_SUBJECT = ("Уточните вид и назначение самого изделия по документам: это готовое сиденье "
                 "для автомобиля, детское кресло безопасности, часть сиденья или другое изделие?")
_SEAT_SUPPLY = ("Для чего поставляется готовое автомобильное сиденье? Укажите, предназначено ли оно "
                "для промышленной сборки моторных транспортных средств товарных позиций 8701–8705, "
                "их узлов или агрегатов, либо укажите другое назначение по документам, например "
                "«готовое сиденье для замены при ремонте».")
_FLOOR_KIND = ("Какое напольное покрытие указано в документах изготовителя: линолеум или другое покрытие? "
               "Для другого покрытия уточните материал и основу. Для линолеума можно указать "
               "«натуральный линолеум в рулоне».")
_SEAT_HEAD = re.compile(r"(?:(?:готовое|автомобильное) ){0,2}сидень[ея]\b")
_CAR_APPLICATION = re.compile(r"(?:автомобильное|для (?:легкового |грузового )?автомобиля|"
                              r"для автобуса|для моторного транспортного средства)\b")
_SEAT_REPLACEMENT = re.compile(r"(?:для |на )замен[ыу] (?:при ремонте|при техническом обслуживании|"
                               r"штатного сиденья(?: при ремонте)?)|для ремонта автомобиля|"
                               r"запасная часть для замены сиденья, не для промышленной сборки")
_SEAT_ASSEMBLY = re.compile(r"для промышленной сборки моторных транспортных средств "
                            r"(?:(?:товарных )?позиций 8701\s*[–—-]\s*8705,? их узлов и агрегатов|"
                            r"товарной позиции 870[1-5])")
_LINOLEUM = re.compile(r"(?:натуральный )?линолеум(?: натуральный)?(?: (?:для пола|в рулон(?:е|ах)))?")
_FLOOR_HEAD = re.compile(r"(?:прочее )?(?:напольное покрытие|покрытие для пола)\b")
_LINOLEUM_HEAD = re.compile(r"(?:натуральный )?линолеум\b")


_SEAT_CONTENTS = ("Подголовник встроен в готовое сиденье или поставляется отдельно? "
                  "Если он встроен, укажите это вместе с назначением, например "
                  "«встроенный подголовник, для замены при ремонте».")
_SEAT_PART = ("Сверьте по документам вид и материал каждой позиции. "
              "Для отдельной детали или комплекта нужен самостоятельный подбор кода.")
_PART_SEPARATE = ("Подголовник поставляется отдельно? Укажите материал самого изделия, тип сиденья "
                  "и назначение по документам. Например, «отдельный подголовник из стали для замены "
                  "при ремонте легкового автомобиля».")
_PART_MATERIAL = ("Из чего изготовлен сам подголовник? Дополните уточнение материалом изделия. "
                  "Сведения только об обивке или креплении недостаточны.")
_PART_APPLICATION = ("Уточните тип сиденья и назначение поставки. Для замены укажите, например, "
                     "«для замены при ремонте легкового автомобиля». Сборка и авиация проверяются отдельно.")
_PART_CHECK = ("Сверьте наименование, состав и назначение по документам. Отдельно проверьте комплект, "
               "подушку, чехол, крепёж, смешанные материалы и противоречия в описании.")
_PART_REPLACEMENT = ("Что именно заменяют — подголовник или другое изделие? "
                     "Укажите по документам материал самой детали, тип сиденья и назначение поставки.")
_PART_QUESTIONS = {_PART_SEPARATE, _PART_MATERIAL, _PART_APPLICATION, _PART_CHECK, _PART_REPLACEMENT}
_PART_PDF = "e87d6249bc007ce274fe3d3ffe575559c65340393100bfdb1ef4ff12c9b232bd"
_PART_HEAD = re.compile(
    r"(?:(?:новый|новые|готовый|готовые|отдельный|отдельные|сменный|сменные|стальной|стальные|"
    r"деревянный|деревянные|автомобильный|автомобильные) ){0,6}подголовники?\b"
)
_PART_CAR = r"(?:легкового )?автомобиля(?: (?:категории )?[мm]1)?"
# A seat may qualify the headrest only as its immediate complement.
# Detached «стальные сиденья» names another product, even in a clarification.
_PART_SEAT = re.compile(
    rf" (?:(?P<car>автомобильного сиденья|автомобильных сидений|(?:сиденья|сидений) {_PART_CAR})"
    r"|сиденья|сидений)\b"
)
_PART_USE = re.compile(
    r"для замены(?: (?:штатного подголовника|штатных подголовников|подголовника|подголовников))?"
    rf"(?: при (?:ремонте|техническом обслуживании)(?: (?P<vehicle>{_PART_CAR}))?)?"
)
_PART_FACT = re.compile(
    r"(?P<separate>отдельн(?:ый|ые|о)|поставляется отдельно|поставляются отдельно)|"
    r"(?P<steel>из (?:нержавеющей )?стали|стальн(?:ой|ые)|сталь)|"
    r"(?P<wood>из (?:дерева|древесины)|древесина|деревянн(?:ый|ые))|"
    rf"(?P<car>автомобильн(?:ый|ые)|для {_PART_CAR})|"
    r"(?P<qualifier>новый|новые|готовый|готовые|сменный|сменные)"
)


def _seat_part_material(title, answer):
    """Both fields describe the named part. The answer cannot replace it."""
    facts = set()
    for field in (title, answer):
        # Consume both fields in full. Unknown modifiers, an accessory or a
        # contradictory end use cannot disappear when the other field is read.
        head = _PART_HEAD.match(field)
        if head:
            words = head[0].split()[:-1]
            tail = field[head.end():]
            if seat := _PART_SEAT.match(tail):
                if seat["car"]:
                    facts.add("car")
                tail = tail[seat.end():]
            field = " ".join([*words, tail.strip(" ,;")]).strip()
        field = field.removesuffix(".").strip()
        for clause in re.split(r"[,;]", field):
            rest = clause.strip()
            while rest:
                # Keep the governed object inside the purpose clause. In
                # "для замены сиденья из стали", neither the seat nor its
                # material describes the invoiced part.
                if rest.startswith("для замены"):
                    use = _PART_USE.fullmatch(rest)
                    if not use:
                        return None, _PART_REPLACEMENT
                    facts.add("replacement")
                    if use["vehicle"]:
                        facts.add("car")
                    break
                fact = _PART_FACT.match(rest)
                if not fact or (fact.end() < len(rest) and rest[fact.end()] != " "):
                    return None, _PART_CHECK
                facts.add(fact.lastgroup)
                rest = rest[fact.end():].lstrip()
    material = facts & {"steel", "wood"}
    if len(material) > 1:
        return None, _PART_CHECK
    if "separate" not in facts:
        return None, _PART_SEPARATE
    if not material:
        return None, _PART_MATERIAL
    if not {"car", "replacement"} <= facts:
        return None, _PART_APPLICATION
    return material.pop(), None


def _seat_part_path(row, material):
    # Match the residual leaf within the correct material branch. Neither
    # «прочие» nor the document list alone identifies a tariff position.
    prefix, parent = ("940191", "из древесины") if material == "wood" else ("940199", "прочие")
    path = row["path"]
    return (row["code"].startswith(prefix) and len(path) == 5
            and _normalize_title(path[1]).startswith("мебель для сидения ")
            and [_normalize_title(label) for label in path[2:]] == ["части", parent, "прочие"]
            and row["label"] == path[-1])


_SEAT_POSITION = re.compile(
    r"^(готовое |автомобильное )?(?:(?:переднее|заднее)(?: (?:левое|правое|центральное))?|"
    r"(?:левое|правое|центральное)(?: (?:переднее|заднее))?) (?=(?:автомобильное )?сиденье\b)"
)
_SEAT_MENTION = re.compile(r"\b(?:(?:авто)?сиден[ьи](?:е|я|ю|и|й|ем|ям|ях|ями)|подголовник[а-я]*)\b")
_SEAT_VEHICLE = re.compile(r"\b(?:автомобил[а-я]*|автобус[а-я]*|автосиден[ьи][а-я]*|моторн[а-я]* транспортн[а-я]* средств[а-я]*)\b")
_SEAT_RELATED = re.compile(r"\b(?:подголовник[а-я]*|чехол|чехл[а-я]*|комплект[а-я]*|каркас[а-я]*|"
                           r"набор[а-я]*|обивк[а-я]*|подушк[а-я]*)\b")
_BUILT_IN = re.compile(r"\b(?:с|со) (?:встроенным|интегрированным) подголовником\b")
_CONFIRM_BUILT_IN = re.compile(r"(?:встроенный подголовник|подголовник встроен)(?:[,;:]? |$)")


def _invoice_seat_text(title, answer):
    """Identify the invoice article before searching by use. Keep document checks separate."""
    if not _SEAT_MENTION.search(title):
        return title, answer, None
    vehicle = _SEAT_VEHICLE.search(title) or _SEAT_VEHICLE.search(answer) or "промышленной сборки" in answer
    name = re.sub(r"\bавтосиден[ьи]е\b", "автомобильное сиденье", title)
    if vehicle:
        name = re.sub(r"\bсидение\b", "сиденье", name)
    name = _SEAT_POSITION.sub(r"\1", name)
    head = _SEAT_HEAD.match(name)
    if not head:
        if _SEAT_RELATED.search(title):
            return title, answer, _SEAT_PART
        if vehicle:
            return title, answer, _SEAT_SUBJECT
        return title, answer, None
    if vehicle:
        # Only parse attributes of the seat itself. A kit or cover cannot become
        # a complete seat merely by adding its intended use in the answer.
        tail = name[head.end():]
        tail = re.sub(r"^ (?:легкового |грузового )?автомобиля\b", " для автомобиля", tail)
        if re.search(r"\bс подголовником\b", tail):
            confirmed = _CONFIRM_BUILT_IN.match(answer)
            if not confirmed:
                return title, answer, _SEAT_CONTENTS
            answer = answer[confirmed.end():]
            tail = tail.replace(" с подголовником", "", 1)
        else:
            tail = _BUILT_IN.sub("", tail, count=1)
        if _SEAT_RELATED.search(tail):
            return title, answer, _SEAT_PART
        name = " ".join((head[0] + tail).split())
    return name, answer, None


def _vehicle_seat_facts(text, *, description):
    """Consume only statements that describe the article, its application and its supply."""
    head = _SEAT_HEAD.match(text)
    if description and head is None:
        return None
    car = bool(head and "автомобильное" in head[0])
    remainder = (text[head.end():] if head else text).strip(" ,;:")
    application = _CAR_APPLICATION.match(remainder)
    if application:
        car = True
        remainder = remainder[application.end():].strip(" ,;:")
    if remainder == "в сборе" or remainder.startswith(("в сборе,", "в сборе ")):
        remainder = remainder[len("в сборе"):].strip(" ,;:")
    if not remainder:
        return car, None
    if remainder in {"назначение не указано", "назначение неизвестно", "неизвестно"}:
        return car, "unknown"
    if _SEAT_REPLACEMENT.fullmatch(remainder):
        return car, "replacement"
    if _SEAT_ASSEMBLY.fullmatch(remainder):
        return True, "assembly"
    return None


def _seat_supply(source, detail):
    """Resolve one stated supply purpose from both parsed fields."""
    if not source or not detail or not (source[0] or detail[0]) or detail[1] == "unknown":
        return None
    purposes = {purpose for _, purpose in (source, detail) if purpose not in {None, "unknown"}}
    return next(iter(purposes)) if len(purposes) == 1 else None


def invoice_replacement_seat(description, clarification):
    """Return the configuration constraint of a replacement seat, or None for no match."""
    title, answer = map(_normalize_title, (description, clarification))
    name, remaining, question = _invoice_seat_text(title, answer)
    if question:
        return None
    supply = _seat_supply(_vehicle_seat_facts(name, description=True),
                          _vehicle_seat_facts(remaining, description=False))
    if supply != "replacement":
        return None
    # A headrest in an accepted seat title must be integrated, either
    # explicitly in the title or as confirmed by the saved clarification.
    return "integrated" if "подголовник" in title else "unspecified"


_FLOOR_BACKING = ("Уточните для покрытия на текстильной основе вид изделия и материал основы по документам. "
                  "Для покрытия, отличного от линолеума, важно, получен ли войлок основы иглопробивным способом.")
_FLOOR_ARTICLE = ("Уточните собственный вид изделия и его характеристики. Упоминание линолеума как назначения "
                  "товара само по себе не подтверждает, что перед нами напольное покрытие.")
_FELT_BACKING = re.compile(r"(?:с основой из|основа из|на основе из) войлока,? полученного иглопробивным способом")
_OTHER_BACKING = re.compile(r"(?:с тканой основой из джута|на тканой джутовой основе|не из иглопробивного войлока)")
_FLOOR_MACHINERY = re.compile(r"(?:машин[аы]|стан(?:ок|ки)|аппарат|оборудование|линия)\b")


def _flooring_facts(text):
    head = _FLOOR_HEAD.match(text)
    other = bool(head and head[0].startswith("прочее "))
    body = text[head.end():].strip(" ,;:") if head else text
    textile = body.startswith("на текстильной основе")
    if textile:
        body = body.removeprefix("на текстильной основе").strip(" ,;:")
    if body.startswith("не линолеум"):
        other = True
        body = body.removeprefix("не линолеум").strip(" ,;:")
    if not body:
        kind = None
    elif _LINOLEUM.fullmatch(body):
        kind = "linoleum"
    elif _FELT_BACKING.fullmatch(body):
        kind = "needle_felt"
    elif _OTHER_BACKING.fullmatch(body):
        kind = "other_backing"
    else:
        return None
    return textile, other, kind


def _foreign_floor_article(title):
    return ("линолеум" in title and not (_FLOOR_HEAD.match(title) or _LINOLEUM_HEAD.match(title)
            or _FLOOR_MACHINERY.match(title)))


def exclude_unconfirmed_seat_floor(rows, description):
    title = _normalize_title(description)
    direct_code = re.sub(r"\s+", "", title)
    return [row for row in rows if row["code"] == direct_code or row.get("seat_floor_confirmed")
            or (not row["code"].startswith(("5904", "940120", "940191", "940199"))
                and (row["code"] != "8451801000" or _FLOOR_MACHINERY.match(title)))]


class CatalogCandidateIndex:
    """A process-local posting list derived solely from terminal nodes of the pinned SQLite."""

    def __init__(self, rows, positive_label):
        self.rows = []
        self.terminal_children = defaultdict(list)
        self.titles = defaultdict(list)
        self.sources = {}
        self.food_notes_source = None
        self.intended_use = {}
        self.purpose_phrases = set()
        self.by_code = {}
        self.trade_branches = {}
        self.named_headings = defaultdict(list)
        self.categories = defaultdict(list)
        self.named_purposes = defaultdict(list)
        self.heading_subjects = defaultdict(set)
        self.qualifiers = set()
        self.postings = defaultdict(dict)
        label_words = lru_cache(maxsize=None)(lambda label: set(map(_stem, _words(positive_label(label)))))
        for code, label, path in rows:
            document = len(self.rows)
            self.rows.append({"code": code, "label": label, "path": path})
            self.by_code[code] = self.rows[-1]
            if len(path) > 2:
                # A simple heading "X" or "X and [adjective] X" actually names
                # the product. An intended-use or parts heading cannot qualify.
                head = re.split(r"[(:;]", path[1].casefold(), maxsplit=1)[0].strip()
                named = re.fullmatch(r"([а-яё-]+)(?: и [а-яё-]+ \1)?", head)
                if named:
                    self.named_headings[_stem(named[1])].append(document)
            title = _specific_title(label)
            if title:
                self.titles[title].append(document)
                purpose = _USE_CLAUSE.sub(" ", title)
                if purpose != title:
                    self.named_purposes[purpose].append(document)
            elif _qualifier(_normalize_title(label)):
                self.qualifiers.add(_normalize_title(label))
            for name in dict.fromkeys(path[1:-1]):
                category = _specific_title(name)
                if category:
                    self.categories[category].append(document)
            for name in path[1:]:
                subject = _subject_words(positive_label(name))
                if subject:
                    self.heading_subjects[code[:4]].update(_word_forms(subject[0]))
                    # A source can name two articles governed by one material,
                    # as in "basins and washbasins of stainless steel".
                    head = re.split(r"[(),;]|\b(?:для|из|с|со|в|во|на)\b", positive_label(name), maxsplit=1)[0]
                    for coordinated in re.split(r"\s+(?:и|или)\s+", head)[1:]:
                        words = _subject_words(coordinated)
                        if len(words) == 1 and words[0] not in _GENERIC:
                            self.heading_subjects[code[:4]].update(_word_forms(words[0]))
            for depth, name in enumerate(path[1:], 1):
                # Closer labels are stronger evidence. Mark names from broad
                # enumerations below short, dedicated labels at the same depth.
                broad = ";" in name or " или " in name or name.count(",") > 2
                grade = max(1, min(depth, 5) * 2 + 2 * int(depth == len(path)-1) - 2 * int(broad))
                for token in label_words(name):
                    self.postings[token][document] = max(grade,self.postings[token].get(document,0))
        self.positive_label = positive_label
        self.dairy_paths = {
            "liquid": [r for r in self.rows if r["code"].startswith("0401")],
            "dry": [r for r in self.rows if r["code"].startswith("0402") and len(r["path"]) > 2
                    and "в порошке" in r["path"][2].lower()],
            "frozen": [r for r in self.rows if r["code"].startswith("2105")],
        }
        self.tyre_paths = [r for r in self.rows if r["code"].startswith(("4011", "4012"))]
        self.cutlery_sets = [r for r in self.rows if _cutlery_set_path(r)]
        self.single_cutlery = [r for r in self.rows if r["code"].startswith("8215") and not _cutlery_set_path(r)]
        self.vehicle_seats = [r for r in self.rows if r["code"].startswith("940120")
                              and len(r["path"]) >= 3
                              and _normalize_title(r["path"][-2]) == "сиденья типа используемых в моторных транспортных средствах"]
        self.seat_parts = [r for r in self.rows if r["code"].startswith(("940191", "940199"))]
        self.floor_coverings = [r for r in self.rows if r["code"].startswith("5904")]
        self.fixed_knives = [r for r in self.rows if _fixed_knife_path(r)]
        self.thread_paths = [r for r in self.rows if r["code"].startswith(("4007", "4008", "5604"))]
        self.textile_paths = {
            heading: [r for r in self.rows if r["code"].startswith(heading)]
            for heading in ("6303", "5407", "5903")
        }
        self.beverage_paths = {
            name: [r for r in self.rows if r["code"].startswith(heading)]
            for name, heading in (("juice", "2009"), ("wine", "2204"))
        }
        self.note_sources = {}
        self._index_fruit()
        self.vocabulary = sorted(self.postings)
        self.aliases = {}
        for keyword, variants in _SYNONYM_MAP.items():
            self.aliases[_stem(keyword)] = variants
            # The existing vocabulary also supplies a few English equivalents.
            for variant in variants:
                if re.fullmatch("[a-z]{3,}", variant):
                    self.aliases.setdefault(variant, [keyword, *variants])

        self.trade_terms = {}
        for stem, variants in self.aliases.items():
            if stem in self.postings or sum(v.isdigit() for v in variants) < 2:
                continue
            terms = tuple(dict.fromkeys(_stem(v) for v in variants if re.fullmatch("[а-яё]+", v)))
            if len(terms) >= 2:
                self.trade_terms[stem] = terms

    @classmethod
    def open(cls, filename: Path, positive_label):
        sql = """SELECT n.code,n.label,n.path_json,n.page,s.url,s.sha256,n.parent_id,
                        (SELECT count(*) FROM recovery_navigation sibling WHERE sibling.parent_id=n.parent_id)
                 FROM recovery_navigation n
                 JOIN recovery_sources s ON s.id=n.source_id
                 WHERE n.kind='coded' AND length(n.code)=10 AND n.code NOT GLOB '*[^0-9]*'
                 AND NOT EXISTS (SELECT 1 FROM recovery_navigation child WHERE child.parent_id=n.id)
                 ORDER BY n.source_order"""
        with closing(sqlite3.connect(filename.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            records = db.execute(sql).fetchall()
        index = cls(((code, label, json.loads(path)) for code, label, path, *_ in records), positive_label)
        index.sources = {code: {"url": url, "page": page, "sha256": digest}
                         for code, _, _, page, url, digest, *_ in records if page and url and digest}
        index.food_notes_source = next((v["url"] + "#page=2" for code, v in index.sources.items()
                                        if code.startswith("2008") and v["sha256"] == _FOOD_NOTE_SHA), None)
        rubber_source = next((v for c, v in index.sources.items()
                              if c.startswith("4007") and v["sha256"] in _RUBBER_NOTE_SOURCES), None)
        if rubber_source:
            index.note_sources[_RUBBER_THREAD_QUESTION] = (rubber_source["url"] + "#page=2",
                                                          "Группа 40 · примечание 7, стр. 2")
        part_source = next((index.sources[r["code"]] for r in index.seat_parts
                            if index.sources.get(r["code"], {}).get("sha256") == _PART_PDF), None)
        if part_source:
            reference = (part_source["url"] + "#page=1", "Группа 94 · примечания 1–3, стр. 1–2")
            index.note_sources.update(dict.fromkeys(_PART_QUESTIONS, reference))
        for series, questions in ((index.vehicle_seats, (_SEAT_SUBJECT, _SEAT_SUPPLY, _SEAT_CONTENTS, _SEAT_PART)), (index.floor_coverings, (_FLOOR_KIND, _FLOOR_BACKING))):
            if series and (source := index.sources.get(series[0]["code"])):
                reference = (source["url"] + f"#page={source['page']}", f"Группа {series[0]['code'][:2]} · стр. {source['page']}")
                index.note_sources.update(dict.fromkeys(questions, reference))
        for row in index.cutlery_sets:
            source = index.sources.get(row["code"])
            if source:
                reference = (source["url"] + f"#page={source['page']}", f"Наборы приборов · стр. {source['page']}")
                index.note_sources[_CUTLERY_COATING] = reference
                index.note_sources[_CUTLERY_MATERIAL] = reference
                index.note_sources[_CUTLERY_VERIFY_MATERIAL] = reference
                index.note_sources[_CUTLERY_DIFFERENT_METALS] = reference
                index.note_sources[_8215_COMPOSITION] = reference
                if source["sha256"] == "7fb742d0c4368b9b20785b8904b4ec98eee4fbb20ec3745de0e3e1aa6672ad15":
                    index.note_sources[_CUTLERY_BASE] = (source["url"] + "#page=1", "Группа 82 · примечание 1, стр. 1")
                    mixed_reference = (source["url"] + "#page=1", "Группа 82 · примечание 3, стр. 1")
                    index.note_sources[_MIXED_COMPOSITION] = mixed_reference
                    index.note_sources[_MIXED_RATIO] = mixed_reference
                break
        if index.single_cutlery:
            source = index.sources.get(index.single_cutlery[0]["code"])
            if source:
                reference = (source["url"] + f"#page={source['page']}", f"Отдельные приборы · стр. {source['page']}")
                index.note_sources[_SINGLE_COATING] = reference
                index.note_sources[_SINGLE_MATERIAL] = reference
                index.note_sources[_SINGLE_SUPPLY] = reference
                index.note_sources[_SINGLE_TONGS_USE] = reference
                index.note_sources[_SINGLE_SET_SUPPLY] = reference
        if index.fixed_knives:
            source = index.sources.get(index.fixed_knives[0]["code"])
            if source:
                index.note_sources[_KNIFE_MATERIAL] = (source["url"] + f"#page={source['page']}",
                                                       f"Столовые ножи · стр. {source['page']}")
                index.note_sources[_KNIFE_BLADE] = index.note_sources[_KNIFE_MATERIAL]
        for question, (chapter, checksum, page, title) in {**_TEXTILE_NOTES, **_BEVERAGE_NOTES}.items():
            original = next((s for c, s in index.sources.items() if c.startswith(chapter) and s["sha256"] == checksum), None)
            if original:
                index.note_sources[question] = (original["url"] + f"#page={page}", title)
        siblings = defaultdict(list)
        for code, label, _, _, _, _, parent_id, child_count in records:
            if parent_id.isdigit():
                index.terminal_children[parent_id].append(code)
            if child_count == 2:
                siblings[parent_id].append((code, label))
        index.index_intended_use(siblings.values())
        return index

    def seat_floor_candidates(self, description, clarification):
        title, answer = map(_normalize_title, (description, clarification))
        if _PART_HEAD.match(title):
            material, question = _seat_part_material(title, answer)
            if question:
                return [], question
            rows = [row for row in self.seat_parts if _seat_part_path(row, material)]
            if len(rows) != 1:
                return [], _PART_CHECK
            source = self.sources.get(rows[0]["code"], {})
            if self.sources and (source.get("sha256") != _PART_PDF or source.get("page") != (4 if material == "wood" else 5)):
                return [], _PART_CHECK
            return [{**rows[0], "seat_floor_confirmed": True, "needs_branch": True,
                     "evidence": [value for value in (description, clarification) if value],
                     "branch_explanation": ("Сверьте материал самой части и поставку для замены. "
                                            "Проверьте, что исключены авиационное применение и промышленная сборка. "
                                            "Код не подтверждает наличие документов.")}], None
        if _PART_HEAD.match(answer) and not _SEAT_MENTION.search(title):
            return [], _PART_CHECK
        title, answer, seat_question = _invoice_seat_text(title, answer)
        if seat_question:
            return [], seat_question
        if _SEAT_HEAD.match(title):
            source = _vehicle_seat_facts(title, description=True)
            detail = _vehicle_seat_facts(answer, description=False)
            if source is None:
                # An explicitly different seat (aircraft, furniture, toilet)
                # stays with the general catalogue, including its genuine leaves.
                if not _SEAT_VEHICLE.search(title) and not _SEAT_VEHICLE.search(answer) and "промышленной сборки" not in answer:
                    return None
                return [], _SEAT_SUBJECT
            if detail is None:
                if (not source[0] and _SEAT_HEAD.fullmatch(title)
                        and not _SEAT_VEHICLE.search(answer) and not _SEAT_RELATED.search(answer)
                        and "промышленной сборки" not in answer):
                    return None
                return [], _SEAT_SUPPLY if source[0] else _SEAT_SUBJECT
            if not (source[0] or detail[0]):
                return [], _SEAT_SUBJECT
            supply = _seat_supply(source, detail)
            if supply is None:
                return [], _SEAT_SUPPLY
            assembly = supply == "assembly"
            rows = [r for r in self.vehicle_seats if
                    (r["label"].startswith("для промышленной сборки моторных транспортных средств товарных позиций 8701")
                     if assembly else _normalize_title(r["label"]) == "прочие")]
            question = _SEAT_SUPPLY
        elif _FLOOR_HEAD.match(title) or _LINOLEUM_HEAD.match(title):
            source, detail = _flooring_facts(title), _flooring_facts(answer)
            if source is None or detail is None:
                # Preserve search on other clearly named materials, but reject
                # queries that contradict the title or state no usable facts.
                other_material = re.compile(r"(?:из )?(?:пвх|поливинилхлорида|пробки|дерева)\b")
                body = _FLOOR_HEAD.sub("", title, count=1).strip(" ,;:")
                if ((other_material.fullmatch(body) and not answer)
                        or (source == (False, False, None) and other_material.fullmatch(answer))):
                    return None
                return [], _FLOOR_KIND
            textile, other = source[0] or detail[0], source[1] or detail[1]
            kinds = {kind for _, _, kind in (source, detail) if kind}
            if kinds == {"linoleum"} and not other:
                rows = [r for r in self.floor_coverings if _normalize_title(r["label"]) == "линолеум"]
                question = _FLOOR_KIND
            elif textile and other and len(kinds) == 1 and "linoleum" not in kinds:
                nearby = [r for r in self.floor_coverings if _normalize_title(r["path"][-2]) == "прочие"]
                needle = kinds == {"needle_felt"}
                rows = [r for r in nearby if ("иглопробивным способом" in r["label"] if needle else r["label"] == "прочие")]
                question = _FLOOR_BACKING
            else:
                return [], _FLOOR_BACKING if textile else _FLOOR_KIND
        elif _foreign_floor_article(title) and ("линолеум" in answer or _FLOOR_HEAD.match(answer)
                                                 or "текстильной основе" in answer):
            return [], _FLOOR_ARTICLE
        elif "линолеум" in answer and not _FLOOR_MACHINERY.match(title):
            # Never let the application of an adhesive, tool or wall covering
            # become the subject of the invoice line.
            return [], _FLOOR_ARTICLE
        else:
            return None
        if len(rows) != 1 or (self.sources and question not in self.note_sources):
            return [], question
        return [{**rows[0], "needs_branch": True, "seat_floor_confirmed": True,
                 "evidence": [value for value in (description, clarification) if value]}], None

    def invoice_composition(self, description, clarification):
        fields = re.split(r"\s*[;\n]\s*состав\s*:\s*", description, maxsplit=1, flags=re.I)
        if len(fields) == 2:
            return self.composition_candidates(fields[0], fields[1], clarification)
        return None

    def composition_candidates(self, subject, statement, clarification=""):
        """Resolve a documented mass fraction only against complementary source branches."""
        title = _specific_title(subject)
        docs = set(self.categories.get(title, ())) | set(self.titles.get(title, ()))
        rows = [self.rows[i] for i in sorted(docs)]
        if not rows:
            rows, truncated = self.search(subject)
            if truncated:
                return None
        if len(rows) < 2:
            return None
        # Require the same named product below exactly two distinct physical
        # branches, one of which explicitly names the substance in the invoice.
        for depth, labels in enumerate(zip(*(row["path"] for row in rows))):
            if len(set(labels)) == 1:
                continue
            names = {_normalize_title(label) for label in labels}
            ingredient = next((n for n in names if n.startswith("содержащие ")), None)
            if len(names) != 2 or "прочие" not in names or not ingredient:
                return None
            subjects = {tuple(_normalize_title(s) for s in row["path"][depth+1:depth+2]) for row in rows}
            if len(subjects) != 1 or not all(subjects) or not _specific_title(next(iter(subjects))[0]):
                return None
            source_name = ingredient.removeprefix("содержащие ")
            question = (f"Укажите документированную массовую долю по признаку «{source_name}». "
                        "Сверьте исключения в полном пути официальной позиции.")
            original = _composition_fact(statement)
            fact = _composition_fact(clarification) if clarification else original
            if clarification:
                unknown = re.fullmatch(r"(?:(?:доля|состав) )?(?:неизвест(?:ен|на|но)|не (?:установлен|указан)[ао]?)",
                                       _normalize_title(statement.strip(" .")))
                if original != fact and not (unknown or not statement.strip()):
                    return [], "Уточнение расходится с исходной строкой состава. Сверьте спецификацию изготовителя."
            if not fact or fact[0] != source_name:
                return [], question
            _, fraction = fact
            if fraction > 100:
                return [], question
            # If the containing heading excludes a percentage or higher,
            # do not resolve a borderline product without its component roles.
            for heading in rows[0]["path"][:depth]:
                _, exclusion, tail = heading.casefold().partition("кроме")
                if exclusion and "%" in tail:
                    limit = re.search(r"(\d+(?:[.,]\d+)?)\s*мас\.?\s*%\s*или более", tail)
                    if not limit or fraction >= Decimal(limit[1].replace(",", ".")):
                        return [], question
            return [{**row, "needs_branch": True} for row in rows
                    if (_normalize_title(row["path"][depth]) == ingredient) == (fraction > 0)], None
        return None

    def split_candidates(self, former_code, former_source, description):
        """Narrow to current children of the selected article, never by number alone."""
        # A heading code padded with zeroes can be the full code of a former
        # leaf. Use only actual, direct children of the longest matching parent.
        unpadded = len(former_code.rstrip("0"))
        codes = next((self.terminal_children[former_code[:size]]
                      for size in range(9, max(4, unpadded) - 1, -1)
                      if former_code[:size] in self.terminal_children), None)
        if not codes:
            return []
        rows = [self.by_code[c] for c in codes]
        if len(rows) < 2:
            return []
        parent = rows[0]["path"][:-1]
        if not parent or any(r["path"][:-1] != parent for r in rows):
            return []
        if former_source:
            former = former_source["path"]
            if [_normalize_title(s) for s in parent] != [_normalize_title(s) for s in former]:
                return []
        else:
            # Old drafts without a source can offer a question on the current
            # edition only if the original description names this exact product.
            title = _specific_title(self.positive_label(parent[-1]).rstrip(" ,;:"))
            if not title or _normalize_title(description) not in {title, _normalize_title(parent[-1])}:
                return []
        return rows

    def index_intended_use(self, siblings):
        """Only complementary terminal children of the same physical parent qualify."""
        for children in siblings:
            if len(children) != 2:
                continue
            residual = next((c for c, label in children if _normalize_title(label) in {"прочие", "прочая", "прочее", "прочий"}), None)
            if not residual:
                continue
            specific = next(((c, label) for c, label in children if c != residual and
                             re.fullmatch(r"для [а-яё -]+(?: \d+\))?", label, re.I)), None)
            if specific:
                code, label = specific
                pair = (code, residual, label)
                self.intended_use[code] = pair
                self.intended_use[residual] = pair
                self.purpose_phrases.add(re.sub(r" \d+\)$", "", _normalize_title(label)))

    def require_intended_use(self, matches, description, clarification):
        user_text = _normalize_title(description + " " + clarification)
        prepared = []
        present = {row["code"] for row in matches}
        for row in matches:
            pair = self.intended_use.get(row["code"])
            if not pair:
                # A stated purpose in a compound leaf does not establish the
                # preceding construction, material or configuration.
                compound = re.search(r",\s*(?:предназначенн|пригодн|используем)[а-яё]*\s+для\b", row["label"], re.I)
                prepared.append({**row, "needs_branch": True} if compound else row)
                continue
            explicit = re.sub(r" \d+\)$", "", _normalize_title(pair[2]))
            # When the invoice explicitly states the listed use, keep the
            # dedicated path and the option to leave its evidence unresolved.
            stated = re.search(r"(?<!\w)" + re.escape(explicit) + r"(?!\w)", user_text) is not None
            if row["code"] != pair[1] or not stated:
                prepared.append({**row, "needs_branch": True, "purpose_pair": pair})
            other = pair[1] if row["code"] == pair[0] else pair[0]
            if other not in present and (not stated or other == pair[0]):
                prepared.append({**self.by_code[other], "needs_branch": True, "purpose_pair": pair,
                                 "evidence": ["Соседняя позиция того же изделия с иным назначением"]})
                present.add(other)
        return prepared

    def item_with_purpose(self, description: str, clarification: str):
        """Preserve an independently identified article before its intended use."""
        subject, separator, purpose = _normalize_title(description).partition(" для ")
        if not separator or not subject or not purpose:
            return None
        detail = _normalize_title(clarification)
        names_item = not detail or detail == subject or detail.startswith("для ")
        # An accessory for an article must not become the article through a
        # clarification, even when that article names a dedicated pair.
        core = subject if names_item else detail
        hits, limited = self.search(core)
        if not hits or limited:
            return None
        pair = self.intended_use.get(hits[0]["code"])
        if not pair or any(self.intended_use.get(row["code"]) != pair for row in hits):
            return None
        if not names_item or (detail.startswith("для ") and detail != "для " + purpose):
            return []
        # A different stated use is evidence for the question, not proof of
        # the residual code. The user must still choose a documented use.
        return hits

    def _index_fruit(self):
        """Derive product names and preparation branches from the accepted paths."""
        self.fruit_names = set()
        self.fruit_paths = []
        self.fruit_families = defaultdict(set)
        raw = [r for r in self.rows if "0803" <= r["code"][:4] <= "0810" and len(r["path"]) > 1]
        for row in raw:
            heading = row["path"][1]
            stem_title = re.split(r",?\s+свеж[а-я]*", heading, flags=re.I)[0]
            self.fruit_names.update(_food_names(stem_title))
            # A collective heading names its fruit species one level below.
            if re.search(r"\b(?:плоды|фрукты)\b", stem_title, re.I) and len(row["path"]) > 2:
                self.fruit_names.update(_food_names(row["path"][2]))
        for row in self.rows:
            prefix = row["code"][:4]
            if not (prefix == "2008" or prefix == "0813" or "0803" <= prefix <= "0810"):
                continue
            path = [self.positive_label(x).casefold().replace("ё","е") for x in row["path"][1:]]
            if not path or any(re.search(r"\bсмес[ьи]", level) for level in path[1:]):
                continue
            names, states = set(), set()
            group = _food_names(re.split(r",?\s+свеж[а-я]*", path[0])[0]) if prefix != "2008" else set()
            for level in path:
                named = set(map(_stem, _words(level))) & self.fruit_names
                if len(named) > 1:
                    # "Mandarins and similar citrus hybrids" names these
                    # fruits, not every member of the citrus family.
                    named.discard("цитрусов")
                if named:
                    names = named
                kinds = set()
                if re.search(r"\bсвеж", level):
                    kinds.add("fresh")
                if re.search(r"\bсушен", level):
                    kinds.add("dried")
                if kinds:
                    states = kinds
            if prefix == "2008":
                states = {"preserved"}
            elif "цитрусов" in group:
                for name in names:
                    self.fruit_families[name].add("цитрусов")
            if names and states:
                self.fruit_paths.append((row, names, states))

    def beverage_candidates(self, description, clarification):
        original = _normalize_title(description)
        # A fruit or wine mentioned as filling, flavour or raw material
        # does not change the article on this line.
        subject = re.split(r"\b(?:для|из|с)\s+", original, maxsplit=1)[0]
        noun = _BEVERAGE_NOUN.search(subject)
        if not noun:
            return None
        text = _normalize_title(description + " " + clarification)
        if "виноград" not in text and not re.fullmatch(r"(?:красн[а-я]* |бел[а-я]* )?вино(?: красн[а-я]*| бел[а-я]*)?", original):
            return None
        juice = bool(re.search(r"\bсок(?:и)?\b",text))
        wine = bool(re.search(r"\bвин[ао]\b",text))
        alcohol, remaining = _beverage_measure(text, _ALCOHOL)
        if juice == wine or alcohol is None or not re.search(r"\bбез добав(?:ки|ок|ления) спирта\b", text):
            return [], _BEVERAGE_FORM
        if juice and alcohol <= Decimal("0.5"):
            if _BRIX.search(remaining) and _VOLUME.search(remaining) and not _JUICE_VALUE.search(remaining):
                return [], _JUICE_NET_VALUE
            matches, question = _grape_juice(self.beverage_paths["juice"], remaining), _JUICE_FACTS
        elif wine:
            matches, question = _grape_wine(self.beverage_paths["wine"], remaining, alcohol), _WINE_FACTS
        else:
            return [], _BEVERAGE_FORM
        if len(matches) != 1:
            return [], question
        return [{**matches[0], "needs_branch": True, "evidence": [description, *([clarification] if clarification else [])]}], None

    def cutlery_set_candidates(self, description, clarification):
        original = _normalize_title(description)
        mixed = self.review_mixed_cutlery(description, clarification)
        if mixed is not None:
            return mixed
        subject = _CUTLERY_SET.match(original)
        if not subject:
            return None
        suffix = original[subject.end():].strip(" ,;:–—.")
        # The source uses "прочие" in both branches. A description borrowing
        # that word cannot establish the plating of the actual articles.
        named_other = original.startswith("наборы кухонных или столовых приборов прочие ")
        if named_other:
            suffix = suffix.removeprefix("прочие ")
        material, original_coating, supported = _cutlery_facts(suffix, answer=False)
        detail = _normalize_title(clarification)
        more_material, answer_coating, valid_answer = _cutlery_facts(detail, answer=True)
        if valid_answer and _UNKNOWN_SET_COATING.search(detail):
            return [], _CUTLERY_COATING if material or more_material else _CUTLERY_MATERIAL
        if material and more_material and material != more_material:
            return [], _CUTLERY_MATERIAL
        material = material or more_material
        if clarification and not answer_coating and not more_material:
            return [], _CUTLERY_COATING
        coatings = {c for c in (original_coating, answer_coating) if c}
        if not supported or not valid_answer or len(coatings) > 1:
            return [], _CUTLERY_COATING if material else _CUTLERY_MATERIAL
        if not coatings:
            return [], _CUTLERY_COATING
        coating = coatings.pop()
        if not material:
            return [], _CUTLERY_BASE if coating == "all" else _CUTLERY_MATERIAL
        return self._select_cutlery_set(description, clarification, coating, material)

    def _select_cutlery_set(self, description, clarification, coating, material):
        leaf_for_metal = {"steel": "из коррозионностойкой стали", "aluminium": "прочие"}.get(material)
        matches = []
        for row in self.cutlery_sets:
            parent = _normalize_title(row["path"][2])
            leaf = _normalize_title(row["label"])
            if coating == "none":
                fits = parent.endswith("приборов прочие") and leaf == leaf_for_metal
            else:
                fits = ("по крайней мере, одно изделие" in parent and
                        (leaf.startswith("содержащие только изделия") if coating == "all"
                         else _normalize_title(row["path"][-2]) == "прочие" and leaf == leaf_for_metal))
            if fits:
                matches.append(row)
        if len(matches) != 1:
            return [], _CUTLERY_COATING
        return [{**matches[0], "needs_branch": True,
                 "evidence": [fact for fact in (description, clarification) if fact]}], None

    def review_mixed_cutlery(self, description, clarification):
        """Return current candidates and question, or None for unrelated invoice lines."""
        # This path uses only material, packing and composition stated in the
        # description/answer. The worksheet quantity counts commercial units.
        title, answer = map(_normalize_title, (description, clarification))
        original_kinds, answer_kinds = map(_cutlery_article_kinds, (title, answer))
        if len(original_kinds) < 2:
            if not _CUTLERY_SET.match(title):
                return None
            # A counted unnamed component is part of the composition even
            # though it cannot establish a kind or count for the note 3 ratio.
            incomplete = ((original_kinds and _COUNTED_UNSPECIFIED_ARTICLE.search(title))
                          or (answer_kinds and _COUNTED_UNSPECIFIED_ARTICLE.search(answer)))
            if len(answer_kinds) < 2 and not incomplete:
                return None
        # Sets composed entirely of articles named in heading 8215 are read
        # directly there. Note 3 only tests sets containing knives of 8211.
        kinds = set(original_kinds + answer_kinds)
        composition_question = _MIXED_COMPOSITION if "table_knife" in kinds or "unspecified" in kinds else _8215_COMPOSITION
        original = _mixed_facts(title, answer=False)
        detail = _mixed_facts(answer, answer=True)
        material_issue = None
        described_items = set()
        if original is None or detail is None:
            if original is None and detail is None:
                return [], composition_question
            missing_title = original is None
            recovered = _unresolved_set_material(title if missing_title else answer, answer=not missing_title)
            if recovered is None:
                return [], composition_question
            facts, material_issue, described_items = recovered
            if missing_title:
                original = facts
            else:
                detail = facts
        packed, original_items, material, coating, last_material, last_coating = original
        more_packed, more_items, more_material, more_coating, last_detail_material, last_detail_coating = detail
        if (last_coating and last_detail_coating and last_coating != last_detail_coating
                and next(reversed(original_items)) == next(reversed(more_items))):
            return [], _CUTLERY_COATING
        if not (packed or more_packed):
            return [], composition_question
        if original_items and more_items and original_items.keys() != more_items.keys():
            return [], composition_question
        items = dict(original_items)
        for kind, value in more_items.items():
            if kind in items and items[kind] is not None and value != items[kind]:
                return [], composition_question
            items[kind] = value
        if len(items) < 2 or None in items.values() or described_items - items.keys():
            return [], composition_question
        if "table_knife" in items:
            other_count = sum(count for kind, count in items.items() if kind != "table_knife")
            if items["table_knife"] > other_count:
                return [], _MIXED_RATIO
        if self.sources and composition_question not in self.note_sources:
            return [], composition_question
        known_metals = {m for m in (material, more_material) if m}
        if material_issue == _CUTLERY_DIFFERENT_METALS or (material_issue and not known_metals):
            return [], material_issue
        if len(known_metals) != 1:
            if not known_metals and (coating or more_coating):
                return [], _CUTLERY_BASE if "all" in (coating, more_coating) else _CUTLERY_VERIFY_MATERIAL
            return [], _CUTLERY_MATERIAL
        if _UNKNOWN_SET_COATING.search(answer):
            return [], _CUTLERY_COATING
        set_metal = known_metals.pop()
        for local in (last_material, last_detail_material):
            if local and local != set_metal:
                return [], _CUTLERY_MATERIAL
        if coating and more_coating and coating != more_coating:
            return [], _CUTLERY_COATING
        set_coating = coating or more_coating
        local_coatings = {last_coating, last_detail_coating}
        if (not set_coating or (set_coating == "all" and "none" in local_coatings)
                or (set_coating == "none" and "plated" in local_coatings)):
            return [], _CUTLERY_COATING
        rows, question = self._select_cutlery_set(description, clarification, set_coating, set_metal)
        return [{**row, "mixed_set_confirmed": True} for row in rows], question

    def single_cutlery_candidates(self, description, clarification):
        original = _normalize_title(description)
        knife = _TABLE_KNIFE.match(original)
        if knife:
            suffix = original[knife.end():].strip(" ,;:.")
            detail = _normalize_title(clarification)
            source_blade, answer_blade = _FIXED_BLADE.match(suffix), _FIXED_BLADE.match(detail)
            if not source_blade and not answer_blade:
                return [], _KNIFE_BLADE
            parts = _knife_materials(suffix[source_blade.end():] if source_blade else suffix)
            more = _knife_materials(detail[answer_blade.end():] if answer_blade else detail)
            if parts is None or more is None or any(k in parts and parts[k] != v for k, v in more.items()):
                return [], _KNIFE_MATERIAL
            parts.update(more)
            if len(parts) != 2 or parts["лезвие"] not in {"stainless", "углеродистой стали"}:
                return [], _KNIFE_MATERIAL
            leaf = ("столовые ножи с ручкой и лезвием из коррозионностойкой стали"
                    if set(parts.values()) == {"stainless"} else "прочие")
            matches = [r for r in self.fixed_knives if _normalize_title(r["label"]) == leaf]
            if len(matches) != 1:
                return [], _KNIFE_MATERIAL
            return [{**matches[0], "needs_branch": True, "fixed_blade_confirmed": True,
                     "evidence": [fact for fact in (description, clarification) if fact]}], None
        article = _SINGLE_ARTICLE.match(original)
        if article is not None and article.lastgroup == "table_knife":
            return None
        needs_purpose = article is None
        if needs_purpose:
            article = _UNQUALIFIED_TONGS.match(original)
            if article is None:
                return None
        source_facts = original[article.end():].strip(" ,;:")
        answer = _normalize_title(clarification)
        separate = _SEPARATE_SUPPLY.match(answer)
        if separate:
            answer = answer[separate.end():].lstrip(" ,;:")
        if needs_purpose:
            # The clarification can add a purpose, but cannot replace an
            # already named purpose or an unsupported article in the title.
            if not _single_article_facts(source_facts)[2]:
                return None
            purpose = _SUGAR_USE.match(answer)
            if not purpose:
                return [], _SINGLE_TONGS_USE
            answer = answer[purpose.end():].lstrip(" ,;:")
            if not separate:
                separate = _SEPARATE_SUPPLY.match(answer)
                if separate:
                    answer = answer[separate.end():].lstrip(" ,;:")
        source_separate = _SEPARATE_SUPPLY.match(source_facts)
        if source_separate:
            source_facts = source_facts[source_separate.end():].lstrip(" ,;:")
        if re.search(r"\bнабор(?:а|ом|е|ы)?\b", answer):
            return [], _SINGLE_SET_SUPPLY
        # Counts can also follow the name («щипцы для сахара, 2 шт.»).
        # They describe physical units and do not determine their presentation.
        source_count, source_facts = _stated_piece_count(source_facts)
        more_count, answer = _stated_piece_count(answer)
        counts = {n for n in (_set_item_count(article), source_count, more_count) if n is not None}
        if len(counts) > 1:
            return [], _SINGLE_SUPPLY
        if ((_single_article_needs_supply(article) or any(n > 1 for n in counts)) and not (separate or source_separate)
                and not re.search(r"\bотдельные\b", article[0])):
            return [], _SINGLE_SUPPLY
        material, coating, valid = _single_article_facts(source_facts)
        more_material, more_coating, supported = _single_article_facts(answer)
        if not valid or not supported:
            return [], _SINGLE_MATERIAL if needs_purpose else _SINGLE_COATING
        if answer and not more_material and not more_coating:
            return [], _SINGLE_COATING
        if material and more_material and material != more_material:
            return [], _SINGLE_MATERIAL
        if coating and more_coating and coating != more_coating:
            return [], _SINGLE_COATING
        coating = coating or more_coating
        material = material or more_material
        if not coating:
            return [], _SINGLE_MATERIAL if separate and not material else _SINGLE_COATING
        # The heading is for articles of base metal. A coating by itself
        # does not prove that the underlying article is within the heading.
        if not material:
            return [], _SINGLE_MATERIAL
        matches = []
        for row in self.single_cutlery:
            path = list(map(_normalize_title, row["path"][2:]))
            if coating == "plated":
                fits = path == ["прочие", "покрытые драгоценным металлом гальваническим способом"]
            else:
                leaf = "из коррозионностойкой стали" if material == "stainless" else "прочие"
                fits = path == ["прочие", "прочие", leaf]
            if fits:
                matches.append(row)
        if len(matches) != 1:
            return [], _SINGLE_MATERIAL
        return [{**matches[0], "needs_branch": True, "single_cutlery_confirmed": True,
                 "evidence": [fact for fact in (description, clarification) if fact]}], None

    def tyre_candidates(self, description, clarification):
        original, detail = map(_normalize_title, (description, clarification))
        subject, original_sizes = _tyre_size_facts(original)
        details, detail_sizes = _tyre_size_facts(detail)
        if not _tyre_article(subject):
            return None
        # An interrogative invoice cell is not an assertion by the supplier.
        # Do not silently remove its question mark during vocabulary matching.
        if any(mark in original or mark in detail for mark in ("?", "？")):
            return [], _TYRE_CONFLICT
        sizes = original_sizes | detail_sizes
        if len(sizes) > 1:
            return [], _TYRE_SIZE
        subject, original_load, original_load_unknown = _tyre_load_facts(subject)
        details, detail_load, detail_load_unknown = _tyre_load_facts(details)
        loads = original_load | detail_load
        if (len(loads) > 1 or detail_load_unknown or (original_load_unknown and not detail_load)
                or (original_load_unknown and original_load)):
            return [], _TYRE_LOAD
        text = subject + " " + details
        # Some unrelated Russian nouns are also called a "шина".
        if _TYRE_HOMONYM.search(original):
            return None
        if not _tyre_supported(text):
            if loads or re.search(_TYRE_LOAD_LABEL, text):
                return [], _TYRE_LOAD
            # A number attached to a speed marking cannot supply load.
            # Ask about load only once the rest identifies a new bus/truck tyre.
            speed = re.search(r"\bиндекс скорости\s*[:=]?\s*[0-9]+\b", text)
            if speed:
                rest = text[:speed.start()] + " " + text[speed.end():]
                states, uses, _ = _tyre_facts(rest)
                if states == {"new"} and uses == {"commercial"} and _tyre_supported(rest):
                    return [], _TYRE_LOAD
            return [], _TYRE_SHAPE
        original_states, original_uses, original_no = _tyre_facts(original)
        detail_states, detail_uses, detail_no = _tyre_facts(detail)
        states = original_states | detail_states
        uses = original_uses | detail_uses
        if len(states) > 1 or len(uses) > 1 or ("retreaded" in states and (original_no or detail_no)):
            return [], _TYRE_CONFLICT
        if _TYRE_UNKNOWN.search(detail):
            return [], _TYRE_STATE if not states else _TYRE_USE
        if _TYRE_UNKNOWN.search(original):
            if "назначение" in original and not detail_uses:
                return [], _TYRE_USE
            if not detail_states and not original_states:
                return [], _TYRE_STATE
        if not states or (states == {"used"} and not (original_no or detail_no)):
            return [], _TYRE_STATE
        if not uses:
            return [], _TYRE_USE
        state, use = states.pop(), uses.pop()
        rows = []
        for row in self.tyre_paths:
            path = row["path"]
            if state == "new" and len(path) > 2 and path[1].startswith("Шины и покрышки пневматические резиновые новые"):
                if path[2].startswith(_TYRE_LABELS[use]):
                    rows.append(row)
            elif len(path) >= 4 and path[2] == "шины и покрышки восстановленные:" and state == "retreaded":
                target = "прочие" if use in {"motorcycle", "bicycle"} else _TYRE_LABELS[use]
                if path[3].startswith(target):
                    rows.append(row)
            elif (state == "used" and len(path) == 4 and path[2] == "шины и покрышки пневматические, бывшие в употреблении:"
                  and (use == "aircraft" or path[3] == "прочие")):
                rows.append(row)
        if not rows:
            return [], _TYRE_USE
        if sizes and state == "new" and use == "passenger":
            rows = _tyre_rim_branch(rows, next(iter(sizes))[2])
        question = None
        if state == "new" and use == "commercial":
            if loads:
                rows = _tyre_load_branch(rows, next(iter(loads)))
            else:
                question = _TYRE_LOAD
        return [{**r, "needs_branch": True, "evidence": [v for v in (description, clarification) if v]}
                for r in rows], question

    def textile_candidates(self, description, clarification):
        thread = _rubber_thread_rows(self, description, clarification)
        if thread is not None:
            return thread
        original = _normalize_title(description)
        text = _normalize_title(description + " " + clarification)
        subject = _cloth_subject(original)
        if subject == "curtain":
            rows, question = _curtain_rows(self.textile_paths["6303"], text), _TEXTILE_FORM
        elif subject == "cloth":
            if re.search(r"покрыти|полиуретан|ламинир|пропит", text.replace("без покрытия", "")):
                rows, question = _coated_rows(self.textile_paths["5903"], text), _TEXTILE_COAT
            elif re.search(r"декоративн|для штор|нетекстурирован|полиэфир|полиэстер", text) and not re.search(r"хлопчатобумажн|хлопков", original):
                rows, question = _roll_rows(self.textile_paths["5407"], text), _TEXTILE_ROLL
            else:
                return None
        else:
            return None
        if len(rows) != 1:
            return [], question
        row = rows[0]
        return [{**row, "needs_branch": True, "evidence": [description, clarification]}], None

    def dairy_candidates(self, description, clarification):
        original = _normalize_title(description)
        milk = bool(_DAIRY_MILK.search(original))
        dessert = bool(_DAIRY_DESSERT.search(original))
        if not (milk or dessert):
            # The ingredient alone does not make a drink, mixture or other
            # compound article milk, even after a later clarification.
            return ([], _DAIRY_FORM) if re.search(r"\bмолочн[а-я]*\s+(?:продукт|напиток|смесь)|\b(?:смесь|заменител)[а-я ]*молочн", original) else None
        text = _normalize_title(description + " " + clarification)
        frozen = bool(_DAIRY_DESSERT.search(text))
        if frozen != dessert or (milk and frozen) or re.search(r"\b(?:сыр|смесь|сгущенн|растительн|заменител|напиток|ароматиз|составно|кефир|йогурт|сыворот)",text):
            return [], _DAIRY_FORM
        fat_values = list(_FAT_VALUE.finditer(text))
        if len(fat_values)!=1 or (dessert and "молочн" not in fat_values[0][1]):
            return [], _DAIRY_FAT
        fat = _dairy_value(fat_values[0][2], "%")
        if not 0<=fat<=100:
            return [], _DAIRY_FAT
        remaining = _FAT_VALUE.sub(" ",text)
        if dessert:
            if "без молочных ингредиентов" in text and fat:
                return [], _DAIRY_COMPOSITION
            form, size, sugar, child = "frozen", None, False, False
        else:
            dry, liquid = bool(_DAIRY_POWDER.search(text)), bool(_DAIRY_LIQUID.search(text))
            if dry == liquid or (liquid and "несгущенн" not in text):
                return [], _DAIRY_FORM
            if "грудных детей" in text:
                return [], _DAIRY_COMPOSITION
            child = True if "детского питания" in text else (False if "обычного назначения" in text else None)
            if child and (dry or "обычного назначения" in text):
                return [], _DAIRY_COMPOSITION
            additions = list(_DAIRY_ADDITIVES.finditer(text))
            if len(additions)!=1:
                return [], _DAIRY_COMPOSITION
            sugar = additions[0][1] != "без"
            if liquid and sugar:
                return [], _DAIRY_FORM
            containers = list(_DAIRY_PACKAGE.finditer(text))
            if len(containers) != 1:
                return [], _DAIRY_SIZE
            container = containers[0]
            dimension = container["before"] or container["after"]
            is_mass = container["unit"] in {"г","кг"}
            if is_mass != dry or (dimension and dimension.startswith("масс") != is_mass):
                return [], _DAIRY_SIZE
            size = _dairy_value(container["value"], container["unit"])
            if size <= 0:
                return [], _DAIRY_SIZE
            form = "dry" if dry else "liquid"
            remaining = _DAIRY_PACKAGE.sub(" ",_DAIRY_ADDITIVES.sub(" ",remaining))
        remaining = _DAIRY_LANGUAGE.sub(" ",remaining)
        if _words(remaining) or re.search(r"\d|[%<>≠±]",remaining):
            return [], _DAIRY_COMPOSITION
        rows = _dairy_branch(self.dairy_paths[form],2,fat,size,sugar,child)
        if len(rows)!=1:
            return [], _DAIRY_COMPOSITION if child is None else _DAIRY_FORM
        return [{**rows[0], "needs_branch":True, "evidence":[description, *([clarification] if clarification else [])]}], None

    def fruit_candidates(self, description: str, clarification: str):
        """Match a named edible fruit to its documented form before ranking."""
        source = _normalize_title(description)
        detail = _normalize_title(clarification)
        words = _words(source)
        names = {_stem(w) for w in words} & self.fruit_names
        if not names:
            return None
        text = " ".join((source, detail)).strip()
        focus = {_stem(w) for w in _words(detail)} & self.fruit_names
        if len(names) != 1 or (focus and focus != names):
            return [], _FOOD_SUBJECT
        name = next(iter(names))
        # A fruit used in a juice, mixture, peel or accessory is not the
        # whole product. Do not let a later processing answer replace it.
        rest = _FOOD_FACTS.sub(" ", _FOOD_SUGAR.sub(" ", text))
        inspect = [w for w in _words(rest) if _stem(w) != name]
        if inspect or re.search(r"\b(?:не|кроме|исключая|смесь|смеси)\b", rest):
            return [], _FOOD_SUBJECT
        states = {state for state, pattern in _FOOD_STATES.items() if pattern.search(text)}
        if len(states) != 1:
            return [], _FOOD_PROCESS
        state = next(iter(states))
        if state == "preserved" and not re.search(r"\bв\s+воде\b", text):
            return [], _FOOD_PREPARATION
        if state != "preserved" and (_FOOD_COMPOSITION.search(text) or re.search(r"\d", text)):
            return [], _FOOD_SUBJECT
        names = {name}
        if state == "preserved":
            names.update(self.fruit_families.get(name, ()))
            if name == "цитрусов":
                names.update(self.fruit_families)
        rows = [r for r, products, methods in self.fruit_paths if products & names and state in methods]
        if state == "preserved":
            if not self.food_notes_source:
                return [], "Сверьте дополнительные примечания главы 20 для этой редакции каталога."
            rows = _food_composition(rows, text, name)
            if rows is None:
                return [], _FOOD_PREPARATION
            # A named species takes precedence over its residual sibling,
            # only under the same preparation and packaging.
            named_parents = {tuple(r["path"][:-1]) for r in rows if name in _food_names(r["label"])}
            rows = [r for r in rows if not (tuple(r["path"][:-1]) in named_parents
                    and _normalize_title(r["label"]) in {"прочие", "прочая", "прочий"})]
        else:
            # A stated variety or taste must actually occur in the path.
            traits = {p for p in _FOOD_TRAITS if re.search(r"\b"+p, text)}
            if traits:
                rows = [r for r in rows if all(re.search(r"\b"+p, " ".join(r["path"][1:]).casefold()) for p in traits)]
        if not rows:
            return [], _FOOD_SUBJECT
        evidence = [description, *([clarification] if detail else [])]
        if state == "preserved":
            threshold = 13 if name in {"ананас", "виноград"} else 9
            evidence.append(f"Содержание сахара по дополнительным примечаниям 2 и 3. Для этого плода превышение {threshold}% относится к ветви с добавками сахара.")
        return [{**r, "needs_branch": True, "evidence": evidence} for r in rows], None

    def needs_product_name(self, text: str) -> bool:
        name = _normalize_title(text)
        # A bare use or other attribute needs its governing article.
        stated = re.sub(r" \d+\)$", "", name)
        if any(stated == phrase or (stated.endswith(" " + phrase)
                   and all(w in _GENERIC for w in _words(stated[:-len(phrase)])))
               for phrase in self.purpose_phrases):
            return True
        return name in self.qualifiers or context_only(name)

    def _prefix(self, prefix: str) -> dict[int,int]:
        if prefix in self.postings:
            return self.postings[prefix]
        if len(prefix) < 4:
            return {}
        matches = {}
        position = bisect_left(self.vocabulary,prefix)
        for offset in range(position,len(self.vocabulary)):
            word = self.vocabulary[offset]
            if not word.startswith(prefix):
                break
            for doc,grade in self.postings[word].items():
                matches[doc]=max(matches.get(doc,0),grade)
        return matches

    def _evidence(self, word: str, allow_alias: bool) -> dict:
        stem = _stem(word)
        literal = self._prefix(stem)
        evidence = {doc:(grade+6,word) for doc,grade in literal.items()}
        # Resolve an instrumental adjective supplied by the user to an
        # attested dictionary form. Folding the source globally would also
        # promote a material only mentioned as a mixture in a broad heading.
        if len(word) > 5 and word.endswith(("ым", "им")):
            for doc, grade in self.postings.get(word[:-2], {}).items():
                evidence.setdefault(doc, (grade + 5, word))
        # A fleeting vowel can reappear in the dictionary headword, as in
        # стержнем/стержень and ремнем/ремень. Match only an attested stem.
        headword = re.sub(r"н(?:ем|ём|я|и)$", "ень", word)
        if word != headword:
            for doc, grade in self.postings.get(_stem(headword), {}).items():
                evidence.setdefault(doc, (grade + 5, f"{word} → {headword}"))
        corroboration = defaultdict(int)
        variants = self.aliases.get(stem,[]) if allow_alias else []
        hints = tuple(v for v in variants if v.isdigit())
        for variant in variants:
            terms = [_stem(w) for w in _words(variant)]
            if not terms or terms == [stem]:
                continue
            parts = [self._prefix(t) for t in terms]
            for doc in set.intersection(*(set(p) for p in parts)):
                if hints and not self.rows[doc]["code"].startswith(hints):
                    continue
                grade = min(p[doc] for p in parts)
                corroboration[doc] += int(grade >= 3)
                score = grade + (2 if len(parts)==1 else 1)
                if score > evidence.get(doc,(0,""))[0]:
                    evidence[doc]=(score,f"{word} → {variant}")
        # A heading hint can rank attested wording but cannot supply a product
        # or make all of the heading's children suitable for the invoice.
        if hints:
            evidence = {doc:(score+2*int(self.rows[doc]["code"].startswith(hints))+3*min(3,corroboration[doc]),why) for doc,(score,why) in evidence.items()}
        return evidence

    def _trade_paths(self, terms):
        """Locate sibling product kinds actually named by joint synonym wording."""
        key = tuple(terms)
        if key not in self.trade_branches:
            results = []
            for doc, row in enumerate(self.rows):
                path = row["path"]
                for i in range(len(path)-1, 0, -1):
                    words = [_stem(w) for w in _words(self.positive_label(path[i]))]
                    if not all(any(word.startswith(term) for word in words) for term in terms):
                        continue
                    # More specific named goods (e.g. ski boots below sports
                    # footwear) need separate evidence; residual leaves can
                    # represent the parent as a conditional alternative.
                    if all(re.fullmatch(r"проч(?:ая|ее|ие|ие изделия|ий)[:.]?", text.strip().lower())
                           for text in path[i+1:]):
                        results.append((doc, path[i]))
                    break
            self.trade_branches[key] = results
        return self.trade_branches[key]

    def trade_candidates(self, description: str, clarification: str):
        """Offer actual material/use branches when a trade name spans headings."""
        initial = _normalize_title(description)
        subject = _words(re.split(r"\b(?:для|из)\b", initial, maxsplit=1)[0])
        if _NEGATION.search(description) or _NEGATION.search(clarification):
            return None
        words = list(dict.fromkeys(_words(description + " " + clarification)))
        if len(_words(initial)) == 1:
            named = self.named_headings.get(_stem(initial), ())
            if len(named) > 1:
                required = _words(clarification)
                if re.search(r"\d", clarification):
                    return []
                evidence = [self._evidence(w, False) for w in required]
                return [{**self.rows[doc], "needs_branch": True,
                         "evidence": [self.rows[doc]["path"][1].rstrip(":"), *required]}
                        for doc in named if all(doc in hits for hits in evidence)]
        subject_stems = {_stem(v) for v in subject}
        for alias, terms in self.trade_terms.items():
            # A commercial synonym and the same official product description
            # in either word order lead to the same material and purpose question.
            if alias in subject_stems:
                matched = [w for w in subject if _stem(w) == alias]
            elif set(terms) <= subject_stems:
                matched = [w for w in subject if _stem(w) in terms]
            else:
                continue
            pool = self._trade_paths(terms)
            if len({self.rows[doc]["code"][:4] for doc, _ in pool}) < 2:
                continue
            # Audience alone cannot establish a material or intended use.
            required = [w for w in words if w not in matched and _stem(w) not in {"мужск","женск","взросл"}]
            if any(re.search(r"\d", text) for text in (description, clarification)):
                return []
            evidence = [self._evidence(w, False) for w in required]
            query_roles = _material_roles(description + " " + clarification)
            role_paths = {doc: [_material_roles(self.positive_label(name)) for name in self.rows[doc]["path"][1:]]
                          for doc, _ in pool} if query_roles else {}
            known_roles = {role for path in role_paths.values() for step in path for role in step}
            relevant = {k: v for k, v in query_roles.items() if k in known_roles}
            result = []
            for doc, label in pool:
                if not all(doc in hits for hits in evidence):
                    continue
                path = role_paths.get(doc, ())
                if any(not any(role in step for step in path)
                       or any(not terms.issubset(step[role]) for step in path if role in step)
                       for role, terms in relevant.items()):
                    continue
                result.append({**self.rows[doc], "needs_branch": True,
                               "evidence": [f"{' '.join(matched)} → {label.rstrip(':')}", *required]})
            return result
        return None

    def needs_branch_choice(self, description: str, matches: list[dict]) -> bool:
        words = _words(description)
        if len(matches) < 2 or not words:
            return False
        # A general product name can cross headings. A bare set or assembly
        # does not establish the distinguishing contents of its individual leaves.
        headings = {m["code"][:4] for m in matches}
        if words[0] in _GENERIC or (len(words) == 1 and len(headings) > 1):
            return True
        title = _specific_title(description)
        if not title or title not in self.titles or len(headings) < 2:
            return False
        # A verbatim article may be a leaf in one heading and listed by name
        # in another heading for a different material. Both require a choice.
        phrase = re.compile(r"(?<!\w)" + re.escape(title) + r"(?!\w)")
        stated = {r["code"][:4] for r in matches if any(
            phrase.search(_normalize_title(self.positive_label(label))) for label in r["path"][1:])}
        return len(stated) > 1

    def confirmed_branch(self, description: str, clarification: str) -> list[dict] | None:
        """Resolve an official category or shared leaf qualifier without guessing its child."""
        wanted = _normalize_title(clarification)
        if not wanted:
            return None
        categories = self.categories.get(wanted, ())
        titles = self.titles.get(wanted) or self.named_purposes.get(_USE_CLAUSE.sub(" ", wanted), ())
        # A complete relation can be split across the two fields. Check
        # the noun independently, allowing attested inflection in the label.
        relation = _USE_CLAUSE.sub(" ", " " + wanted).strip()
        if not titles and not categories and re.match(r"^во? ", relation):
            titles = [d for name, docs in self.named_purposes.items()
                      if name.endswith(" " + relation) for d in docs]
        if categories or titles:
            original = _subject_words(description)
            if not original:
                return []
            subject = original[0]
            forms = _word_forms(subject)
            pool = []
            for d in dict.fromkeys([*categories, *titles]):
                row = self.rows[d]
                if d in titles:
                    name = _subject_words(self.positive_label(row["label"]))
                    named = bool(name and forms & _word_forms(name[0]))
                else:
                    named = subject not in _GENERIC and bool(forms & self.heading_subjects[row["code"][:4]])
                if not named:
                    continue
                # An express different use or material cannot be overwritten
                # by a later category. Unknown wording asks for clarification.
                available = {form for label in row["path"][1:] for w in _words(self.positive_label(label))
                             for form in _word_forms(w)}
                if all(w == subject or _word_forms(w) & available for w in _words(description)):
                    pool.append(d)
            if categories:
                specific = []
                for d in pool:
                    path = self.rows[d]["path"]
                    if d not in categories:
                        continue
                    level = next(i for i, label in enumerate(path) if _normalize_title(label) == wanted)
                    if any(forms & _word_forms(word) for label in path[level + 1:]
                           for word in _subject_words(self.positive_label(label))[:1]):
                        specific.append(d)
                if specific:
                    pool = specific
            return [{**self.rows[d], "needs_branch": len(pool) > 1 or d in categories,
                     "evidence": [subject, clarification]} for d in pool]

        if wanted not in self.qualifiers:
            return None
        # Two identical material leaves under different parent conditions can
        # both match. A deeper parent by itself is no reason to discard one.
        product, _ = self.search(description)
        headings = {r["code"][:4] for r in product}
        if not headings:
            return None
        words = _words(description)
        product_hits = [self._evidence(w, True) for w in words]
        matches = [r for d, r in enumerate(self.rows) if r["code"][:4] in headings
                   and _normalize_title(r["label"]) == wanted and all(d in hits for hits in product_hits)]
        if len(matches) < 2:
            return None
        return [{**r, "needs_branch": True, "evidence": [description, clarification]} for r in matches]

    def names_article(self, description: str, row: dict) -> bool:
        """Require a product noun, not just words following a purpose or material."""
        name = _normalize_title(_IDENTIFIERS.sub(" ", description))
        if not name or context_only(name):
            return False
        subject = _subject_words(name)
        if not subject:
            return False
        forms = _word_forms(subject[0])
        for depth, label in enumerate(row["path"][1:], 1):
            positive = _normalize_title(self.positive_label(label))
            if name == positive:
                return True
            # A lone inflected word under a different parent can be a
            # dependent genitive ("каталоги / часов"), not a product.
            if depth > 1 and len(_words(positive)) == 1 and positive.endswith(("ов", "ев", "ей", "и")):
                continue
            for part in re.split(r"[,;]\s+(?=[^,;]+\s+(?:и|или)\s+)", positive):
                head = re.split(r"[(),;]|\b(?:для|из|при|в|во|на|с|со|от|под)\b", part, maxsplit=1)[0]
                for member in re.split(r"\s+(?:и|или)\s+", head):
                    noun = _subject_words(member)
                    if not noun or not forms & _word_forms(noun[0]):
                        continue
                    # Stemming a soft sign may conflate two distinct nouns.
                    if subject[0] != noun[0] and subject[0].rstrip("ь") == noun[0].rstrip("ь"):
                        continue
                    return True
        # A trade synonym must describe a real article in this path.
        # In particular a part of the advertised article is not sufficient.
        if len(_words(name)) == 1 and not any(
                re.match(r"^(?:части|принадлежности)\b", _normalize_title(p)) for p in row["path"][1:]):
            return any(reason.startswith(name + " → ") for reason in row.get("evidence", ()))
        return False

    def refine_product(self, description: str, clarification: str):
        """Narrow the original article before any ranking or presentation limit."""
        if not _product_words(description):
            return [], False
        # A complete quoted label may contain numeric bounds. Never drop numbers
        # to make a partial description fit a different size or application.
        combined = _normalize_title(description + " " + clarification)
        exact = self.titles.get(combined)
        if exact:
            return [{**self.rows[i], "needs_branch": True} for i in exact], False

        # Determine eligibility on the description alone. Re-scoring with extra
        # words can otherwise promote a different article in a shared heading.
        original, _ = self.search(description, limit=len(self.rows))
        if not original:
            return [], False
        codes = {r["code"] for r in original}
        narrowed, limited = self.search(combined, within_title=description, limit=len(self.rows))
        result = [r for r in narrowed if r["code"] in codes]
        # Prefer the article itself to e.g. parts whose description merely
        # mentions the article. Keep all directly named variants for branching.
        title = _normalize_title(description)
        direct = [r for r in result if _normalize_title(self.positive_label(r["label"])).startswith(title + " ")]
        if direct:
            return direct, limited
        return [r for r in result if self.names_article(description, r)], limited

    def search(self, text: str, limit: int=40, *, within_title: str = "") -> tuple[list[dict],bool]:
        text = _IDENTIFIERS.sub(" ",text)
        if _NEGATION.search(text) or self.needs_product_name(text):
            return [],False
        if re.search(r"\d", text):
            # Numeric conditions must match verbatim. Never discard an
            # unmatched size, range or heading number to find an article.
            exact = self.titles.get(_normalize_title(text), ()) if not within_title else ()
            return [{**self.rows[d], "needs_branch": True} for d in exact], False
        words = list(dict.fromkeys(_words(text)))
        if not words or len(words)>12 or all(w in _GENERIC for w in words):
            return [],False
        # A synonym belonging only to the intended use cannot identify an
        # accessory as its host ("чехол для ноутбука").
        subject = set(_words(re.split(r"\b(?:для|из)\b",text.casefold(),maxsplit=1)[0]))
        choices = [self._evidence(w,w in subject) for w in words]
        # A material or intended use narrows the originally named product.
        # Competing products in a shared heading cannot replace its exact leaves.
        scope = self.titles.get(_specific_title(within_title)) if within_title else None
        if scope:
            for word, matches in zip(words, choices):
                # Genitives such as "магния" and "вольфрама" can name a
                # material spelled "магний" or "вольфрам" in the official path.
                nominative = re.sub(r"(?:ием|ию|ия|ии)$", "ий", word)
                for variant in dict.fromkeys((nominative, word.removesuffix("а"))):
                    if variant == word or len(variant) < 3:
                        continue
                    alternatives = self._evidence(variant, False)
                    for doc in scope:
                        if doc in alternatives and doc not in matches:
                            score, _ = alternatives[doc]
                            matches[doc] = (score - 1, f"{word} → {variant}")
        if not all(choices):
            return [],False
        common = set.intersection(*(set(c) for c in choices))
        if scope:
            common.intersection_update(scope)
        # A lower branch can settle a positive/negative distinction stated as
        # alternatives in the common heading (e.g. roasted or unroasted).
        for word in words:
            term = _stem(word)
            opposite = term[2:] if term.startswith("не") else "не" + term
            if len(opposite) < 3 or opposite not in self.postings or term not in self.postings:
                continue
            conflict = common.intersection(self.postings[opposite], self.postings[term])
            for doc in conflict:
                for label in reversed(self.rows[doc]["path"][1:]):
                    tokens = {_stem(token) for token in _words(self.positive_label(label))}
                    if term in tokens or opposite in tokens:
                        if opposite in tokens and term not in tokens:
                            common.discard(doc)
                        break
        # A term in a broad heading listing several distinct goods is weak
        # evidence when a matching sibling actually names that term lower down.
        # Keep branches whose profile is not dominated across all query words.
        best_in_heading = {}
        for doc in common:
            heading = self.rows[doc]["code"][:4]
            profile = tuple(c[doc][0] for c in choices)
            current = best_in_heading.setdefault(heading,[])
            if any(all(a >= b for a,b in zip(p,profile)) for p in current):
                continue
            current[:] = [p for p in current if not all(a >= b for a,b in zip(profile,p))]
            current.append(profile)
        common = [doc for doc in common if tuple(c[doc][0] for c in choices) in best_in_heading[self.rows[doc]["code"][:4]]]
        ranked = sorted(common,key=lambda doc:(-sum(c[doc][0] for c in choices),self.rows[doc]["code"]))
        # Rank a complete, verbatim product title above indirect vocabulary
        # matches. Keep every homonymous leaf available for a tree question.
        direct = set(self.titles.get(_specific_title(text), ()))
        if scope:
            direct.intersection_update(scope)
        if direct:
            # Preserve the existing order among ranked homonyms. Append other
            # exact leaves after them so the question can reach every parent.
            earlier = set(ranked)
            exact = [doc for doc in ranked if doc in direct]
            exact.extend(sorted(direct - earlier, key=lambda doc: self.rows[doc]["code"]))
            ranked = exact + [doc for doc in ranked if doc not in direct]
        retained = max(limit, len(direct))
        result = []
        for doc in ranked[:retained]:
            row = self.rows[doc]
            vocabulary = [w for label in reversed(row["path"][1:]) for w in _words(label)]
            if doc in direct:
                result.append({**row, "evidence": ["Точное наименование в справочнике"]})
                continue
            reasons = []
            for choice in choices:
                reason = choice[doc][1]
                if " → " in reason:
                    source, variant = reason.split(" → ")
                    words = [next((w for w in vocabulary if _stem(w).startswith(_stem(t))),t) for t in _words(variant)]
                    reason = source + " → " + " ".join(words)
                reasons.append(reason)
            result.append({**row, "evidence": reasons})
        return result, len(ranked) > retained


def read_label_text(content: bytes) -> str:
    """Recognize label text using only the system Vision framework on macOS."""
    import io
    import subprocess
    import sys
    import tempfile
    from fastapi import HTTPException
    from PIL import Image, ImageOps, UnidentifiedImageError

    if sys.platform != "darwin":
        raise HTTPException(503, "Распознавание этикетки доступно в локальном профиле macOS. Введите описание вручную.")
    with tempfile.TemporaryDirectory() as scratch:
        filename = Path(scratch) / "label.png"
        try:
            with Image.open(io.BytesIO(content)) as picture:
                if picture.format not in {"JPEG", "PNG"} or picture.width * picture.height > 12_000_000:
                    raise HTTPException(422, "Выберите PNG или JPEG до 12 мегапикселей.")
                image = ImageOps.exif_transpose(picture).convert("RGB")
                image.thumbnail((2200,2200))
                image.save(filename)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, "Фотографию не удалось прочитать.") from exc
        try:
            run = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _VISION_TEXT, str(filename)],
                                 capture_output=True, text=True, timeout=25, check=True)
            rows = json.loads(run.stdout)
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            raise HTTPException(503, "Локальное распознавание недоступно. Введите текст с этикетки.") from exc
    text = " ".join(row.strip() for row in rows if isinstance(row, str)).strip()
    if not text:
        raise HTTPException(422, "Текст на этикетке не распознан. Введите описание вручную.")
    return text[:1200]


_VISION_TEXT = r"""ObjC.import('Foundation'); ObjC.import('Vision');
function run(argv) {
  const url = $.NSURL.fileURLWithPath(argv[0]);
  const request = $.VNRecognizeTextRequest.alloc.init;
  request.recognitionLevel = 0;
  const handler = $.VNImageRequestHandler.alloc.initWithURLOptions(url, $.NSDictionary.dictionary);
  const err = Ref();
  if (!handler.performRequestsError($.NSArray.arrayWithObject(request),err)) throw Error("OCR failed "+ObjC.unwrap(err[0].localizedDescription));
  const rows = [];
  const results = request.results;
  for (let i=0;i<Math.min(30,results.count);i++) {
    const top = results.objectAtIndex(i).topCandidates(1).firstObject;
    if (top) rows.push(ObjC.unwrap(top.string));
  }
  return JSON.stringify(rows);
}
"""
