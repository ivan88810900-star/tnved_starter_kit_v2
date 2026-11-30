import unittest
from datetime import date

from app.services.local_ntm_rules import _corpus, _in_scope, evaluate_local_rules


class LocalRuleCorpusTests(unittest.TestCase):
    def matches(self, code, family, **kwargs):
        return [row for row in evaluate_local_rules(code, **kwargs)["matches"] if row["family"] == family]

    def test_every_row_has_a_traceable_edition_and_conditional_outcome(self):
        data = _corpus()
        self.assertEqual(len(data["rules"]), len({r["id"] for r in data["rules"]}))
        for row in data["rules"]:
            edition = data["editions"][row["edition_id"]]
            self.assertIn(edition["act_id"], data["acts"])
            self.assertRegex(edition["sha256"], "^[a-f0-9]{64}$")
            self.assertTrue(row["conditions"] and row["description"] and row["locator"])
            for start, end in row["included"] + row["excluded"]:
                self.assertTrue(start.isdigit() and len(start) == len(end) == 10 and start <= end)
        self.assertTrue(all(f["sources"] for f in data["families"]))
        self.assertEqual({f["id"] for f in data["families"] if f["status"] == "SOURCE_ONLY"}, {"trois", "export_control"})

    def test_source_exclusion_applies_inside_prefix_and_range_endpoints_are_inclusive(self):
        for family in ("pesticides", "licensing"):
            self.assertTrue(self.matches("3808911000", family))
            self.assertFalse(self.matches("3808941000", family))
        self.assertFalse(_in_scope("8412100013", [["8412100010", "8412100012"]]))
        self.assertTrue(_in_scope("8412100012", [["8412100010", "8412100012"]]))

    def test_toy_edition_filters_previous_date_and_direction_but_never_admits(self):
        current = self.matches("9503002100", "tr", direction="import", operation_date=date(2025, 9, 28))
        self.assertEqual({r["edition_id"] for r in current}, {"toys76.zip"})
        self.assertEqual(current[0]["document_types"], ["сертификат соответствия"])
        self.assertFalse(self.matches("9503002100", "tr", direction="import", operation_date="2025-09-27"))
        self.assertFalse(self.matches("9503002100", "tr", direction="export"))
        self.assertEqual(current[0]["status"], "CONDITIONAL_SOURCE_MATCH")
        self.assertEqual(current[0]["date_status"], "EDITION_AT_OPERATION_UNVERIFIED")

    def test_distinguishes_code_candidates_description_and_shipment_documents(self):
        result = evaluate_local_rules("5208330000", "ткань одежная, материалы одежные", document_count=1)
        self.assertIn("одежные", result["matches"][0]["description_terms"])
        self.assertGreater(result["match_count"], 1)
        self.assertEqual(result["shipment_evidence"], {"submitted_document_count": 1, "registry_verified": False,
                                                      "shipment_verified": False})
        self.assertTrue(all(r["entries_in_corpus"] == 0 for r in result["document_registries"]))
        self.assertTrue(self.matches("3926909709", "vet"))
        self.assertTrue(self.matches("8517130000", "radio"))
        self.assertTrue(self.matches("6403999900", "marking"))

    def test_dates_before_adoption_are_impossible_even_without_an_effective_date(self):
        for code in ("3808911000", "0702000005", "4820200000"):
            with self.subTest(code=code):
                self.assertEqual(evaluate_local_rules(code, operation_date="1900-01-01")["matches"], [])
        historical = self.matches("0702000005", "phyto", operation_date="2010-06-18")
        self.assertTrue(historical)
        self.assertIsNone(historical[0]["valid_from"])
        self.assertEqual(historical[0]["date_status"], "EDITION_AT_OPERATION_UNVERIFIED")

    def test_empty_lookup_preserves_source_gaps(self):
        result = evaluate_local_rules("9999999999")
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["status"], "PARTIAL_SOURCE_COVERAGE")
        self.assertEqual(evaluate_local_rules("85")["matches"], [])
