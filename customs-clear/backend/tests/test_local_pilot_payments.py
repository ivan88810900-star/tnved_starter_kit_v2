"""The pilot classifies a product from the accepted tree, independently of rates."""
import unittest
from unittest.mock import Mock

from fastapi import HTTPException

from app.local_pilot_payments import catalog_code_issue
from app.services.tnved_recovery_store import TnvedRecoveryStore


class CatalogProductSelectionTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock(spec=TnvedRecoveryStore)
        self.store.lookup.return_value = {"kind": "coded", "code": "3304100000"}
        self.store.has_children.return_value = False

    def test_real_product_ending_in_four_zeroes(self):
        self.assertIsNone(catalog_code_issue(self.store, "3304100000"))

    def test_ten_digits_with_children_still_requires_selection(self):
        self.store.has_children.return_value = True
        self.assertEqual(catalog_code_issue(self.store, "3304100000")["status"], "CLARIFICATION_NEEDED")

    def test_heading_alias_does_not_silently_select_the_resolved_code(self):
        self.assertEqual(catalog_code_issue(self.store, "3304")["status"], "CLARIFICATION_NEEDED")

    def test_reserved_and_unknown_items_cannot_be_calculated(self):
        with self.assertRaises(HTTPException) as marker:
            catalog_code_issue(self.store, "[0503]")
        self.assertEqual(marker.exception.status_code, 422)
        self.store.lookup.return_value = None
        with self.assertRaises(HTTPException) as missing:
            catalog_code_issue(self.store, "9900999987")
        self.assertEqual(missing.exception.status_code, 404)


