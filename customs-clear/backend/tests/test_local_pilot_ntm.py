import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.services.local_pilot_ntm import archive_normative_block


class LocalNormativeBlockTests(unittest.TestCase):
    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_invoice_seat_requires_consistent_configuration_and_supply(self, lookup):
        title = "Сиденье автомобильное"
        with_rest = title + " с подголовником"
        detail = "встроенный подголовник, для замены при ремонте"
        replacement = "готовое сиденье для замены при ремонте"
        assembly = "для промышленной сборки моторных транспортных средств товарной позиции 8703"
        facts = dict(vehicle_kind="vehicle_seat", vehicle_context="replacement",
                     operation_direction="import", operation_date="2026-12-01")

        def check(name, answer, configuration, expected, **changes):
            block = archive_normative_block("9401200009", name, invoice_clarification=answer,
                                            seat_configuration=configuration, **(facts | changes))["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(block["required_documents"], [])
            self.assertFalse(block["rule_corpus"]["shipment_evidence"]["shipment_verified"])
            review = block["rule_corpus"]["vehicle_review"]
            self.assertEqual(len(review["routes"]), expected, (name, answer, configuration, changes))
            self.assertEqual(sum(r.get("vehicle_kind") == "vehicle_seat"
                                 for r in block["rule_corpus"]["matches"]), expected)
            if expected:
                self.assertIn("поз. 32", review["routes"][0]["locator"])
            else:
                self.assertTrue(review["questions"])

        for name, answer, config in (
            (with_rest, detail, "integrated"), (title, replacement, "complete"),
            ("Сиденье автомобильное со встроенным подголовником", replacement, "integrated"),
            ("Переднее левое сиденье для легкового автомобиля", "для замены при ремонте", "complete"),
            ("Автосиденье для замены при ремонте", "", "complete"),
        ):
            with self.subTest(name=name):
                check(name, answer, config, 1)
                check(name, answer, "unknown", 0)
                check(name, answer, "separate", 0)
                if config == "integrated":
                    check(name, answer, "complete", 0)
                for changed in ({"vehicle_kind": "unknown"}, {"vehicle_context": "unknown"},
                                {"vehicle_context": "assembly"}, {"vehicle_context": "used_component"},
                                {"operation_direction": "export"}, {"operation_date": None},
                                {"operation_date": "2026-12-02"}, {"operation_date": "2026-10-07"}):
                    check(name, answer, config, 0, **changed)
        for name, answer in ((title, ""), (title, assembly), (title + " для замены при ремонте", assembly),
                             (with_rest, replacement), (with_rest, detail + " и чехол"),
                             (with_rest, "отдельный подголовник, для замены при ремонте"),
                             ("", replacement), ("9401200009", replacement), ("Сиденье для самолёта", replacement),
                             ("Комплект из сиденья автомобиля и подголовника", replacement),
                             ("Подголовник сиденья автомобиля", replacement), ("Чехол на сиденье", replacement)):
            check(name, answer, "integrated", 0)
        # A manual check has no saved line. An empty saved answer is a different input.
        check(title, None, "complete", 1)
        check(title, "", "complete", 0)

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_invoice_headrest_needs_the_whole_line_and_separate_confirmations(self, lookup):
        title = "Подголовник сиденья автомобиля"
        detail = "отдельный готовый подголовник из стали, для замены при ремонте легкового автомобиля M1"
        complete = "Новый отдельный подголовник сиденья легкового автомобиля M1 из стали для замены при ремонте"
        facts = dict(vehicle_kind="vehicle_headrest", vehicle_context="replacement", headrest_category="m1",
                     operation_direction="import", operation_date="2026-12-01")

        def check(name, clarification, expected, **changes):
            block = archive_normative_block("9401990009", name, invoice_clarification=clarification,
                                            **(facts | changes))["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(block["required_documents"], [])
            corpus = block["rule_corpus"]
            review = corpus["vehicle_review"]
            self.assertEqual(len(review["routes"]) if review else 0, expected)
            self.assertEqual(sum(m.get("vehicle_kind") == "vehicle_headrest" for m in corpus["matches"]), expected)
            self.assertFalse(corpus["shipment_evidence"]["shipment_verified"])

        for name, answer in ((title, detail), (complete, "")):
            check(name, answer, 1)
            for changes in ({"vehicle_kind": "unknown"}, {"vehicle_context": "unknown"},
                            {"headrest_category": "unknown"}, {"vehicle_context": "assembly"},
                            {"vehicle_context": "used_component"}, {"headrest_category": "other"},
                            {"operation_direction": "export"}, {"operation_date": None},
                            {"operation_date": "2026-12-02"}, {"operation_date": "2026-10-07"}):
                with self.subTest(name=name, changes=changes):
                    check(name, answer, 0, **changes)
        for answer in ("", "для промышленной сборки моторных транспортных средств товарной позиции 8703",
                       "готовое сиденье для замены при ремонте", "9401 99 000 9",
                       "встроенный подголовник, для замены при ремонте", "отдельные стальные сиденья для замены",
                       "отдельный из дерева для замены", detail + " и чехол"):
            with self.subTest(answer=answer):
                check(title, answer, 0)
        for name in ("9401990009", "Чехол на подголовник", "Резиновая накладка", "Подголовник в комплекте"):
            check(name, detail, 0)

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_headrest_reference_never_approves_the_shipment(self, lookup):
        for category, expected in (("m1", 1), ("unknown", 0), ("other", 0)):
            block = archive_normative_block(
                "9401990009", "Подголовник сиденья", vehicle_kind="vehicle_headrest",
                vehicle_context="replacement", headrest_category=category,
                operation_direction="import", operation_date="2026-11-25",
                permits=[{"type": "СС", "number": "DEMO-523"}],
            )["normative_block"]
            rules = block["rule_corpus"]
            self.assertEqual(len(rules["vehicle_review"]["routes"]), expected)
            self.assertEqual(rules["shipment_evidence"], dict(submitted_document_count=1, registry_verified=False,
                                                              shipment_verified=False))
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(block["required_documents"], [])
            self.assertEqual(block["missing_documents"], [])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_separate_headrest_cannot_inherit_a_seat_route(self, lookup):
        for fact, expected in (("unknown", 0), ("integrated", 1), ("separate", 0)):
            block = archive_normative_block(
                "9401200009", "Сиденье автомобильное с подголовником", vehicle_kind="vehicle_seat",
                vehicle_context="replacement", seat_configuration=fact,
                operation_direction="import", operation_date="2026-11-25",
            )["normative_block"]
            self.assertEqual(len(block["rule_corpus"]["vehicle_review"]["routes"]), expected)
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(block["required_documents"], [])
            self.assertEqual(block["missing_documents"], [])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_seat_reference_cannot_validate_a_certificate_for_a_shipment(self, lookup):
        for context, expected in [("replacement", 1), ("assembly", 0), ("used_component", 0)]:
            with self.subTest(context=context):
                block = archive_normative_block(
                    "9401200009", "Сиденье автомобильное", vehicle_kind="vehicle_seat",
                    vehicle_context=context, operation_direction="import", operation_date="2026-11-25",
                    permits=[{"type": "СС", "number": "DEMO-519"}],
                )["normative_block"]
                rules = block["rule_corpus"]
                self.assertEqual(len(rules["vehicle_review"]["routes"]), expected)
                self.assertEqual(sum(m.get("vehicle_kind") == "vehicle_seat" for m in rules["matches"]), expected)
                self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
                self.assertEqual(block["required_documents"], [])
                self.assertEqual(block["missing_documents"], [])
                self.assertEqual(rules["shipment_evidence"]["submitted_document_count"], 1)
                self.assertFalse(rules["shipment_evidence"]["registry_verified"])
                self.assertFalse(rules["shipment_evidence"]["shipment_verified"])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_road_wheel_does_not_approve_an_import(self, lookup):
        block = archive_normative_block("8708705009", "Алюминиевое сменное колесо", vehicle_kind="replacement_wheel",
                                        vehicle_context="replacement", operation_direction="import",
                                        operation_date="2026-12-01")["normative_block"]
        self.assertIn("Сертификат", block["rule_corpus"]["vehicle_review"]["routes"][0]["label"])
        self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(block["required_documents"], [])
        self.assertFalse(block["rule_corpus"]["shipment_evidence"]["registry_verified"])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_wardrobe_declaration_is_conditional_in_the_archive(self, lookup):
        block = archive_normative_block("9403500009", "Шкаф для спальни", furniture_use="household_wardrobe",
                                        furniture_state="new_complete", operation_direction="import",
                                        operation_date="2026-12-01")["normative_block"]
        self.assertEqual(block["rule_corpus"]["furniture_review"]["status"], "CONDITIONAL_ROUTE")
        self.assertFalse(block["rule_corpus"]["shipment_evidence"]["shipment_verified"])
        self.assertEqual(block["required_documents"], [])
        self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_electrical_source_review_preserves_no_automatic_documents(self, _lookup):
        block = archive_normative_block("8508110000", "Бытовой пылесос", operation_direction="import",
                                        operation_date="2026-12-01", electrical_kind="household_vacuum",
                                        electrical_scope="new_finished", electrical_supply="ac_in_range",
                                        electrical_radio="present", electrical_crypto="absent",
                                        permits=[{"type": "сертификат", "number": "SYNTHETIC"}])["normative_block"]
        self.assertEqual(len(block["rule_corpus"]["electrical_review"]["routes"]), 3)
        self.assertFalse(block["rule_corpus"]["shipment_evidence"]["registry_verified"])
        self.assertFalse(block["rule_corpus"]["shipment_evidence"]["shipment_verified"])
        self.assertEqual(block["required_documents"], [])
        self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_corpus_works_without_an_archived_tr_card(self, lookup):
        result = archive_normative_block("9503002100", "Кукла", operation_direction="import",
                                        operation_date="2026-11-30")["normative_block"]
        matches = result["rule_corpus"]["matches"]
        self.assertTrue(any(m["edition_id"] == "toys76.zip" for m in matches))
        self.assertEqual(result["assessment"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(result["required_documents"], [])
        self.assertEqual(result["archive_acts"], [])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes")
    def test_archived_match_is_a_reference_only(self, lookup):
        lookup.return_value = [{"act_code": "009/2011", "short_name": "ТР", "source_revision": "archive",
                                "source_url": "", "in_registry": True}]
        response = archive_normative_block("3304100000", "товар")
        self.assertIn("009/2011", lookup.call_args.args[0])
        self.assertEqual(response["status"], "WARNING")
        block = response["normative_block"]
        self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual([act["act_code"] for act in block["archive_acts"]], ["009/2011"])
        self.assertEqual([block[k] for k in ("required_documents", "missing_documents", "advisory_requirements")], [[], [], []])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes")
    def test_missing_registry_card_is_not_presented_as_a_source(self, lookup):
        lookup.return_value = [{"act_code": "009/2011", "in_registry": False}]
        block = archive_normative_block("3304100000", "")["normative_block"]
        self.assertEqual(block["archive_acts"], [])
        self.assertNotIn("product_review", block)
        self.assertIn("Недостаточно данных", block["empty_message"])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", side_effect=OperationalError("lookup", {}, Exception()))
    def test_database_failure_is_not_reported_as_no_requirements(self, lookup):
        with self.assertRaises(HTTPException) as failure:
            archive_normative_block("3304100000", "")
        self.assertEqual(failure.exception.status_code, 503)

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes")
    def test_conditional_routes_require_article_six_and_leave_shipment_unassessed(self, lookup):
        lookup.return_value = [{"act_code": "009/2011", "in_registry": True, "short_name": "", "source_revision": "", "source_url": ""}]
        block = archive_normative_block("3304100000", "")["normative_block"]
        review = block["product_review"]
        self.assertEqual(review["status"], "NEEDS_CLARIFICATION")
        self.assertEqual({r["document_type"] for r in review["source_routes"]},
                         {"Государственная регистрация", "Декларация о соответствии"})
        for route in review["source_routes"]:
            self.assertIn("статья 6 с учётом статьи 1 пунктов 2 и 3", route["condition"])
            self.assertTrue(route["source_url"].startswith("https://docs.eaeunion.org/"))
        self.assertIn("ст. 5", review["edition"]["scope_limit"])
        self.assertTrue(any("на носителе" in q for q in review["questions"]))
        self.assertEqual(review["product_documents"]["status"], "NOT_PROVIDED")
        self.assertFalse(review["product_documents"]["shipment_verified"])
        self.assertTrue(any("артикул" in q for q in review["questions"]))
        supplied = archive_normative_block("3304100000", "косметика", country="RU")["normative_block"]["product_review"]
        self.assertFalse(any("страна происхождения" in q or "артикул" in q for q in supplied["questions"]))

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes")
    def test_lookup_is_limited_to_one_pinned_excerpt_and_exact_sgr_numbers(self, lookup):
        import hashlib
        import json
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory

        lookup.return_value = [{"act_code": "009/2011", "in_registry": True, "short_name": "", "source_revision": "", "source_url": ""}]
        synthetic = {"number": "EXAMPLE-1", "product": "Example", "issued_on": "2020-01-01",
                     "snapshot_date": "2026-11-25", "registry_status": "Example status"}
        raw = json.dumps(synthetic).encode()

        def check(documents):
            b = archive_normative_block("3304100000", "другой товар", permits=documents)["normative_block"]
            self.assertEqual(b["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(b["required_documents"], [])
            return b["product_review"]["product_documents"]

        with TemporaryDirectory() as tmp, patch("app.services.local_pilot_ntm._SGR_EXCERPT_SHA256", hashlib.sha256(raw).hexdigest()):
            path = Path(tmp) / "record.json"
            path.write_bytes(raw)
            with patch.dict(os.environ, {"TARIFF_PILOT_SGR_EVIDENCE": str(path)}):
                matched = check([{"type": "СГР", "number": "example-1"}])
                self.assertEqual(matched["comparison"], "NUMBER_MATCH_ONLY")
                self.assertEqual(matched["registry_matches"], 1)
                self.assertFalse(matched["shipment_verified"])
                self.assertEqual(matched["registered_product"], "Example")
                missing = check([{"type": "СГР", "number": "example-10"}])
                self.assertEqual(missing["comparison"], "NO_NUMBER_IN_LOCAL_EXCERPT")
                self.assertNotIn("registered_product", missing)
                self.assertFalse(check([{"type": "ДС", "number": "EXAMPLE-1"}])["registry_checked"])
                self.assertFalse(check([{"type": "СГР", "number": " "}])["registry_checked"])
                path.write_bytes(raw + b" ")
                with self.assertRaises(HTTPException) as failure:
                    check([{"type": "SGR", "number": "EXAMPLE-1"}])
                self.assertEqual(failure.exception.status_code, 503)
            with patch.dict(os.environ, {"TARIFF_PILOT_SGR_EVIDENCE": ""}):
                self.assertEqual(check([{"type": "СГР", "number": "EXAMPLE-1"}])["comparison"], "EXCERPT_NOT_CONFIGURED")


    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_national_tableware_routes_are_scoped_by_product_and_code(self, lookup):
        for code in ("7323940000", "7323920000", "7323930000", "8215103000", "8215201000", "8215991000"):
            with self.subTest(code=code):
                block = archive_normative_block(code, "товар")["normative_block"]
                review = block["product_review"]
                self.assertEqual(review["family"], "RF_TABLEWARE")
                self.assertEqual(review["source_routes"], [])
                self.assertNotIn("scope", review["edition"])
                self.assertEqual(block["required_documents"], [])
                self.assertEqual(block["missing_documents"], [])
        for code in ("8205598099", "7323910000", "7323990000", "8215999000", "9403208009"):
            with self.subTest(code=code):
                self.assertNotIn("product_review", archive_normative_block(code, "кастрюля")["normative_block"])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_stainless_ware_routes_distinguish_vessels_utensils_and_a_mixed_set(self, lookup):
        common = dict(tableware_age="adult", operation_date="2026-12-14", operation_direction="import")

        def check(code, use, expected=None, **facts):
            block = archive_normative_block(code, "Учебный товар", tableware_use=use,
                        permits=[{"type": "ДС", "number": "TEST-ONLY"}], **(common | facts))["normative_block"]
            self.assertEqual((block["required_documents"], block["missing_documents"]), ([], []))
            item = block["product_review"]
            self.assertFalse(item["product_documents"]["shipment_verified"])
            self.assertFalse(item["product_documents"]["registry_checked"])
            if expected:
                route, = item["source_routes"]
                self.assertIn("поз. " + expected + ",", route["locator"])
                self.assertTrue(route["source_url"].endswith("?index=221"))
                self.assertIn("строки " + expected + " сноска 2", item["edition"]["scope_limit"])
                self.assertIn("27002-2020" if expected == "3.1" else "32583-2013", item["questions"][0])
                self.assertNotIn("32583-2013" if expected == "3.1" else "27002-2020", item["questions"][0])
            else:
                self.assertFalse(item["source_routes"])
                self.assertNotIn("scope", item["edition"])
                self.assertNotIn("протокол", str(item).lower())
                self.assertNotIn("?index=670", str(item))
            return item

        for code, use, expected in [
                ("7323930000", "stainless_tableware", "3.1"), ("7323930000", "stainless_cutlery", "4.1"),
                ("8215201000", "stainless_cutlery", "4.1"), ("8215991000", "stainless_cutlery", "4.1"),
                ("8215103000", "stainless_mixed_plated_set", "4.1")]:
            with self.subTest(code=code, use=use):
                check(code, use, expected)
                check(code, use, expected, operation_date="2025-09-01")
                for facts in ({"operation_date": None}, {"operation_date": "2025-08-31"}, {"operation_date": "2026-12-15"},
                              {"operation_direction": "unknown"}, {"operation_direction": "export"},
                              {"tableware_age": "unknown"}, {"tableware_age": "under_3"}, {"tableware_age": "over_3"}):
                    check(code, use, **facts)
        for code in ("8215201000", "8215991000", "8215103000"):
            check(code, "stainless_tableware")
        for code in ("7323930000", "8215201000", "8215991000"):
            check(code, "stainless_mixed_plated_set")
        self.assertIn("Подтвердите состав набора", check("8215103000", "stainless_cutlery")["questions"][0])
        check("7323930000", "other_household_item")
        check("7323930000", "enameled_steel_household")

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_pottery_and_glass_require_product_facts_a_supported_code_and_a_dated_import(self, lookup):
        def review(code, use=None, age="adult", day="2026-12-01", direction="import"):
            result = archive_normative_block(code, "учебное изделие", tableware_use=use, tableware_age=age,
                                             operation_direction=direction, operation_date=day)
            block = result["normative_block"]
            self.assertEqual(block["required_documents"], [])
            self.assertFalse(block["product_review"]["product_documents"]["shipment_verified"])
            return block["product_review"]

        positives = [
            ("6911100000", "adult_ceramic_food", "48.1"), ("6912002500", "adult_ceramic_food", "48.1"),
            ("6913100000", "food_decorative_ceramic", "48.2"), ("6914100000", "adult_artistic_ceramic", "48.3"),
            ("7013420000", "heat_resistant_colorless_glass", "47.1"), ("7013100000", "glass_ceramic_cookware", "47.1"),
        ]
        for code, use, pos in positives:
            with self.subTest(code=code, use=use):
                row, = review(code, use)["source_routes"]
                self.assertIn("поз. " + pos + ",", row["locator"])
                self.assertIn("аккредитованной", row["condition"])
        for code, use in [("7013420000", None), ("7013990000", "heat_resistant_colorless_glass"),
                          ("7013420000", "glass_ceramic_cookware"), ("7013100000", "heat_resistant_colorless_glass"),
                          ("6911900000", "adult_ceramic_food"), ("6912008500", "adult_ceramic_food"),
                          ("6913100000", "non_food"), ("6911100000", "heat_resistant_colorless_glass")]:
            with self.subTest(code=code, use=use):
                self.assertEqual(review(code, use)["source_routes"], [])
        for age, day, direction in [("under_3", "2026-12-01", "import"), ("unknown", "2026-12-01", "import"),
                                    ("adult", None, "import"), ("adult", "2025-08-31", "import"),
                                    ("adult", "2026-12-02", "import"), ("adult", "2026-12-01", "export")]:
            self.assertFalse(review("6911100000", "adult_ceramic_food", age, day, direction)["source_routes"])

        for code, use in [("7013420000", "heat_resistant_colorless_glass"), ("6913100000", "food_decorative_ceramic")]:
            for age in (None, "unknown"):
                given = review(code, use, age)
                self.assertEqual(len(given["source_routes"]), 1)
                self.assertIn("нет возрастной оговорки", given["questions"][0])
            self.assertEqual(review(code, use, "under_3")["source_routes"], [])

        for age, pos, doc in [("under_3", "6,", "Государственная регистрация"), ("over_3", "6¹,", "Сертификат")]:
            row, = review("6912002500", "child_food_ceramic", age)["source_routes"]
            self.assertIn("поз. " + pos, row["locator"])
            self.assertIn(doc, row["document_type"])
        for code, age in [("6911100000", "under_3"), ("6912008500", "over_3"), ("6912002500", "exactly_3")]:
            self.assertFalse(review(code, "child_food_ceramic", age)["source_routes"])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_child_intent_and_document_numbers_never_admit_a_shipment(self, lookup):
        permits = [{"type": "ДС", "number": "EXAMPLE-ONLY"}, {"type": "СГР", "number": "EXAMPLE-ONLY"}]
        with patch("app.services.local_pilot_ntm._product_documents", side_effect=AssertionError("unrelated certificate register")):
            result = archive_normative_block("7323940000", "Кастрюля для детей", tableware_age="over_3", permits=permits)
        block = result["normative_block"]
        review = block["product_review"]
        self.assertEqual(result["status"], "WARNING")
        self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(review["source_routes"], [])
        self.assertIn("ТР ТС 007/2011", review["questions"][0])
        self.assertEqual(review["product_documents"]["submitted_count"], 2)
        self.assertFalse(review["product_documents"]["registry_checked"])
        self.assertFalse(review["product_documents"]["shipment_verified"])
        self.assertNotIn("EXAMPLE-ONLY", str(result))
        self.assertEqual(review["edition"]["status"], "PARTIALLY_RECONSTRUCTED")
        self.assertNotIn("scope", review["edition"])
        self.assertNotIn("лаборатор", str(review))

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_enameled_household_tableware_uses_the_dated_row_and_confirmed_material(self, lookup):
        defaults = dict(tableware_use="enameled_steel_household", tableware_age="adult",
                        operation_date="2026-12-14", operation_direction="import")

        def review(code="7323940000", **facts):
            block = archive_normative_block(code, "Хозяйственное изделие", **(defaults | facts))["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual((block["required_documents"], block["missing_documents"]), ([], []))
            self.assertFalse(block["product_review"]["product_documents"]["shipment_verified"])
            item = block["product_review"]
            if not item["source_routes"]:
                for term in ("лаборатор", "протокол", "сноска 2", "?index=670", "эквивалентн", "ГОСТ "):
                    self.assertNotIn(term.casefold(), str(item).casefold())
                self.assertFalse(item["edition"]["decisions"])
            return item

        for day in (date(2025, 9, 1), "2026-01-29", "2026-09-01", "2026-12-14"):
            item = review(operation_date=day)
            route, = item["source_routes"]
            self.assertEqual(route["document_type"], "Декларация о соответствии")
            self.assertIn("2.1", route["locator"])
            self.assertIn("аккредитованной лаборатории", route["condition"])
            self.assertTrue(route["source_url"].endswith("?index=219"))
            self.assertIn("№ 63", item["edition"]["scope_limit"])
            self.assertIn("строки 2.1 сноска 2", item["edition"]["scope_limit"])
            self.assertTrue(item["edition"]["scope"]["source_url"].endswith("?index=670"))
            self.assertIn("заголовок", item["edition"]["scope_limit"])
            self.assertIn("01.09.2026", item["edition"]["limit"])
            self.assertIn("24788-2018", item["questions"][0])
        for facts in ({"tableware_age": "unknown"}, {"tableware_age": "exactly_3"}, {"tableware_use": "unknown"},
                      {"tableware_use": "other_household_item"}, {"tableware_use": "enameled_cast_iron_household"},
                      {"operation_date": "2025-08-31"}, {"operation_date": "2026-12-15"}, {"operation_date": None},
                      {"operation_direction": "export"}, {"operation_direction": "unknown"}):
            with self.subTest(facts=facts):
                self.assertEqual(review(**facts)["source_routes"], [])
        self.assertFalse(review("7323930000", operation_direction="export")["source_routes"])
        for use in ("unknown", "enameled_cast_iron_household", "enameled_steel_household"):
            item = review("7323920000", tableware_use=use)
            self.assertEqual(item["source_routes"], [])
            self.assertIn("7323920000", item["questions"][0])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_glass_plate_needs_explicit_use_and_manufacturer_age(self, lookup):
        code = "7013491000"
        permits = [{"type": "СС", "number": "EXAMPLE-ONLY"}]

        def check(use, age, code=code):
            block = archive_normative_block(
                code, "Тарелка для детей 4+", permits=permits,
                tableware_use=use, tableware_age=age,
            )["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual((block["required_documents"], block["missing_documents"]), ([], []))
            rv = block["product_review"]
            self.assertEqual(rv["product_documents"]["submitted_count"], 1)
            self.assertFalse(rv["product_documents"]["registry_checked"])
            self.assertFalse(rv["product_documents"]["shipment_verified"])
            return rv

        self.assertEqual(check(None, None)["family"], "RF_TABLEWARE")
        self.assertEqual(check("unknown", "adult")["family"], "RF_TABLEWARE")
        types = {"under_3": ("Государственная регистрация с последующим декларированием соответствия", "ст. 12 п. 2"),
                 "over_3": ("Сертификат соответствия", "ст. 12 п. 4")}
        for age, (document, locator) in types.items():
            with self.subTest(age=age):
                rv = check("child_food_glass", age)
                self.assertEqual(rv["family"], "EAEU_CHILD_GLASS_TABLEWARE")
                self.assertEqual([r["document_type"] for r in rv["source_routes"]], [document])
                self.assertIn(locator, rv["source_routes"][0]["locator"])
                self.assertIn("/317/3175/", rv["source_routes"][0]["source_url"])
                self.assertIn("маркиров", " ".join(rv["questions"]) + rv["edition"]["scope_limit"])
                self.assertNotIn("ПП РФ № 2425", str(rv))
        for use, age, target, question in [
            ("child_food_glass", "unknown", code, "полный диапазон"),
            ("child_food_glass", "exactly_3", code, "одному указанию"),
            ("child_food_glass", "adult", code, "противоречат"),
            ("child_food_glass", "over_3", "7013990000", "выбранный код"),
            ("child_food_glass", "over_3", "7323940000", "выбранный код"),
            ("unknown", "over_3", code, "материал"),
        ]:
            with self.subTest(use=use, age=age, target=target):
                rv = check(use, age, target)
                self.assertEqual(rv["source_routes"], [])
                self.assertIn(question, rv["questions"][0])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_drinking_vessel_requires_its_own_manufacturer_designation(self, lookup):
        def review(code, use, age):
            block = archive_normative_block(
                code, "Детский стакан для воды, 4+", tableware_use=use, tableware_age=age,
                permits=[{"type": "СС", "number": "EXAMPLE-ONLY"}],
            )["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual((block["required_documents"], block["missing_documents"]), ([], []))
            item = block["product_review"]
            self.assertFalse(item["product_documents"]["shipment_verified"])
            return item

        code = "7013371000"
        for age, form, locator, url in [
            ("under_3", "Государственная регистрация с последующим декларированием соответствия", "поз. 6,", "/251/9400/"),
            ("over_3", "Сертификат соответствия", "поз. 6¹,", "/335/4893/"),
        ]:
            with self.subTest(age=age):
                (route,) = review(code, "child_drinking_cup", age)["source_routes"]
                self.assertEqual(route["document_type"], form)
                self.assertIn(locator, route["locator"])
                self.assertIn("из 7013", route["locator"])
                self.assertIn("аналогичный сосуд", route["condition"])
                self.assertTrue(route["source_url"].endswith(url))
        for target, use, age, question in [
            (code, "child_food_glass", "over_3", "поильник"),
            (code, "unknown", "under_3", "поильник"),
            (code, "child_drinking_cup", "exactly_3", "одному указанию"),
            (code, "child_drinking_cup", "unknown", "полный диапазон"),
            (code, "child_drinking_cup", "adult", "противоречат"),
            ("7013375100", "child_drinking_cup", "over_3", "выбранный код"),
            ("7013379900", "child_drinking_cup", "over_3", "выбранный код"),
            ("7013491000", "child_drinking_cup", "over_3", "выбранный код"),
        ]:
            with self.subTest(target=target, use=use, age=age):
                item = review(target, use, age)
                self.assertEqual(item["source_routes"], [])
                self.assertIn(question, item["questions"][0])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_printed_publications_match_type_reader_and_alternative_document(self, lookup):
        def check(code, kind, age):
            block = archive_normative_block(
                code, "Книга для детей", publication_kind=kind, reader_age_years=age,
                permits=[{"type": "ДС", "number": "EXAMPLE-ONLY"}],
            )["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual((block["required_documents"], block["missing_documents"]), ([], []))
            item = block["product_review"]
            self.assertFalse(item["product_documents"]["registry_checked"])
            self.assertFalse(item["product_documents"]["shipment_verified"])
            self.assertEqual(item["family"], "EAEU_CHILD_PRINTED_PUBLICATION")
            return item

        for code, kind, age in [
            ("4901990000", "child_printed_book", 7),
            ("4903000000", "child_coloring_book", 4),
            ("4903000000", "child_coloring_book", 8),
            ("4903000000", "child_picture_book", 3),
            ("4903000000", "child_picture_book", 0),
        ]:
            with self.subTest(code=code, kind=kind, age=age):
                review = check(code, kind, age)
                self.assertEqual([r["document_type"] for r in review["source_routes"]],
                                 ["Декларация о соответствии", "Сертификат соответствия по выбору заявителя"])
                self.assertIn("поз. 40", review["source_routes"][1]["locator"])
                self.assertIn("3д, 4д или 6д", review["source_routes"][0]["condition"])
                qs = " ".join(review["questions"])
                self.assertEqual("5 мм" in qs, kind == "child_coloring_book" and 3 <= age <= 6)
                self.assertEqual("массу бумаги раскраски" in qs, kind == "child_coloring_book")
                self.assertEqual("для графитного карандаша" in qs, kind == "child_coloring_book")
                self.assertEqual("многокрасочных иллюстрациях" in qs, kind == "child_picture_book")
                self.assertEqual("дистиллированной воде" in qs, age <= 3)

        for code, kind, age, text in [
            ("4901990000", "unknown", 7, "Укажите вид"),
            ("4901990000", "child_printed_book", None, "возрастную группу"),
            ("4901990000", "child_printed_book", 18, "читательскому адресу"),
            ("4903000000", "textbook", 7, "учебные пособия"),
            ("4903000000", "toy_book", 4, "издание с игрушкой"),
            ("4903000000", "child_printed_book", 7, "код расходятся"),
            ("4901990000", "child_picture_book", 7, "код расходятся"),
            ("4901910000", "child_printed_book", 7, "выходит за проверенные"),
        ]:
            with self.subTest(code=code, kind=kind, age=age):
                review = check(code, kind, age)
                self.assertEqual(review["source_routes"], [])
                self.assertIn(text, review["questions"][0])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_school_notebook_requires_declared_use_and_distinguishes_printed_exercises(self, lookup):
        def check(code, kind, age):
            block = archive_normative_block(code, "Тетрадь", publication_kind=kind, reader_age_years=age,
                                            permits=[{"type": "ДС", "number": "EXAMPLE-ONLY"}])["normative_block"]
            self.assertEqual(block["assessment"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual((block["required_documents"], block["missing_documents"]), ([], []))
            rv = block["product_review"]
            self.assertEqual(rv["family"], "EAEU_SCHOOL_NOTEBOOK")
            self.assertFalse(rv["product_documents"]["shipment_verified"])
            self.assertFalse(rv["product_documents"]["registry_checked"])
            return rv

        for age in (7, None):
            rv = check("4820200000", "school_exercise_book", age)
            self.assertEqual([r["document_type"] for r in rv["source_routes"]],
                             ["Декларация о соответствии", "Сертификат соответствия по выбору заявителя"])
            self.assertIn("1д или 2д", rv["source_routes"][0]["condition"])
            self.assertIn("не более 3 лет", rv["source_routes"][0]["condition"])
            self.assertNotIn("3 лет", rv["source_routes"][1]["condition"])
            self.assertIn("поз. 41", rv["source_routes"][1]["locator"])
            questions = " ".join(rv["questions"])
            self.assertEqual("возрастную группу" in questions, age is None)
            for fact in ("60,0 ± 3,0 г/м²", "0,1–0,4 мм", "приложению № 22"):
                self.assertIn(fact, questions)
        for code, kind, age, text in [
            ("4820200000", "unknown", 7, "Что подтверждает изготовитель"),
            ("4820200000", "school_exercise_book", 18, "возраст"),
            ("4820103000", "office_notepad", 18, "общего назначения"),
            ("4820103000", "school_exercise_book", 7, "Выбранный код расходится"),
            ("4901990000", "school_exercise_book", 7, "Выбранный код расходится"),
            ("4901990000", "printed_workbook", 7, "учебные вопросы"),
            ("4820200000", "printed_workbook", 7, "учебные вопросы"),
            ("4820200000", "textbook", 7, "Учебные пособия"),
        ]:
            with self.subTest(code=code, kind=kind, age=age):
                rv = check(code, kind, age)
                self.assertEqual(rv["source_routes"], [])
                self.assertIn(text, rv["questions"][0])

    @patch("app.services.local_pilot_ntm.lookup_tr_ts_acts_by_codes", return_value=[])
    def test_finished_clothing_fabric_requires_use_stage_and_reviewed_edition(self, lookup):
        def block(code="5208330000", use="adult_clothing", stage="finished_fabric_roll", released="2026-04-26"):
            return archive_normative_block(
                code, "Хлопчатобумажная саржа", textile_use=use, textile_stage=stage,
                textile_release_date=released, permits=[{"type": "ДС", "number": "УЧЕБНЫЙ"}],
            )["normative_block"]

        for code, released in (("5208330000", "2026-04-26"), ("5209320000", date(2026, 11, 30))):
            review = block(code, released=released)["product_review"]
            self.assertEqual(review["family"], "EAEU_COTTON_CLOTHING_FABRIC")
            routes = review["source_routes"]
            self.assertEqual(len(routes), 2)
            self.assertIn("4д", routes[0]["condition"])
            self.assertIn("5 лет", routes[0]["condition"])
            self.assertIn("Для 6д дополнительно нужна копия сертификата системы менеджмента качества", routes[0]["condition"])
            self.assertIn("срок не устанавливается", routes[0]["condition"])
            self.assertIn("по выбору", routes[1]["document_type"])
            self.assertIn("26.04.2026", review["edition"]["limit"])
            self.assertFalse(review["product_documents"]["shipment_verified"])

        for use, stage in (("unknown", "unknown"), (None, None), (None, "unknown"), ("unknown", None)):
            ordinary = block("5201001000", use=use, stage=stage, released=None)
            self.assertNotIn("product_review", ordinary)

        self.assertIn("код", block("5201001000", use="technical", stage="unknown", released=None)["product_review"]["questions"][0])
        for opts, expected in [
            ({"stage": "greige_for_finishing"}, "суровая"),
            ({"stage": "raw_fibre"}, "волокно"),
            ({"stage": "finished_article"}, "Готовое изделие"),
            ({"stage": None}, "стадии"),
            ({"use": "technical"}, "технического назначения"),
            ({"use": "child_clothing"}, "детей"),
            ({"use": "unknown"}, "назначение"),
            ({"released": None}, "дату"),
            ({"released": "2026-02-30"}, "дату"),
            ({"released": "2026-04-25"}, "прежней редакции"),
            ({"released": "2026-12-01"}, "позже"),
            ({"code": "5208329900"}, "код"),
        ]:
            with self.subTest(opts=opts):
                evidence = block(**opts)
                self.assertEqual(evidence["assessment"], "INSUFFICIENT_EVIDENCE")
                self.assertEqual(evidence["required_documents"], [])
                review = evidence["product_review"]
                self.assertEqual(review["source_routes"], [])
                self.assertIn(expected, review["questions"][0])

    def test_standard_route_keeps_authenticated_default_checker(self):
        from app.api import auth, non_tariff
        from tests.support_auth import login_declarant

        app = FastAPI()
        app.include_router(auth.router, prefix="/api/auth")
        app.include_router(non_tariff.router, prefix="/api/non_tariff")
        body = {"items": [{"hs_code": "3304100000", "description": "описание", "country": "FR"}]}
        result = {"status": "OK", "normative_block": {"status": "OK"}}
        with TestClient(app) as client, patch.object(non_tariff, "check_position_non_tariff", new_callable=AsyncMock) as checker:
            checker.return_value = result
            self.assertEqual(client.post("/api/non_tariff/normative-block", json=body).status_code, 401)
            checker.assert_not_awaited()
            login_declarant(client)
            reply = client.post("/api/non_tariff/normative-block", json=body)
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.json()["items"][0]["normative_block"], result["normative_block"])
            checker.assert_awaited_once_with("3304100000", "описание", "FR", [])
