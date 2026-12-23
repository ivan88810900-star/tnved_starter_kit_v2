"""Rebuild the local public rule corpus offline from its pinned source files on macOS."""
import argparse
import hashlib
import io
import json
import re
import subprocess
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

import pdfplumber
from lxml import html

WORD = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
CODE = r"(?:\d{10}|\d{9}|\d{6}|\d{4}(?: \d{2}(?: \d{3}(?: \d)?)?)?|\d{2})(?!\d)"
SPAN = re.compile(r"(?<!\d)(" + CODE + r")(?:\s*[-–—]\s*(?:из\s*)?(" + CODE + r"))?")
FAMILIES = {
    "tr": ("ТР ЕАЭС, СС и ДС", "Выборка строк для одежды, мебели, игрушек и электротехники. Применимость к конкретному изделию и последующие поправки проверяются отдельно."),
    "rf_conformity": ("Национальные перечни РФ и ГОСТ", "Семь позиций ПП № 2425. Области и обязательные пункты стандартов для остальных позиций не извлечены."),
    "sanitary": ("Санитарные меры и СГР", "Товарные строки исходного раздела II № 299. Изменения, более поздние ТР, исключения раздела III и записи реестра требуют сверки."),
    "crypto": ("Шифровальные средства и нотификации", "Раздел 2.19 исходного перечня и перечня в редакции № 137 с 01.01.2022. Промежуточные изменения исторических строк полностью не восстановлены. Нужны фактическая функция и применимая редакция приложения 9."),
    "radio": ("РЭС и ВЧУ", "Три позиции раздела 2.16. Для модели проверяются диапазон, режим и перечень исключений приложения 2 к положению."),
    "licensing": ("Лицензирование", "Извлечён частный товарный охват раздела 2.2. Форма и исключения разрешительного порядка требуют проверки."),
    "vet": ("Ветеринарный контроль", "Строки единого перечня № 317. Маршрут, вид продукции и примечания проверяются отдельно."),
    "phyto": ("Фитосанитарный контроль", "Перечень № 318 разделяет высокий и низкий риск. Условия конкретного ввоза и сертификаты проверяются отдельно."),
    "pesticides": ("Пестициды", "Сфера раздела 2.2. Записи регистрации средства, состав и разрешённое использование не проверены."),
    "export_control": ("Экспортный контроль", "Публичный 183-ФЗ устанавливает порядок идентификации и контроля. Нет проверенной товарной строки применимого контрольного списка."),
    "marking": ("Обязательная маркировка", "Перечень обуви решения № 72. Территория и даты обязательной маркировки устанавливаются национальными мерами."),
    "trois": ("Таможенные реестры интеллектуальной собственности", "Сверена процедура ведения реестра. Требуется проверить объект, правообладателя, срок и территорию."),
}
LIMITS = {
    "tr": "Сверить назначение и вид изделия, границы регламента и документ в действующей редакции.",
    "rf_conformity": "Сопоставить наименование и код, назначение, применимые стандарты, редакцию на дату и область доказательств.",
    "sanitary": "Сопоставить пп. 1–11 раздела II, описание, код и первое изготовление в Союзе или первый ввоз. Отдельно проверить раздел III и последующие ТР.",
    "crypto": "Сопоставить назначение и фактическую шифровальную функцию модели. Проверить выбранную процедуру по приложению 9 и запись нотификации, если применяется.",
    "radio": "Проверить вместе код, радиофункцию и технические сведения модели, приложение 2 к положению, направление и процедуру.",
    "licensing": "Проверить назначение вещества, вид перемещения и применимое положение о разрешительном порядке.",
    "pesticides": "Уточнить назначение для защиты растений, конкретный препарат, регистрацию и условия применения.",
    "vet": "Сверить описание, состав или вид товара, происхождение, маршрут, назначение и примечания к перечню.",
    "phyto": "Проверить название, форму и степень обработки, маршрут, происхождение, категорию риска и карантинные условия.",
    "marking": "Сверить страну и дату ввода в оборот, способ движения товара и национальные этапы маркировки.",
}
REGISTRIES = [
    {"id": "conformity", "title": "Единый реестр сертификатов и деклараций", "source_url": "https://docs.eaeunion.org/documents/414/7397/", "entries_in_corpus": 0},
    {"id": "sgr", "title": "Единый реестр свидетельств о государственной регистрации", "source_url": "https://docs.eaeunion.org/documents/211/8993/", "entries_in_corpus": 0},
    {"id": "notifications", "title": "Единый реестр нотификаций", "source_url": "https://docs.eaeunion.org/documents/292/1553/", "entries_in_corpus": 0},
    {"id": "trois", "title": "Единый таможенный реестр ОИС", "source_url": "https://docs.eaeunion.org/documents/253/140/", "entries_in_corpus": 0},
]


def clean(value):
    return " ".join((value or "").split())


def code_intervals(expression):
    """Only index a complete expression in the supported grammar; keep the printed expression."""
    text = clean(expression).lower()
    positive, *negative = re.split(r"(?:за исключением|кроме)", text, maxsplit=1)
    result = []
    for fragment in (positive, *negative):
        spans = []
        for match in SPAN.finditer(fragment):
            start = match[1].replace(" ", "")
            end = (match[2] or match[1]).replace(" ", "")
            if not all(1 <= int(v[:2]) <= 97 and v[:2] != "77" for v in (start, end)) or start > end.ljust(10, "9"):
                return None
            spans.append([start.ljust(10, "0"), end.ljust(10, "9")])
        residue = SPAN.sub(" ", fragment)
        residue = re.sub(r"\b(?:из|и|или|группы|групп|группа)\b|[\s,;().*]+", "", residue)
        if residue or not spans:
            return None
        result.append(spans)
    return result[0], result[1] if negative else []


def zip_member(path, name):
    with zipfile.ZipFile(path) as archive:
        for member in archive.namelist():
            try:
                decoded = member.encode("cp437").decode("cp866")
            except UnicodeError:
                decoded = member
            if decoded == name:
                return archive.read(member)
    raise ValueError(f"Отсутствует приложение {name} в {path.name}")


