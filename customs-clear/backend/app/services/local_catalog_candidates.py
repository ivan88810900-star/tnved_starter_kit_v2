"""Read-only lexical retrieval across the accepted navigation paths."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from contextlib import closing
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


def _qualifier(normalized: str) -> bool:
    words = _words(normalized)
    return bool(
        _PROPERTY_PHRASE.fullmatch(normalized)
        or (":" not in normalized and re.match(r"^(?:из|для|с|со|без)\s+", normalized))
        or (len(words) >= 2 and all(_ADJECTIVE.search(word) for word in words))
    )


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


class CatalogCandidateIndex:
    """A process-local posting list derived solely from terminal nodes of the pinned SQLite."""

    def __init__(self, rows, positive_label):
        self.rows = []
        self.titles = defaultdict(list)
        self.qualifiers = set()
        self.postings = defaultdict(dict)
        label_words = lru_cache(maxsize=None)(lambda label: set(map(_stem, _words(positive_label(label)))))
        for code, label, path in rows:
            document = len(self.rows)
            self.rows.append({"code": code, "label": label, "path": path})
            title = _specific_title(label)
            if title:
                self.titles[title].append(document)
            elif _qualifier(_normalize_title(label)):
                self.qualifiers.add(_normalize_title(label))
            for depth, name in enumerate(path[1:], 1):
                # Closer labels are stronger evidence. Mark names from broad
                # enumerations below short, dedicated labels at the same depth.
                broad = ";" in name or " или " in name or name.count(",") > 2
                grade = max(1, min(depth, 5) * 2 + 2 * int(depth == len(path)-1) - 2 * int(broad))
                for token in label_words(name):
                    self.postings[token][document] = max(grade,self.postings[token].get(document,0))
        self.positive_label = positive_label
        self.vocabulary = sorted(self.postings)
        self.aliases = {}
        for keyword, variants in _SYNONYM_MAP.items():
            self.aliases[_stem(keyword)] = variants
            # The existing vocabulary also supplies a few English equivalents.
            for variant in variants:
                if re.fullmatch("[a-z]{3,}", variant):
                    self.aliases.setdefault(variant, [keyword, *variants])

    @classmethod
    def open(cls, filename: Path, positive_label):
        sql = """SELECT n.code,n.label,n.path_json FROM recovery_navigation n
                 WHERE n.kind='coded' AND length(n.code)=10 AND n.code NOT GLOB '*[^0-9]*'
                 AND NOT EXISTS (SELECT 1 FROM recovery_navigation child WHERE child.parent_id=n.id)
                 ORDER BY n.source_order"""
        with closing(sqlite3.connect(filename.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            return cls(((code,label,json.loads(path)) for code,label,path in db.execute(sql)),positive_label)

    def needs_product_name(self, text: str) -> bool:
        name = _normalize_title(text)
        # An attested bare leaf can ask for its governing subject. A longer
        # free description may start with a purpose yet still name the item.
        if name in self.qualifiers or _PROPERTY_PHRASE.fullmatch(name):
            return True
        return len(name.split()) == 2 and re.match(r"^(?:из|для|без)\s+", name) is not None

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

    def search(self, text: str, limit: int=40, *, within_title: str = "") -> tuple[list[dict],bool]:
        text = _IDENTIFIERS.sub(" ",text)
        if _NEGATION.search(text) or re.search(r"\d",text) or self.needs_product_name(text):
            return [],False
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
