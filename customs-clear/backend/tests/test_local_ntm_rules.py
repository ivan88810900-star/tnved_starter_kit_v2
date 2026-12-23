import unittest
from datetime import date

from app.services.local_ntm_rules import _corpus, _in_scope, beverage_excise_check, evaluate_local_rules


class LocalRuleCorpusTests(unittest.TestCase):
    def test_rubber_teat_product_route_preserves_import_list_source_gap(self):
        common = dict(direction="import", operation_date="2026-12-09", care_use="feeding_teat",
                      care_material="vulcanized_rubber", care_supply="batch", child_care_age_months=4)
        def result(code="4014900000", **facts):
            return evaluate_local_rules(code, **(common | facts))
        for use, question in (("feeding_teat", "пятикратного кипячения"), ("soother", "не менее 40 Н")):
            for material in ("vulcanized_rubber", "rubber_latex"):
                with self.subTest(use=use, material=material):
                    raw = result(care_use=use, care_material=material)
                    r = raw["child_care_review"]
                    self.assertEqual(r["status"], "CONDITIONAL_ROUTE")
                    route, = r["routes"]
                    self.assertIn("4д", route["condition"])
                    self.assertIn("1 года", route["condition"])
                    self.assertIn(question, " ".join(r["questions"]))
                    self.assertEqual({c["key"]: c["status"] for c in r["document_checks"]},
                                     {"import_list":"SOURCE_CONFIRMED", "product_regulation":"SOURCE_CONFIRMED", "consignment":"NEEDS_FACTS"})
                    self.assertIn("4014900001", " ".join(r["limitations"]))
                    self.assertTrue(any(m["family"] == "sanitary" for m in raw["matches"]))
                    self.assertFalse(any("поз. 7," in m["locator"] for m in raw["matches"]))
        self.assertIn("5 лет", result(care_supply="series")["child_care_review"]["routes"][0]["condition"])
        self.assertIn("Уточните", result(care_supply=None)["child_care_review"]["routes"][0]["condition"])
        for age in (0, 35, 36, 37, 215):
            self.assertTrue(result(child_care_age_months=age)["child_care_review"]["routes"])
        for key, values in (("care_use", ["adult", "medical", "used", "custom", "other", "unknown"]),
                            ("care_material", ["silicone", "other", "unknown"]),
                            ("child_care_age_months", [None, 216, -1, True]),
                            ("direction", ["export",None]), ("operation_date", ["2026-12-08",None])):
            for value in values:
                with self.subTest(key=key,value=value):
                    self.assertFalse(result(**{key:value})["child_care_review"]["routes"])
        optical=result("3926909707")
        self.assertFalse(optical["child_care_review"]["routes"])
        self.assertFalse(any(m["family"]=="tr" and ("поз. 1," in m["locator"] or "поз. 7," in m["locator"]) for m in optical["matches"]))
        self.assertTrue(any(m["family"]=="vet" for m in optical["matches"]))
        self.assertIsNone(result("4014100000")["child_care_review"])
        self.assertIsNone(result("3926909709")["child_care_review"])

    def test_child_hygiene_product_type_material_and_certificate(self):
        standard = dict(direction="import", operation_date="2026-12-09", care_use="child_bath",
                        care_material="polypropylene", care_supply="batch", child_care_age_months=5)

        def review(code="3922100000", **values):
            raw = evaluate_local_rules(code, **(standard | values))
            return raw["child_hygiene_review"], {m.get("child_list_position") for m in raw["matches"]}

        bath, positions = review()
        self.assertEqual(bath["status"], "CONDITIONAL_ROUTE")
        self.assertIn(2, positions)
        route, = bath["routes"]
        self.assertIn("Сертификат", route["label"])
        self.assertIn("1с, 2с, 3с и 4с", route["condition"])
        self.assertIn("партии", route["condition"])
        self.assertIn("1,5 %", " ".join(bath["questions"]))
        self.assertIn("65–75", " ".join(bath["questions"]))
        self.assertEqual({c["key"]:c["status"] for c in bath["document_checks"]},
                         {"import_list":"SOURCE_CONFIRMED","consignment":"NEEDS_FACTS"})
        potty, _ = review("3924900009", care_use="child_potty", child_care_age_months=36, care_supply="series")
        self.assertEqual(len(potty["routes"]),1)
        self.assertIn("серии", potty["routes"][0]["condition"])
        self.assertNotIn("1,5 %", " ".join(potty["questions"]))
        for key, values in (("care_use", ["adult", "used", "medical", "custom", "unknown", "child_potty"]),
                            ("care_material", ["metal", "silicone", "unknown", None]),
                            ("operation_date", [None, "2016-01-01", "2026-12-10"]),
                            ("direction", ["export",None]), ("child_care_age_months", [216,None,-1,True])):
            for value in values:
                with self.subTest(field=key,value=value):
                    v, p = review(**{key:value})
                    self.assertFalse(v["routes"])
                    self.assertNotEqual(v["document_checks"][0]["status"],"SOURCE_CONFIRMED")
                    if key=="care_use" and value!="unknown" or key=="care_material" and value=="metal":
                        self.assertNotIn(2,p)
        for age in (0,35,36,167):
            self.assertTrue(review(child_care_age_months=age)[0]["routes"])
        for code in ("3922200000", "3924900001", "4014900000", "3926909707"):
            self.assertIsNone(review(code)[0])

    def test_steel_child_bath_requires_product_identity_and_uses_metal_protocol(self):
        standard = dict(direction="import", operation_date="2026-12-10", care_use="child_bath",
                        care_material="pressed_steel", care_supply="batch", child_care_age_months=5)

        def review(code="7324290000", **facts):
            return evaluate_local_rules(code, **(standard | facts))["child_hygiene_review"]

        result = review()
        route, = result["routes"]
        self.assertEqual(result["status"], "CONDITIONAL_ROUTE")
        self.assertEqual(route["rule_id"], "ef1e3a09af2e4604c7ba")
        self.assertIn("партии", route["condition"])
        self.assertIn("отдельная строка для металла", route["locator"])
        self.assertIn("серии", review(care_supply="series")["routes"][0]["condition"])
        self.assertIn("Уточните", review(care_supply="unknown")["routes"][0]["condition"])
        self.assertEqual({r["key"]: r["status"] for r in result["document_checks"]},
                         {"import_list": "SOURCE_CONFIRMED", "consignment": "NEEDS_FACTS"})
        self.assertTrue(result["document_checks"][0]["source_url"].endswith("#page=2"))
        questions = " ".join(result["questions"])
        for term in ("выделения", "мг/дм³", "железо — 0,3", "алюминий — 0,5", "свинец — 0,03",
                     "коррозии", "покрытий"):
            self.assertIn(term, questions)
        for term in ("1,5 %", "65–75", "двукратной"):
            self.assertNotIn(term, questions)
        for age in (0, 36, 167):
            self.assertTrue(review(child_care_age_months=age)["routes"])
        for key, values in (("care_use", ["adult", "used", "medical", "custom", "other", "child_potty", "unknown"]),
                            ("care_material", ["metal", "polypropylene", "unknown", "other"]),
                            ("direction", ["export", None]), ("child_care_age_months", [216, None, True])):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertFalse(review(**{key: value})["routes"])
        for code in ("7324290000", "7324210000", "7615200000", "3922100000", "4014900000"):
            broad = evaluate_local_rules(code, direction="import", operation_date="2026-12-10")["matches"]
            self.assertIn(2, {rule.get("child_list_position") for rule in broad})
            expected = {rule["id"] for rule in broad if rule.get("child_list_position") != 2}
            basin = evaluate_local_rules(code, direction="import", operation_date="2026-12-10",
                                        care_use="household_basin")
            self.assertEqual({rule["id"] for rule in basin["matches"]}, expected)
            if basin["child_hygiene_review"]:
                self.assertFalse(basin["child_hygiene_review"]["routes"])
        for code, kind, material, day in (("7324290000", "child_bath", "pressed_steel", "2026-12-10"),
                                         ("3922100000", "child_bath", "polypropylene", "2026-12-09"),
                                         ("3924900009", "child_potty", "polypropylene", "2026-12-09")):
            for age in (168, 215):
                raw = evaluate_local_rules(code, direction="import", operation_date=day, care_use=kind,
                                           care_material=material, care_supply="batch", child_care_age_months=age)
                teen = raw["child_hygiene_review"]
                self.assertFalse(teen["routes"])
                self.assertEqual(teen["document_checks"][0]["status"], "NEEDS_FACTS")
                self.assertIn("только для подростков", " ".join(teen["questions"]))
                self.assertNotIn(2, {rule.get("child_list_position") for rule in raw["matches"]})
        self.assertEqual(review(operation_date="2026-12-09")["document_checks"][0]["status"], "SOURCE_GAP")
        self.assertEqual(review(operation_date=None)["document_checks"][0]["status"], "NEEDS_FACTS")
        for code in ("7324210000", "7324100009", "7324900009", "7323930000", "7615200000"):
            self.assertIsNone(review(code))

    def test_child_care_row_two_exclusions_on_other_metal_codes(self):
        for code in ("7324900009", "7326909409", "7615200000", "7616999008"):
            facts = dict(direction="import", operation_date="2026-12-14")
            baseline = evaluate_local_rules(code, **facts)["matches"]
            self.assertIn(2, {rule.get("child_list_position") for rule in baseline})
            remaining = [rule["id"] for rule in baseline if rule.get("child_list_position") != 2]
            for use in ("adult", "used", "medical", "custom", "household_basin"):
                with self.subTest(code=code, use=use):
                    raw = evaluate_local_rules(code, care_use=use, **facts)
                    self.assertEqual([r["id"] for r in raw["matches"]], remaining)
                    self.assertIsNone(raw["child_hygiene_review"])
            for use in (None, "unknown", "other"):
                with self.subTest(code=code, use=use):
                    raw = evaluate_local_rules(code, care_use=use, **facts)
                    self.assertEqual(raw["matches"], baseline)
                    self.assertIsNone(raw["child_hygiene_review"])

    def test_child_import_list_plastic_code_amendments_and_product_text(self):
        def matched(code, day, **facts):
            raw = evaluate_local_rules(code, direction="import", operation_date=day, **facts)
            return {r["child_list_position"]: r for r in raw["matches"] if r.get("child_list_position")}

        old_code, new_code = "3926909707", "3926909709"
        for day, old, new in [
            ("2016-12-21", set(), {1, 7}),
            ("2016-12-22", {1, 3, 7}, set()),
            ("2017-06-16", {1, 3, 7}, set()),
            ("2017-06-17", set(), {1, 3, 7}),
            ("2020-01-25", set(), {1, 3, 7}),
            ("2020-01-26", set(), {1, 3, 7}),
            ("2026-12-09", set(), {1, 3, 7}),
        ]:
            with self.subTest(date=day):
                self.assertEqual(set(matched(old_code, day)), old)
                self.assertEqual(set(matched(new_code, day)), new)

        confirmed = evaluate_local_rules(old_code, direction="import", operation_date="2026-12-09")["child_care_review"]
        self.assertEqual(confirmed["document_checks"][0]["status"], "SOURCE_CONFIRMED")
        self.assertTrue(confirmed["document_checks"][0]["source_url"].endswith("#page=13"))
        self.assertEqual(confirmed["routes"], [])
        self.assertEqual(evaluate_local_rules(old_code)["child_care_review"]["document_checks"][0]["status"], "NEEDS_FACTS")
        lines = matched(new_code, "2026-12-09")
        self.assertEqual(lines[3]["description"], "3. Галантерейные изделия детские из пластмасс")
        self.assertEqual(lines[3]["document_types"], ["сертификат соответствия"])
        self.assertTrue(all(r["status"] == "CONDITIONAL_SOURCE_MATCH" for r in lines.values()))
        self.assertIn("до 3 лет", matched(new_code, "2020-01-25")[7]["description"])
        self.assertIn("для детей и подростков", lines[7]["description"])
        for code, rows in [("9615190000", {3}), ("9603210000", {7}), ("4014900001", set()), ("4014900000", {1, 2, 7})]:
            self.assertEqual(set(matched(code, "2026-12-09")), rows)
        self.assertEqual(set(matched("4014900000", "2026-12-09", care_use="soother")), {1})
        self.assertEqual(set(matched("4014900001", "2015-10-01")), {1, 7})
        self.assertEqual(set(matched("4014900001", "2015-10-02")), set())
        self.assertEqual(set(matched("4014900009", "2015-10-01")), {2, 7})
        self.assertEqual(set(matched("4014900009", "2015-10-02")), set())
        for day, codes in [("2015-10-01", {7}), ("2015-10-02", {1, 2, 7})]:
            self.assertEqual(set(matched("4014900000", day)), codes)
        for day, pos in [("2015-10-01", {2, 3, 7}), ("2015-10-02", set()), ("2016-12-22", {2, 3, 7})]:
            self.assertEqual(set(matched("3924900009", day)), pos)
        self.assertFalse(matched("9113900001", "2015-10-01"))
        self.assertEqual(set(matched("9113900001", "2015-10-02")), {37})
        self.assertEqual(set(matched("4202129900", "2026-12-09")), {37})
        for facts in ({"care_use":"medical"}, {"care_use":"adult"}, {"care_use":"feeding_teat","care_material":"silicone"}):
            self.assertFalse(matched("4014900000", "2026-12-09", **facts))

    def test_amended_manual_child_toothbrush_age_supply_and_real_scope(self):
        defaults = dict(direction="import", operation_date="2026-12-09", toothbrush_use="child_manual",
                        toothbrush_age_years=5, toothbrush_supply="series")

        def review(code="9603210000", **overrides):
            return evaluate_local_rules(code, **(defaults | overrides))

        for age, text in [(2, "мягкая"), (3, "мягкая"), (12, "не дают однозначной"),
                          (13, "средней жёсткости"), (17, "средней жёсткости")]:
            with self.subTest(age=age):
                case = review(toothbrush_age_years=age)
                item = case["toothbrush_review"]
                route, = item["routes"]
                self.assertIn("затем декларация", route["label"])
                self.assertIn("Для прежнего свидетельства", " ".join(item["limitations"]))
                self.assertIn("25.03.2028", " ".join(item["limitations"]))
                self.assertIn("3д", route["condition"])
                self.assertIn("5 лет", route["condition"])
                self.assertIn(text, " ".join(item["questions"]))
                match, = [m for m in case["matches"] if "поз. 7," in m["locator"] and m["family"] == "tr"]
                self.assertEqual(match["valid_from"], "2020-01-26")
                self.assertIn("для детей и подростков", match["description"])
        batch, = review(toothbrush_supply="batch")["toothbrush_review"]["routes"]
        self.assertIn("4д", batch["condition"])
        self.assertIn("1 года", batch["condition"])
        self.assertNotIn("5 лет", batch["condition"])
        unspecified, = review(toothbrush_supply=None)["toothbrush_review"]["routes"]
        self.assertNotIn("года", unspecified["condition"])
        self.assertIn("Уточните", unspecified["condition"])
        for key, values in (("toothbrush_use", ["medical", "denture", "adult", "used", "custom", "electric", None]),
                            ("toothbrush_age_years", [None, True, 18, 19, 21]), ("direction", ["export", None]),
                            ("operation_date", [None, "2026-12-08"])):
            for value in values:
                with self.subTest(key=key, value=value):
                    case = review(**{key:value})
                    self.assertFalse(case["toothbrush_review"]["routes"])
                    if (key == "toothbrush_use" and value) or (key == "toothbrush_age_years" and value in {18, 19, 21}):
                        self.assertFalse(any("поз. 7," in x["locator"] and x["family"] == "tr" for x in case["matches"]))
        historical = review(operation_date="2020-01-25", toothbrush_age_years=2)
        row, = [m for m in historical["matches"] if "поз. 7," in m["locator"] and m["family"] == "tr"]
        self.assertIn("до 3 лет", row["description"])
        self.assertEqual(row["valid_to"], "2020-01-25")
        for age in (3, 5, 17):
            historical = review(operation_date="2020-01-25", toothbrush_age_years=age)
            self.assertFalse(any("поз. 7," in m["locator"] and m["family"] == "tr" for m in historical["matches"]))
        current = review(operation_date="2020-01-26", toothbrush_age_years=5)
        self.assertTrue(any("поз. 7," in m["locator"] and m["family"] == "tr" for m in current["matches"]))
        self.assertIsNone(review("9603293000")["toothbrush_review"])
        self.assertIsNone(review("8509800000")["toothbrush_review"])

    def test_beverage_document_checks_distinguish_sources_from_shipment_evidence(self):
        common = dict(direction="import", country="Чили", operation_date="2026-12-09",
                      beverage_route="commercial_chile_to_ru")

        def checks(code, form, **overrides):
            result = evaluate_local_rules(code, beverage_form=form, **(common | overrides))["beverage_review"]
            return {row["key"]: row for row in result["document_checks"]}

        for code, form in (("2204219800", "still_grape_wine"), ("2009611007", "ordinary_grape_juice"),
                           ("2009611007", "specialized_juice")):
            with self.subTest(code=code, form=form):
                rows = checks(code, form)
                for key in ("excise", "license", "marking"):
                    self.assertEqual(rows[key]["status"], "SOURCE_GAP")
                    self.assertTrue(rows[key]["next_question"])
                    self.assertNotIn("amount", rows[key])
                    self.assertNotIn("rate", rows[key])
                self.assertEqual(rows["excise"], beverage_excise_check(code, common["operation_date"]))
                self.assertEqual(rows["eaeu_route"]["status"], "SOURCE_CONFIRMED")
                self.assertEqual(rows["consignment"]["status"], "NEEDS_FACTS")
                self.assertEqual(checks(code, form, document_count=3)["consignment"]["status"], "NEEDS_FACTS")
                for changes in ({"country": "Бразилия"}, {"direction": "export"}, {"operation_date": None},
                                {"beverage_route": "personal"}):
                    incomplete = checks(code, form, **changes)
                    self.assertEqual(incomplete["eaeu_route"]["status"], "NEEDS_FACTS")
                    self.assertEqual(incomplete["excise"]["status"], "SOURCE_GAP")
                other_date = checks(code, form, operation_date="2027-01-01")
                self.assertEqual(other_date["eaeu_route"]["status"], "SOURCE_GAP")
                self.assertIn("указанной даты", other_date["excise"]["basis"])
        self.assertIn("срок", checks("2204219800", "still_grape_wine")["license"]["next_question"])
        self.assertIn("специальные марки", checks("2204219800", "still_grape_wine")["marking"]["label"])
        self.assertIn("специализированного", checks("2009611007", "specialized_juice")["marking"]["next_question"])
        self.assertNotIn("специализированного", checks("2009611007", "ordinary_grape_juice")["marking"]["next_question"])
        self.assertEqual(checks("2009611007", "still_grape_wine")["eaeu_route"]["status"], "NEEDS_FACTS")
        self.assertIsNone(beverage_excise_check("2204219700", common["operation_date"]))
        self.assertIsNone(beverage_excise_check("2009619000"))

    def test_commercial_chilean_grape_drinks_keep_juice_and_wine_requirements_separate(self):
        def outcome(code, form, **overrides):
            facts = dict(direction="import", operation_date="2026-12-09", country="Чили",
                         beverage_route="commercial_chile_to_ru", beverage_form=form)
            return evaluate_local_rules(code, **(facts | overrides))["beverage_review"]

        juice = outcome("2009611007", "ordinary_grape_juice")
        self.assertEqual(juice["status"], "CONDITIONAL_ROUTE")
        self.assertIn("сроку годности", juice["routes"][0]["condition"])
        self.assertIn("1Д, 2Д, 3Д и 4Д", juice["routes"][0]["condition"])
        self.assertIn("из 2009", juice["routes"][0]["locator"])
        special = outcome("2009611007", "specialized_juice")
        self.assertIn("государственной регистрации", special["routes"][0]["label"])
        self.assertIn("при их наличии", special["routes"][0]["condition"].lower())
        wine = outcome("2204219800", "still_grape_wine")
        self.assertIn("021/2011", wine["routes"][0]["locator"])
        self.assertIn("01.01.2027", " ".join(wine["limitations"]))
        self.assertIn("VI-1", " ".join(wine["questions"]))
        self.assertNotIn("047/2018", wine["routes"][0]["locator"])
        for form, code in (("still_grape_wine", "2009611007"), ("ordinary_grape_juice", "2204219800"),
                           ("unknown", "2204219800")):
            self.assertEqual(outcome(code, form)["status"], "NEEDS_FACTS")
        for facts in ({"country": "Аргентина"}, {"country": ""}, {"direction": "export"}, {"operation_date": "2027-01-01"},
                      {"beverage_route": "personal"}, {"beverage_route": "other"}):
            self.assertFalse(outcome("2009611007", "ordinary_grape_juice", **facts)["routes"])
        for country in ("Чили (CL)", "CHL", "Chile", "152"):
            self.assertTrue(outcome("2204219800", "still_grape_wine", country=country)["routes"])
        self.assertIsNone(outcome("2204219700", "still_grape_wine"))
        self.assertIsNone(outcome("2009619000", "ordinary_grape_juice"))

    def test_curtains_require_an_imported_finished_good_or_matching_decorative_fabric(self):
        args = dict(direction="import", operation_date="2026-12-07", textile_use="adult_home_furnishing",
                    textile_stage="finished_curtain")

        def result(code, **extra):
            return evaluate_local_rules(code, **(args | extra))

        curtain = result("6303929000")
        self.assertIsNone(curtain["apparel_review"])
        route = curtain["curtain_review"]["routes"][0]
        self.assertIn("поз. 4", route["locator"])
        self.assertIn("2д для партии", route["condition"])
        self.assertNotIn("качества", route["condition"])
        alternative = curtain["curtain_review"]["routes"][1]
        self.assertIn("Только для 6д нужна копия сертификата системы менеджмента качества", alternative["condition"])
        self.assertIn("5 подп. 8", alternative["locator"])
        textile, = [r for r in curtain["matches"] if r["edition_id"] == "textile.zip"]
        self.assertIsNone(textile["exceptions"])
        self.assertNotIn("бельевые", textile["conditions"])
        for code in ("5407613000", "5903209000"):
            roll = result(code, textile_stage="finished_fabric_roll")
            self.assertIn("декоративные", roll["curtain_review"]["routes"][0]["locator"])
            row, = [r for r in roll["matches"] if r["edition_id"] == "textile.zip"]
            self.assertIn("суровых", row["exceptions"])
            for use in ("technical", "child"):
                excluded = result(code, textile_stage="finished_fabric_roll", textile_use=use)
                self.assertEqual(excluded["curtain_review"]["status"], "SOURCE_BOUNDARY")
                self.assertFalse(any(r["edition_id"] == "textile.zip" for r in excluded["matches"]))
            for stage in ("finished_curtain", "raw_for_finishing"):
                self.assertFalse(result(code, textile_stage=stage)["curtain_review"]["routes"])
        for changes in ({"textile_stage": "finished_fabric_roll"}, {"textile_use": "unknown"},
                        {"textile_stage": None}, {"direction": "export"}, {"operation_date": "2026-04-25"},
                        {"operation_date": "2026-12-08"}):
            self.assertFalse(result("6303929000", **changes)["curtain_review"]["routes"])
        self.assertIsNone(result("6303921000")["curtain_review"])
        self.assertFalse(curtain["shipment_evidence"]["shipment_verified"])

    def test_dairy_documents_depend_on_product_destination_and_composition(self):
        args = dict(direction="import", operation_date="2026-12-01", dairy_form="pasteurized_milk",
                    dairy_consignment="commercial_food", dairy_route="third_country_to_ru", country="Уругвай")

        def review(code="0401209109", **extra):
            return evaluate_local_rules(code, **(args | extra))["dairy_review"]

        milk = review()
        self.assertIn("разрешение", milk["routes"][0]["label"])
        self.assertIn("строка 26", milk["routes"][0]["locator"])
        self.assertIn("MGAP", " ".join(milk["limitations"]))
        self.assertIn("строка 28", review("0402101100", dairy_form="milk_powder")["routes"][0]["locator"])
        for v in ["UY", "URY", "858", "Uruguay", " УРУГВАЙ (UY) "]:
            self.assertEqual(review(country=v)["status"], "CONDITIONAL_ROUTE")
        for change in [dict(dairy_route="eaeu"), dict(dairy_consignment="personal_luggage"),
                       dict(dairy_consignment="unknown"), dict(country="Россия"), dict(country=""),
                       dict(direction="export"), dict(dairy_form="other"), dict(operation_date="2026-11-30")]:
            self.assertFalse(review(**change)["routes"])
        self.assertIsNone(review("0401201109"))
        self.assertIsNone(review("2105009100", dairy_form="dairy_ice_cream", dairy_animal_share="ge50"))
        def ice(form, share):
            return review("2105001000", dairy_form=form, dairy_animal_share=share)
        self.assertEqual(ice("fruit_ice", "unknown")["status"], "SOURCE_BOUNDARY")
        excluded = evaluate_local_rules("2105001000", **(args | {"dairy_form": "fruit_ice"}))
        self.assertFalse(any(r["family"] == "vet" and r["code_expression"] == "из 2105 00" for r in excluded["matches"]))
        self.assertEqual(ice("fruit_ice", "ge50")["status"], "NEEDS_FACTS")
        self.assertEqual(ice("dairy_ice_cream", "unknown")["status"], "NEEDS_FACTS")
        self.assertEqual(ice("dairy_ice_cream", "lt50")["status"], "SOURCE_BOUNDARY")
        route = ice("dairy_ice_cream", "ge50")["routes"][0]
        self.assertIn("сноску 4", route["condition"])
        self.assertIn("не предусматривает разрешения", route["condition"])

    def test_fruit_import_matches_product_origin_and_type_of_consignment(self):
        args = dict(direction="import", operation_date="2026-12-01", fruit_form="fresh_whole",
                    fruit_consignment="commercial_food", fruit_origin="EG")

        def check(code="0805102000", **extra):
            return evaluate_local_rules(code, **(args | extra))["fruit_review"]

        fresh = check()
        self.assertEqual(fresh["status"], "CONDITIONAL_ROUTE")
        self.assertEqual(len(fresh["routes"]), 1)
        self.assertIn("из 0805", fresh["routes"][0]["regulation_locator"])
        self.assertIn("каждой упаковки", fresh["routes"][0]["condition"])
        for code, form in [("2007911000", "cooked_jam"), ("2008309009", "preserved_citrus")]:
            processed = check(code, fruit_form=form)
            self.assertEqual(processed["status"], "SOURCE_BOUNDARY")
            self.assertFalse(processed["routes"])
            self.assertIn(code[:4], processed["limitations"][0])
            self.assertEqual(len(processed["sources"]), 3 if form == "preserved_citrus" else 2)
            if form == "preserved_citrus":
                self.assertIn("свыше 9 мас.%", " ".join(processed["limitations"]))
            self.assertEqual(check(code)["status"], "NEEDS_FACTS")
        for change in [dict(direction="export"), dict(fruit_origin="eaeu"), dict(fruit_origin="other_third_country"),
                       dict(fruit_origin="unknown"), dict(fruit_consignment="unknown"),
                       dict(fruit_consignment="postal"), dict(fruit_consignment="passenger_baggage"),
                       dict(fruit_form="dried"), dict(fruit_form="preserved_citrus"),
                       dict(operation_date="2026-10-27"), dict(operation_date="2026-12-02")]:
            with self.subTest(change=change):
                self.assertEqual(check(**change)["status"], "NEEDS_FACTS")
                self.assertFalse(check(**change)["routes"])
        self.assertTrue(check(operation_date="2026-10-28")["routes"])
        for spelling in ("EG", "Египет", " Арабская Республика ЕГИПЕТ ", "Egypt", "Египет (EG)", "А.Р.Е.", "EGY", "818"):
            self.assertEqual(check(country=spelling)["status"], "CONDITIONAL_ROUTE")
        for conflict in ("BR", "Бразилия", "Египет/Бразилия", "неизвестно"):
            self.assertEqual(check(country=conflict)["status"], "NEEDS_FACTS")
            self.assertFalse(check(country=conflict)["routes"])
        self.assertIsNone(check("0805108000"))
        self.assertIsNone(check("2008309001", fruit_form="preserved_citrus"))

    def test_headrest_binds_amended_row_to_name_and_confirmed_supply(self):
        common = dict(direction="import", operation_date="2026-11-15", vehicle_kind="vehicle_headrest",
                      vehicle_context="replacement", headrest_category="m1")

        def check(code="9401990009", description="Подголовник сиденья автомобиля", **overrides):
            result = evaluate_local_rules(code, description, **(common | overrides))
            rows = [m for m in result["matches"] if m.get("vehicle_kind") == "vehicle_headrest"]
            return result["vehicle_review"], rows

        for day in ("2026-10-08", "2026-12-01"):
            for name in ("Подголовники сидений", "Новый отдельный сменный подголовник сиденья легкового автомобиля",
                         "Подголовник автомобильного сиденья", "Подголовник для замены", "Автомобильный подголовник",
                         "Отдельный готовый подголовник сиденья", "Подголовник автомобильный",
                         "Подголовник сиденья для легкового автомобиля M1", "Подголовник сиденья автомобиля категории М1"):
                with self.subTest(day=day, name=name):
                    review, (row,) = check(operation_date=day, description=name)
                    self.assertEqual(review["status"], "CONDITIONAL_ROUTE")
                    route, = review["routes"]
                    self.assertEqual(route["rule_id"], row["id"])
                    self.assertEqual(row["code_expression"], "9401 99 000 9")
                    self.assertEqual(row["original_code_expression"], "9401 90 800 9")
                    self.assertEqual(route["source_url"], _corpus()["editions"]["77-official-zip.zip"]["source_url"])
                    self.assertEqual(route["amendment_url"], row["source_url"])
                    self.assertIn("поз. 33", route["locator"])
                    self.assertIn("поз. 32", route["regulation_locator"])
                    self.assertIn("25-04", route["regulation_locator"])
                    self.assertEqual(row["date_status"], "EDITION_AT_OPERATION_UNVERIFIED")
        for facts in (
            [{"description": name} for name in ("", "прочие", "Чехол на подголовник", "Подголовник и сиденье",
                "Подголовник в комплекте с чехлом", "Сиденье со встроенным подголовником", "Подголовник кресла",
                "Подголовник б/у", "Не подголовник", "Подголовник сиденья для автобуса", "Подголовник для сборки",
                "Готовый подголовник сиденья для автомобиля M2", "Подголовник автомобильный в комплекте",
                "Подголовник сиденья для легкового автомобиля M1 и чехол", "Отдельный готовый чехол подголовника")]
            + [{"vehicle_context": v} for v in ("unknown", "assembly", "used_component", "temporary", "special", "series")]
            + [{"direction": v} for v in ("unknown", "export")]
            + [{"operation_date": v} for v in (None, "2026-10-07", "2026-12-02")]
            + [{"headrest_category": v} for v in ("other", "unknown")]
            + [{"seat_configuration": v} for v in ("separate", "integrated", "complete")]
        ):
            with self.subTest(facts=facts):
                review, rows = check(**facts)
                self.assertEqual(rows, [])
                self.assertEqual(review["status"], "NEEDS_FACTS")
                self.assertTrue(review["questions"])
                self.assertEqual(review["routes"], [])
        for kind in (None, "unknown", "other", "vehicle_seat", "replacement_wheel"):
            self.assertEqual(check(vehicle_kind=kind), (None, []))
        for code in ("9401908009", "9401990002", "9401200009"):
            review, rows = check(code=code)
            self.assertEqual(rows, [])
            self.assertFalse(review and review["routes"])

    def test_vehicle_seat_shows_the_same_source_row_and_route_only_inside_its_scope(self):
        common = dict(direction="import", operation_date="2026-12-01", vehicle_kind="vehicle_seat",
                      vehicle_context="replacement")

        def check(code="9401200009", description="Сиденье для легкового автомобиля", **facts):
            result = evaluate_local_rules(code, description, **(common | facts))
            rows = [m for m in result["matches"] if m.get("vehicle_kind") == "vehicle_seat"]
            return result["vehicle_review"], rows

        for day in ["2026-10-08", "2026-12-01"]:
            for name in ["", "Сиденье для легкового автомобиля", "Готовое автомобильное сиденье для замены при ремонте",
                         "Новое отдельное сменное сиденье для эксплуатируемого автомобиля", "Сиденья автомобилей"]:
                with self.subTest(day=day, name=name):
                    review, rows = check(operation_date=day, description=name)
                    self.assertEqual(review["status"], "CONDITIONAL_ROUTE")
                    route, = review["routes"]
                    row, = rows
                    self.assertEqual(route["rule_id"], row["id"])
                    self.assertEqual(row["code_expression"], "9401 20 000 9")
                    self.assertEqual(row["document_expression"], "сертификат соответствия")
                    self.assertIn("поз. 32", row["locator"])
                    self.assertIn("поз. 31", route["regulation_locator"])
                    self.assertIn("383", route["regulation_locator"])
                    self.assertIn("192", route["amendment_locator"])
                    self.assertIn("сведени", route["label"].lower())
                    self.assertNotIn("колес", str(review).lower())

        for facts in [
            {"vehicle_kind": kind} for kind in ("unknown", "replacement_wheel", "other")
        ] + [{"vehicle_context": value} for value in ("unknown", "assembly", "used_component", "series", "single",
                                                      "temporary", "special", "other")] + [
            {"direction": "export"}, {"direction": None}, {"operation_date": None},
            {"operation_date": "2026-10-07"}, {"operation_date": "2026-12-02"}, {"operation_date": "2026-12-21"},
        ] + [{"description": value} for value in (
            "Сиденье авиапассажирское", "Каркас сиденья", "Подголовник сиденья", "Чехол для сиденья",
            "Готовое переднее левое сиденье автомобиля", "Сиденье автомобильное с подголовником",
            "Сиденье автомобильное со встроенным подголовником", "Подголовник сиденья автомобиля",
            "Комплект из сиденья автомобиля и отдельного подголовника", "Сиденье автомобиля",
            "Сиденье для промышленной сборки", "Сиденье не новое", "Новое или бывшее в употреблении",
            "Не для ремонта", "Детское удерживающее устройство", "Назначение не установлено",
        )]:
            with self.subTest(facts=facts):
                review, rows = check(**facts)
                self.assertEqual(rows, [])
                self.assertEqual(review["status"], "NEEDS_FACTS")
                self.assertTrue(review["questions"])
                self.assertEqual(review["routes"], [])
        used_questions = " ".join(check(vehicle_context="used_component")[0]["questions"])
        self.assertIn("п. 81", used_questions)
        self.assertNotIn("прим. 3", used_questions)
        self.assertIn("Укажите дату", " ".join(check(operation_date=None)[0]["questions"]))
        self.assertIn("вне периода", " ".join(check(operation_date="2026-12-21")[0]["questions"]))
        for code in ["9401200001", "9401990009", "9401100000"]:
            self.assertEqual(check(code), (None, []))

    def test_seat_configuration_must_agree_with_article_and_explicit_supply(self):
        common = dict(direction="import", operation_date="2026-12-01", vehicle_kind="vehicle_seat",
                      vehicle_context="replacement")
        def check(description, configuration, expected, **extra):
            with self.subTest(description=description, configuration=configuration, facts=extra):
                data = evaluate_local_rules("9401200009", description, seat_configuration=configuration,
                                            **(common | extra))
                review = data["vehicle_review"]
                self.assertEqual(len(review["routes"]), expected)
                self.assertEqual(sum(m.get("vehicle_kind") == "vehicle_seat" for m in data["matches"]), expected)
                self.assertEqual(review["status"], "CONDITIONAL_ROUTE" if expected else "NEEDS_FACTS")
                self.assertFalse(data["shipment_evidence"]["shipment_verified"])
                return review

        for name, confirm in [
            ("Готовое переднее левое сиденье автомобиля", "complete"),
            ("Заднее правое автомобильное сиденье", "complete"),
            ("Сиденье автомобильное со встроенным подголовником", "integrated"),
            ("Сиденье автомобильное с подголовником", "integrated"),
        ]:
            check(name, confirm, 1)
            check(name, confirm, 1, operation_date="2026-10-08")
            check(name, "unknown", 0)
            check(name, "separate", 0)
            for conflict in (dict(vehicle_context="assembly"), dict(vehicle_kind="other"),
                             dict(direction="export"), dict(vehicle_context="used_component"),
                             dict(operation_date="2026-12-02"), dict(operation_date=None)):
                check(name, confirm, 0, **conflict)
        ambiguous = "Сиденье автомобильное с подголовником"
        for title in ("Сиденье автомобильное без подголовника",
                      "Готовое переднее левое сиденье автомобиля без подголовника"):
            check(title, "complete", 1)
            for conflict in ("unknown", "integrated", "separate"):
                check(title, conflict, 0)
            check(title + " и чехол", "complete", 0)
            check(title + " и чехол", "integrated", 0)
        check("Подушка сиденья автомобиля без подголовника", "complete", 0)
        check("Сиденье автомобильное со встроенным подголовником без подголовника", "complete", 0)
        self.assertIn("подголовник", " ".join(check(ambiguous, "unknown", 0)["questions"]).lower())
        check(ambiguous, "complete", 0)
        check("Сиденье автомобильное со встроенным подголовником", "complete", 0)
        check("Сиденье для легкового автомобиля", "separate", 0)
        for name in ("Подголовник сиденья автомобиля", "Комплект из сиденья и подголовника",
                     "Сиденье автомобильное с отдельным подголовником", "Каркас автомобильного сиденья",
                     "Сиденье автомобильное с подголовником и чехлом", "Сиденье автомобильное не новое",
                     "Крепление переднего левого сиденья автомобиля", "Сиденье для самолёта",
                     "Сиденье автомобиля для промышленной сборки моторных транспортных средств товарной позиции 8703"):
            for confirmed in ("complete", "integrated"):
                check(name, confirmed, 0)

    def test_vehicle_source_routes_distinguish_type_single_unit_and_component(self):
        def review(code="8703221099", kind="m1_passenger", context="series", **extra):
            args = dict(direction="import", operation_date="2026-12-01", vehicle_kind=kind, vehicle_context=context)
            return evaluate_local_rules(code, **(args | extra))["vehicle_review"]

        self.assertIn("ОТТС", review()["routes"][0]["label"])
        self.assertIn("Решение Совета ЕЭК от 13.03.2026 № 37", review()["routes"][0]["amendment_locator"])
        single = review(context="single")
        self.assertIn("СБКТС", single["routes"][0]["label"])
        self.assertIn("комплектные", single["routes"][0]["condition"])
        self.assertIn("68–71", single["routes"][0]["regulation_locator"])
        self.assertIn("личного имущества", " ".join(single["limitations"]))
        wheel = review("8708705009", "replacement_wheel", "replacement")
        self.assertIn("Сертификат", wheel["routes"][0]["label"])
        self.assertIn("конкретной идентифицированной партии", wheel["routes"][0]["condition"])
        for context in ("unknown", "temporary", "assembly", "used_component", "special", "other"):
            for code, kind in [("8703221099", "m1_passenger"), ("8708705009", "replacement_wheel")]:
                with self.subTest(code=code, context=context):
                    self.assertFalse(review(code, kind, context)["routes"])
        for args in [dict(direction="export"), dict(operation_date=None), dict(operation_date="2026-10-07"),
                     dict(operation_date="2026-12-02"), dict(kind="unknown"), dict(kind="replacement_wheel"),
                     dict(context="replacement")]:
            self.assertFalse(review(**args)["routes"])
        self.assertTrue(review(operation_date="2026-10-08")["routes"])
        self.assertIsNone(review("8708705001", "replacement_wheel", "replacement"))
        self.assertIsNone(review("8703221010"))
        self.assertFalse(review("8708705009", "m1_passenger", "single")["routes"])

    def test_wardrobe_routes_match_both_the_product_and_the_named_row(self):
        base = dict(furniture_use="household_wardrobe", furniture_state="new_complete",
                    direction="import", operation_date="2026-12-01")

        def review(code="9403500009", **extra):
            result = evaluate_local_rules(code, **(base | extra))
            return result["furniture_review"], [r for r in result["matches"] if r["edition_id"] == "furniture44.zip"]

        for use, number, form in [("household_wardrobe", 20, "декларация"), ("child_wardrobe", 21, "сертификат"),
                                  ("preschool_wardrobe", 7, "сертификат")]:
            for state in ["new_complete", "new_disassembled"]:
                with self.subTest(use=use, state=state):
                    actual, matches = review(furniture_use=use, furniture_state=state)
                    self.assertEqual(len(matches), 1)
                    self.assertTrue(matches[0]["locator"].endswith(f"строка {number}"))
                    self.assertEqual(actual["routes"][0]["rule_id"], matches[0]["id"])
                    self.assertIn(form, actual["routes"][0]["label"])
                    if state == "new_disassembled":
                        self.assertIn("монтажа", " ".join(actual["limitations"]))
        custom, _ = review(furniture_state="individual_order")
        self.assertIn("аналогичную", custom["routes"][0]["condition"])
        for extra in [dict(furniture_use="unknown"), dict(furniture_use="other"), dict(furniture_state="part"),
                      dict(furniture_state="used"), dict(furniture_state="exhibition"), dict(furniture_state="unknown"),
                      dict(furniture_use="school_wardrobe"), dict(furniture_use="child_wardrobe", furniture_state="individual_order"),
                      dict(direction="export"), dict(operation_date=None), dict(operation_date="2021-12-31"),
                      dict(operation_date="2026-12-02")]:
            with self.subTest(extra=extra):
                actual, _ = review(**extra)
                self.assertEqual(actual["routes"], [])
                self.assertTrue(actual["questions"])
        self.assertFalse(review(furniture_use="school_wardrobe")[1])
        self.assertFalse(review(furniture_state="part")[1])
        self.assertTrue(review(operation_date="2022-01-01")[0]["routes"])
        self.assertIsNone(review("9403500001")[0])

    def matches(self, code, family, **kwargs):
        return [row for row in evaluate_local_rules(code, **kwargs)["matches"] if row["family"] == family]

    def test_electrical_scope_keeps_independent_source_conditions(self):
        def review(code="8471300000", **extra):
            facts = dict(direction="import", operation_date="2026-12-01", electrical_kind="personal_computer",
                         electrical_scope="new_finished", electrical_supply="dc_in_range",
                         electrical_radio="present", electrical_crypto="present")
            return evaluate_local_rules(code, **(facts | extra))["electrical_review"]

        def labels(view):
            return [r["label"] for r in view["routes"]]

        full = review()
        self.assertEqual(len(full["routes"]), 4)
        self.assertIn("поз. 4", full["routes"][-1]["locator"])
        self.assertTrue(all(r["source_url"].startswith("https://") for r in full["routes"]))
        low = review(electrical_supply="outside_range", electrical_radio="unknown", electrical_crypto="unknown")
        self.assertEqual(labels(low), ["ТР ТС 020/2011 — сертификат соответствия"])
        self.assertEqual(len(low["questions"]), 2)
        self.assertIn("адаптер", " ".join(low["limitations"]))
        filtered = evaluate_local_rules("8471300000", electrical_kind="personal_computer", electrical_scope="used",
                                        electrical_radio="absent", electrical_crypto="absent", operation_date="2026-12-01")["matches"]
        self.assertFalse(any(r["family"] in {"radio", "crypto"} or "electrical_kind" in r for r in filtered))
        self.assertIn("входы и выходы", " ".join(r["condition"] for r in full["routes"]))
        for scope in ("unknown", "used", "component", "special"):
            current = labels(review(electrical_scope=scope))
            self.assertEqual(len(current), 2)
            self.assertFalse(any("сертификат" in l for l in current))
        for when in (None, "2026-12-02", "2015-03-31"):
            self.assertFalse(review(operation_date=when)["routes"])
        self.assertEqual(len(review(operation_date="2023-04-16")["routes"]), 2)
        self.assertFalse(review(operation_date="2023-04-15")["routes"])
        self.assertEqual(len(review(direction="export")["routes"]), 1)
        self.assertIn("2.19", review(direction="export")["routes"][0]["locator"])
        self.assertFalse(review(direction="unknown")["routes"])
        self.assertFalse(review(electrical_kind="network_router")["routes"])
        self.assertIsNone(review("8517620002"))
        self.assertIsNone(review("8517620003"))
        vacuum = review("8508110000", electrical_kind="household_vacuum", electrical_crypto="absent")
        self.assertEqual(len(vacuum["routes"]), 3)
        self.assertTrue(any("независимо от кода" in r["condition"] for r in vacuum["routes"]))
        self.assertEqual(len(review("8508110000", electrical_kind="household_vacuum", electrical_crypto="absent", electrical_radio="absent")["routes"]), 2)
        router = review("8517620009", electrical_kind="network_router", electrical_radio="absent")
        self.assertEqual(len(router["routes"]), 1)
        self.assertIn("поз. 9", router["routes"][0]["locator"])
        router = review("8517620009", electrical_kind="network_router", electrical_crypto="absent")
        self.assertEqual(len(router["routes"]), 1)
        self.assertIn("РЭС", router["routes"][0]["label"])

    def test_crypto_source_replacement_and_full_continued_source_row(self):
        self.assertFalse(self.matches("8517130000", "crypto", operation_date="2021-12-31"))
        smartphone, = self.matches("8517130000", "crypto", operation_date="2022-01-01")
        self.assertEqual(smartphone["crypto_position"], 7)
        self.assertEqual(smartphone["valid_from"], "2022-01-01")
        row = next(r for r in self.matches("8523519101", "crypto", operation_date="2026-12-01") if r["crypto_position"] == 11)
        self.assertIn("с. 2–3", row["locator"])
        self.assertEqual({i["crypto_position"] for i in _corpus()["rules"] if i.get("crypto_position")}, set(range(1, 18)))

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
        self.assertTrue(self.matches("6403511100", "marking"))

    def test_dates_before_adoption_are_impossible_even_without_an_effective_date(self):
        for code in ("3808911000", "0702000005", "4820200000"):
            with self.subTest(code=code):
                self.assertEqual(evaluate_local_rules(code, operation_date="1900-01-01")["matches"], [])
        historical = self.matches("0702000005", "phyto", operation_date="2010-06-18")
        self.assertTrue(historical)
        self.assertIsNone(historical[0]["valid_from"])
        self.assertEqual(historical[0]["date_status"], "EDITION_AT_OPERATION_UNVERIFIED")

    def test_apparel_forms_require_declared_facts_and_separate_the_age_boundaries(self):
        def review(code, audience, kind, layer=None, age=None, **overrides):
            fields = dict(direction="import", operation_date="2026-11-30", apparel_audience=audience,
                          apparel_kind=kind, apparel_layer=layer, apparel_age_months=age)
            return evaluate_local_rules(code, **{**fields, **overrides})["apparel_review"]

        certificate = "сертификат соответствия"
        for code, audience, kind, layer, age, expression in [
            ("6109100000", "child", "underwear", "first", 35, "и декларация"),
            ("6109100000", "child", "underwear", "first", 37, certificate),
            ("6115950000", "child", "hosiery", "second", 36, certificate),
            ("6202400009", "child", "outerwear", "third", 11, certificate),
            ("6202400009", "child", "outerwear", "third", 13, "или сертификат"),
            ("6403511100", "child", "footwear", None, 72, certificate),
            ("6404199000", "child", "coarse_felt_footwear", None, 72, "или сертификат"),
            ("6403511100", "adult", "footwear", None, None, "или сертификат"),
            ("6302210000", "adult", "bed_linen", None, None, certificate),
            ("6302210000", "child", "bed_linen", None, 18, certificate),
        ]:
            with self.subTest(code=code, audience=audience, kind=kind, age=age):
                result = review(code, audience, kind, layer, age)
                self.assertEqual(result["status"], "CONDITIONAL_ROUTE")
                self.assertTrue(all(expression in r["label"] and r["source_url"] and r["rule_id"] for r in result["routes"]))
        for code, audience, kind, layer, age in [
            ("6109100000", "child", "underwear", "first", 36), ("6202400009", "child", "outerwear", "third", 12),
            ("6109100000", "child", "clothing", "first", 18), ("6403511100", "child", "footwear", None, None),
            ("6403511100", "adult", "footwear", None, 18), ("6406101000", "adult", "footwear", None, None),
            ("6403511100", "child", "coarse_felt_footwear", None, 72), ("6302210000", "child", "footwear", None, 18),
            ("6403511100", "adult", "special", None, None),
        ]:
            with self.subTest(code=code, kind=kind, age=age):
                self.assertFalse(review(code, audience, kind, layer, age)["routes"])
        for override in [dict(direction="export"), dict(direction=None), dict(operation_date=None),
                         dict(operation_date="2026-04-25"), dict(operation_date="2026-12-01")]:
            self.assertFalse(review("6403511100", "adult", "footwear", **override)["routes"])
        self.assertIsNone(review("5208330000", "adult", "footwear"))

    def test_explicit_exclusions_in_separate_column_and_terminal_names_win_over_declared_kind(self):
        for code, rows in [("6211110000", {18, 20}), ("6112419000", {18}), ("4202125001", {35})]:
            found = self.matches(code, "tr", direction="import", operation_date="2026-11-30")
            self.assertFalse(any(r["edition_id"] == "textile.zip" and int(r["locator"].split()[-1]) in rows for r in found))
        for code, audience, kind, layer, age in [
            ("6211110000", "adult", "outerwear", "second", None), ("6112419000", "adult", "outerwear", "second", None),
            ("6302600000", "adult", "bed_linen", None, None), ("6302400000", "child", "bed_linen", None, 30),
            ("6404110000", "child", "footwear", None, 72), ("6402121000", "adult", "footwear", None, None),
            ("6401100000", "adult", "footwear", None, None), ("6402990500", "child", "footwear", None, 72),
            ("6405100001", "adult", "coarse_felt_footwear", None, None),
            ("6115109000", "adult", "hosiery", "first", None), ("6107910000", "adult", "underwear", "first", None),
        ]:
            with self.subTest(code=code, kind=kind):
                review = evaluate_local_rules(code, direction="import", operation_date="2026-11-30", apparel_audience=audience,
                                              apparel_kind=kind, apparel_layer=layer, apparel_age_months=age)["apparel_review"]
                self.assertEqual(review["routes"], [])
                self.assertTrue(review["questions"])
        for code, invalid in [("6211110000", "изделия плательные"), ("6302600000", "белье постельное"),
                              ("6302210000", "белье столовое")]:
            current = self.matches(code, "tr", direction="import", operation_date="2026-11-30")
            self.assertFalse(any(r["description"].startswith(invalid) for r in current))
        swim = evaluate_local_rules("6211110000", direction="import", operation_date="2026-11-30", apparel_audience="adult",
                                    apparel_kind="underwear", apparel_layer="first")["apparel_review"]
        self.assertEqual([r["label"] for r in swim["routes"]], ["сертификат соответствия"])

    def test_import_list_amendments_replace_the_corresponding_source_rows_on_their_own_dates(self):
        def positions(code, when):
            return self.matches(code, "tr", direction="import", operation_date=when)

        orig = positions("6302210000", "2022-11-05")
        self.assertTrue(any(r["edition_id"] == "textile.zip" and "постельное, столовое" in r["description"] for r in orig))
        new = positions("6302210000", "2022-11-06")
        self.assertFalse(any("постельное, столовое" in r["description"] for r in new))
        docs = {r["description"]: r["document_expression"] for r in new if r["edition_id"] == "136-2.zip"}
        self.assertEqual(docs["белье постельное"], "сертификат соответствия")
        kitchen = [r for r in positions("6302600000", "2022-11-06") if r["edition_id"] == "136-2.zip"]
        self.assertEqual(len(kitchen), 1)
        self.assertIn("белье столовое и кухонное", kitchen[0]["description"])
        self.assertIn("или", kitchen[0]["document_expression"])
        old9, = [r for r in positions("6202400009", "2020-01-25") if "поз. 9," in r["locator"]]
        new9, = [r for r in positions("6202400009", "2020-01-26") if "поз. 9," in r["locator"]]
        self.assertTrue("старше" in old9["description"] and "6209" in old9["code_expression"])
        self.assertIn("не менее 40 процентов", new9["description"])
        self.assertEqual(new9["code_expression"], old9["code_expression"])

    def test_national_metal_tableware_excludes_documented_conflicts_only(self):
        def rows(code, use=None, age=None, day="2026-12-14", direction="import"):
            return evaluate_local_rules(code, tableware_use=use, tableware_age=age, operation_date=day,
                                        direction=direction)["matches"]

        def national(matches):
            return [r for r in matches if r["edition_id"] == "rf642.pdf"]

        metal = rows("7323940000", "enameled_steel_household", "adult")
        row, = national(metal)
        self.assertIn("поз. 2.1,", row["locator"])
        self.assertFalse(any(r.get("tableware_position") in {"6", "6¹"} for r in metal))
        self.assertTrue(national(rows("7323940000")))
        self.assertTrue(national(rows("7323940000", "non_food", "adult")))
        for use in ("other_household_item", "enameled_cast_iron_household", "adult_ceramic_food"):
            self.assertFalse(national(rows("7323940000", use)))
        child = rows("7323940000", "enameled_steel_household", "over_3")
        self.assertFalse(national(child))
        self.assertTrue(any(r.get("tableware_position") == "6¹" for r in child))
        for code in ("7323910000", "7323920000", "7323990000", "7324290000"):
            self.assertFalse(national(rows(code, "enameled_steel_household", "adult")))
        self.assertFalse(national(rows("7323940000", direction="export")))
        self.assertFalse(national(rows("7323940000", day="2025-08-31")))
        self.assertEqual(len(national(rows("7323930000"))), 2)
        self.assertFalse(national(rows("7323930000", "enameled_steel_household", "adult")))
        self.assertFalse(national(rows("7323930000", age="under_3")))

    def test_cutlery_index_distinguishes_specific_goods_and_the_limits_of_chapter_82(self):
        def matches(code, use="unknown", age="adult", direction="import", day="2026-12-14"):
            rows = evaluate_local_rules(code, tableware_use=use, tableware_age=age,
                                        operation_date=day, direction=direction)["matches"]
            return {r["locator"].split("поз. ")[1].split(",")[0] for r in rows if r["edition_id"] == "rf642.pdf"}

        self.assertEqual(matches("7323930000"), {"3.1", "4.1"})
        self.assertEqual(matches("7323930000", "stainless_tableware"), {"3.1"})
        self.assertEqual(matches("7323930000", "stainless_cutlery"), {"4.1"})
        self.assertEqual(matches("8215103000", "stainless_mixed_plated_set"), {"4.1"})
        self.assertEqual(matches("8215201000", "stainless_cutlery"), {"4.1"})
        self.assertFalse(matches("8215201000", "stainless_mixed_plated_set"))
        self.assertFalse(matches("8215991000", "stainless_tableware"))
        for code in ("8215999000", "8215209000", "8215108000", "8205400000", "8212200000", "8211940000"):
            self.assertFalse(matches(code))
        for code in ("8211910001", "8215102000", "8215910000", "8214900000", "8201500000", "8208300000"):
            self.assertEqual(matches(code), {"4.1"})  # index only; other materials and functions remain open
            self.assertEqual(matches(code, "stainless_cutlery"), {"4.1"})
        for code in ("8204110000", "8211950000", "8214200000"):
            self.assertFalse(matches(code))
        self.assertFalse(matches("7323930000", "unknown", age="under_3"))
        child = evaluate_local_rules("7323930000", tableware_use="unknown", tableware_age="under_3",
                                     operation_date="2026-12-14", direction="import")["matches"]
        self.assertTrue(any(r.get("tableware_position") == "6" for r in child))
        self.assertFalse(matches("7323930000", "stainless_cutlery", age="under_3"))
        self.assertFalse(matches("7323930000", "stainless_cutlery", direction="export"))
        self.assertFalse(matches("7323930000", "stainless_cutlery", day="2025-08-31"))

    def test_kitchen_utensil_row_excludes_trade_tools_but_keeps_mixed_uses(self):
        # PDF 82 pp. 2–9. Test both the default index and a caller declaring
        # a conflicting use: the latter cannot turn a spade or hammer into cutlery.
        excluded = (
            "8201100000", "8205200000", "8205300000", "8205510010", "8205591000",
            "8201900009", "8202998000", "8203400000", "8205598091", "8205901000",
            "8207130000", "8207909900", "8208100000", "8208400000", "8208900000", "8209008000", "8214100000",
        )
        possible = (
            "8201500000", "8202100000", "8203200001", "8205510090", "8205598099",
            "8208300000", "8210000000", "8211910009", "8213000000", "8214900000", "8215991000",
        )
        for code in (*excluded, *possible):
            for use in ("unknown", "stainless_cutlery"):
                with self.subTest(code=code, use=use):
                    rows = evaluate_local_rules(code, operation_date="2026-12-14", direction="import",
                                                tableware_use=use, tableware_age="adult")["matches"]
                    has_row = any(r["edition_id"] == "rf642.pdf" and "поз. 4.1," in r["locator"] for r in rows)
                    self.assertEqual(has_row, code in possible)

    def test_tableware_editions_age_boundaries_and_specific_terminal_names(self):
        def match(code, day, age=None, use=None, direction="import"):
            rows = evaluate_local_rules(code, operation_date=day, direction=direction,
                                        tableware_age=age, tableware_use=use)["matches"]
            return {r["tableware_position"]: r for r in rows if r.get("tableware_position")}

        old = match("7013491000", "2020-01-25")
        amended = match("7013491000", "2020-01-26")
        self.assertEqual(set(old), {"6"})
        self.assertEqual(set(amended), {"6", "6¹"})
        self.assertNotIn("ножи", old["6"]["description"])
        self.assertIn("ножи", amended["6"]["description"])
        self.assertIn("пластмассы", amended["6"]["description"])
        self.assertEqual(amended["6¹"]["document_types"], ["сертификат соответствия"])
        self.assertIn("из 8211", amended["6"]["code_expression"])
        self.assertEqual(set(match("6912002500", "2026-12-01", "under_3", "child_food_ceramic")), {"6"})
        self.assertEqual(set(match("6912002500", "2026-12-01", "over_3", "child_food_ceramic")), {"6¹"})
        self.assertEqual(match("6911100000", "2026-12-01", "under_3", "child_food_ceramic"), {})
        self.assertEqual(match("7013990000", "2026-12-01"), {})
        self.assertEqual(match("6911100000", "2026-12-01", "adult", "adult_ceramic_food", "export"), {})
        self.assertEqual(set(match("6911100000", "2026-12-01", "adult", "adult_ceramic_food")), {"48.1"})

    def test_empty_lookup_preserves_source_gaps(self):
        result = evaluate_local_rules("9999999999")
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["status"], "PARTIAL_SOURCE_COVERAGE")
        self.assertEqual(evaluate_local_rules("85")["matches"], [])

    def test_source_journal_dates_keep_independent_amendments_separate(self):
        def journal(on):
            families = evaluate_local_rules("8501000000", direction="export", operation_date=on)["families"]
            family = next(row for row in families if row["id"] == "export_control")
            self.assertEqual(family["rule_count"], 0)
            return {entry["id"]: entry for entry in family["source_journal"]["entries"]}

        self.assertEqual(len(journal(None)), 5)
        self.assertTrue(all(e["operation_date_status"] == "DATE_UNKNOWN" for e in journal(None).values()))
        self.assertEqual(journal("2022-07-21")["ru-pp-1299"]["operation_date_status"], "BEFORE_PUBLICATION")
        self.assertEqual(journal("2022-07-22")["ru-pp-1299"]["operation_date_status"], "WITHIN_SOURCE_WINDOW")
        self.assertEqual(journal("2026-06-04")["ru-pp-317"]["operation_date_status"], "PENDING_EFFECT")
        self.assertEqual(journal("2026-06-04")["ru-pp-698"]["operation_date_status"], "WITHIN_SOURCE_WINDOW")
        for act, ninetieth, following in [("105", "2023-05-01", "2023-05-02"),
                                          ("308", "2024-06-14", "2024-06-15"),
                                          ("317", "2026-06-23", "2026-06-24")]:
            prior = journal(ninetieth)["ru-pp-" + act]
            self.assertIsNone(prior["effective_from"])
            self.assertEqual(prior["calendar_day_90"], ninetieth)
            self.assertEqual(prior["operation_date_status"], "BOUNDARY_REQUIRES_CONFIRMATION")
            self.assertEqual(journal(following)["ru-pp-" + act]["operation_date_status"], "WITHIN_SOURCE_WINDOW")

    def test_kazakhstan_snapshot_is_dated_evidence_separate_from_the_union_and_the_shipment(self):
        for on, status in [("2026-11-26", "BEFORE_SNAPSHOT"), ("2026-11-27", "ON_SNAPSHOT"),
                           ("2026-11-28", "AFTER_SNAPSHOT")]:
            result = evaluate_local_rules("9503002100", operation_date=on)
            families = {family["id"]: family for family in result["families"]}
            self.assertEqual({k for k, v in families.items() if "source_journal" in v}, {"trois", "export_control"})
            entries = families["trois"]["source_journal"]["entries"]
            record = next(e for e in entries if "public_record" in e)
            self.assertEqual(record["jurisdiction"], "Республика Казахстан")
            self.assertEqual(record["operation_date_status"], status)
            self.assertEqual(record["public_record"]["registry_id"], "01188/ТЗ-190619")
            self.assertEqual(record["public_record"]["protection_until"], "2027-03-15")
            self.assertEqual(set(record["public_record"]), {"registry_id", "designation", "nice_class", "goods",
                                                            "code_prefixes", "protection_until"})
            self.assertEqual({e["jurisdiction"] for e in entries if e is not record}, {"ЕАЭС"})
            self.assertFalse(any(m["family"] in {"trois", "export_control"} for m in result["matches"]))
            self.assertFalse(result["shipment_evidence"]["registry_verified"])
            self.assertFalse(result["shipment_evidence"]["shipment_verified"])
