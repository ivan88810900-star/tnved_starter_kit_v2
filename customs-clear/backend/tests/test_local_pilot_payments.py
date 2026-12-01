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
