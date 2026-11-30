import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("ordinal_test_target", Path(__file__).resolve().parents[1] / "scripts/ett_source_ordinals.py")
ordinal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ordinal)


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def fixture(first, code, total=2, duty="5"):
    sha = "a" * 64
    source = dict(source_id="official-example", source_revision="retained", source_url="https://eec.eaeunion.org/example.pdf",
                  object_bucket="official-originals", object_key="example.pdf", sha256=sha, size_bytes=16,
                  authority="EEC", dataset="EEC-ETT", media_type="application/pdf", status="COLLECTED_UNVERIFIED",
                  captured_at="2026-11-30 00:00:00")
    raw = dict(hs_code=code, description="Товар", supplementary_unit="–", duty_text=duty, raw_line=code + " Товар – " + duty)
    material = dict(raw, page_number=1, line_number=first)
    row_sha = digest(material)
    raw.update(source_id=source["source_id"], ordinal=1, row_sha256=row_sha, status=source["status"])
    scope = dict(chapter="52", global_ordinal_first=first, global_ordinal_last=first, full_source_count=total,
                 raw_layout_sha256="0"*64, effective_from=None, effective_to=None, legal_admission=False)
    identity = {k:source[k] for k in ("source_id", "source_revision", "source_url", "object_bucket", "object_key")}
    identity.update(source_sha256=sha, source_size_bytes=16, parser_version=ordinal.RAW_VERSION, scope=scope.copy())
    origin = dict(ordinal=1, hs_code=code, page_number=1, line_number=first, row_sha256=row_sha)
    scope.update(row_provenance=[origin], source_identity=identity, stage_counts={"normalized":0, "verified":0, "admitted":0})
    run = dict(run_id="ett:"+digest(identity), source_id=source["source_id"], parser_version=ordinal.RAW_VERSION,
               status=source["status"], scope=json.dumps(scope), raw_count=1, unique_count=1, normalized_count=0,
               rejected_count=0, resume_cursor=json.dumps({"next_ordinal":2, "raw_count":1, "complete":True}))
    normalized = dict(source_id=source["source_id"], source_revision=source["source_revision"], raw_row_sha256=row_sha,
                      ordinal=1, parser_version=ordinal.OLD_VERSION, hs_code=code, page_number=1, line_number=first,
                      original_raw_line=raw["raw_line"], original_description=raw["description"], original_duty_text=duty,
                      original_supplementary_unit="–", syntax_status="PARSED", normalized_rate_text=duty, is_ambiguous=False,
                      ambiguity_reason=None, legal_status="UNVERIFIED", verified=False, admitted=False)
    normalized["result_sha256"] = digest(normalized)
    for key in ("is_ambiguous","verified","admitted"):
        normalized[key] = int(normalized[key])
    return {"source_objects":[source],"ingest_runs":[run],"ett_collected_rows":[raw],"ett_normalization_results":[normalized]}


class OrdinalTests(unittest.TestCase):
    def setUp(self):
        self.parts = [fixture(1, "5200000001"), fixture(2, "5200000002")]

    def test_projection_is_reversible_and_independent_of_slice_order(self):
        saved = copy.deepcopy(self.parts)
        projected, cross = ordinal.project_chapter("52", self.parts)
        self.assertEqual(self.parts, saved)
        self.assertEqual((projected, cross), ordinal.project_chapter("52", self.parts[::-1]))
        self.assertEqual([r["global_ordinal"] for r in cross], [1, 2])
        for i, (original, candidate) in enumerate(zip(self.parts, projected)):
            mapping = cross[i]
            reversed_row = candidate["ett_normalization_results"][0].copy()
            reversed_row.update(ordinal=mapping["local_ordinal"], parser_version=mapping["old_parser_version"],
                                result_sha256=mapping["old_result_sha256"])
            self.assertEqual(reversed_row, original["ett_normalization_results"][0])
            self.assertEqual(candidate["ett_collected_rows"][0]["row_sha256"], mapping["raw_row_sha256"])
            self.assertEqual(candidate["ingest_runs"], original["ingest_runs"])
            self.assertNotEqual(mapping["old_result_sha256"], mapping["new_result_sha256"])

    def test_corrupt_raw_text_and_normalized_hash_are_rejected(self):
        for table, key in (("ett_collected_rows","duty_text"), ("ett_normalization_results","result_sha256"),
                           ("ett_normalization_results","original_description")):
            with self.subTest(table=table,key=key):
                records = copy.deepcopy(self.parts)
                records[1][table][0][key] = "changed"
                with self.assertRaises(ValueError):
                    ordinal.project_chapter("52", records)

    def test_run_identity_and_range_must_be_bound(self):
        run = self.parts[1]["ingest_runs"][0]
        scope = json.loads(run["scope"])
        scope.update(global_ordinal_first=1,global_ordinal_last=1)
        run["scope"] = json.dumps(scope)
        with self.assertRaisesRegex(ValueError,"identity"):
            ordinal.project_chapter("52", self.parts)

    def test_reject_gaps_overlap_tail_and_duplicate_code(self):
        second = "5200000002"
        first = "5200000001"
        cases = [[fixture(1,first,3),fixture(3,second,3)], [fixture(1,first),fixture(1,second)],
                 self.parts[:1], [fixture(1,first),fixture(2,first)]]
        for parts in cases:
            with self.subTest(parts=len(parts)), self.assertRaises(ValueError):
                ordinal.project_chapter("52",parts)

    def test_cap_and_legal_state(self):
        oversized = copy.deepcopy(self.parts)
        oversized[0]["ett_collected_rows"] *= 87
        with self.assertRaisesRegex(ValueError,"size"):
            ordinal.project_chapter("52",oversized)
        self.parts[0]["ett_normalization_results"][0]["admitted"] = 1
        with self.assertRaisesRegex(ValueError,"legal"):
            ordinal.project_chapter("52",self.parts)