def doc_tables(path, member):
    raw = zip_member(path, member)
    if member.endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(raw)) as doc:
            tree = ET.fromstring(doc.read("word/document.xml"))
        result = []
        for table in tree.findall(".//w:tbl", WORD):
            rows = []
            for tr in table.findall("w:tr", WORD):
                cells = []
                for tc in tr.findall("w:tc", WORD):
                    lines = []
                    for paragraph in tc.findall("w:p", WORD):
                        text = "".join(n.text or "" if n.tag.endswith("}t") else " " for n in paragraph.iter()
                                       if n.tag.rsplit("}", 1)[-1] in {"t", "br", "tab"})
                        lines.append(text)
                    cells.append(clean(" ".join(lines)))
                rows.append(cells)
            result.append(rows)
        return result
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "source.doc"
        source.write_bytes(raw)
        raw = subprocess.check_output(["/usr/bin/textutil", "-convert", "html", "-stdout", str(source)])
    return html_tables(raw.decode())


def html_tables(text):
    document = html.fromstring(text)
    return [[[clean(" ".join(cell.itertext())) for cell in row.xpath("./td|./th")]
              for row in table.xpath("./tr|./thead/tr|./tbody/tr")]
            for table in document.xpath("//table[not(.//table)]")]


class CorpusBuilder:
    def __init__(self, inputs, apparel_sources=None, electrical_sources=None):
        self.apparel_sources = apparel_sources or inputs
        self.electrical_inputs = electrical_sources or inputs
        self.inputs = inputs
        self.files = json.loads((inputs / "sources.json").read_bytes())
        self.acts, self.editions, self.rules, self.omissions = {}, {}, [], []
        for name, source in sorted(self.files.items()):
            if hashlib.sha256((inputs / name).read_bytes()).hexdigest() != source["sha256"]:
                raise ValueError(f"Изменился файл {name}")
            self.acts[source["act"]] = {"title": source["title"], "adopted": source["adopted"]}
            self.editions[name] = {"act_id": source["act"], "label": source["edition"], "source_url": source["url"],
                                   "sha256": source["sha256"], "effective_from": source["effective_from"]}

    def add(self, edition, family, locator, description, expr, *, documents=(), conditions="", exceptions="",
            direction="import", since=None, document_expression=None):
        parsed = code_intervals(expr)
        if not parsed:
            self.omissions.append({"edition_id": edition, "locator": locator, "code_expression": expr,
                                   "reason": "Неоднозначная запись кода"})
            return
        included, excluded = parsed
        identity = f"{edition}|{family}|{locator}|{description}|{expr}"
        self.rules.append({
            "id": hashlib.sha256(identity.encode()).hexdigest()[:20], "edition_id": edition, "family": family,
            "description": description, "code_expression": expr, "included": included, "excluded": excluded,
            "direction": direction, "directions": ["import", "export"] if direction in {"both", "border_unspecified"} else ["import"],
            "conditions": " ".join(filter(None, (LIMITS[family], conditions))), "exceptions": exceptions or None,
            "document_types": list(documents), "document_expression": document_expression, "locator": locator, "valid_from": since, "valid_to": None,
        })

    def conformity(self):
        sources = [
            ("textile.zip", "Приложение к Реш. Коллегии № 228 - Перечень.doc", "Перечень № 228"),
            ("toys76.zip", "Перечень продукции.docx", "Перечень № 76"),
            ("furniture44.zip", "Приложение к Реш. Коллегии № 44 - Перечень.docx", "Перечень № 44"),
        ]
        for name, member, title in sources:
            table = max(doc_tables(self.inputs / name, member), key=len)
            section = section_note = ""
            for index, cells in enumerate(table[2:], 3):
                if len(cells) == 1 and cells[0]:
                    section, section_note = cells[0], ""
                    continue
                if len(cells) != 4:
                    continue
                desc, expr, doc, note = cells
                if name == "textile.zip" and expr and re.match(r"^\d+\.\s", desc):
                    # This complete numbered position starts a new item, even with populated code cells.
                    section = section_note = ""
                if not expr and desc:
                    section, section_note = desc, note
                if not expr or not desc or not doc:
                    continue
                doc_types = [d for d in ("декларация о соответствии", "сертификат соответствия") if d in doc.lower()]
                if not doc_types:
                    raise ValueError((name, index, doc))
                exclusions = re.findall(r"кроме купальных костюмов \(коды (.+?) ТН ВЭД|кроме кода (.+?) ТН ВЭД", note)
                self.add(name, "tr", f"{title}, таблица, строка {index}", desc, expr, documents=doc_types,
                         conditions=section, exceptions=" ".join(filter(None, (section_note, note))), document_expression=doc)
                if exclusions:
                    row = self.rules[-1]
                    if row["locator"] != f"{title}, таблица, строка {index}":
                        raise ValueError(f"Не найдена основная строка для исключения {index}")
                    for multiple, single in exclusions:
                        intervals = code_intervals(multiple or single)
                        if not intervals or intervals[1]:
                            raise ValueError(f"Неоднозначное исключение из графы примечаний: {note}")
                        row["excluded"].extend(intervals[0])

    def conformity_amendments(self):
        # Base tables supply the unchanged columns. Amendment dates delimit the old wording.
        editions = [
            ("235-rus.zip", "eec235", "2019-12-24", "2020-01-26", "335/4893", "83f66445d8facf75c06634be60495f17f58eabe28b552798c200d478a6f53aaa"),
            ("136-2.zip", "eec136", "2022-10-04", "2022-11-06", "399/6965", "17222320e3f3bf232ffa4217737738583b02c0cb23398e1a30b20e6c4bdbeb1b"),
        ]
        for name, act, adopted, since, url, digest in editions:
            if hashlib.sha256((self.apparel_sources / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"Изменился текст поправки {name}")
            title = "Решение Коллегии ЕЭК № " + act.removeprefix("eec")
            self.acts[act] = {"title": title, "adopted": adopted}
            self.editions[name] = {"act_id": act, "label": title + ", приложение",
                                   "source_url": f"https://docs.eaeunion.org/documents/{url}/",
                                   "sha256": digest, "effective_from": since}
        patch = zip_member(self.apparel_sources / "235-rus.zip", "Изменения.docx")
        with zipfile.ZipFile(io.BytesIO(patch)) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        self.child_tableware_amendment(root)
        paragraphs = [clean("".join(t.text or "" for t in par.findall(".//w:t", WORD)))
                      for par in root.findall("./w:body/w:p", WORD)]
        replacement = "д) в позиции 7 в графе 1 слова «до 3 лет» заменить словами «и подростков»;"
        if replacement not in paragraphs:
            raise ValueError("Не подтверждена редакция позиции 7 по решению № 235.")
        brush = next(r for r in self.rules if r["edition_id"] == "child28.pdf" and "поз. 7," in r["locator"])
        if not brush["description"].endswith("для детей до 3 лет"):
            raise ValueError("Не подтверждена исходная возрастная граница позиции 7.")
        brush["valid_to"] = "2020-01-25"
        self.add("235-rus.zip", "tr", "Перечень № 28, раздел V, поз. 7, с. 4; № 235 п. 2 подп. д",
                 brush["description"].removesuffix("до 3 лет") + "и подростков", brush["code_expression"],
                 documents=brush["document_types"], document_expression=brush["document_expression"],
                 conditions="Код и форма сохранены из перечня № 28. Назначение указывает изготовитель.")
        descriptions = {}
        for paragraph in root.findall("./w:body/w:p", WORD):
            value = clean("".join(n.text or "" for n in paragraph.findall(".//w:t", WORD))).strip("«»;")
            match = re.match(r"^(8|9|10)\. ", value)
            if match:
                descriptions[int(match[1])] = value
        if set(descriptions) != {8, 9, 10}:
            raise ValueError("Не найдены все три замены в позициях 8–10.")
        for number, description in descriptions.items():
            row = next(r for r in self.rules if r["edition_id"] == "child28.pdf" and f"поз. {number}," in r["locator"])
            row["valid_to"] = "2020-01-25"
            self.add("235-rus.zip", "tr", f"Перечень № 28, поз. {number}, № 235 п. 2 подп. е; " + row["locator"].split(", ")[-1],
                     description, row["code_expression"], documents=row["document_types"],
                     conditions="Код и форма сохранены из перечня № 28.", exceptions=row["exceptions"],
                     document_expression=row["document_expression"])

        for r in self.rules:
            if r["edition_id"] == "textile.zip" and r["locator"].split()[-1] in {"24", "25", "26"}:
                r["valid_to"] = "2022-11-05"
        table, = doc_tables(self.apparel_sources / "136-2.zip", "Приложение.docx")
        for index, (_, description, expr, doc, note, _) in enumerate(table[1:], 1):
            types = [d for d in ("декларация о соответствии", "сертификат соответствия") if d in doc]
            self.add("136-2.zip", "tr", f"Перечень № 228, поз. 2; № 136, п. 2 подп. г, строка {index}",
                     description, expr, documents=types, document_expression=doc,
                     exceptions=clean(table[0][4] + " " + note.rstrip("»;")))
        # The next row gains an exception in the same amendment (swimwear).
        swim = next(r for r in self.rules if r["edition_id"] == "textile.zip" and r["locator"].endswith("строка 27"))
        swim["valid_to"] = "2022-11-05"
        self.add("136-2.zip", "tr", "Перечень № 228, поз. 2; № 136, п. 2 подп. г, абзац 16",
                 swim["description"], swim["code_expression"], documents=swim["document_types"],
                 document_expression=swim["document_expression"], exceptions=swim["exceptions"] + ", кроме простыней купальных")

    def child_tableware_amendment(self, root):
        old = next(r for r in self.rules if r["edition_id"] == "child28.pdf" and "поз. 6," in r["locator"])
        old["valid_to"] = "2020-01-25"
        old["tableware_position"] = "6"
        old["tableware_age"] = "under_3"
        # Decision 235 replaces the name and inserts one code into item 6.
        description = old["description"].replace("вилки,", "вилки, ножи,").replace(
            "из бумаги и картона", "из бумаги, картона и пластмассы")
        expression = old["code_expression"].replace("из 7615", "из 7615 из 8211")
        if "ножи," not in description or "из 8211" not in expression or "картона и пластмассы" not in description:
            raise ValueError("Основная строка 6 не согласуется с текстом поправки № 235.")
        self.add("235-rus.zip", "tr", "Перечень № 28, раздел IV, поз. 6, № 235 п. 2 подп. в", description,
                 expression, documents=old["document_types"], document_expression=old["document_expression"])
        self.rules[-1].update(tableware_position="6", tableware_age="under_3")
        table, = doc_tables(self.apparel_sources / "235-rus.zip", "Изменения.docx")
        (desc, expr, doc), = table
        raised = [t.text for run in root.findall(".//w:tbl/w:tr/w:tc/w:p/w:r", WORD)
                  if any(v.get("{" + WORD["w"] + "}val") == "superscript" for v in run.findall("w:rPr/w:vertAlign", WORD))
                  for t in run.findall("w:t", WORD)]
        if "1" not in raised or not desc.startswith("«61.") or "старше 3 лет" not in desc:
            raise ValueError("Не подтверждены надстрочная нумерация и возраст новой позиции 6¹.")
        desc = "6¹." + desc.removeprefix("«61.")
        doc = doc.rstrip("»;")
        self.add("235-rus.zip", "tr", "Перечень № 28, раздел IV, поз. 6¹, № 235 п. 2 подп. г", desc,
                 expr, documents=[doc], document_expression=doc)
        self.rules[-1].update(tableware_position="6¹", tableware_age="over_3")

    def apparel_facts(self):
        # These selectors describe the facts explicitly stated in a cited import-list row.
        # Ages record completed months. At the exact threshold no route is selected.
        child = {
            8: ("outerwear", "third", 0, 11), 9: ("outerwear", "third", 13, 215),
            10: ("outerwear", "second", 0, 215), 11: ("underwear", "first", 0, 35),
            12: ("underwear", "first", 37, 215), 17: ("bed_linen", None, 0, 215),
            21: ("outerwear", "third", 0, 11), 22: ("outerwear", "third", 13, 215),
            23: ("outerwear", "second", 0, 215), 24: ("underwear", "first", 0, 35),
            25: ("underwear", "first", 37, 215), 26: ("hosiery", "first", 0, 35),
            27: ("hosiery", "first", 37, 215), 28: ("hosiery", "second", 0, 215),
            35: ("footwear", None, 0, 215), 36: ("coarse_felt_footwear", None, 0, 215),
        }
        adult = {14: ("hosiery", ["first"]), 15: ("hosiery", ["second"]),
                 18: ("outerwear", ["second", "third"]), 19: ("outerwear", ["second"]),
                 20: ("outerwear", ["second", "third"]), 21: ("outerwear", ["second"]),
                 22: ("outerwear", ["second"]), 39: ("footwear", [])}
        for r in self.rules:
            edition = r["edition_id"]
            if edition in {"child28.pdf", "235-rus.zip"} and not r.get("tableware_position"):
                number = int(r["description"].split(".")[0])
                if number in child:
                    kind, layer, lo, hi = child[number]
                    r["apparel"] = {"audience": "child", "kinds": [kind], "layers": [layer] if layer else [],
                                    "min_months": lo, "max_months": hi}
            elif edition == "textile.zip":
                number = int(r["locator"].split()[-1])
                if number in adult:
                    kind, layers = adult[number]
                    kinds = [kind, "coarse_felt_footwear"] if number == 39 else [kind]
                    r["apparel"] = {"audience": "adult", "kinds": kinds, "layers": layers}
            elif edition == "136-2.zip":
                number = int(r["locator"].split()[-1])
                if number in {1, 2, 16}:
                    r["apparel"] = {"audience": "adult", "kinds": ["bed_linen" if number == 2 else "underwear"],
                                    "layers": [] if number == 2 else ["first"]}

    def child_goods(self):
        # Only complete, single-form rows bounded by a heading or the end of the physical page.
        pages = {1: [1], 2: [3], 3: [5, 6], 4: [7, 8, 9], 5: [10, 11], 6: [12], 7: [17],
                 8: [21, 22, 23], 9: [24, 25, 26, 27], 10: [28, 29], 11: [35], 12: [36, 37], 13: [40, 41]}
        with pdfplumber.open(self.inputs / "child28.pdf") as pdf:
            for page_no, positions in pages.items():
                pg = pdf.pages[page_no - 1]
                lines = pg.extract_text_lines(return_chars=False)
                for pos in positions:
                    start = next(i for i, line in enumerate(lines) if line["text"].startswith(f"{pos}. "))
                    stop = next((line["top"] for line in lines[start + 1:]
                                 if re.match(r"^(?:\d+\. |[IVX]+\. |Примечани)", line["text"])), pg.height)
                    fields = []
                    for left, right in ((78, 335), (335, 458), (458, 650), (650, 800)):
                        words = [w["text"] for w in pg.extract_words() if left <= w["x0"] < right
                                 and lines[start]["top"] - 0.5 <= w["top"] < stop - 0.5]
                        fields.append(clean(" ".join(words)))
                    if pos == 9:
                        tail = pdf.pages[page_no]
                        after_header = next(l["bottom"] for l in tail.extract_text_lines(return_chars=False)
                                            if l["text"] == "1 2 3 4")
                        before_next = next(l["top"] for l in tail.extract_text_lines(return_chars=False)
                                           if l["text"].startswith("10. "))
                        for i, (left, right) in enumerate(((78, 335), (335, 458), (458, 650), (650, 800))):
                            continuation = [w["text"] for w in tail.extract_words() if left <= w["x0"] < right
                                            and after_header < w["top"] < before_next - 0.5]
                            fields[i] = clean(" ".join([fields[i], *continuation]))
                    desc, expr, doc, note = fields
                    if pos in {35, 36}:
                        note = clean("Раздел X: кроме спортивной, национальной и ортопедической. " + note)
                    types = [d for d in ("свидетельство о государственной регистрации", "декларация о соответствии",
                                          "сертификат соответствия") if d in doc]
                    if not desc.startswith(f"{pos}.") or not types:
                        raise ValueError((page_no, pos, fields))
                    self.add("child28.pdf", "tr", f"Перечень № 28, поз. {pos}, PDF с. {page_no}" + ("–5" if pos == 9 else ""), desc, expr,
                             documents=types, document_expression=doc, exceptions=note)

    def child_import_code_history(self, path):
        """Reconstruct the independently sourced date windows for rows 1, 2, 3, 7 and 37."""
        source_defs = [
            ("109.pdf", "2015-09-01", "2015-10-02", "481cc81f991481c4e6660cd6797fde611db71e09e350e0110a48fe00eb213faa",
             "https://docs.eaeunion.org/upload/iblock/890/kuyd86f0jkcpqu45c9277fmhoeiiu7qt/clcd_02092015_109_doc.pdf#page=5"),
            ("149.zip", "2016-11-15", "2016-12-22", "c492c92bb9d64b9634abcefc1fdfbfc7f736d6d7d079a653cd8b80844477cbb5",
             "https://docs.eaeunion.org/upload/iblock/c1c/hr8zzkzdr06bz94i2fwtrya09ikrh3o6/clcd_22112016_149_att.zip"),
            ("54.pdf", "2017-05-16", "2017-06-17", "9b7d4ada012cffad69b3896638054de2ef98c35cb43f3595e3ef7bc1b4654a84",
             "https://docs.eaeunion.org/upload/iblock/7ac/8p4jiqon0np7a732ticbkor6jdwj5epy/clcd_18052017_54_doc.pdf#page=13"),
        ]
        for name, adopted, effect, sha, url in source_defs:
            if hashlib.sha256((path / name).read_bytes()).hexdigest() != sha:
                raise ValueError(f"Изменился исходник детского перечня {name}")
            number = name.split(".")[0]
            act = f"eec{number}_child_list"
            title = f"Решение Коллегии ЕЭК № {number} об изменении перечня детской продукции"
            self.acts[act] = {"title": title, "adopted": adopted}
            self.editions["child-list-" + name] = {"act_id": act, "label": title, "source_url": url,
                                                  "sha256": sha, "effective_from": effect}

        # The stored merged annex already contains some later replacements. Do not apply
        # its printed column backwards through the separately dated primary amendments.
        positions = {1, 3, 7, 37}
        source_rows = {}
        keep = []
        for row in self.rules:
            name = row["description"].split(".", 1)[0]
            if row["edition_id"] in {"child28.pdf", "235-rus.zip"} and name.isascii() and name.isdigit() and int(name) in positions:
                source_rows[int(name), row["edition_id"]] = row
            else:
                keep.append(row)
        self.rules = keep
        originals = {i: source_rows[i, "child28.pdf"] for i in positions}
        adult_brush = source_rows[7, "235-rus.zip"]
        old, a109, a149, a54 = "child28.pdf", "child-list-109.pdf", "child-list-149.zip", "child-list-54.pdf"
        day109, day149, day54, day235 = "2015-10-02", "2016-12-22", "2017-06-17", "2020-01-26"
        pre109, pre149, pre54, pre235 = "2015-10-01", "2016-12-21", "2017-06-16", "2020-01-25"
        locator109 = "№ 109, приложение 1 п. 4, физ. с. 5–6"
        locator149 = "№ 149, приложение п. 4"
        locator54 = "№ 54, приложение п. 6, физ. с. 13"
        condition = "Слово «из» ограничивает строку указанным видом изделия. Сверьте назначение и характеристики изготовителя, документы конкретной партии и редакцию на дату операции."

        def version(pos, edition, first, last, codes, locator, *, template=None, description=None):
            ref = template if template is not None else originals[pos]
            page = {1: "1", 2: "1–2", 3: "2", 7: "4", 37: "12"}[pos]
            self.add(edition, "tr", f"Перечень № 28, поз. {pos}, PDF с. {page}; {locator}",
                     description or ref["description"], " ".join("из " + c for c in codes),
                     documents=ref["document_types"], document_expression=ref["document_expression"],
                     exceptions=ref["exceptions"], conditions=condition, since=first)
            record = self.rules[-1]
            record.update(valid_to=last, child_list_position=pos)
            if pos == 7:
                record["child_max_age_years_exclusive"] = 18 if first == day235 else 3

        plastic7, plastic9 = "3926 90 970 7", "3926 90 970 9"
        rubber_old, rubber_new, rubber_prefix = "4014 90 000 1", "4014 90 000 0", "4014 90 000"
        plastic0, plastic1, plastic09, plastic_prefix = "3924 90 000 0", "3924 90 000 1", "3924 90 000 9", "3924 90 000"
        brushes = ["8509 80 000 0", "9603 21 000 0"]
        for pos, initial, changed, revised in (
            (1, [rubber_old], [rubber_new], [rubber_new]),
            (7, [rubber_prefix, plastic09, *brushes], [rubber_new, plastic0, *brushes], [rubber_new, plastic09, *brushes]),
        ):
            version(pos, old, None, pre109, initial, "исходные номера до " + locator109)
            version(pos, a109, day109, pre149, changed, locator109)
            # №149 explicitly identifies the previous .9709 but does not date its start.
            version(pos, old, pre149, pre149, [plastic9], locator149 + ", прежний номер накануне замены; начало редакции не установлено")
            version(pos, a149, day149, pre54, [plastic7, *revised], locator149 + "; " + locator109)
            version(pos, a54, day54, pre235 if pos == 7 else None, [plastic9, *revised], locator54 + "; " + locator109)
            if pos == 7:
                version(7, "235-rus.zip", day235, None, [plastic9, *revised],
                        "№ 235 п. 2 подп. д; " + locator54 + "; " + locator109, template=adult_brush)

        # Row 3 was fully restated in 2016, including its nine-digit 3924 prefix.
        others3 = ["9603 29", "9603 30 900 0", "9605 00 000 0", "9615"]
        version(3, old, None, pre109, [plastic_prefix], "исходный номер до " + locator109)
        version(3, a109, day109, pre149, [plastic0], locator109)
        version(3, a149, day149, pre54, [plastic_prefix, plastic7, *others3], locator149 + " подп. д")
        version(3, a54, day54, None, [plastic_prefix, plastic9, *others3], locator54 + "; " + locator149)

        # The printed row 2 crosses pages; each material has its own TN VED codes.
        # Keep materials distinct even though all three segments share the printed form.
        cert = {"document_types": ["сертификат соответствия"], "document_expression": "сертификат соответствия", "exceptions": None}
        rubber = "2. Изделия санитарно-гигиенические: изделия из резины формовые или неформовые для ухода за детьми"
        for ed, start, end, code in [(old, None, pre109, "4014 90 000 9"), (a109, day109, None, rubber_new)]:
            version(2, ed, start, end, [code], locator109 + " подп. б", template=cert, description=rubber)
        initial = "2. Изделия санитарно-гигиенические: изделия из пластмасс (ванночка, горшок туалетный, стульчик и другие изделия для выполнения туалета) для ухода за детьми"
        revised = initial.replace(", стульчик", "")
        same = ["3922 10 000 0", "3922 20 000 0", "3922 90 000 0", "3926 20 000 0", "3926 90 920 0"]
        for ed, start, end, text, keys, cite in (
            (old, None, pre109, initial, [plastic1, plastic09], locator109),
            (a109, day109, pre149, initial, [plastic0], locator109),
            (a149, day149, None, revised, [plastic1, plastic09], locator149 + " подп. г"),
        ):
            version(2, ed, start, end, [*same, *keys], cite, template=cert, description=text)
        metal = "2. Изделия санитарно-гигиенические: изделия из металла (ванна, тазик и другие изделия для выполнения туалета) для ухода за детьми"
        version(2, old, None, None, ["7324", "7326", "7615 20 000 0", "7616"], "отдельная строка для металла",
                template=cert, description=metal)
        same37 = ["4202", "4203", "6216 00 000 0", "6217"]
        version(37, old, None, pre109, [*same37, "9113 90 000 0"], "исходный номер до " + locator109)
        version(37, a109, day109, None, [*same37, "9113 90 000"], locator109 + " подп. д")

    def sanitary(self):
        table = max(html_tables((self.inputs / "sanitary.html").read_text()), key=len)
        group = ""
        for index, cells in enumerate(table, 1):
            if len(cells) == 1 and cells[0].startswith("Группа"):
                group = cells[0]
            elif len(cells) >= 2 and re.match(r"^(из\s*)?\d", cells[0], re.I) and cells[1]:
                self.add("sanitary.html", "sanitary", f"Приложение 1, раздел II, {group[:9]}, строка {index}",
                         cells[1], cells[0], documents=["свидетельство о государственной регистрации"])

    def border_tables(self, name, family):
        entries = []
        risk = ""
        with pdfplumber.open(self.inputs / name) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables():
                    for row_no, row in enumerate(table, 1):
                        cells = [clean(c) for c in row]
                        if family == "vet":
                            expr, desc, note = cells
                            if expr.startswith("Код ТН"):
                                continue
                        else:
                            desc, expr = cells
                            note = ""
                            if desc.startswith(("I.", "II.")):
                                risk = desc
                                continue
                            if desc == "Наименование":
                                continue
                        if not expr:
                            if desc and entries:
                                entries[-1]["desc"] += " " + desc
                                entries[-1]["note"] += " " + note
                                entries[-1]["end_page"] = page.page_number
                            continue
                        entries.append({"page": page.page_number, "end_page": page.page_number, "row": row_no,
                                        "expr": expr, "desc": desc, "note": note, "risk": risk})
        for e in entries:
            if family == "phyto" and "для научно-" in e["desc"]:
                self.omissions.append({"edition_id": name, "locator": f"PDF с. {e['page']}, строка {e['row']}",
                                       "reason": "Исследовательские образцы вне обработанной товарной выборки"})
                continue
            pages = str(e["page"]) if e["end_page"] == e["page"] else f'{e["page"]}–{e["end_page"]}'
            self.add(name, family, f'Единый перечень, PDF с. {pages}, строка таблицы {e["row"]}',
                     e["desc"], e["expr"], conditions=e["risk"], exceptions=clean(e["note"]), direction="border_unspecified")

    def additional(self):
        table = max(doc_tables(self.inputs / "mark72.zip", "Приложение Перечень товаров (обувь).docx"), key=len)
        for index, (expr, desc) in enumerate(table[1:], 1):
            self.add("mark72.zip", "marking", f"Перечень обувных товаров, строка {index}", desc, expr, direction="market")
        tables = doc_tables(self.inputs / "crypto.zip", "Приложение 2.doc")
        crypto = next(t for t in tables if len(t)>1 and t[1][0].startswith("1. Принтеры, копировальные"))
        for i, row in enumerate(crypto[1:], 1):
            if len(row)==2 and row[1] and re.match(r"^\d+\.",row[0]):
                self.add("crypto.zip", "crypto", f"Приложение 2, раздел 2.19, поз. {row[0].split('.')[0]}",
                         row[0], row[1], direction="both")
        # Values and exclusions are transcribed from these short official rows.
        for family in ("pesticides", "licensing"):
            self.add("pesticides.pdf", family, "Раздел 2.2, PDF с. 1, единственная строка",
                     "Средства защиты растений (пестициды)", "из 3808 (за исключением 3808 94)",
                     exceptions="Лента с липким слоем для защиты деревьев от насекомых.")
        radios = [
            ("Высокочастотные устройства промышленного, научного и медицинского назначения с высокочастотными генераторами", "из 8419, из 8514, из 8540, из 8543, из 9018, из 9027"),
            ("Радиоэлектронные средства передачи или приёма голоса, изображения, данных или иных видов информации", "из 8470, из 8471, из 8517, из 8518, из 8519, из 8521, из 8525, из 8526, из 8527, из 8528, из 8531, из 90"),
            ("Программно-аппаратные комплексы технического радиоконтроля и приёмная аппаратура для обнаружения источников радиоизлучения", "из 8526, из 8527"),
        ]
        for i, (desc, expr) in enumerate(radios, 1):
            self.add("radio.pdf", "radio", f"Раздел 2.16, поз. {i}, PDF с. 1, примечания с. 1–2", desc, expr)
        household = [
            ("2.1", 219, "Стальная эмалированная хозяйственная посуда для взрослых", "7323 94 000 0"),
            ("3.1", 221, "Хозяйственная посуда из коррозионностойкой стали для взрослых", "7323 93 000 0"),
            ("4.1", 221, "Столовые приборы и кухонные принадлежности из коррозионностойкой стали, кроме изделий для детей", "7323 93 000 0 или из группы 82"),
            ("47.1", 407, "Хозяйственная посуда из бесцветного жаростойкого стекла либо из ситаллов", "из 7013"),
            ("48.1", 408, "Посуда керамическая (фарфоровая, полуфарфоровая, фаянсовая, майоликовая) для взрослых", "из 6911 из 6912 00"),
            ("48.2", 411, "Изделия художественно-декоративные, подарочные и сувенирные керамические, применяемые для пищевых продуктов (вазы для пищевых продуктов, наборы для напитков, чайные, свадебные)", "из 6911 из 6912 00 из 6913 из 6914"),
            ("48.3", 414, "Посуда художественная керамическая, применяемая для пищевых продуктов, стопки (стаканы) (для взрослых)", "из 6911 из 6912 00 из 6914"),
        ]
        self.editions["rf642.pdf"]["label"] = "Семь строк перечня декларирования в редакции ПП № 642, с учётом изменений № 63"
        for pos, page, desc, expr in household:
            self.add("rf642.pdf", "rf_conformity", f"ПП РФ № 642, поз. {pos}, PDF с. {page}, сноска 2 с. 670–671",
                     desc, expr, documents=["декларация о соответствии"], direction="market", conditions="Сноска 2 требует протокол аккредитованной лаборатории.")
            if pos in {"47.1", "48.1", "48.2", "48.3"}:
                self.rules[-1].update(tableware_position=pos, source_page=page)

    def electrical_sources(self):
        # All four conformity rows are a transcription of the original sealed table,
        # including the document form inherited from its parent row.
        editions = [
            ("28.pdf", "eec28_emc", "Решение Коллегии ЕЭК № 28 от 14.03.2023, перечень к ТР ТС 020/2011", "2023-03-14", "2023-04-16",
             "https://docs.eaeunion.org/upload/iblock/981/xdn9s7ljhppzdhd8tdlwqiw2fwq39jb7/err_17032023_28_doc.pdf", "c427075c346a046388552ff6170d7559954fbc7c228f1ec02ad813352fb254e7"),
            ("29.pdf", "eec29_low_voltage", "Решение Коллегии ЕЭК № 29 от 14.03.2023, перечень к ТР ТС 004/2011", "2023-03-14", "2023-04-16",
             "https://docs.eaeunion.org/upload/iblock/7c2/e0mgbdlk7e141281far0ztucf2rp0tin/err_17032023_29_doc.pdf", "e3dc5e6889c6373f29af2ff706b49b83fdeb0f6e8ef5d55b3de64d61f10660fb"),
            ("section219.pdf", "eec137_crypto", "Решение Коллегии ЕЭК № 30, раздел 2.19 в редакции № 137", "2021-10-11", "2022-01-01",
             "https://eec.eaeunion.org/upload/files/catr/EP.pdf/2.19_137.pdf", "fb36fe473e8de8b845d8cb08dea2dbe3af67581e4fa6588dcc908dfe28b8ad73"),
        ]
        for name, act, title, adopted, since, url, digest in editions:
            if hashlib.sha256((self.electrical_inputs / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"Изменился официальный файл {name}")
            self.acts[act] = {"title": title, "adopted": adopted}
            self.editions[name] = {"act_id": act, "label": title, "source_url": url, "sha256": digest, "effective_from": since}
        computer = ("2 подп. 1", "Персональные электронные вычислительные машины, в том числе системные блоки",
                    "8471 30 000 0, 8471 41 000 0, 8471 49 000 0", "personal_computer")
        vacuum = ("1 подп. 3", "Бытовые пылесосы сухой и влажной чистки", "8508 11 000 0, 8508 19 000 1, 8508 19 000 9, 8508 60 000 0", "household_vacuum")
        for name, number, computer_page, last in [("28.pdf", "2", 15, "18"), ("29.pdf", "91", 17, "19–20")]:
            for (position, desc, codes, kind), page in [(computer, computer_page), (vacuum, 6)]:
                low = name == "29.pdf"
                condition = "Новая самостоятельная продукция для конечного пользователя."
                exclusion = ("Оговорки примечания 2 включают специальное оборудование, бывшее в употреблении, медицинские изделия и определённые компоненты."
                             if low else "Примечание 2 исключает использованные устройства, встраиваемые несамостоятельные компоненты, пассивные технические средства, медицинское, специальное атомное и оборонное оборудование.")
                if low:
                    condition += " Рабочее напряжение изделия 50–1000 В переменного или 75–1500 В постоянного тока включительно. Сверьте все входы и выходы: пределы 1000 В AC и 1500 В DC, за исключением импульса искрового разряда (ст. 1 п. 1, ст. 2 в редакции № 90)."
                self.add(name, "tr", f"Перечень № {number}, поз. {position}, PDF с. {page}; прим. 1–2 с. {last}",
                         desc, codes, documents=["сертификат соответствия"], document_expression="сертификат соответствия",
                         conditions=condition, exceptions=exclusion)
                self.rules[-1]["electrical_kind"] = kind
        for row in self.rules:
            if row["edition_id"] == "crypto.zip":
                row["valid_to"] = "2021-12-31"
        entries = []
        with pdfplumber.open(self.electrical_inputs / "section219.pdf") as doc:
            for page in doc.pages:
                header = page.find_tables()[0].rows[0].cells
                boundary, header_bottom = header[0][2], header[0][3]
                words = [w for w in page.extract_words() if w["top"] > header_bottom]
                anchors = [(w["top"] - .4, int(w["text"][:-1])) for w in words
                           if w["x0"] < 80 and re.fullmatch(r"\d+\.", w["text"])]
                bottom = min((w["top"] - .4 for w in words if w["text"] == "Примечание"), default=page.height)
                for start, end, number in zip([header_bottom] + [y for y,n in anchors],
                                               [y for y,n in anchors] + [bottom], [None] + [n for y,n in anchors]):
                    if number:
                        entries.append({"number": number, "description": [], "codes": [], "pages": []})
                    body = [w for w in words if start <= w["top"] < end]
                    if not body:
                        continue
                    entry = entries[-1]
                    entry["pages"].append(str(page.page_number))
                    for w in body:
                        entry["description" if w["x0"] < boundary else "codes"].append(w["text"])
        if [e["number"] for e in entries] != list(range(1, 18)):
            raise ValueError("Ожидались позиции 1–17 раздела 2.19.")
        for e in entries:
            description, expr = " ".join(e["description"]), " ".join(e["codes"])
            if not re.fullmatch(r"(?:из [0-9 ]+)+", expr):
                raise ValueError(f"Неоднозначный код в позиции {e['number']}: {expr}")
            self.add("section219.pdf", "crypto", f"Раздел 2.19, поз. {e['number']}, PDF с. {'–'.join(e['pages'])}; примечание с. 4",
                     description, expr, direction="both")
            self.rules[-1]["crypto_position"] = e["number"]

    def vehicle_sources(self, path):
        name = "77-official-zip.zip"
        digest = "45596fd131983be2bccf68cb41b80edccbda9ffb76a8545a9d6206d23a802495"
        if hashlib.sha256((path / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Изменилось исходное приложение № 77 к ТР ТС 018/2011.")
        title = "Перечень к ТР ТС 018/2011, решение Коллегии ЕЭК от 14.07.2015 № 77"
        self.acts["eec77vehicles"] = {"title": title, "adopted": "2015-07-14"}
        self.editions[name] = {
            "act_id": "eec77vehicles", "label": "Исходная таблица № 77, изученные позиции 2, 20 и 32",
            "source_url": "https://docs.eaeunion.org/documents/292/1711/", "sha256": digest, "effective_from": "2015-08-14",
        }
        table, = doc_tables(path / name, "Приложение к решению № 77.docx")
        cases = [("2", "8703221099", "m1_passenger", "Для четырёхколёсного дорожного автомобиля M1 проверьте пассажирское назначение и не более восьми мест помимо места водителя."),
                 ("20", "8708705009", "replacement_wheel", "Для отдельно поставленного нового сменного колеса установите модель, применяемость к эксплуатируемому автомобилю и условия поставки."),
                 ("32", "9401200009", "vehicle_seat", "Сопоставьте наименование и код нового отдельного сменного сиденья для эксплуатируемого автомобиля с документами изготовителя.")]
        for position, code, kind, condition in cases:
            row, = [r for r in table if r[0].startswith(position + ". ")]
            locator = f"Перечень № 77, поз. {position}, прим. 1–2"
            exceptions = "Уточните исключения перечня и область ТР ТС 018/2011."
            if kind == "vehicle_seat":
                if row[1].replace(" ", "") != code:
                    raise ValueError("Код сиденья отличается от строки 32 официального перечня № 77.")
                locator = "Перечень № 77, поз. 32, физ. с. 20 (печатная с. 18), прим. 1–2"
                exceptions = ("Для сборочного производства, бывшего в употреблении или восстановленного компонента "
                              "отдельно проверьте п. 81 ТР. Примечание 2 перечня относится к транспортным средствам и шасси.")
            forms = row[2].split(" или ")
            self.add(name, "tr", locator, row[0].split(". ", 1)[1], code, documents=forms, document_expression=row[2],
                     conditions=condition, exceptions=exceptions)
            # Keep the complete printed expression alongside the locally reviewed code.
            self.rules[-1].update(code_expression=row[1], vehicle_kind=kind)

        # Position 33 keeps its name and document; amendment 192 replaces only its code.
        amendment = "192-pdf.pdf"
        amendment_sha = "354a3801ef2d7b985f2c73010a784ff5b0af05412b88be5513d8223baff13ead"
        if hashlib.sha256((path / amendment).read_bytes()).hexdigest() != amendment_sha:
            raise ValueError("Изменился официальный скан № 192 с поправкой к позиции 33.")
        headrest, = (row for row in table if row[0].startswith("33. "))
        if headrest[:3] != ["33. Подголовники сидений", "9401 90 800 9", "сертификат соответствия"]:
            raise ValueError("Позиция 33 не совпадает с исходной строкой № 77.")
        self.editions[amendment] = {
            "act_id": "eec77vehicles", "label": "Перечень № 77, позиция 33 с изменением по решению № 192",
            "source_url": "https://docs.eaeunion.org/upload/iblock/a19/8j2y6lvgi7lae77sapznzenxydox6kn7/err_30122021_192_doc.pdf",
            "sha256": amendment_sha, "effective_from": "2022-01-29",
            "applies_to_relationships_from": "2022-01-01",
        }
        # Transcription from the signed image on physical page 4, tied to the digest above.
        expression = "9401 99 000 9"
        self.add(amendment, "tr", "Перечень № 77, поз. 33, физ. с. 21, прим. 1–2; № 192, приложение, п. 1 «б», физ. с. 4",
                 headrest[0].split(". ", 1)[1], expression, documents=[headrest[2]], document_expression=headrest[2],
                 conditions="Для ввоза нового отдельного сменного подголовника сиденья эксплуатируемого автомобиля "
                            "сверьте наименование и код с документами изготовителя, состояние, назначение и состав поставки.",
                 exceptions="Готовое сиденье со встроенным подголовником и другие части требуют отдельной проверки. "
                            "Для сборочного производства проверьте п. 81 и прим. 3 приложения 10 ТР, для бывшего "
                            "в употреблении или восстановленного компонента — п. 81. Прим. 2 перечня касается ТС и шасси.")
        self.rules[-1].update(vehicle_kind="vehicle_headrest", original_edition_id=name, original_source_page=21,
                              original_code_expression=headrest[1], source_page=4)

    def build(self, vehicle_sources=None, child_list_sources=None):
        self.conformity()
        self.child_goods()
        self.conformity_amendments()
        self.apparel_facts()
        self.sanitary()
        self.border_tables("vet.pdf", "vet")
        self.border_tables("phyto.pdf", "phyto")
        self.additional()
        self.electrical_sources()
        if vehicle_sources is not None:
            self.vehicle_sources(vehicle_sources)
        self.child_import_code_history(child_list_sources or self.apparel_sources)
        counts = Counter(rule["family"] for rule in self.rules)
        if len({r["id"] for r in self.rules}) != len(self.rules):
            raise ValueError("Повтор идентификатора правила.")
        families = [{"id": key, "title": title, "rule_count": counts[key], "limit": limit,
                     "status": "PARTIAL" if counts[key] else "SOURCE_ONLY"} for key, (title, limit) in FAMILIES.items()]
        family_editions = {key: set() for key in FAMILIES}
        for rule in self.rules:
            family_editions[rule["family"]].add(rule["edition_id"])
        family_editions["export_control"].add("export.pdf")
        family_editions["trois"].add("trois.html")
        family_editions["crypto"].add("crypto-proc.pdf")
        for family in families:
            family["sources"] = [{
                "edition_id": name, "source_url": self.editions[name]["source_url"],
                "title": self.acts[self.editions[name]["act_id"]]["title"],
            } for name in sorted(family_editions[family["id"]])]
        registries = [dict(row) for row in REGISTRIES]
        registries[-1]["source_url"] = self.editions["trois.html"]["source_url"]
        return {"schema_version": 1, "observed_on": "2026-11-30", "acts": self.acts, "editions": self.editions,
                "families": families, "rules": self.rules, "unindexed": self.omissions, "document_registries": registries}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--apparel-sources", type=Path, help="Папка с официальными 235-rus.zip и 136-2.zip")
    parser.add_argument("--electrical-sources", type=Path, help="Официальные сканы 28.pdf, 29.pdf и раздел section219.pdf")
    parser.add_argument("--vehicle-sources", type=Path, help="Официальные 77-official-zip.zip и 192-pdf.pdf")
    parser.add_argument("--child-list-sources", type=Path, help="Официальные 109.pdf, 149.zip, 54.pdf; по умолчанию --apparel-sources")
    args = parser.parse_args()
    result = CorpusBuilder(args.sources, args.apparel_sources, args.electrical_sources).build(args.vehicle_sources, args.child_list_sources)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print({f["id"]: f["rule_count"] for f in result["families"]}, "unindexed", len(result["unindexed"]))