class LocalQuoteInputTests(unittest.TestCase):
    def quote(self, **values):
        from app.local_pilot_payments import LocalQuoteRequest
        return LocalQuoteRequest(hs_code="5301100000", customs_value=2000, **values)

    def test_foreign_value_requires_explicit_dated_fx(self):
        from pydantic import ValidationError
        for fields in ({}, {"manual_fx":{"USD":90}}, {"fx_date":"2026-11-20","manual_fx":{"USD":True}},
                       {"fx_date":"2026-11-20","manual_fx":{"EUR":90}}, {"manual_fx":{"USD":0},"fx_date":"2026-11-20"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                self.quote(invoice_currency="USD", **fields)
        self.quote(invoice_currency="USD",manual_fx={"USD":90},fx_date="2026-11-20")

    def test_specific_and_combined_operands_have_distinct_meaning(self):
        from pydantic import ValidationError
        rate = {"amount": 2, "currency":"RUB", "unit":"kg"}
        for kind, percent in (("specific",10),("combined_add",None)):
            with self.assertRaises(ValidationError):
                self.quote(formula={**rate,"kind":kind,"percent":percent})
        with self.assertRaises(ValidationError):
            self.quote(duty_rate=2,formula={**rate,"kind":"specific"})
        self.assertEqual(self.quote(formula={**rate,"kind":"combined_max","percent":7.5}).formula.label(),
                         "7,5 % но не менее 2 RUB/кг")

    def test_beverages_preserve_manual_excise_and_hold_unconfirmed_zero(self):
        from app.local_pilot_payments import LocalQuoteRequest, describe_beverage_excise
        from app.schemas.payment_quote import PaymentQuoteLineItem, PaymentQuoteResponse
        for code in ("2009611007", "2204219800"):
            for amount in (None, 0, 150):
                with self.subTest(code=code, amount=amount):
                    req = LocalQuoteRequest(hs_code=code, customs_value=10000, excise=amount)
                    item = PaymentQuoteLineItem(code="excise", label="Акциз", amount_rub=amount or 0,
                        status="not_applicable" if amount is None else "manual_override")
                    res = PaymentQuoteResponse(status="OK", hs_code=code, customs_value_rub=10000,
                        invoice_currency="RUB", line_items=[item], total_payable_rub=100,
                        legal_basis={"excise": "Не применяется"})
                    describe_beverage_excise(req, res)
                    self.assertEqual(res.line_items[0].amount_rub, amount)
                    self.assertEqual(res.line_items[0].status, "manual_review_required" if amount is None else "manual_override")
                    self.assertIsNone(res.total_payable_rub)
                    self.assertEqual(res.legal_basis["excise"], res.line_items[0].reason)
                    self.assertEqual(res.sources[0]["status"], "SOURCE_GAP")

    def test_piece_rates_require_whole_counts_but_weights_may_be_fractional(self):
        from pydantic import ValidationError
        rate = {"kind": "specific", "amount": 202, "currency": "RUB", "unit": "pcs"}
        for count in (None, True, 0, -1, 7.5, "7.0000000000000001", "NaN", "8.9", 2**53):
            with self.subTest(count=count), self.assertRaises(ValidationError):
                self.quote(formula=rate, extra_quantity=count, quantity=8)
        self.assertEqual(self.quote(formula=rate, extra_quantity=8.0).extra_quantity, 8)
        self.assertEqual(self.quote(formula=rate, extra_quantity="8.00").extra_quantity, 8)
        kg = self.quote(formula={**rate, "unit": "kg"}, net_weight_kg=7.5)
        self.assertEqual(kg.net_weight_kg, 7.5)

    def test_documented_pure_alcohol_volume_is_a_distinct_operand(self):
        from pydantic import ValidationError
        form = {"kind": "specific", "amount": 2, "currency": "RUB", "unit": "l_pure"}
        for missing in ({}, {"quantity": 5}, {"net_weight_kg": 5}, {"extra_quantity": 0}):
            with self.subTest(fields=missing), self.assertRaises(ValidationError):
                self.quote(formula=form, **missing)
        self.assertEqual(self.quote(formula=form, extra_quantity=5).formula.label(), "2 RUB/л 100% спирта")
        self.assertEqual(self.quote(formula={**form, "unit": "l"}, extra_quantity=12).formula.label(), "2 RUB/л")

    def test_vehicle_fee_date_is_source_context_and_never_zero(self):
        from datetime import date
        from app.local_pilot_payments import LocalQuoteRequest, describe_vehicle_fee
        from app.schemas.payment_quote import PaymentQuoteResponse, PaymentQuoteLineItem
        for day, status in ((None, "DATE_UNKNOWN"), (date(2025,11,30), "BEFORE_AMENDMENT"), (date(2025,12,1), "ON_OR_AFTER_AMENDMENT")):
            with self.subTest(day=day):
                request = LocalQuoteRequest(hs_code="8703231910", customs_value=5000, operation_date=day)
                result = PaymentQuoteResponse(status="OK", hs_code=request.hs_code, customs_value_rub=5000,
                    invoice_currency="RUB", total_payable_rub=99, line_items=[
                    PaymentQuoteLineItem(code="duty", label="Пошлина", amount_rub=12.34, status="manual_override")])
                describe_vehicle_fee(request,result)
                self.assertIsNone(result.line_items[-1].amount_rub)
                self.assertEqual(result.sources[-1]["source_date_status"],status)
                self.assertEqual(result.total_partial_rub,12.34)
                self.assertIsNone(result.total_payable_rub)
                self.assertEqual(result.status,"REVIEW_REQUIRED")

    def test_declared_power_is_preserved_without_admitting_a_vehicle_fee(self):
        from app.local_pilot_payments import LocalQuoteRequest, describe_vehicle_fee
        from app.schemas.payment_quote import PaymentQuoteResponse
        for category, power, prompt in ((None, None, "относится ли ТС"), (True, None, "укажите мощность"),
                                         (True, 108.25, None), (False, None, None)):
            with self.subTest(category=category, power=power):
                req = LocalQuoteRequest(hs_code="8703231940", customs_value=5000, operation_date="2025-12-01",
                                 vehicle_category_m1=category, engine_power_kw=power)
                result = PaymentQuoteResponse(status="OK", hs_code=req.hs_code, customs_value_rub=5000,
                                              invoice_currency="RUB", total_payable_rub=10)
                describe_vehicle_fee(req, result)
                item = result.line_items[-1]
                if prompt:
                    self.assertIn(prompt, item.reason)
                else:
                    self.assertNotIn("укажите мощность", item.reason)
                facts = {row.key: row.value for row in result.assumptions}
                self.assertEqual(facts.get("declared_engine_power_kw"), "108,25 кВт" if power else None)
                self.assertEqual("declared_vehicle_m1" in facts, category is not None)
                self.assertIsNone(item.amount_rub)
                self.assertIsNone(result.total_payable_rub)

    def test_vehicle_inputs_are_optional_and_typed(self):
        from pydantic import ValidationError
        for fields in ({"vehicle_is_new":"no"}, {"engine_volume":False}, {"engine_volume":0}, {"operation_date":"2025-13-01"},
                       {"engine_power_kw":0}, {"engine_power_kw":True}, {"engine_power_kw":float("inf")},
                       {"vehicle_category_m1":"yes"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                self.quote(**fields)

    def test_declaration_charge_depends_on_date_scope_and_entire_value(self):
        from app.local_pilot_payments import LocalQuoteRequest, describe_declaration_fee
        from app.schemas.payment_quote import PaymentQuoteResponse, PaymentQuoteLineItem

        brackets = [(200000, 1231), (450000, 2462), (1200000, 4924), (2700000, 13541),
                    (4200000, 18465), (5500000, 21344), (10000000, 49240), (10000000.01, 73860)]
        ordinary = "ordinary_single_line_import"
        cases = [("6911100000", day, basis, 200000, None)
                 for day, basis in [(None, ordinary), ("2025-12-31", ordinary), ("2026-01-01", "unconfirmed")]]
        cases.extend((code, "2026-01-01", ordinary, 200000, None)
                     for code in ("8471300000", "8517620009", "9101910000", "9504500001"))
        for index, (value, fee) in enumerate(brackets):
            cases.append(("6911100000", "2026-01-01", ordinary, value, fee))
            if index < len(brackets) - 1:
                cases.append(("8508110000", "2026-01-01", ordinary, value + .01, brackets[index + 1][1]))
        for code, day, basis, value, expected in cases:
            with self.subTest(code=code, day=day, value=value, basis=basis):
                req = LocalQuoteRequest(hs_code=code, customs_value=value, operation_date=day, customs_fee_basis=basis)
                result = PaymentQuoteResponse(hs_code=code, status="OK", customs_value_rub=value, invoice_currency="RUB",
                    line_items=[PaymentQuoteLineItem(code="duty", label="Пошлина", amount_rub=8, status="applied"),
                                PaymentQuoteLineItem(code="customs_fee", label="Сбор", amount_rub=1231, status="applied")],
                    legal_basis={"customs_fee": "Шкала 2026"}, total_payable_rub=1239)
                describe_declaration_fee(req, result)
                item = result.line_items[1]
                self.assertEqual(item.amount_rub, expected)
                self.assertEqual(item.status, "manual_review_required" if expected is None else "manual_override")
                self.assertEqual(result.legal_basis["customs_fee"], item.reason)
                self.assertEqual(result.total_partial_rub, 8 + (expected or 0))
                self.assertIsNone(result.total_payable_rub)
                self.assertFalse(result.sources[-1]["verified_rate"])

    def test_annex_fee_requires_a_matching_code_and_one_declaration(self):
        from app.local_pilot_payments import LocalQuoteRequest, describe_declaration_fee
        from app.schemas.payment_quote import PaymentQuoteResponse, PaymentQuoteLineItem

        special = "annex1_single_line_import"
        cases = [
            ("8471300000", special, "2026-01-01", 5000, 1, 73860),
            ("8517620009", special, "2026-12-01", 10000001, 200, 73860),
            ("8508110000", special, "2026-12-01", 5000, 1, None),
            ("8471300000", "other_declaration", "2026-12-01", 5000, 2, None),
            ("8471300000", "ordinary_single_line_import", "2026-12-01", 5000, 1, None),
            ("8471300000", "unconfirmed", "2026-12-01", 5000, 1, None),
            ("8471300000", special, None, 5000, 1, None),
            ("8471300000", special, "2025-12-31", 5000, 1, None),
            ("8471300000", special, "2026-12-02", 5000, 1, None),
        ]
        for code, basis, day, value, quantity, expected in cases:
            with self.subTest(code=code, basis=basis, day=day):
                req = LocalQuoteRequest(hs_code=code, customs_value=value, quantity=quantity,
                                        operation_date=day, customs_fee_basis=basis)
                result = PaymentQuoteResponse(hs_code=code, status="OK", customs_value_rub=value,
                    invoice_currency="RUB", line_items=[PaymentQuoteLineItem(
                        code="customs_fee", label="Сбор", amount_rub=1231, status="applied")])
                describe_declaration_fee(req, result)
                self.assertEqual(result.line_items[0].amount_rub, expected)
                self.assertEqual(result.line_items[0].status, "manual_override" if expected else "manual_review_required")
                self.assertIsNone(result.total_payable_rub)
                self.assertEqual(result.total_partial_rub, expected or 0)
                self.assertFalse(result.sources[-1]["verified_rate"])

    def test_m1_power_basis_uses_documented_traction_and_stays_unpriced(self):
        from app.local_pilot_payments import LocalQuoteRequest, describe_vehicle_fee
        from app.schemas.payment_quote import PaymentQuoteResponse
        for code,kind,motors,ice,greater,residual,category,day,expected in [
            ("8703800003", "electric", [40,30], None, None, False, True, "2025-12-01", "70 кВт"),
            ("8703800005", "series_hybrid", [40.1,30.2], 99, None, False, True, "2026-12-01", "70,3 кВт"),
            ("8703401098", "other_hybrid", [30,20], 90, True, False, True, "2026-12-01", "140 кВт"),
            ("8703401098", "other_hybrid", [30,20], 40, True, False, True, "2026-12-01", None),
            ("8703401099", "other_hybrid", [30,20], 40, False, False, True, "2026-12-01", "90 кВт"),
            ("8703401099", "other_hybrid", [30,20], 50, False, False, True, "2026-12-01", "100 кВт"),
            ("8703401099", "other_hybrid", [30,20], 51, False, False, True, "2026-12-01", None),
            ("8703800004", "electric", [40,30], None, None, True, True, "2026-12-01", None),
            ("8703800008", "electric", [40,30], None, None, True, True, "2026-12-01", None),
            ("8703800003", "series_hybrid", [40,30], None, None, False, True, "2026-12-01", None),
            ("8703800003", "electric", None, None, None, False, True, "2026-12-01", None),
            ("8703800003", "electric", [40,30], None, None, False, None, None, None),
            ("8703800003", "electric", [40,30], None, None, False, False, "2026-12-01", None),
            ("8703800003", "electric", [40,30], None, None, False, True, "2026-12-02", None),
        ]:
            with self.subTest(code=code, kind=kind, day=day, expected=expected):
                req = LocalQuoteRequest(hs_code=code, customs_value=5000, operation_date=day,
                    vehicle_category_m1=category, vehicle_powertrain=kind, engine_power_kw=ice,
                    electric_motor_30min_kw=motors)
                result = PaymentQuoteResponse(hs_code=code, status="OK", customs_value_rub=5000, invoice_currency="RUB")
                describe_vehicle_fee(req, result, greater, excludes_m1=residual)
                facts = {row.key: row.value for row in result.assumptions}
                self.assertEqual(facts.get("recycling_power_basis_kw"), expected)
                if kind == "series_hybrid":
                    self.assertNotIn("declared_engine_power_kw", facts)
                self.assertIsNone(result.line_items[-1].amount_rub)
                self.assertIsNone(result.total_payable_rub)

    def test_invalid_traction_power_never_becomes_an_operand(self):
        from pydantic import ValidationError
        for kind, values in [("electric", []), ("electric", [True]), ("electric", [0]),
                             ("electric", [float("inf")]), ("combustion", [20]), ("unknown", [20])]:
            with self.subTest(kind=kind, values=values), self.assertRaises(ValidationError):
                self.quote(vehicle_powertrain=kind, electric_motor_30min_kw=values)

    def test_printed_lower_of_alternatives_keeps_arithmetic_out_of_payments(self):
        from app.local_pilot_payments import LocalQuoteRequest, compare_motorhome_alternatives
        from app.schemas.payment_quote import PaymentQuoteResponse

        ending = "объема двигателя, в зависимости от того, какая из исчисленных сумм таможенной пошлины ниже"
        rate = {"hs_code": "8703221091", "source_url": "https://eec.eaeunion.org/example.pdf", "page_number": 27,
                "pdf_sha256": "4c705ac9b62fd54b57ff40bb6aa88c17e2109a3bf3d00e706ded973e74071016", "legal_status": "UNVERIFIED",
                "original_duty_text": "15, либо 12,5, но не менее 3 0,6 евро за 1 см " + ending,
                "display": {"text": "15 %, либо 12,5 %, но не менее 0,6 евро за 1 см³ " + ending, "unit": "шт"}}
        for value,chosen,lower in [(400000,"first","60000.00"), (500000,"equal","75000.00"),
                                    (550000,"second","75000.00"), (800000,"second","100000.00")]:
            req = LocalQuoteRequest(hs_code=rate["hs_code"], customs_value=value, vehicle_is_new=True, quantity=1,
                engine_volume=1250, compare_motorhome_duty=True, manual_fx={"EUR":100}, fx_date="2026-12-01", operation_date="2026-12-01")
            result = PaymentQuoteResponse(hs_code=req.hs_code, status="REVIEW_REQUIRED", customs_value_rub=value, invoice_currency="RUB")
            compare_motorhome_alternatives(req, result, rate)
            detail = result.sources[-1]
            self.assertEqual((detail["chosen"],detail["lower_rub"],detail["volume_floor_rub"]),(chosen,lower,"75000.00"))
            self.assertEqual(result.line_items, [])
            self.assertIsNone(result.total_payable_rub)
            self.assertFalse(detail["verified_rate"])
        second_rate = {**rate, "hs_code":"8703231100", "page_number":28,
                       "original_duty_text":rate["original_duty_text"].replace("0,6","0,79"),
                       "display":{**rate["display"], "text":rate["display"]["text"].replace("0,6","0,79")}}
        other_req = LocalQuoteRequest(**{**req.model_dump(),"hs_code":"8703231100","engine_volume":2000,"customs_value":1200000})
        other_result = PaymentQuoteResponse(hs_code=other_req.hs_code, status="REVIEW_REQUIRED", customs_value_rub=1200000, invoice_currency="RUB")
        compare_motorhome_alternatives(other_req, other_result, second_rate)
        self.assertEqual(other_result.sources[0]["lower_rub"], "158000.00")
        self.assertEqual(other_result.sources[0]["volume_floor_rub"], "158000.00")
        self.assertTrue(other_result.sources[0]["url"].endswith("#page=28"))
        with self.assertRaises(HTTPException):
            compare_motorhome_alternatives(other_req, other_result, rate)
        for change in ({"pdf_sha256":"0"*64},{"original_duty_text":rate["original_duty_text"].replace("0,6","0,7")},
                       {"display":{**rate["display"],"note":"1)"}},{"display":{**rate["display"],"text":"15 %"}}):
            with self.subTest(change=change), self.assertRaises(HTTPException) as unavailable:
                compare_motorhome_alternatives(req, result, {**rate, **change})
            self.assertEqual(unavailable.exception.status_code, 503)

    def test_alternative_requires_matching_vehicle_operands_and_exchange_date(self):
        from pydantic import ValidationError
        from app.local_pilot_payments import LocalQuoteRequest
        inputs = dict(hs_code="8703221091", customs_value=100000, quantity=1, vehicle_is_new=True, engine_volume=1250,
                      compare_motorhome_duty=True, manual_fx={"EUR":100}, operation_date="2026-12-01", fx_date="2026-12-01")
        for change in ({"quantity":2},{"quantity":None},{"hs_code":"8703221099"},{"engine_volume":1000},
                       {"engine_volume":1501},{"manual_fx":{}},{"fx_date":"2026-11-30"},{"operation_date":None},
                       {"vehicle_is_new":False},{"vehicle_powertrain":"electric"},{"duty_rate":15},{"compare_motorhome_duty":1}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                LocalQuoteRequest(**{**inputs,**change})
    def test_documented_hybrid_motorhome_branches(self):
        from pydantic import ValidationError
        from app.local_pilot_payments import LocalQuoteRequest, compare_motorhome_alternatives
        from app.schemas.payment_quote import PaymentQuoteResponse

        suffix = " объема двигателя, в зависимости от того, какая из исчисленных сумм таможенной пошлины ниже"
        for code, charging, lo, hi, page, amount in [
            ("8703403091", False, 1000, 1500, 36, "0,6"), ("8703405101", False, 1500, 3000, 38, "0,79"),
            ("8703603091", True, 1000, 1500, 54, "0,6"), ("8703605101", True, 1500, 3000, 56, "0,79"),
        ]:
            inputs = dict(hs_code=code, customs_value=600000, vehicle_is_new=True, quantity=1, engine_volume=hi,
                          motorhome_configuration_confirmed=True, vehicle_powertrain="other_hybrid", external_charging=charging,
                          engine_power_kw=61, electric_motor_30min_kw=[30,30], compare_motorhome_duty=True,
                          manual_fx={"EUR":100}, fx_date="2026-12-01", operation_date="2026-12-01")
            raw_unit = f"{amount} евро за 1 см³" if page == 38 else f"3 {amount} евро за 1 см"
            rate = dict(hs_code=code, pdf_sha256="4c705ac9b62fd54b57ff40bb6aa88c17e2109a3bf3d00e706ded973e74071016",
                        page_number=page, legal_status="UNVERIFIED", source_url="https://eec.eaeunion.org/example.pdf",
                        original_duty_text="15, либо 12,5, но не менее " + raw_unit + suffix,
                        display={"text":f"15 %, либо 12,5 %, но не менее {amount} евро за 1 см³" + suffix,"unit":"шт"})
            for volume in (lo+1,hi):
                with self.subTest(code=code,volume=volume):
                    req = LocalQuoteRequest(**{**inputs,"engine_volume":volume})
                    result = PaymentQuoteResponse(hs_code=code, status="REVIEW_REQUIRED", customs_value_rub=600000, invoice_currency="RUB")
                    compare_motorhome_alternatives(req,result,rate)
                    self.assertIsNone(result.total_payable_rub)
                    self.assertEqual(result.line_items,[])
                    self.assertTrue(result.sources[-1]["url"].endswith(f"#page={page}"))
            for change in ({"engine_volume":lo},{"engine_volume":hi+1},{"engine_power_kw":60},{"engine_power_kw":59},
                           {"external_charging":None},{"external_charging":not charging},{"motorhome_configuration_confirmed":None},
                           {"vehicle_powertrain":"series_hybrid"},{"electric_motor_30min_kw":None}):
                with self.subTest(code=code,change=change), self.assertRaises(ValidationError):
                    LocalQuoteRequest(**{**inputs,**change})
    def test_beet_sugar_weight_and_seasons(self):
        from app.local_pilot_payments import LocalQuoteRequest, describe_beet_sugar
        from app.schemas.payment_quote import PaymentQuoteResponse
        from pydantic import ValidationError
        facts = dict(net_kg=1250.25, polarization=98.5, product_confirmed=True)
        day = "2026-06-30"
        data = dict(hs_code="1701121001", customs_value=90000, manual_fx={"USD":92}, operation_date=day,fx_date=day,sugar_preview=facts)
        label = "250 долларов США за 1000 кг"
        raw = {"pdf_sha256":"dfd21c0be4bad3d6306a8298a20ad4ff6df4f4a207bbae82236a89772136ea36",
               "source_url":"https://eec.eaeunion.org/comission/department/catr/ett/ru.2022/ru.17_2022_08.03.2026.pdf",
               "page_number":2,"legal_status":"UNVERIFIED","original_duty_text":label.replace(" США","\nСША"),
               "display":{"text":label,"unit":"–","note":"","limitation":None}}
        for code,date in [("1701121001","2026-01-01"),("1701121001",day),("1701121009","2026-07-01"),("1701121009","2026-12-31")]:
            req = LocalQuoteRequest(**{**data,"hs_code":code,"operation_date":date,"fx_date":date})
            result = PaymentQuoteResponse(hs_code=code,status="REVIEW_REQUIRED",customs_value_rub=90000,invoice_currency="RUB")
            describe_beet_sugar(req,result,{**raw,"hs_code":code})
            detail = result.sources[-1]
            self.assertEqual((detail["amount_usd"],detail["amount_rub"]),("312.56","28755.75"))
            self.assertEqual(result.line_items,[])
            self.assertIsNone(result.total_payable_rub)
            for delta in ({"pdf_sha256":"0"*64},{"page_number":3},{"hs_code":"1701129001"},{"original_duty_text":"250 долларов США за 1 кг"}):
                with self.subTest(code=code,delta=delta), self.assertRaises(HTTPException) as held:
                    describe_beet_sugar(req,result,{**raw,"hs_code":code,**delta})
                self.assertEqual(held.exception.status_code,503)
        for change in ({"hs_code":"1701121009"},{"hs_code":"1701129001"},{"fx_date":"2026-06-29"},{"operation_date":None},{"manual_fx":{}},
                       {"net_weight_kg":1250},{"extra_quantity":1},{"duty_rate":0},{"compare_motorhome_duty":True}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                LocalQuoteRequest(**{**data,**change})
        for change in ({"net_kg":0},{"net_kg":True},{"net_kg":float("inf")},{"polarization":99.5},{"polarization":0},{"product_confirmed":False},{"net_t":1.25}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                LocalQuoteRequest(**{**data,"sugar_preview":{**facts,**change}})
