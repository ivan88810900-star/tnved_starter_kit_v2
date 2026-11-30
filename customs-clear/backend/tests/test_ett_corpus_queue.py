import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from app.services.local_ett_manifest import load_reviewed_packages, load_display_manifest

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

    def test_raw_recovery_cap_and_checksum(self):
        self.assertEqual((len(queue.CHAPTERS),queue.CAP),(96,86))
        identity = {"pdf":"sha"}
        queue.write_json(self.root/"checkpoint.json",{"identity":identity,"files":{self.part.name:queue.file_sha(self.part)}})
        self.assertTrue(queue.verified_checkpoint(self.root,identity))
        self.part.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError,"content mismatch"):
            queue.verified_checkpoint(self.root,identity)

