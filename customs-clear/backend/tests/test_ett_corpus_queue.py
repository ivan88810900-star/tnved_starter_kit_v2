import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.services.local_ett_manifest import load_reviewed_packages, load_display_manifest, load_recipient_notes

queue_path = Path(__file__).resolve().parents[1] / "scripts/ett_corpus_queue.py"
spec = importlib.util.spec_from_file_location("ett_corpus_queue", queue_path)
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.doc = self.root / "reviewed.json"
        self.part = self.root / "60-001-001.sqlite"
        self.part.write_bytes(b"bounded rate part")
        self.url = "https://eec.eaeunion.org/test/a.pdf"
        self.source_sha = "b" * 64
        self.entry = {"ZIP": "rate.zip", "ZIP_sha256":"a"*64, "state":"reviewed_local",
                      "source":{"url":self.url, "sha256":self.source_sha}, "rows":1,
                      "parts":[{"first":"6000000001","last":"6000000001",
                                "file":self.part.name,"sha256":queue.file_sha(self.part)}]}

    def write(self, doc):
        queue.write_json(self.doc, doc)
        return queue.file_sha(self.doc)

    def package(self):
        return {"schema_version":1,"chapters":{"60":self.entry}}

    def test_legacy_recipient_notes_are_bound_to_printed_lines(self):
        manifest = self.package()
        self.assertEqual(load_recipient_notes(self.doc, self.write(manifest)), {})
        file = self.root / "recipient-notes.json"
        line = {"page":1, "page_line":2, "text":"Legacy destination."}
        key = "chapter.60.ordinary.1"
        original = {"scope_key":key, "source_lines":[line], "source_pdf_sha256":self.source_sha}
        source = {self.source_sha:{"chapter":"60", "source_url":self.url, "notes":[original]}}
        recipient = "d" * 64
        note = {"scope_key":key, "scope":"code_prefixes", "prefixes":["4810"], "source_pdf_sha256":self.source_sha,
                "page":1, "last_page":1, "source_url":self.url+"#page=1", "source_lines":[line]}
        def load():
            note["source_text_sha256"] = hashlib.sha256((json.dumps(note["source_lines"], ensure_ascii=False,
                                                                   indent=2)+"\n").encode()).hexdigest()
            queue.write_json(file, {"schema_version":1,"chapters":{"48":{"pdf_sha256":recipient,"notes":[note]}}})
            manifest["recipient_notes"] = {"file":file.name,"sha256":queue.file_sha(file)}
            with patch("app.services.local_ett_manifest.load_display_manifest",return_value=source):
                return load_recipient_notes(self.doc, self.write(manifest))
        self.assertEqual(load(), {recipient:[note]})
        note["prefixes"] = ["4701"]
        with self.assertRaisesRegex(ValueError, "recipient note scope"):
            load()
        note["prefixes"] = ["4810"]
        note["source_lines"] = [{**line, "text":"Wrong clause from another article."}]
        with self.assertRaisesRegex(ValueError, "absent from its printed source"):
            load()

    def test_description_indices_need_a_geometric_attachment(self):
        path = queue_path.with_name("ett_reviewed_corpus_package.py")
        spec = importlib.util.spec_from_file_location("ett_reviewed_corpus_package", path)
        packager = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(packager)
        self.assertEqual(packager.inline_description_kind("2", "O", 1.1), "subscript")
        self.assertEqual(packager.inline_description_kind("–6", "0", -5.5), "superscript")
        self.assertIsNone(packager.inline_description_kind("5)", "O", -5.5))
        self.assertIsNone(packager.inline_description_kind("2", "O", -5.5))
        self.assertIsNone(packager.inline_description_kind("6", "0", -5.5))
        self.assertEqual(packager.inline_description_kind("3", "м", -5.5), "superscript")
        self.assertEqual(packager.inline_description_kind("2", "H", 0), "reduced_inline")
        self.assertIsNone(packager.inline_description_kind("2", "X", 0))
        for text, symbol in [("3", "H"), ("3", "O"), ("5", "С"), ("10", "Q")]:
            self.assertEqual(packager.inline_description_kind(text, symbol, 0), "reduced_inline")
        self.assertEqual(packager.inline_description_kind("2", "е", 0, "F"), "reduced_inline")
        self.assertIsNone(packager.inline_description_kind("2", "е", 0, "н"))
        self.assertIsNone(packager.inline_description_kind("10)", "Q", 0))
        self.assertEqual(packager.inline_description_kind("9", "В", 0), "reduced_inline")
        self.assertIsNone(packager.inline_description_kind("9", "В", -6))
        glyph = {"text":"3", "x0":12, "x1":16, "bottom":20, "size":8}
        letters = [{"text":"с", "x0":0, "x1":6, "bottom":25, "size":13},
                   {"text":"м", "x0":6, "x1":12, "bottom":25, "size":13}]
        self.assertEqual(packager.printed_unit_power(glyph, letters), "см³")
        square = {**glyph, "text": "2"}
        self.assertEqual(packager.printed_unit_power(square, letters[1:]), "м²")
        self.assertIsNone(packager.printed_unit_power({**square, "bottom":25}, letters[1:]))
        self.assertFalse(packager.printed_unit_power({**glyph, "bottom":25}, letters))
        self.assertFalse(packager.printed_unit_power(glyph, letters[1:]))
        self.assertFalse(packager.printed_unit_power({**glyph, "text":"2"}, letters))
        rows = [{"text":"Дополнительное примечание:"}, {"text":"1. Отдельный пункт."}]
        self.assertEqual(packager.note_groups(rows)[0]["group"], "additional")

    def test_cross_chapter_excerpt_validates_source_paragraphs_and_pages(self):
        path = queue_path.with_name("ett_reviewed_corpus_package.py")
        spec = importlib.util.spec_from_file_location("ett_reviewed_corpus_package", path)
        packager = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(packager)
        lines = [{"page":page,"page_line":idx,"global_line":idx,"text":text}
                 for idx,(page,text) in enumerate([(1,"1. Определения:"),(2,"(г) Сталь"),
                                                   (2,"продолжение"),(3,"(д) Другая сталь")],1)]
        docs = {"72":{"chapter":[{"group":"ordinary","number":1,"source_lines":lines}],"pdf":self.root/"72.pdf"}}
        ref = {"source":"72","group":"ordinary","number":1,"prefixes":["73"],"paragraphs":["г"]}
        policy = {"external_notes":{"73":[ref]},"sources":{"72":{"url":self.url,"sha256":self.source_sha}},
                  "chapters":{"72":{"section":"XV","notes":{"ordinary":[["72"]]}}},"limitations":{}}
        notes, pdfs = packager.external_notes("73",policy,docs)
        self.assertEqual(notes[0]["source_lines"], lines[1:3])
        self.assertEqual(notes[0]["source_url"], self.url+"#page=2")
        self.assertEqual(notes[0]["source_paragraphs"], ["г"])
        self.assertIn("source/referenced-chapter-72.pdf", pdfs)
        ref["paragraphs"] = ["е"]
        with self.assertRaisesRegex(ValueError,"paragraphs changed"):
            packager.external_notes("73",policy,docs)
        ref.update(paragraphs=["г"],prefixes=["74"])
        with self.assertRaisesRegex(ValueError,"cross-chapter note"):
            packager.external_notes("73",policy,docs)

    def test_split_count_unit_keeps_the_multiplier(self):
        rate = {"raw":"15", "display":"15 %", "display_unit":"1000 шт", "unit":"1000\nшт",
                "raw_row_sha256":"b"*64, "page":3, "source_line_sha256":"c"*64, "limitation":None}
        doc = self.package()
        source = {"chapter":"60","source_url":self.url,"rates":{"6000000001":rate},"notes":[]}
        def read_display():
            display = self.root / "display.json"
            queue.write_json(display, {"schema_version":1, "sources":{self.source_sha:source}})
            doc["display"] = {"file":"display.json","sha256":queue.file_sha(display)}
            return load_display_manifest(self.doc, self.write(doc))
        self.assertEqual(read_display()[self.source_sha]["rates"]["6000000001"]["display_unit"], "1000 шт")
        rate.update(unit="л\n100%\nспирта", display_unit="л 100% спирта")
        self.assertEqual(read_display()[self.source_sha]["rates"]["6000000001"]["display_unit"], "л 100% спирта")
        rate["display_unit"] = "л"
        with self.assertRaisesRegex(ValueError, "unit differs"):
            read_display()
        rate.update(unit="100\nшт", display_unit="100 шт")
        self.assertEqual(read_display()[self.source_sha]["rates"]["6000000001"]["display_unit"], "100 шт")
        rate["display_unit"] = "1000 шт"
        with self.assertRaisesRegex(ValueError, "unit differs"):
            read_display()
        for printed, rendered in [
            ("1000\n3\nм", "1000 м³"), ("1000\nкВт·ч", "1000 кВт·ч"),
            ("кг\nP O\n2 5", "кг P₂O₅"), ("кг\nP2O5", "кг P₂O₅"),
            ("кг\nNaOH", "кг NaOH"), ("кг\nKOH", "кг KOH"), ("кг\nH2O2", "кг H₂O₂"),
        ]:
            rate.update(unit=printed, display_unit=rendered)
            self.assertEqual(read_display()[self.source_sha]["rates"]["6000000001"]["display_unit"], rendered)
            rate["display_unit"] = "кг" if "кг" in rendered else rendered.removeprefix("1000 ")
            with self.assertRaisesRegex(ValueError, "unit differs"):
                read_display()
        rate.update(unit="шт\n(колод)", display_unit="шт (колод)")
        self.assertEqual(read_display()[self.source_sha]["rates"]["6000000001"]["display_unit"], "шт (колод)")
        rate["display_unit"] = "шт"
        with self.assertRaisesRegex(ValueError, "unit differs"):
            read_display()

    def test_trusted_future_package_and_altered_part(self):
        sha = self.write(self.package())
        self.assertEqual(load_reviewed_packages(self.doc,sha,self.root)["60"]["source"]["sha256"],self.source_sha)
        self.part.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"digest mismatch"):
            load_reviewed_packages(self.doc,sha,self.root)

    def test_raw_excluded_and_nonlocal_names_rejected(self):
        self.entry["state"] = "RAW_UNVERIFIED"
        with self.assertRaisesRegex(ValueError,"Unreviewed"):
            load_reviewed_packages(self.doc,self.write(self.package()),self.root)
        self.entry["state"] = "reviewed_local"
        self.entry["parts"][0]["file"] = "../raw.sqlite"
        with self.assertRaisesRegex(ValueError,"filename"):
            load_reviewed_packages(self.doc,self.write(self.package()),self.root)

    def test_reviewed_unit_preserves_raised_power_and_refuses_substitution(self):
        display_file = self.root / "display.json"
        rate = {"raw":"0,61 евро за 1 кг", "display":"0,61 евро за 1 кг", "marker":None,
                "unit":"2\nм", "display_unit":"м²", "raw_row_sha256":"d"*64,
                "page":5, "source_line_sha256":"c"*64, "limitation":None}
        source = {"chapter":"60","source_url":self.url,"rates":{"6000000001":rate},"notes":[]}
        manifest = self.package()

        def load():
            queue.write_json(display_file, {"schema_version":1,"sources":{self.source_sha:source}})
            manifest["display"] = {"file":display_file.name,"sha256":queue.file_sha(display_file)}
            return load_display_manifest(self.doc,self.write(manifest))

        self.assertEqual(load()[self.source_sha]["rates"]["6000000001"]["display_unit"], "м²")
        rate["display_unit"] = "кг"
        with self.assertRaisesRegex(ValueError, "unit differs"):
            load()

    def test_display_source_raw_and_scope_are_bound(self):
        rendered = self.root/"display.json"
        form = {"raw":"563С)","display":"5 %","marker":"63С)","unit":"–","page":3,
                "source_line_sha256":"c"*64,"limitation":None}
        source = {"chapter":"60","source_url":self.url,"rates":{"6000000001":form},"notes":[]}
        queue.write_json(rendered,{"schema_version":1,"sources":{self.source_sha:source}})
        doc = self.package()
        doc["display"] = {"file":rendered.name,"sha256":queue.file_sha(rendered)}
        sha=self.write(doc)
        self.assertEqual(load_display_manifest(self.doc,sha)[self.source_sha]["rates"]["6000000001"],form)
        self.entry["source"]["sha256"]="d"*64
        with self.assertRaisesRegex(ValueError,"source set mismatch"):
            load_display_manifest(self.doc,self.write(doc))

    def test_note_table_refuses_joining_superscript_to_decimal(self):
        table = {"page":1, "rows":[[{"lines":["0,1²"]}]], "raised_markers":[]}
        encoded = lambda value: (json.dumps(value,ensure_ascii=False,indent=2)+"\n").encode()
        lines = [{"page":1,"page_line":2,"text":"0,12"}]
        note = {"scope":"nomenclature","page":1,"last_page":1,"source_url":self.url+"#page=1",
                "source_pdf_sha256":self.source_sha,"source_lines":lines,
                "source_text_sha256":hashlib.sha256(encoded(lines)).hexdigest(),"display_table":table,
                "display_table_sha256":hashlib.sha256(encoded(table)).hexdigest()}
        form = {"raw":"0","display":"0 %","unit":"–","page":1,"source_line_sha256":"d"*64,"limitation":None}
        source = {"chapter":"60","source_url":self.url,"rates":{"6000000001":form},"notes":[note]}
        def read():
            rendered = self.root/"display.json"
            queue.write_json(rendered,{"schema_version":1,"sources":{self.source_sha:source}})
            doc = self.package()
            doc["display"] = {"file":rendered.name,"sha256":queue.file_sha(rendered)}
            return load_display_manifest(self.doc,self.write(doc))
        self.assertEqual(read()[self.source_sha]["notes"][0]["display_table"],table)
        table["rows"][0][0]["lines"][0] = "0,12"
        with self.assertRaisesRegex(ValueError,"note table changed"):
            read()

    def test_raw_recovery_cap_and_checksum(self):
        self.assertEqual((len(queue.CHAPTERS),queue.CAP),(96,86))
        identity = {"pdf":"sha"}
        queue.write_json(self.root/"checkpoint.json",{"identity":identity,"files":{self.part.name:queue.file_sha(self.part)}})
        self.assertTrue(queue.verified_checkpoint(self.root,identity))
        self.part.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError,"content mismatch"):
            queue.verified_checkpoint(self.root,identity)

    def test_one_failed_part_leaves_other_bounded_part_usable(self):
        from unittest.mock import patch

        rows = [{"anchor":True,"hs_code":f"0100{n:06d}"} for n in range(87)]
        def stage(path, batch, first, *args):
            if not first:
                path.write_bytes(b"incomplete")
                raise ValueError("independent rejection")
            path.write_bytes(b"complete")
        with patch.object(queue,"stage_part",side_effect=stage):
            parts, errors = queue.stage_slices(self.root,None,b"",rows,None,{})
        self.assertEqual((len(errors),len(errors[0]["codes"]),parts[0]["rows"]),(1,86,1))
        self.assertEqual([p.name for p in self.root.glob("raw-*")], [parts[0]["file"]])

    def test_same_code_in_description_is_retained_as_an_ordinary_reference(self):
        from unittest.mock import patch

        code = "0100000001"
        nodes = [(code,"Товар",1,[{"page":1,"baseline":25,"text":"Товар"}])]
        layout = b"0100 00 000 1  product  -  10\n                  0100 00 000 1"
        class Parser:
            StagingRawIngestError = ValueError

            @staticmethod
            def prepare_ett_staging_batch(line,**options):
                if "product" not in line.decode():
                    raise ValueError("No columns")
                return {"batch":{"rows":[{"description":"product","supplementary_unit":"-","duty_text":"10"}]}}
        def cell(text):
            return [{"text":text,"size":12,"page":1,"baseline":25}]
        with patch.object(queue,"geometry",return_value=({code:{"unit":cell("-"),"duty":cell("10")}},[])):
            rows,issues,refs,_ = queue.capture("01",None,layout,nodes,Parser)
        self.assertFalse(issues)
        self.assertEqual((rows[0]["anchor"]["line"],refs[0]["line"]),(1,2))

    def test_external_note_requires_bound_pdf_and_untouched_printed_text(self):
        note_sha = "f" * 64
        target = "https://eec.eaeunion.org/section.pdf"
        lines = [{"page":1, "page_line":3, "text":"1. Примечание к разделу."}]
        content = (json.dumps(lines, ensure_ascii=False, indent=2) + "\n").encode()
        note = {"scope":"code_prefixes", "prefixes":["60"], "page":1, "last_page":1,
                "source_url":target + "#page=1", "source_pdf_sha256":note_sha, "source_lines":lines,
                "source_text_sha256":hashlib.sha256(content).hexdigest()}
        source = {"chapter":"60", "source_url":self.url, "rates":{}, "notes":[note], "note_sources":{note_sha:target}}
        self.entry["rows"] = 0
        def check():
            file = self.root/"display.json"
            queue.write_json(file, {"schema_version":1, "sources":{self.source_sha:source}})
            manifest = self.package()
            manifest["display"] = {"file":file.name, "sha256":queue.file_sha(file)}
            return load_display_manifest(self.doc,self.write(manifest))
        self.assertEqual(check()[self.source_sha]["notes"][0]["source_url"],target+"#page=1")
        note["source_pdf_sha256"] = "e"*64
        with self.assertRaisesRegex(ValueError,"source note"):
            check()
        note["source_pdf_sha256"] = note_sha
        lines[0]["text"] = "Другая строка"
        with self.assertRaisesRegex(ValueError,"printed note text changed"):
            check()

    def test_printed_note_scope_and_page_continuation(self):
        script = Path(__file__).resolve().parents[1]/"scripts/ett_reviewed_corpus_package.py"
        spec = importlib.util.spec_from_file_location("ett_corpus_package_test",script)
        package = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(package)
        rows = package.line_map("Примечания:\n1. Первая строка\n\fПродолжение\nПримечания к субпозициям:\n1. Другой текст")
        groups = package.note_groups(rows)
        rules = {"ordinary":[["88"]], "subheading":[["8802"]]}
        source = {"sha256":"a"*64,"url":self.url}
        args = ("chapter","88","XVII",groups,{"limitations":{}})
        notes, _ = package.format_notes(*args,rules,source,"88")
        self.assertEqual([n["last_page"] for n in notes],[2,2])
        self.assertEqual(notes[0]["source_lines"][1]["text"],"Продолжение")
        self.assertNotEqual(notes[0]["label"],notes[1]["label"])
        with self.assertRaisesRegex(ValueError,"scoped source"):
            package.format_notes(*args, {"ordinary":[["88"]]},source,"88")
