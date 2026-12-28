import io
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.api.auth import router as auth_router
from app.api.local_pilot_invoice import pilot_invoice_router
from tests.support_auth import login_admin, login_declarant, login_viewer


def row(code, kind, path):
    return {"code": code, "kind": kind, "path": ["Учебная группа", *path], "label": path[-1]}


class SmallCatalog:
    rows = [
        row(None, "codeless", ["Мебель", "Стулья:"]),
        row("9401000000", "coded", ["Мебель", "Стулья:"]),
        row("9401000001", "coded", ["Мебель", "Стулья:", "деревянные"]),
        row("9401000002", "coded", ["Мебель", "Стулья:", "металлические"]),
        row("9401999999", "reserved_marker", ["Мебель", "Стулья:", "зарезервировано"]),
        row("9999999999", "coded", ["Мебель", "Шкафы"]),
    ]

    def search_page(self, term, limit):
        hits = [r for r in self.rows if term in " ".join(r["path"]).casefold()]
        return {"results": hits, "total": len(hits), "limit": limit, "has_more": False}

    def lookup(self, code):
        return next((row for row in self.rows if row["code"] == code), None)

    def has_children(self, code):
        return code == "9401000000"


@contextmanager
def catalog_reader(path, check):
    check()
    yield SmallCatalog()
    check()


class LocalInvoiceTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda: None, Path(scratch)))
        self.enterContext(patch("app.api.local_pilot_invoice.pilot_catalog_reader", catalog_reader))
        self.client = self.enterContext(TestClient(app))
        self.base = "/api/local-invoice/drafts"

    def _load_index_line(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import _positive_label
        branch = ["Шины и покрышки пневматические резиновые новые:",
                  "для автобусов или моторных транспортных средств для перевозки грузов:"]
        rows = [row("4011201000", "coded", branch + ["с индексом нагрузки не более 121"]),
                row("4011209000", "coded", branch + ["с индексом нагрузки более 121"])]
        index = CatalogCandidateIndex([(r["code"], r["label"], r["path"]) for r in rows], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", rows))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        login_declarant(self.client)
        draft = self.client.post(self.base, json={"description": "Шина новая для автобуса 205/75 R17.5"}).json()
        return self.base + "/" + draft["draft_id"] + "/lines/1"

    def test_load_range_is_an_alternative_to_a_documented_number(self):
        line = self._load_index_line()
        first = self.client.post(line + "/candidates", json={}).json()
        self.assertIn("индекс нагрузки", first["product_question"])
        self.assertIn("диапазон", first["question"]["text"])
        self.assertNotIn("explanation", first["question"])
        self.assertEqual(len(first["question"]["options"]), 2)
        for option in first["question"]["options"]:
            choice = {"answers": [option["value"]]}
            second = self.client.post(line + "/candidates", json=choice).json()
            self.assertIsNone(second["product_question"])
            leaf, = second["candidates"]
            self.assertEqual(leaf["label"], option["label"])
            self.assertFalse(leaf["selectable"])
            premature = self.client.put(line + "/choice", json={**choice, "code": leaf["code"]})
            self.assertEqual(premature.status_code, 422)
            choice["answers"].append(second["question"]["options"][0]["value"])
            last = self.client.post(line + "/candidates", json=choice).json()
            self.assertTrue(last["candidates"][0]["selectable"])
            self.assertIsNone(last["selected_code"])

    def test_saved_quote_is_bound_to_the_clarification_even_when_code_is_unchanged(self):
        line = self._load_index_line()
        code = "4011201000"

        def choice(value):
            detail = {"clarification": f"индекс нагрузки {value}"}
            found = self.client.post(line + "/candidates", json=detail).json()
            self.assertEqual([c["code"] for c in found["candidates"]], [code])
            return {**detail, "code": code, "answers": [found["question"]["options"][0]["value"]]}

        original = choice(121)
        self.client.put(line + "/choice", json=original).raise_for_status()
        body = {"inputs": {"hs_code": code, "customs_value": 30000, "duty_rate": 10}, "measure_source": "unused"}
        binding = self.client.post(line + "/quote-binding", json=body).json()
        replay = {**body, "proof": binding["proof"]}
        updated = choice(120)
        stale = {**updated, "answers": original["answers"]}
        self.assertEqual(self.client.put(line + "/choice", json=stale).status_code, 422)
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).json(), binding)
        saved = self.client.put(line + "/choice", json=updated).json()["lines"][0]
        self.assertEqual((saved["selected_code"], saved["clarification"]), (code, updated["clarification"]))
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).status_code, 409)
        fresh = self.client.post(line + "/quote-binding", json=body).json()
        self.assertNotEqual(fresh["line_ref"], binding["line_ref"])
        self.assertNotEqual(fresh["proof"], binding["proof"])
        self.client.put(line + "/choice", json=original).raise_for_status()
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).json(), binding)

    def test_tyre_clarification_and_source_confirmation_before_save(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import _positive_label
        heading = "Шины и покрышки пневматические резиновые:"
        branch = "шины и покрышки восстановленные:"
        code = "4012120000"
        leaf = "для автобусов или моторных транспортных средств для перевозки грузов"
        action = row(code, "coded", [heading, branch, leaf])
        index = CatalogCandidateIndex([(code, leaf, action["path"])], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", [action]))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        login_declarant(self.client)
        draft = self.client.post(self.base, json={"description": "Покрышка автомобильная"}).json()
        address = self.base + "/" + draft["draft_id"]
        line = address + "/lines/1"
        initial = self.client.post(line + "/candidates", json={}).json()
        self.assertIn("состоянии", initial["product_question"])
        facts = {"clarification": "после восстановления, для автобуса"}
        choices = self.client.post(line + "/candidates", json=facts).json()
        self.assertFalse(choices["candidates"][0]["selectable"])
        self.assertEqual(self.client.put(line + "/choice", json={**facts, "code": code}).status_code, 422)
        confirm = choices["question"]["options"][0]["value"]
        saved = self.client.put(line + "/choice", json={**facts, "answers": [confirm], "code": code})
        self.assertEqual(saved.status_code, 200)
        final = self.client.get(address).json()["lines"][0]
        self.assertEqual((final["description"], final["clarification"], final["selected_code"]),
                         ("Покрышка автомобильная", facts["clarification"], code))

    def test_handoff_requires_current_explicit_choice_and_owner(self):
        login_declarant(self.client)
        book = Workbook()
        sheet = book.active
        sheet.append(["Описание", "Количество", "Единица", "Цена за единицу", "Сумма строки", "Валюта"])
        sheet.append(["Стулья", 2, "шт", "1,25", 2.5, "eur"])
        sheet.append(["Стулья", None, None, "=1+1", None, None])
        sheet.append(["Стулья", 0, "шт", 0, None, "USD"])
        stream = io.BytesIO()
        book.save(stream)
        draft = self.client.post(self.base + "/upload", files={"file": ("source.xlsx", stream.getvalue())}).json()
        routes = self.base + "/" + draft["draft_id"]
        self.assertEqual(draft["lines"][1]["quantity"], None)
        self.assertIsNone(draft["lines"][2]["quantity"])
        line = routes + "/lines/1"
        params = {"code": "9401000001"}
        self.assertEqual(self.client.get(line + "/handoff", params=params).status_code, 409)
        self.client.put(line + "/choice", json=params).raise_for_status()
        details = self.client.get(line + "/handoff", params=params)
        self.assertRegex(details.json()["line_ref"], r"^[0-9a-f]{64}$")
        self.assertEqual(details.json(), {**params, "line_ref": details.json()["line_ref"], "quantity": 2, "unit": "шт", "unit_price": "1.25", "line_total": "2.5", "currency": "EUR"})
        self.assertIn("no-store", details.headers["Cache-Control"])
        self.assertEqual(self.client.get(line + "/handoff", params={"code": "9401000002"}).status_code, 409)
        for number, amount in [(2, None), (3, "0")]:
            other = routes + f"/lines/{number}"
            self.client.put(other + "/choice", json=params).raise_for_status()
            seen = self.client.get(other + "/handoff", params=params).json()
            self.assertEqual(seen["unit_price"], amount)
            self.assertIsNone(seen["line_total"])
        self.assertEqual(self.client.get(routes).json()["lines"][0]["unit_price"], "1.25")
        self.client.put(line + "/choice", json={"code":"9401000002"}).raise_for_status()
        self.assertEqual(self.client.get(line + "/handoff", params=params).status_code, 409)
        login_admin(self.client)
        self.assertEqual(self.client.get(line + "/handoff", params=params).status_code, 404)
        login_viewer(self.client)
        self.assertEqual(self.client.get(line + "/handoff", params=params).status_code, 403)

    def test_alcohol_measure_binding_requires_explicit_pure_alcohol_unit_on_the_same_invoice_line(self):
        login_declarant(self.client)
        code = "2208308800"
        self.enterContext(patch.object(SmallCatalog, "rows", [row(code, "coded", ["Виски"])]))
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        for amount, unit in [(1.25,"л 100% спирта"), (1.25,"л"), (1.25,"бутылки"), (2,"л 100% спирта")]:
            book.active.append(["Виски", amount, unit])
        source = io.BytesIO()
        book.save(source)
        draft = self.client.post(self.base + "/upload", files={"file":("spirits.xlsx",source.getvalue())}).json()
        inputs = {"hs_code":code, "customs_value":500, "extra_quantity":1.25,
                  "formula":{"kind":"specific", "amount":3, "currency":"RUB", "unit":"l_pure"}}
        for line in draft["lines"]:
            path = self.base + "/" + draft["draft_id"] + "/lines/" + str(line["line"])
            self.client.put(path + "/choice",json={"code":code}).raise_for_status()
            result = self.client.post(path + "/quote-binding",json={"inputs":inputs,"measure_source":"invoice"})
            self.assertEqual(result.status_code, 200 if line["line"]==1 else 422, line["line"])
        # Keeping the same number does not turn pure-alcohol litres into beverage litres.
        ordinary = {**inputs,"formula":{**inputs["formula"],"unit":"l"}}
        self.assertEqual(self.client.post(self.base+"/"+draft["draft_id"]+"/lines/1/quote-binding",
                                        json={"inputs":ordinary,"measure_source":"invoice"}).status_code,422)

    def test_invoice_sets_cannot_supply_pieces_even_when_numbers_match(self):
        login_declarant(self.client)
        code = "4012110000"
        self.enterContext(patch.object(SmallCatalog, "rows", [row(code, "coded", ["Шины"])]))
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        book.active.append(["Шины", 2, "комплект"])
        book.active.append(["Шины", 8, "шт"])
        stream = io.BytesIO()
        book.save(stream)
        draft = self.client.post(self.base + "/upload", files={"file": ("sets.xlsx", stream.getvalue())}).json()
        lines = self.base + "/" + draft["draft_id"] + "/lines/"
        for line in ("1", "2"):
            self.client.put(lines + line + "/choice", json={"code": code}).raise_for_status()
        inputs = {"hs_code": code, "customs_value": 4000, "extra_quantity": 8,
                  "formula": {"kind": "combined_max", "amount": 202, "currency": "RUB", "unit": "pcs", "percent": 15}}
        sets = lines + "1/quote-binding"
        pieces = lines + "2/quote-binding"
        for count in (2, 8):
            body = {"inputs": {**inputs, "extra_quantity": count}, "measure_source": "invoice"}
            self.assertEqual(self.client.post(sets, json=body).status_code, 422)
        manual = {"inputs": inputs, "measure_source": "manual"}
        proof = self.client.post(sets, json=manual).json()["proof"]
        signed = {**manual, "proof": proof}
        self.assertEqual(self.client.post(sets, json=signed).status_code, 200)
        modified = {**signed, "inputs": {**inputs, "extra_quantity": 2}}
        self.assertEqual(self.client.post(sets, json=modified).status_code, 409)
        self.assertEqual(self.client.post(pieces, json=signed).status_code, 409)
        self.assertEqual(self.client.post(pieces, json={"inputs": inputs, "measure_source": "invoice"}).status_code, 200)

    def test_binding_requires_the_actual_formula_operand_before_issuing_a_proof(self):
        login_declarant(self.client)
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        for unit in ("м²", "шт", "кг"):
            book.active.append(["Стулья", 3, unit])
        stream = io.BytesIO()
        book.save(stream)
        book.close()
        draft = self.client.post(self.base + "/upload", files={"file": ("test.xlsx", stream.getvalue())}).json()
        code = "9401000001"
        formula = {"kind": "combined_add", "percent": 10, "amount": 0.17, "currency": "EUR", "unit": "kg"}
        inputs = {"hs_code": code, "customs_value": 30000, "quantity": 3, "formula": formula,
                  "fx_date": "2026-12-14", "manual_fx": {"EUR": 100}}
        for n in range(1, 4):
            line = f"{self.base}/{draft['draft_id']}/lines/{n}"
            self.client.put(line + "/choice", json={"code": code}).raise_for_status()

            def bind(values, source="manual", **extra):
                return self.client.post(line + "/quote-binding",
                                        json={"inputs": values, "measure_source": source, **extra})

            for invalid in ({}, {"extra_quantity": 3}, {"net_weight_kg": 0}, {"net_weight_kg": -1},
                            {"net_weight_kg": "NaN"}, {"net_weight_kg": "Infinity"}, {"net_weight_kg": True}):
                with self.subTest(n=n, invalid=invalid):
                    response = bind({**inputs, **invalid})
                    self.assertEqual(response.status_code, 422)
                    self.assertNotIn("proof", response.json())
            # Equal numbers do not turn area or a piece count into a net weight.
            self.assertEqual(bind({**inputs, "net_weight_kg": 3}, "invoice").status_code, 200 if n == 3 else 422)
            manual = {**inputs, "net_weight_kg": 4.75}
            proof = bind(manual).json()["proof"]
            self.assertEqual(bind(manual, proof=proof).status_code, 200)
            self.assertEqual(bind({**manual, "net_weight_kg": 3}, proof=proof).status_code, 409)
            self.assertEqual(bind({**manual, "formula": {**formula, "unit": "m2"}}).status_code, 422)
            self.assertEqual(bind({**inputs, "formula": {**formula, "unit": "m2"},
                                   "extra_quantity": 3}, "invoice").status_code, 200 if n == 1 else 422)

    def test_sugar_quote_binding_matches_its_own_confirmed_net_kilograms(self):
        login_declarant(self.client)
        code = "1701121009"
        self.enterContext(patch.object(SmallCatalog, "rows", [row(code, "coded", ["Сахар свекловичный"])]))
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        for amount, unit in [(7.5, "кг"), (7.5, "шт"), (8, "кг")]:
            book.active.append(["Сахар свекловичный", amount, unit])
        data = io.BytesIO()
        book.save(data)
        draft = self.client.post(self.base + "/upload", files={"file": ("sugar.xlsx", data.getvalue())}).json()
        lines = self.base + "/" + draft["draft_id"] + "/lines/"
        inputs = {"hs_code": code, "customs_value": 500, "operation_date":"2026-12-07", "fx_date":"2026-12-07",
                  "manual_fx":{"USD":80}, "sugar_preview":{"net_kg":7.5, "polarization":98, "product_confirmed":True}}
        body = {"inputs":inputs, "measure_source":"invoice"}
        for n in range(1,4):
            path = lines + str(n)
            self.assertEqual(self.client.post(path+"/quote-binding",json=body).status_code,409)
            self.client.put(path+"/choice",json={"code":code}).raise_for_status()
            self.assertEqual(self.client.post(path+"/quote-binding",json=body).status_code,200 if n==1 else 422)
            manual = self.client.post(path+"/quote-binding",json={**body,"measure_source":"manual"})
            manual.raise_for_status()
            self.assertEqual(self.client.post(path+"/quote-binding",json={**body,"measure_source":"unused"}).status_code,422)
        changed = {**inputs, "sugar_preview":{**inputs["sugar_preview"], "net_kg":7.499}}
        self.assertEqual(self.client.post(lines+"1/quote-binding",json={**body,"inputs":changed}).status_code,422)

    def test_quote_binding_checks_selected_row_draft_user_and_actual_measure(self):
        login_declarant(self.client)
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        for _ in range(2):
            book.active.append(["Стулья", 5, "шт"])
        stream = io.BytesIO()
        book.save(stream)
        codes = {"code": "9401000001"}
        paths = []
        for _ in range(2):
            draft = self.client.post(self.base + "/upload", files={"file": ("out.xlsx", stream.getvalue())}).json()
            for number in [1, 2]:
                path = self.base + "/" + draft["draft_id"] + "/lines/" + str(number)
                self.client.put(path + "/choice", json=codes).raise_for_status()
                paths.append(path)
        inputs = {"hs_code": codes["code"], "customs_value": 500, "extra_quantity": 5,
                  "formula": {"kind": "specific", "amount": 2, "currency": "RUB", "unit": "pcs"}}
        body = {"inputs": inputs, "measure_source": "invoice"}
        binding = self.client.post(paths[0] + "/quote-binding", json=body).json()
        body["proof"] = binding["proof"]
        self.assertEqual(self.client.post(paths[0] + "/quote-binding", json=body).json(), binding)
        for other in paths[1:]:
            self.assertEqual(self.client.post(other + "/quote-binding", json=body).status_code, 409)
        for key, value, status in [("customs_value", 600, 409), ("extra_quantity", 6, 422)]:
            self.assertEqual(self.client.post(paths[0] + "/quote-binding", json={**body, "inputs": {**inputs, key: value}}).status_code, status)
        self.assertEqual(self.client.post(paths[0] + "/quote-binding", json={**body, "measure_source": "manual"}).status_code, 409)
        login_admin(self.client)
        self.assertEqual(self.client.post(paths[0] + "/quote-binding", json=body).status_code, 404)

    def test_export_preserves_documented_amounts_by_line_and_does_not_invent_a_total(self):
        login_declarant(self.client)
        book = Workbook()
        book.active.append(["Description", "Quantity", "Unit", "Unit price", "Amount", "Currency"])
        source_rows = [
            ["Стулья", 8, "шт", "1.2500", "9.901", "EUR"],
            ["Столы", 6, "шт", 0, None, "USD"],
        ]
        for row in source_rows:
            book.active.append(row)
        buffer = io.BytesIO()
        book.save(buffer)
        draft = self.client.post(self.base + "/upload", files={"file":("amounts.xlsx",buffer.getvalue())}).json()
        exported = self.client.get(self.base + "/" + draft["draft_id"] + "/export.xlsx")
        exported.raise_for_status()
        sheet = load_workbook(io.BytesIO(exported.content), read_only=True)
        self.addCleanup(sheet.close)
        header, first, second = sheet.active.values
        self.assertEqual(header[-3:], ("Цена за единицу", "Сумма строки", "Валюта"))
        self.assertEqual(first[-3:], ("1.2500", "9.901", "EUR"))
        self.assertEqual(second[-3:], ("0", None, "USD"))
        self.assertEqual([first[0], second[0]], [r[0] for r in source_rows])

    def test_mixed_serving_articles_keep_choice_and_quote_scoped_to_the_xlsx_line(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import _positive_label

        code = "8215201000"
        leaf = row(code, "coded", ["Ложки, вилки, половники, ножи для рыбы, масла:",
                                   "наборы кухонных или столовых приборов прочие:",
                                   "из коррозионностойкой стали"])
        index = CatalogCandidateIndex([(code, leaf["label"], leaf["path"])], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", [leaf]))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        login_declarant(self.client)
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        articles = ("половник", "нож для масла", "нож для рыбы")
        for article in articles:
            book.active.append(["Набор столовых приборов: 1 столовый нож и 1 " + article, 12, "комплект"])
        book.active.append(["Набор столовых приборов: 2 столовых ножа и 1 нож для рыбы", 12, "комплект"])
        data = io.BytesIO()
        book.save(data)
        book.close()
        draft = self.client.post(self.base + "/upload", files={"file": ("sets.xlsx", data.getvalue())}).json()
        url = self.base + "/" + draft["draft_id"]
        detail = {"clarification": "из нержавеющей стали, без покрытия"}
        binding = {"inputs": {"hs_code": code, "customs_value": 10000}, "measure_source": "unused"}
        first_answer = first_proof = None
        for n in range(1, 5):
            line = url + f"/lines/{n}"
            preview = self.client.post(line + "/candidates", json=detail).json()
            choice = {**detail, "code": code}
            self.assertEqual(self.client.put(line + "/choice", json=choice).status_code, 422)
            if n > 1:
                # Even an identical tariff path and number of packages do not transfer confirmation.
                wrong = {**choice, "answers": [first_answer]}
                self.assertEqual(self.client.put(line + "/choice", json=wrong).status_code, 422)
            if n == 4:
                self.assertFalse(preview["candidates"])
                self.assertRegex(preview["product_question"].lower(), r"примечани[яю] 3")
                self.assertIn("8215", preview["product_question"])
                self.assertIn("8211", preview["product_question"])
                self.assertEqual(self.client.post(line + "/quote-binding", json=binding).status_code, 409)
                continue
            self.assertEqual([r["code"] for r in preview["candidates"]], [code])
            self.assertFalse(preview["candidates"][0]["selectable"])
            answer = preview["question"]["options"][0]["value"]
            selected = self.client.put(line + "/choice", json={**choice, "answers": [answer]})
            selected.raise_for_status()
            quote = self.client.post(line + "/quote-binding", json=binding)
            quote.raise_for_status()
            if n == 1:
                first_answer, first_proof = answer, quote.json()["proof"]
            else:
                copied = {**binding, "proof": first_proof}
                self.assertEqual(self.client.post(line + "/quote-binding", json=copied).status_code, 409)
        saved = self.client.get(url).json()["lines"]
        expected = [code, code, code, None]
        self.assertEqual([r["selected_code"] for r in saved], expected)
        result = load_workbook(io.BytesIO(self.client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(result.close)
        _, *rows = result.active.values
        self.assertEqual([r[3] for r in rows], expected)
        self.assertEqual([r[:3] for r in rows], [(r["description"], 12, "комплект") for r in draft["lines"]])

    def test_sugar_tong_pairs_require_count_and_reconfirmation_even_for_the_same_code(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import _positive_label

        code = "8215209000"
        leaf = row(code, "coded", ["Ложки, вилки, половники, щипцы для сахара:",
                                   "наборы кухонных или столовых приборов прочие:", "прочие"])
        index = CatalogCandidateIndex([(code, leaf["label"], leaf["path"])], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", [leaf]))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        login_declarant(self.client)
        title = "Набор столовых приборов: 2 столовых ножа и щипцы для сахара"
        draft = self.client.post(self.base, json={"description": title}).json()
        url = self.base + "/" + draft["draft_id"]
        line = url + "/lines/1"
        finish = "все приборы из алюминия, без покрытия"

        def check(detail):
            result = self.client.post(line + "/candidates", json={"clarification": detail})
            result.raise_for_status()
            return result.json()

        for detail in (finish, "2 столовых ножа и 1 пара щипцов для сахара, " + finish):
            pending = check(detail)
            self.assertFalse(pending["candidates"])
            self.assertRegex(pending["product_question"].lower(),
                             "количеств|число" if detail == finish else "примечания 3")
            forced = {"code": code, "clarification": detail}
            self.assertEqual(self.client.put(line + "/choice", json=forced).status_code, 422)
            self.assertEqual(self.client.get(line + "/handoff", params={"code": code}).status_code, 409)

        def choice(n):
            detail = f"2 столовых ножа и {n} пары щипцов для сахара, " + finish
            result = check(detail)
            self.assertEqual([(c["code"], c["selectable"]) for c in result["candidates"]], [(code, False)])
            return {"code": code, "clarification": detail, "answers": [result["question"]["options"][0]["value"]]}

        first = choice(2)
        self.client.put(line + "/choice", json=first).raise_for_status()
        quote = {"inputs": {"hs_code": code, "customs_value": 10000}, "measure_source": "unused"}
        proof = self.client.post(line + "/quote-binding", json=quote).json()["proof"]
        replay = {**quote, "proof": proof}
        second = choice(3)
        # The tariff path and rate are unchanged, but the evidence for this line changed.
        stale = {**second, "answers": first["answers"]}
        self.assertEqual(self.client.put(line + "/choice", json=stale).status_code, 422)
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).status_code, 200)
        self.client.put(line + "/choice", json=second).raise_for_status()
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).status_code, 409)
        self.assertNotEqual(self.client.post(line + "/quote-binding", json=quote).json()["proof"], proof)
        current = self.client.get(url).json()["lines"][0]
        self.assertEqual((current["selected_code"], current["clarification"]), (code, second["clarification"]))
        exported = load_workbook(io.BytesIO(self.client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(exported.close)
        _, record = exported.active.values
        self.assertEqual(record[3:6], (code, second["clarification"], "Выбран"))

    def test_aluminium_set_change_requires_new_path_and_retires_first_quote(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import _positive_label

        plain, partial = "8215209000", "8215108000"
        heading = "Ложки, вилки, половники, ножи для рыбы, масла:"
        plated = ("наборы кухонных или столовых приборов, содержащие, по крайней мере, "
                  "одно изделие, покрытое драгоценным металлом гальваническим способом:")
        leaves = [
            row(plain, "coded", [heading, "наборы кухонных или столовых приборов прочие:", "прочие"]),
            row(partial, "coded", [heading, plated, "прочие:", "прочие"]),
        ]
        index = CatalogCandidateIndex([(r["code"], r["label"], r["path"]) for r in leaves], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", leaves))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        login_declarant(self.client)
        title = "Набор столовых приборов: 1 нож для масла и 1 нож для рыбы"
        draft = self.client.post(self.base, json={"description": title}).json()
        url = self.base + "/" + draft["draft_id"]
        line = url + "/lines/1"

        def candidate(coating, code):
            detail = {"clarification": "все приборы из алюминия, " + coating}
            result = self.client.post(line + "/candidates", json=detail).json()
            self.assertEqual([r["code"] for r in result["candidates"]], [code])
            self.assertFalse(result["candidates"][0]["selectable"])
            option = result["question"]["options"][0]
            self.assertEqual(option["label"], " › ".join(SmallCatalog().lookup(code)["path"][1:]))
            return {**detail, "code": code, "answers": [option["value"]]}

        first = candidate("без покрытия", plain)
        self.client.put(line + "/choice", json=first).raise_for_status()
        quote = {"inputs": {"hs_code": plain, "customs_value": 10000, "duty_rate": 7.5}, "measure_source": "unused"}
        proof = self.client.post(line + "/quote-binding", json=quote).json()["proof"]
        replay = {**quote, "proof": proof}
        changed = candidate("только часть", partial)
        # Both leaves say «прочие» and have the same rate. Neither detail is a path confirmation.
        for invalid in (dict(changed, answers=first["answers"]), dict(changed, code=plain),
                        dict(first, clarification="из металла, без покрытия")):
            self.assertEqual(self.client.put(line + "/choice", json=invalid).status_code, 422)
        self.assertEqual(self.client.get(url).json()["lines"][0]["selected_code"], plain)
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).status_code, 200)
        self.client.put(line + "/choice", json=changed).raise_for_status()
        self.assertEqual(self.client.post(line + "/quote-binding", json=replay).status_code, 409)
        self.assertEqual(self.client.get(line + "/handoff", params={"code": plain}).status_code, 409)
        self.assertEqual(self.client.get(line + "/handoff", params={"code": partial}).status_code, 200)
        new_quote = {**quote, "inputs": {**quote["inputs"], "hs_code": partial}}
        copied = {**new_quote, "proof": proof}
        self.assertEqual(self.client.post(line + "/quote-binding", json=copied).status_code, 409)
        self.assertNotEqual(self.client.post(line + "/quote-binding", json=new_quote).json()["proof"], proof)
        saved = self.client.get(url).json()["lines"][0]
        self.assertEqual((saved["selected_code"], saved["clarification"]), (partial, changed["clarification"]))
        result = load_workbook(io.BytesIO(self.client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(result.close)
        _, exported = result.active.values
        self.assertEqual(exported[3:6], (partial, changed["clarification"], "Выбран"))

    def test_use_cannot_replace_the_invoice_subject_on_any_route(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import PilotDrafts, _positive_label

        use = "для сборки автомобилей-самосвалов"
        title = "Гидроцилиндры телескопические"
        rows = [
            row("8412212001", "coded", ["Цилиндры", title + " " + use + " грузоподъемностью 18 – 20 т"]),
            row("8412904001", "coded", ["Части", "части гидроцилиндров, предназначенных " + use]),
            row("9603500001", "coded", ["Щетки и резиновые швабры", "Щетки:", "для сборки машин"]),
            row("8604000000", "coded", ["Транспортные средства для ремонта путей"]),
            row("8306290000", "coded", ["Статуэтки", "из меди"]),
            row("9403100001", "coded", ["Шкафы", "для школ"]),
            row("9403100002", "coded", ["Шкафы", "для школ с креплениями"]),
        ]
        index = CatalogCandidateIndex([(r["code"], r["label"], r["path"]) for r in rows], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", rows))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drafts = PilotDrafts(scratch)
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda: None, scratch, drafts=drafts))
        client = self.enterContext(TestClient(app))
        login_declarant(client)
        examples = [
            ("Салфетка из микрофибры", use, 0),
            ("Этикетка гидроцилиндра", "при сборке автомобилей-самосвалов", 0),
            ("Резиновая накладка", "для сборки машин", 2),
            ("Пластмассовая вставка", "для ремонта путей", 3),
            ("Ярлык самоклеящийся", "из меди", 4),
            (use, "", 0),
            ("Сборка автомобилей-самосвалов", "", 0),
            ("Ремонт путей", "", 3),
            ("Сборка машин", "", 2),
        ]
        all_rows = examples + [(title, use, 0), ("Шкафы", "для школ", 5)]
        draft = drafts.create("declarant", [
            {"line": n, "description": name, "unit": "шт", "quantity": n}
            for n, (name, _, _) in enumerate(all_rows, 1)
        ])["draft_id"]
        url = self.base + "/" + draft
        for n, (_, detail, k) in enumerate(all_rows[:-1], 1):
            code = rows[k]["code"]
            source = {"path": rows[k]["path"], "page": 1, "url": "https://eec.eaeunion.org/example.pdf"}
            drafts.choose("declarant", draft, n, code, detail, source=source if n % 2 else None)
        original = drafts.read("declarant", draft)
        active = client.get(url).json()["lines"]
        batch = client.post(url + "/candidates").json()["lines"]
        book = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(book.close)
        header, *exported = book.active.values
        for n, (name, detail, k) in enumerate(examples, 1):
            with self.subTest(name=name):
                code = rows[k]["code"]
                line = url + f"/lines/{n}"
                self.assertIsNone(active[n - 1]["selected_code"])
                self.assertEqual(active[n - 1]["edition_review"]["previous_code"], code)
                self.assertIsNone(exported[n - 1][3])
                self.assertEqual(exported[n - 1][header.index("Предыдущий код")], code)
                preview = client.post(line + "/candidates", json={"clarification": detail}).json()
                self.assertEqual({"line": n, **preview}, batch[n - 1])
                self.assertFalse(preview["candidates"])
                self.assertTrue(preview["product_question"])
                for answers in ([], ["a" * 24]):
                    bad = {"code": code, "clarification": detail, "answers": answers}
                    self.assertEqual(client.put(line + "/choice", json=bad).status_code, 422)
                self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, 409)
                body = {"inputs": {"hs_code": code, "customs_value": 3000}, "measure_source": "unused"}
                self.assertEqual(client.post(line + "/quote-binding", json=body).status_code, 409)
        self.assertEqual(drafts.read("declarant", draft), original)
        self.assertEqual(active[-2]["selected_code"], "8412212001")
        self.assertEqual(exported[-2][3], "8412212001")
        good = url + f"/lines/{len(all_rows)-1}"
        self.assertEqual(client.get(good + "/handoff", params={"code": "8412212001"}).status_code, 200)
        last = url + f"/lines/{len(all_rows)}"
        answers = {"clarification": "для школ"}
        pending = client.post(last + "/candidates", json=answers).json()
        self.assertIsNotNone(pending["question"])
        self.assertEqual(len(pending["candidates"]), 2)
        self.assertTrue(all(not c["selectable"] for c in pending["candidates"]))
        self.assertEqual(client.put(last + "/choice", json={**answers, "code": "9403100001"}).status_code, 422)
        option = next(x["value"] for x in pending["question"]["options"] if x["label"] == "для школ")
        branch = client.post(last + "/candidates", json={**answers, "answers": [option]}).json()
        self.assertFalse(branch["candidates"][0]["selectable"])
        path = branch["question"]["options"][0]["value"]
        saved = client.put(last + "/choice", json={**answers, "answers": [option, path], "code": "9403100001"})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(client.get(url).json()["lines"][-1]["selected_code"], "9403100001")

    def test_invoice_part_cannot_be_selected_by_reusing_a_path_or_changing_the_article(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import PilotDrafts, _positive_label

        code = "9401990009"
        path = ["Мебель для сидения (кроме указанной в товарной позиции 9402), её части:", "части:", "прочие:", "прочие"]
        rows = [row(code, "coded", path), row("9401200009", "coded", ["сиденья", "прочие"])]
        index = CatalogCandidateIndex([(r["code"], r["label"], r["path"]) for r in rows], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", rows))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drafts = PilotDrafts(scratch)
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        invoices = pilot_invoice_router(Path("unused"), lambda: None, scratch, drafts=drafts)
        app.include_router(invoices)
        client = self.enterContext(TestClient(app))
        login_declarant(client)
        item = "Подголовник сиденья автомобиля"
        detail = "Отдельный готовый подголовник из стали, для замены при ремонте легкового автомобиля M1"
        draft = drafts.create("declarant", [
            {"line": n, "description": name, "unit": "шт", "quantity": 2}
            for n, name in enumerate([item, item, "Чехол на подголовник", "Комплект из сиденья и подголовника"], 1)
        ])["draft_id"]
        url = self.base + "/" + draft
        line = url + "/lines/1"
        self.assertFalse(client.post(line + "/candidates", json={}).json()["candidates"])
        preview = client.post(line + "/candidates", json={"clarification": detail}).json()
        self.assertEqual([r["code"] for r in preview["candidates"]], [code])
        self.assertFalse(preview["candidates"][0]["selectable"])
        choice = {"code": code, "clarification": detail}
        self.assertEqual(client.put(line + "/choice", json=choice).status_code, 422)
        choice["answers"] = [preview["question"]["options"][0]["value"]]
        for n in (2, 3, 4):
            self.assertEqual(client.put(url + f"/lines/{n}/choice", json=choice).status_code, 422)
        for change in ({"code": "9401200009"}, {"clarification": detail + " в комплекте"},
                       {"clarification": detail.replace("готовый ", "")}):
            self.assertEqual(client.put(line + "/choice", json=choice | change).status_code, 422)
        self.assertEqual(client.put(line + "/choice", json=choice).status_code, 200)
        drafts.choose("declarant", draft, 3, code, detail)
        reopened = client.get(url).json()["lines"]
        self.assertEqual([v["selected_code"] for v in reopened], [code, None, None, None])
        self.assertEqual(reopened[0]["clarification"], detail)
        self.assertEqual(reopened[2]["edition_review"]["previous_code"], code)
        book = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(book.close)
        _, *exported = book.active.values
        self.assertEqual(exported[0][3:5], (code, detail))
        self.assertIsNone(exported[2][3])
        quote = {"inputs": {"hs_code": code, "customs_value": 10000}, "measure_source": "unused"}
        proof = client.post(line + "/quote-binding", json=quote).json()["proof"]
        for n, expected in [(1, 200), (2, 409), (3, 409), (4, 409)]:
            endpoint = url + f"/lines/{n}"
            self.assertEqual(client.get(endpoint + "/handoff", params={"code": code}).status_code, expected)
            self.assertEqual(client.post(endpoint + "/quote-binding", json=quote | {"proof": proof}).status_code, expected)

        # Neither a bad edit nor a historical code can establish what is being replaced.
        bad = "отдельный из стали для замены сиденья автомобиля"
        first = drafts.line("declarant", draft, 1)
        params = {"code": code, "purpose": "requirements"}
        source = client.get(line + "/handoff", params=params)
        self.assertEqual(source.status_code, 200)
        self.assertIn("no-store", source.headers["cache-control"])
        self.assertEqual(source.json(), {"code": code, "description": item, "clarification": detail,
                                         "line_ref": client.get(line + "/handoff", params={"code": code}).json()["line_ref"]})
        self.assertEqual(client.get(url + "/lines/3/handoff", params=params).status_code, 409)
        self.assertEqual(client.get(line + "/handoff", params=params | {"purpose": "other"}).status_code, 422)
        from fastapi import HTTPException
        from app.api.local_pilot_invoice import InvoiceSelection
        saved = InvoiceSelection(draft_id=draft, line=1, line_ref=source.json()["line_ref"])
        user = {"username": "declarant", "role": "declarant"}
        self.assertEqual(invoices.requirements_line(user, saved, code, item), first)
        for override, name, status in (({"role": "viewer"}, item, 403), ({"username": "admin"}, item, 404),
                                       ({}, "Подголовник", 409)):
            with self.assertRaises(HTTPException) as caught:
                invoices.requirements_line(user | override, saved, code, name)
            self.assertEqual(caught.exception.status_code, status)
        for conflicting in (bad, "отдельно, стальные сиденья для замены",
                            "отдельные сиденья автомобиля из стали для замены"):
            with self.subTest(conflicting=conflicting):
                edit = client.post(line + "/candidates", json={"clarification": conflicting}).json()
                self.assertEqual(edit["candidates"], [])
                self.assertTrue(edit["product_question"])
                changed = choice | {"clarification": conflicting}
                self.assertEqual(client.put(line + "/choice", json=changed).status_code, 422)
                self.assertEqual(drafts.line("declarant", draft, 1), first)
                self.assertEqual(client.post(line + "/quote-binding", json=quote | {"proof": proof}).status_code, 200)

        drafts.choose("declarant", draft, 2, code, bad)
        drafts.choose("declarant", draft, 1, code, "отдельный из стали для замены")
        with self.assertRaises(HTTPException) as stale:
            invoices.requirements_line(user, saved, code, item)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertNotEqual(client.get(line + "/handoff", params=params).json()["line_ref"], saved.line_ref)
        old = drafts.read("declarant", draft)
        second = client.get(url).json()["lines"][1]
        self.assertIsNone(second["selected_code"])
        self.assertEqual(second["edition_review"]["previous_code"], code)
        other = url + "/lines/2"
        self.assertEqual(client.get(other + "/handoff", params={"code": code}).status_code, 409)
        self.assertEqual(client.post(other + "/quote-binding", json=quote).status_code, 409)
        exported = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(exported.close)
        header, _, second, *_ = exported.active.values
        self.assertIsNone(second[3])
        self.assertEqual(second[header.index("Предыдущий код")], code)
        self.assertEqual(drafts.read("declarant", draft), old)

    def test_reopened_floor_and_seat_lines_preserve_history_without_charging_an_unrelated_product(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import PilotDrafts, _positive_label

        rows = [
            row("8451801000", "coded", ["Машины", "для нанесения покрытия"]),
            row("8703211091", "coded", ["Автомобили", "легковые"]),
            row("5904100000", "coded", ["Напольные покрытия", "линолеум"]),
            row("9401200009", "coded", ["Сиденья типа используемых в моторных транспортных средствах:", "прочие"]),
            row("8544300001", "coded", ["Комплекты проводов", "для промышленной сборки"]),
            row("8708220001", "coded", ["Стекла", "для промышленной сборки"]),
        ]
        index = CatalogCandidateIndex([(v["code"], v["label"], v["path"]) for v in rows], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", rows))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drafts = PilotDrafts(scratch)
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda: None, scratch, drafts=drafts))
        client = self.enterContext(TestClient(app))
        login_declarant(client)
        titles = ["Напольное покрытие", "Сиденье для легкового автомобиля", "Линолеум",
                  "Сиденье для легкового автомобиля", "Клей для линолеума", "Автомобили легковые"]
        details = ["", "", "", "готовое сиденье для замены при ремонте", "линолеум", ""]
        # Older drafts could retain a vehicle, wire set or windscreen based on supply terms alone.
        assembly = "для промышленной сборки моторных транспортных средств товарной позиции 8703"
        titles.extend(["Сиденье автомобиля", "Комплект из сиденья автомобиля и отдельного подголовника",
                       "Переднее левое сиденье для легкового автомобиля", "Подголовник сиденья автомобиля"])
        details.extend(["", assembly, assembly, assembly])
        draft = drafts.create("declarant", [
            {"line": n, "description": title, "unit": "шт", "quantity": 1} for n, title in enumerate(titles, 1)
        ])["draft_id"]
        saved = [*rows[:4], rows[2], rows[1], rows[1], rows[4], rows[5], rows[4]]
        for n, leaf in enumerate(saved, 1):
            source = {"path": leaf["path"], "page": 1, "url": "https://eec.eaeunion.org/example.pdf"}
            drafts.choose("declarant", draft, n, leaf["code"], details[n - 1], source=source)
        original = drafts.read("declarant", draft)
        url = self.base + "/" + draft
        lines = client.get(url).json()["lines"]
        book = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(book.close)
        header, *exported = book.active.values
        for n, leaf in enumerate(saved, 1):
            line = url + f"/lines/{n}"
            code = leaf["code"]
            invalid = n in (1, 2, 5, 7, 8, 9, 10)
            item = lines[n - 1]
            self.assertEqual(item["selected_code"], None if invalid else code)
            self.assertEqual(exported[n - 1][3], item["selected_code"])
            if invalid:
                self.assertEqual(item["edition_review"]["previous_code"], code)
                self.assertEqual(item["edition_review"]["previous_source"]["path"], leaf["path"])
                self.assertEqual(exported[n - 1][header.index("Предыдущий код")], code)
                if n >= 7:
                    rejected = client.put(line + "/choice", json={"code": code, "clarification": details[n - 1]})
                    self.assertEqual(rejected.status_code, 422)
            status = 409 if invalid else 200
            self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, status)
            requirements = client.get(line + "/handoff", params={"code": code, "purpose": "requirements"})
            self.assertEqual(requirements.status_code, status)
            if not invalid:
                self.assertEqual(requirements.json()["description"], titles[n - 1])
                self.assertEqual(requirements.json()["clarification"], details[n - 1])
                self.assertEqual(requirements.json()["line_ref"],
                                 client.get(line + "/handoff", params={"code": code}).json()["line_ref"])
            quote = {"inputs": {"hs_code": code, "customs_value": 10000}, "measure_source": "unused"}
            self.assertEqual(client.post(line + "/quote-binding", json=quote).status_code, status)
        self.assertEqual(drafts.read("declarant", draft), original)
        for n, answer in enumerate(("натуральный линолеум в рулоне", details[3]), 1):
            line = url + f"/lines/{n}"
            candidates = client.post(line + "/candidates", json={"clarification": answer}).json()
            code = rows[n + 1]["code"]
            self.assertEqual([r["code"] for r in candidates["candidates"]], [code])
            choice = {"code": code, "clarification": answer}
            self.assertEqual(client.put(line + "/choice", json=choice).status_code, 422)
            choice["answers"] = [candidates["question"]["options"][0]["value"]]
            active = client.put(line + "/choice", json=choice).json()["lines"][n - 1]
            self.assertEqual(active["selected_code"], code)
            self.assertEqual(active["previous_selection"]["previous_code"], rows[n - 1]["code"])
            self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, 200)

    def test_restored_plated_set_needs_evidence_of_material_before_reusing_code(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import PilotDrafts, _positive_label

        code = "8215102000"
        leaf = row(code, "coded", [
            "Ложки, вилки, половники, ножи для рыбы, масла:",
            "наборы кухонных или столовых приборов, содержащие, по крайней мере, "
            "одно изделие, покрытое драгоценным металлом гальваническим способом:",
            "содержащие только изделия, покрытые драгоценным металлом гальваническим способом",
        ])
        index = CatalogCandidateIndex([(code, leaf["label"], leaf["path"])], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", [leaf]))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drafts = PilotDrafts(scratch)
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda: None, scratch, drafts=drafts))
        client = self.enterContext(TestClient(app))
        login_declarant(client)
        title = "Набор столовых приборов"
        plated = "все изделия покрыты драгоценным металлом гальваническим способом"
        known = "из алюминия, " + plated
        source = {"path": leaf["path"], "page": 10, "url": "https://eec.eaeunion.org/test.pdf", "sha256": "a" * 64}
        # The previous build accepted plating alone for this path. Keep the original source in history.
        draft = drafts.create("declarant", [
            {"line": n, "description": title, "unit": "шт", "quantity": 1} for n in (1, 2)
        ])["draft_id"]
        for n, detail in enumerate((plated, known), 1):
            drafts.choose("declarant", draft, n, code, detail, source=source)
        original = drafts.read("declarant", draft)
        url = self.base + "/" + draft
        line = url + "/lines/1"
        active, control = client.get(url).json()["lines"]
        self.assertIsNone(active["selected_code"])
        self.assertEqual(active["edition_review"]["previous_source"], source)
        self.assertIn("материал", active["edition_review"]["reason"])
        self.assertEqual(control["selected_code"], code)
        self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, 409)
        quote = {"inputs": {"hs_code": code, "customs_value": 10000}, "measure_source": "unused"}
        self.assertEqual(client.post(line + "/quote-binding", json=quote).status_code, 409)
        batch = client.post(url + "/candidates").json()["lines"]
        self.assertFalse(batch[0]["candidates"])
        self.assertTrue(batch[0]["product_question"])
        book = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(book.close)
        header, pending, valid = book.active.values
        self.assertIsNone(pending[3])
        self.assertEqual(pending[header.index("Предыдущий код")], code)
        self.assertEqual(valid[3], code)
        self.assertEqual(drafts.read("declarant", draft), original)
        change = {"clarification": known, "code": code}
        preview = client.post(line + "/candidates", json=change).json()
        self.assertFalse(preview["candidates"][0]["selectable"])
        self.assertEqual(client.put(line + "/choice", json=change).status_code, 422)
        answer = preview["question"]["options"][0]["value"]
        saved, other = client.put(line + "/choice", json={**change, "answers": [answer]}).json()["lines"]
        self.assertEqual((saved["selected_code"], saved["clarification"]), (code, known))
        self.assertEqual(saved["previous_selection"]["previous_source"], source)
        self.assertEqual(other, control)
        self.assertEqual(client.post(line + "/quote-binding", json=quote).status_code, 200)

    def test_old_single_article_keyword_hit_needs_evidence_before_handoff(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import PilotDrafts, _positive_label

        code = "8215999000"
        leaf = row(code, "coded", ["Ложки, вилки, шумовки:", "прочие:", "прочие:", "прочие"])
        index = CatalogCandidateIndex([(code, leaf["label"], leaf["path"])], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", [leaf]))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drafts = PilotDrafts(scratch)
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda: None, scratch, drafts=drafts))
        client = self.enterContext(TestClient(app))
        login_declarant(client)
        alias, metal = "Шумовки", "из алюминия, без покрытия"
        detail = "отдельные приборы " + metal
        source = {"path": leaf["path"], "page": 10, "url": "https://eec.eaeunion.org/test.pdf", "sha256": "a" * 64}
        titles = (alias, "Шумовка", "8215 99 900 0", alias, alias, alias)
        draft = drafts.create("declarant", [
            {"line": n, "description": title, "unit": "шт", "quantity": 8}
            for n, title in enumerate(titles, 1)
        ])["draft_id"]
        history = ("", metal, "", "отдельные приборы из нержавеющей стали, без покрытия", metal, detail)
        for n, text in enumerate(history, 1):
            drafts.choose("declarant", draft, n, code, text, source=source)
        before = drafts.read("declarant", draft)
        url = self.base + "/" + draft
        line = url + "/lines/1"
        active = client.get(url).json()["lines"]
        self.assertEqual([r["selected_code"] for r in active], [None, code, code, None, None, code])
        self.assertEqual(active[0]["edition_review"]["previous_source"], source)
        self.assertIn("материал", active[0]["edition_review"]["reason"])
        quote = {"inputs": {"hs_code": code, "customs_value": 10000}, "measure_source": "unused"}
        self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, 409)
        self.assertEqual(client.post(line + "/quote-binding", json=quote).status_code, 409)
        self.assertEqual(client.put(line + "/choice", json={"code": code}).status_code, 422)
        result = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
        self.addCleanup(result.close)
        header, *rows = result.active.values
        self.assertEqual([r[3] for r in rows], [None, code, code, None, None, code])
        self.assertEqual(rows[0][header.index("Предыдущий код")], code)
        self.assertIn("материал", rows[0][5])
        self.assertEqual(drafts.read("declarant", draft), before)
        missing_supply = {"code": code, "clarification": metal}
        self.assertEqual(client.put(line + "/choice", json=missing_supply).status_code, 422)
        amended = {"code": code, "clarification": detail}
        offer = client.post(line + "/candidates", json=amended).json()
        self.assertFalse(offer["candidates"][0]["selectable"])
        self.assertEqual(client.put(line + "/choice", json=amended).status_code, 422)
        answer = offer["question"]["options"][0]["value"]
        saved = client.put(line + "/choice", json={**amended, "answers": [answer]}).json()["lines"]
        self.assertEqual((saved[0]["selected_code"], saved[0]["clarification"]), (code, detail))
        self.assertEqual(saved[0]["previous_selection"]["previous_source"], source)
        self.assertEqual(saved[1:], active[1:])
        self.assertEqual(client.post(line + "/quote-binding", json=quote).status_code, 200)

    def test_mixed_set_rechecks_old_counts_before_display_export_and_calculation(self):
        from app.services.local_catalog_candidates import CatalogCandidateIndex
        from app.services.local_pilot_invoice import PilotDrafts, _positive_label

        code = "8215201000"
        leaf = row(code, "coded", ["Ложки, вилки:", "наборы кухонных или столовых приборов прочие:",
                                   "из коррозионностойкой стали"])
        index = CatalogCandidateIndex([(code, leaf["label"], leaf["path"])], _positive_label)
        self.enterContext(patch.object(SmallCatalog, "rows", [leaf]))
        self.enterContext(patch.object(SmallCatalog, "navigation_enabled", True, create=True))
        self.enterContext(patch("app.api.local_pilot_invoice.TnvedRecoveryStore", SmallCatalog))
        self.enterContext(patch.object(CatalogCandidateIndex, "open", return_value=index))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drafts = PilotDrafts(scratch)
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda: None, scratch, drafts=drafts))
        client = self.enterContext(TestClient(app))
        login_declarant(client)
        owner = "declarant"
        title = "Столовый нож и ложка"
        finish = "из нержавеющей стали, без покрытия"
        valid = "один набор, 1 столовый нож, 1 ложка, " + finish
        bad = valid.replace("1 ложка", ".5 ложки")
        rows = [title, "Набор столовых приборов: 1 столовый нож, ,5 ложки", title,
                "Набор столовых приборов из нержавеющей стали"]
        draft = drafts.create(owner, [
            {"line": n, "description": description, "unit": "шт", "quantity": 19}
            for n, description in enumerate(rows, 1)
        ])["draft_id"]
        # Simulate choices sealed by the old parser. The code and catalog path still exist.
        source = {"path": leaf["path"], "page": 10, "url": "https://eec.eaeunion.org/test.pdf", "sha256": "a" * 64}
        for n, detail in enumerate((bad, finish, valid, "без покрытия"), 1):
            drafts.choose(owner, draft, n, code, detail, source=source)
        before = drafts.read(owner, draft)
        url = self.base + "/" + draft
        active = client.get(url).json()["lines"]
        self.assertEqual([r["selected_code"] for r in active], [None, None, code, code])
        batch = client.post(url + "/candidates").json()["lines"]
        data = {"inputs": {"hs_code": code, "customs_value": 10000, "duty_rate": 7.5}, "measure_source": "unused"}
        for n, detail in ((1, bad), (2, finish)):
            line = url + f"/lines/{n}"
            self.assertEqual(active[n-1]["edition_review"]["kind"], "mixed_composition")
            self.assertEqual(active[n-1]["edition_review"]["previous_source"], source)
            for result in (batch[n-1], client.post(line + "/candidates", json={"clarification": detail}).json()):
                self.assertIsNone(result["selected_code"])
                self.assertFalse(result["candidates"])
                self.assertTrue(result["product_question"])
            self.assertEqual(client.put(line + "/choice", json={"code": code, "clarification": detail}).status_code, 422)
            self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, 409)
            self.assertEqual(client.post(line + "/quote-binding", json=data).status_code, 409)
        with self.subTest("export"):
            book = load_workbook(io.BytesIO(client.get(url + "/export.xlsx").content), read_only=True)
            self.addCleanup(book.close)
            header, *exported = book.active.values
            for record in exported[:2]:
                self.assertIsNone(record[header.index("Подтвержденный код")])
                self.assertEqual(record[header.index("Предыдущий код")], code)
                self.assertIn("состав", record[header.index("Состояние")])
            self.assertEqual([r[3] for r in exported[2:]], [code, code])
        self.assertEqual(drafts.read(owner, draft), before)
        line = url + "/lines/1"
        proposal = client.post(line + "/candidates", json={"clarification": valid}).json()
        self.assertFalse(proposal["candidates"][0]["selectable"])
        self.assertEqual(client.put(line + "/choice", json={"code": code, "clarification": valid}).status_code, 422)
        token = proposal["question"]["options"][0]["value"]
        chosen = client.put(line + "/choice", json={"code": code, "clarification": valid, "answers": [token]})
        chosen.raise_for_status()
        updated = chosen.json()["lines"]
        self.assertEqual(updated[0]["selected_code"], code)
        self.assertEqual(updated[0]["previous_selection"]["previous_code"], code)
        self.assertNotIn("edition_review", updated[0])
        self.assertEqual(updated[1:], active[1:])
        self.assertEqual(client.get(line + "/handoff", params={"code": code}).status_code, 200)
        self.assertEqual(client.post(line + "/quote-binding", json=data).status_code, 200)

    def test_restored_withdrawn_choice_is_read_only_and_blocked_in_all_current_paths(self):
        login_declarant(self.client)
        prototype = self.client.post(self.base, json={"description":"Стулья"}).json()
        url = self.base + "/" + prototype["draft_id"]
        line = url + "/lines/1"
        code = "9401000001"
        self.client.put(line + "/choice", json={"code":code, "clarification":"деревянный"}).raise_for_status()
        quote = {"inputs":{"hs_code":code, "customs_value":500, "duty_rate":0.05}, "measure_source":"unused"}
        prior = self.client.post(line + "/quote-binding", json=quote).json()
        with patch.object(SmallCatalog, "rows", [r for r in SmallCatalog.rows if r["code"] != code]):
            visible = self.client.get(url).json()["lines"][0]
            self.assertIsNone(visible["selected_code"])
            self.assertEqual(visible["clarification"], "деревянный")
            self.assertEqual(visible["edition_review"]["previous_code"], code)
            self.assertIsNone(visible["edition_review"]["previous_source"])
            for reply in (self.client.post(line+"/candidates",json={}).json(),
                          self.client.post(url+"/candidates").json()["lines"][0]):
                self.assertIsNone(reply["selected_code"])
                self.assertEqual(reply["edition_review"]["previous_code"],code)
                self.assertEqual(reply["candidates"], [])
                self.assertIn("Соответствие", reply["notice"])
            for other in SmallCatalog.rows:
                self.assertEqual(self.client.put(line+"/choice", json={"code":other["code"]}).status_code, 422)
            self.assertEqual(self.client.get(line+"/handoff",params={"code":code}).status_code,409)
            self.assertEqual(self.client.post(line+"/quote-binding",json={**quote,"proof":prior["proof"]}).status_code,409)
            sheet = load_workbook(io.BytesIO(self.client.get(url+"/export.xlsx").content),read_only=True)
            self.addCleanup(sheet.close)
            header, item = sheet.active.values
            self.assertIsNone(item[header.index("Подтвержденный код")])
            self.assertEqual(item[header.index("Предыдущий код")],code)
            self.assertEqual(item[header.index("Состояние")],"Требуется повторный выбор в текущей редакции")
            self.assertEqual(self.client.put(line+"/choice",json={"code":code}).status_code,422)
        # Viewing and exporting in another edition left the historical choice
        # intact, including the exact proof for the original manual receipt.
        self.assertEqual(self.client.get(url).json()["lines"][0]["selected_code"],code)
        self.assertEqual(self.client.post(line+"/quote-binding",json={**quote,"proof":prior["proof"]}).json(),prior)

    def test_ambiguous_source_headers_and_formula_amounts_stay_unknown(self):
        from app.services.local_pilot_invoice import invoice_source_fields

        book = Workbook()
        book.active.append(["Description", "Unit price", "Цена", "Amount", "Currency"])
        book.active.append(["Стулья", 2, 3, "=2+3", "EUR/USD"])
        stream = io.BytesIO()
        book.save(stream)
        stream.seek(0)
        self.assertEqual(invoice_source_fields(stream, {1})[1],
                         {"unit_price": None, "line_total": None, "currency": None, "quantity": None, "unit": "", "quantity_confirmed_source": 0})

    def test_handoff_accepts_only_an_attested_item_measure_that_survives_roundtrip(self):
        import sqlite3

        login_declarant(self.client)
        samples = [
            (["Batch No", "Unit"], [51478, "шт"], None, ""),
            (["Количество коробок", "Единица"], [5, "шт"], None, ""),
            (["Количество брутто", "Unit"], [12.7, "кг"], None, ""),
            (["Quantity", "Unit of packaging"], [9, "шт"], 9, ""),
            (["Quantity", "Weight unit gross"], [2, "кг"], 2, ""),
            (["Qty", "UOM"], ["9007199254740993", "шт"], None, ""),
            (["Qty", "UOM"], ["1.0000000000000001", "л"], None, ""),
            (["Qty", "UOM"], ["0.1", "л"], 0.1, "л"),
        ]
        for headers, values, quantity, unit in samples:
            with self.subTest(headers=headers, values=values):
                book = Workbook()
                book.active.append(["Description", *headers])
                book.active.append(["Стулья", *values])
                data = io.BytesIO()
                book.save(data)
                draft = self.client.post(self.base + "/upload", files={"file": ("measure.xlsx", data.getvalue())}).json()
                url = self.base + "/" + draft["draft_id"] + "/lines/1"
                params = {"code":"9401000001"}
                self.client.put(url + "/choice", json=params).raise_for_status()
                handoff = self.client.get(url + "/handoff", params=params).json()
                self.assertEqual((handoff["quantity"], handoff["unit"]), (quantity, unit))

        # Old restored entries keep their original display fields and carry no
        # proof of the source columns for a new calculation.
        state = self.enterContext(tempfile.TemporaryDirectory())
        app = FastAPI()
        app.include_router(auth_router, prefix="/api/auth")
        app.include_router(pilot_invoice_router(Path("unused"), lambda:None, Path(state)))
        with sqlite3.connect(Path(state)/"invoice-drafts.sqlite") as db:
            db.execute("""INSERT INTO draft_lines(owner,draft_id,line,description,quantity,unit,selected_code)
                       VALUES('declarant','old',1,'Стулья',51478,'шт','9401000001')""")
        with TestClient(app) as client:
            login_declarant(client)
            self.assertEqual(client.get(self.base + "/old").json()["lines"][0]["quantity"], 51478)
            result = client.get(self.base + "/old/lines/1/handoff", params=params).json()
            self.assertEqual((result["quantity"], result["unit"]), (None, ""))

    def test_tree_answers_candidates_and_saved_explicit_choice(self):
        response = self.client.post(self.base, json={"description": "  Стулья "})
        self.assertEqual(response.status_code, 401)
        login_declarant(self.client)
        created = self.client.post(self.base, json={"description": "  Стулья "}).json()
        address = self.base + "/" + created["draft_id"]
        line = address + "/lines/1"
        self.assertEqual(created["lines"][0]["description"], "Стулья")
        self.assertIsNone(created["lines"][0]["selected_code"])
        initial = self.client.post(line + "/candidates", json={}).json()
        self.assertEqual([r["code"] for r in initial["candidates"]], ["9401000001", "9401000002"])
        self.assertFalse(initial["limited"])
        answer = next(o["value"] for o in initial["question"]["options"] if o["label"] == "деревянные")
        narrowed = self.client.post(line + "/candidates", json={"answers": [answer]}).json()
        self.assertIsNone(narrowed["question"])
        self.assertIsNone(narrowed["selected_code"])
        self.assertEqual([r["code"] for r in narrowed["candidates"]], ["9401000001"])
        for code in ("9401000000", "9401000002", "9401999999", "9999999999", "9401"):
            with self.subTest(code=code):
                self.assertEqual(self.client.put(line + "/choice", json={"code": code, "answers":[answer]}).status_code, 422)
        saved = self.client.put(line + "/choice", json={"code": "9401000001", "answers":[answer]})
        self.assertEqual(saved.json()["lines"][0]["selected_code"], "9401000001")
        self.assertEqual(self.client.get(address).json(), saved.json())
        login_admin(self.client)
        self.assertEqual(self.client.get(address).status_code, 404)
        self.assertEqual(self.client.put(line + "/choice", json={"code":"9401000001"}).status_code, 404)

    def test_chapter_title_is_not_a_product_description(self):
        from app.services.local_pilot_invoice import find_candidates

        title = "Печатные книги, газеты и другие изделия полиграфической промышленности"
        book = row("4901990000", "coded", ["Печатные книги сброшюрованные:", "прочие"])
        notes = row("4904000000", "coded", ["Ноты, печатные или рукописные, в переплете"])
        binders = row("4820300000", "coded", ["Бухгалтерские книги, съемные переплеты:", "папки"])
        for item in (book, notes, binders):
            item["path"][0] = title
        with patch.object(SmallCatalog, "rows", [book, notes]):
            catalog = SmallCatalog()
            for description, clarification in (("Книги", ""), ("Издание", "Печатные книги")):
                matches, _, _ = find_candidates(catalog, description, clarification)
                self.assertEqual([item["code"] for item in matches], [book["code"]])
                self.assertEqual(matches[0]["path"][0], title)
            self.assertEqual(find_candidates(catalog, "Издание", "Книги в переплёте")[0], [])
            with patch.object(SmallCatalog, "rows", [binders]):
                self.assertEqual(find_candidates(catalog, "Издание", "Книги в переплёте")[0], [])
                matched = find_candidates(catalog, "Изделие", "Съёмные переплёты")[0]
                self.assertEqual([item["code"] for item in matched], [binders["code"]])
            own = find_candidates(catalog, "Издание", "Ноты в переплёте")[0]
            self.assertEqual([item["code"] for item in own], [notes["code"]])

    def test_exercise_book_requires_content_and_keeps_notepads_separate(self):
        rows = [
            row("4820200000", "coded", ["Тетради, блокноты, канцелярские товары:", "тетради"]),
            row("4820103000", "coded", ["Тетради, блокноты, канцелярские товары:", "блокноты"]),
            row("4901990000", "coded", ["Печатные книги сброшюрованные", "прочие"]),
        ]
        login_declarant(self.client)
        with patch.object(SmallCatalog, "rows", rows):
            other = self.client.post(self.base, json={"description": "Ремешок для пенала"}).json()
            line = self.base + "/" + other["draft_id"] + "/lines/1"
            detail = {"clarification": "Тетрадь, разлинованные страницы для записей"}
            self.assertFalse(self.client.post(line + "/candidates", json=detail).json()["candidates"])
            draft = self.client.post(self.base, json={"description": "Рабочая тетрадь"}).json()
            address = self.base + "/" + draft["draft_id"]
            line = address + "/lines/1"
            for answer in ("", "Школьная тетрадь", "Для занятий", "Задания", "Разлиновка для записей и печатные задания",
                           "Сброшюрованное печатное пособие с заданиями, преобладают картинки"):
                payload = {"clarification": answer}
                result = self.client.post(line + "/candidates", json=payload).json()
                self.assertIn("на страницах", result["product_question"])
                self.assertFalse(result["candidates"])
                self.assertEqual(self.client.put(line + "/choice", json={**payload, "code": "4820200000"}).status_code, 422)
            for answer, expected in [("Разлинованные страницы для записей", "4820200000"),
                                     ("Образцы написания букв для копирования", "4820200000"),
                                     ("Сброшюрованное печатное пособие с заданиями", "4901990000")]:
                payload = {"clarification": answer}
                result = self.client.post(line + "/candidates", json=payload).json()
                self.assertEqual([c["code"] for c in result["candidates"]], [expected])
                self.assertIsNone(result["selected_code"])
                self.assertEqual(self.client.put(line + "/choice", json={**payload, "code": "4820103000"}).status_code, 422)
            self.assertEqual(self.client.put(line + "/choice", json={**payload, "code": expected}).status_code, 200)
            saved = self.client.get(address).json()["lines"][0]
            self.assertEqual((saved["selected_code"], saved["clarification"]), (expected, answer))

    def test_notebook_with_leading_purpose_remains_ambiguous(self):
        login_declarant(self.client)
        for text in ("Для занятий: рабочая тетрадь", "Для школы: тетрадь", "Для записей тетрадь",
                     "Для школы ученическая тетрадь", "Формат А5, рабочая тетрадь"):
            draft = self.client.post(self.base, json={"description": text}).json()
            line = self.base + "/" + draft["draft_id"] + "/lines/1"
            result = self.client.post(line + "/candidates", json={}).json()
            self.assertIn("на страницах", result["product_question"], text)
            self.assertEqual(result["candidates"], [], text)
            self.assertEqual(self.client.put(line + "/choice", json={"code": "4820103000"}).status_code, 422)
        cover = row("4820900000", "coded", ["Обложки и тетради:", "обложки"])
        notebook = row("4820200000", "coded", ["Обложки и тетради:", "тетради"])
        pad = row("4820103000", "coded", ["Обложки и тетради:", "блокноты"])
        with patch.object(SmallCatalog, "rows", [cover, notebook, pad]):
            for text in ("Обложка для тетради", "Обложка для школьной тетради", "Обложки для школьных тетрадей",
                         "Обложка на тетрадь"):
                draft = self.client.post(self.base, json={"description": text}).json()
                line = self.base + "/" + draft["draft_id"] + "/lines/1"
                result = self.client.post(line + "/candidates", json={}).json()
                self.assertEqual([c["code"] for c in result["candidates"]], [cover["code"]], text)
                self.assertEqual(self.client.put(line + "/choice", json={"code": notebook["code"]}).status_code, 422)
                self.assertEqual(self.client.put(line + "/choice", json={"code": pad["code"]}).status_code, 422)

        passport_cover = row("1234567890", "coded", ["Обложки для паспортов:", "из кожи"])
        with patch.object(SmallCatalog, "rows", [passport_cover, notebook, pad]):
            draft = self.client.post(self.base, json={"description": "Обложки для паспортов"}).json()
            line = self.base + "/" + draft["draft_id"] + "/lines/1"
            response = self.client.post(line + "/candidates", json={"clarification": "Обложки для паспортов из кожи"}).json()
            self.assertEqual([c["code"] for c in response["candidates"]], [passport_cover["code"]])

    def test_child_book_audience_does_not_identify_content(self):
        rows = [row("4901990000", "coded", ["Печатные книги сброшюрованные", "прочие"]),
                row("4903000000", "coded", ["Книги-картинки, книги для рисования или раскрашивания, детские"])]
        login_declarant(self.client)
        with patch.object(SmallCatalog, "rows", rows):
            created = self.client.post(self.base, json={"description": "Детская книга"}).json()
            line = self.base + "/" + created["draft_id"] + "/lines/1"
            for clarification in ("", "Детские книги", "Бумажная книжка для детей от 4 лет", "Книги"):
                arguments = {"clarification": clarification}
                result = self.client.post(line + "/candidates", json=arguments).json()
                self.assertIn("текст для чтения", result["product_question"])
                self.assertIn("картинки", result["product_question"])
                self.assertIn("раскрашивания", result["product_question"])
                self.assertEqual(result["candidates"], [])
                self.assertIsNone(result["selected_code"])
                self.assertEqual(self.client.put(line + "/choice", json={**arguments, "code": "4903000000"}).status_code, 422)
            for term, expected in (("Печатные книги сброшюрованные", "4901990000"), ("Книги-картинки", "4903000000"),
                                   ("Книги для раскрашивания", "4903000000")):
                result = self.client.post(line + "/candidates", json={"clarification": term}).json()
                self.assertEqual([c["code"] for c in result["candidates"]], [expected])
                self.assertIsNone(result["selected_code"])
                self.assertIsNone(result["product_question"])

    def test_unrecognized_name_requires_a_product_type_before_selecting(self):
        login_declarant(self.client)
        draft = self.client.post(self.base, json={"description": "Креслице деревянное"}).json()
        addr = self.base + "/" + draft["draft_id"]
        line = addr + "/lines/1"
        initial = self.client.post(line + "/candidates", json={}).json()
        self.assertTrue(initial["product_question"])
        self.assertEqual(initial["candidates"], [])
        self.assertIsNone(initial["selected_code"])
        self.assertEqual(self.client.put(line + "/choice", json={"code":"9401000001"}).status_code, 422)
        wrong_category = self.client.post(line + "/candidates", json={"clarification": "Стулья стеклянные"}).json()
        self.assertEqual(wrong_category["candidates"], [])
        clarified = self.client.post(line + "/candidates", json={"clarification":"Стулья"}).json()
        self.assertEqual([r["code"] for r in clarified["candidates"]], ["9401000001"])
        self.assertIsNone(clarified["selected_code"])
        self.assertIsNone(clarified["product_question"])
        self.assertEqual(self.client.put(line + "/choice", json={
            "code":"9999999999","clarification":"Стулья"}).status_code, 422)
        result = self.client.put(line + "/choice", json={"code":"9401000001","clarification":"Стулья"})
        self.assertEqual(result.status_code, 200)
        saved = self.client.get(addr).json()["lines"][0]
        self.assertEqual((saved["selected_code"], saved["clarification"]), ("9401000001", "Стулья"))

    def test_unknown_product_type_is_not_inferred_from_leading_modifiers(self):
        login_declarant(self.client)
        for description in ("Креслице деревянное", "Деревянное креслице"):
            with self.subTest(description=description):
                draft = self.client.post(self.base, json={"description":description}).json()
                line = self.base + "/" + draft["draft_id"] + "/lines/1"
                reply = self.client.post(line + "/candidates", json={}).json()
                self.assertTrue(reply["product_question"])
                self.assertEqual(reply["candidates"], [])
                reply = self.client.post(line + "/candidates", json={"clarification":"Стулья"}).json()
                self.assertEqual([c["code"] for c in reply["candidates"]], ["9401000001"])
                self.assertIsNone(reply["selected_code"])

    def test_yo_in_description_and_clarification_preserves_originals(self):
        entries = [
            row("7013491000", "coded", ["Посуда", "из упрочненного стекла"]),
            row("7013371000", "coded", ["Сосуды", "из упрочненного стекла"]),
        ]
        login_declarant(self.client)
        with patch.object(SmallCatalog, "rows", entries):
            for spelling in ("упрочненного", "упрочнённого", "упрочне\u0308нного"):
                with self.subTest(spelling=spelling):
                    text = "Тарелка из " + spelling + " стекла"
                    clarification = "Посуда из " + spelling + " стекла"
                    draft = self.client.post(self.base, json={"description":text}).json()
                    addr = self.base + "/" + draft["draft_id"]
                    line = addr + "/lines/1"
                    hit = self.client.post(line + "/candidates", json={"clarification":clarification}).json()
                    self.assertEqual([c["code"] for c in hit["candidates"]], ["7013491000"])
                    self.assertEqual(hit["candidates"][0]["label"], "из упрочненного стекла")
                    self.assertIsNone(hit["selected_code"])
                    self.assertEqual(self.client.put(line + "/choice",
                        json={"code":"7013491000","clarification":clarification}).status_code, 200)
                    saved = self.client.get(addr).json()["lines"][0]
                    self.assertEqual((saved["description"], saved["clarification"]), (text, clarification))

    def test_complete_category_page_covers_truncated_modifier_search(self):
        from app.services.local_pilot_invoice import find_candidates

        candidate = row("7013491000", "coded", ["Посуда", "из упрочненного стекла"])
        class Catalog(SmallCatalog):
            def search_page(self, term, limit):
                if term == "декор":
                    return {"results": [], "total": 250, "limit": limit, "has_more": True}
                return {"results": [candidate], "total": 1, "limit": limit, "has_more": False}

        found, limited, notice = find_candidates(Catalog(), "Декор", "Посуда")
        self.assertEqual([c["code"] for c in found], ["7013491000"])
        self.assertFalse(limited)
        self.assertIsNone(notice)

    def test_excluded_words_in_official_label_do_not_support_a_choice(self):
        from app.services.local_pilot_invoice import find_candidates

        for exclusion in ("кроме", "исключая", "за исключением"):
            with self.subTest(exclusion=exclusion):
                official = f"Посуда ({exclusion} сосудов для питья (в том числе кружек)) кухонная"
                rows = [row("7013491000", "coded", [official]),
                        row("7013371000", "coded", ["Сосуды для питья"])]
                with patch.object(SmallCatalog, "rows", rows):
                    catalog = SmallCatalog()
                    found, _, _ = find_candidates(catalog, "Сосуды", "Сосуды для питья")
                    self.assertEqual([item["code"] for item in found], ["7013371000"])
                    found, _, _ = find_candidates(catalog, "Кружек")
                    self.assertEqual(found, [])
                    found, _, _ = find_candidates(catalog, "Посуда кухонная")
                    self.assertEqual([item["label"] for item in found], [official])

    def test_unparenthesized_exception_cannot_make_an_ineligible_material_match(self):
        from app.services.local_pilot_invoice import find_candidates

        vessel = "Сосуды (бытовые) для питья, кроме изготовленных из стеклокерамики, из дерева:"
        plate = "Посуда (жаростойкая, кроме украшений) столовая"
        rows = [
            row("7013371000", "coded", [vessel, "из упрочненного стекла"]),
            row("7013491000", "coded", [plate]),
        ]
        with patch.object(SmallCatalog, "rows", rows):
            catalog = SmallCatalog()
            for excluded in ("стеклокерамики", "дерева"):
                self.assertEqual(find_candidates(catalog, "Сосуды", f"Сосуды для питья из {excluded}")[0], [])
            self.assertEqual(find_candidates(catalog, "Украшения")[0], [])
            for clarification, official in (("Бытовые из упрочнённого стекла", "7013371000"),
                                            ("Жаростойкая посуда столовая", "7013491000")):
                result = find_candidates(catalog, "Посуда", clarification)[0]
                self.assertEqual([item["code"] for item in result], [official])
            self.assertEqual(find_candidates(catalog, "Сосуды")[0][0]["path"][1], vessel)

    def test_two_xlsx_lines_keep_separate_confirmed_choices(self):
        login_declarant(self.client)
        book = Workbook()
        book.active.append(["Описание", "Количество", "Единица"])
        book.active.append(["Стулья", 8, "шт"])
        book.active.append(["Стулья", 6, "шт"])
        stream = io.BytesIO()
        book.save(stream)
        book.close()
        draft = self.client.post(self.base + "/upload", files={"file": ("two.xlsx", stream.getvalue())}).json()
        address = self.base + "/" + draft["draft_id"]
        for i, (label, code, wrong) in enumerate([
            ("деревянные", "9401000001", "9401000002"),
            ("металлические", "9401000002", "9401000001"),
        ], start=1):
            line = address + f"/lines/{i}"
            choices = self.client.post(line + "/candidates", json={}).json()
            answer = next(o["value"] for o in choices["question"]["options"] if o["label"] == label)
            self.assertEqual(self.client.put(line + "/choice", json={"answers": [answer], "code": wrong}).status_code, 422)
            self.assertIsNone(self.client.get(address).json()["lines"][i - 1]["selected_code"])
            self.assertEqual(self.client.put(line + "/choice", json={"answers": [answer], "code": code}).status_code, 200)
        restored = self.client.get(address).json()["lines"]
        self.assertEqual([(line["line"], line["description"], line["quantity"], line["unit"], line["selected_code"])
                          for line in restored], [(1, "Стулья", 8, "шт", "9401000001"), (2, "Стулья", 6, "шт", "9401000002")])

    def test_negated_property_is_not_a_positive_candidate(self):
        login_declarant(self.client)
        draft = self.client.post(self.base, json={"description": "Стулья без дерева"}).json()
        addr = self.base + "/" + draft["draft_id"] + "/lines/1"
        reply = self.client.post(addr + "/candidates", json={}).json()
        self.assertEqual(reply["candidates"], [])
        self.assertIsNone(reply["question"])
        self.assertIn("положительной форме", reply["notice"])
        self.assertEqual(self.client.put(addr + "/choice", json={"code":"9401000001"}).status_code, 422)

    def test_xlsx_lines_and_invalid_inputs(self):
        login_viewer(self.client)
        self.assertEqual(self.client.post(self.base, json={"description":"Стулья"}).status_code, 403)
        login_declarant(self.client)
        workbook = Workbook()
        workbook.active.append(["Description","Quantity","Unit"])
        workbook.active.append(["Стулья", 12, "шт"])
        workbook.active.append(["Неизвестныйтовар", 2, "шт"])
        stream = io.BytesIO()
        workbook.save(stream)
        workbook.close()
        upload = self.base + "/upload"
        created = self.client.post(upload, files={"file":("lines.xlsx", stream.getvalue())}).json()
        self.assertEqual([(l["quantity"], l["unit"]) for l in created["lines"]], [(12, "шт"), (2, "шт")])
        addr = self.base + "/" + created["draft_id"] + "/lines"
        self.assertEqual(self.client.post(addr + "/2/candidates", json={}).json()["candidates"], [])
        self.assertEqual(self.client.post(addr + "/1/candidates", json={"answers":["a"*24]}).status_code, 422)
        self.assertEqual(self.client.post(addr + "/3/candidates", json={}).status_code, 404)
        for filename in ("bad.xlsx","other.txt"):
            self.assertEqual(self.client.post(upload, files={"file":(filename,b"bad")}).status_code, 422)

    def test_textile_measurements_are_compared_with_the_official_path(self):
        from app.services.local_pilot_invoice import find_candidates

        title = "Ткани хлопчатобумажные, содержащие 85 мас.% или более хлопковых волокон, с поверхностной плотностью "
        twill = "3- или 4-ниточного саржевого переплетения, включая обратную саржу"
        low = row("1111111111", "coded", [title + "не более 192 г/м²:", "окрашенные:", twill])
        high = row("2222222222", "coded", [title + "более 192 г/м²:", "окрашенные:", twill])
        plain = row("3333333333", "coded", [title + "более 192 г/м²:", "окрашенные:", "полотняного переплетения"])
        bleached = row("4444444444", "coded", [title + "более 192 г/м²:", "отбеленные:", twill])
        with patch.object(SmallCatalog, "rows", [low, high, plain, bleached]):
            catalog = SmallCatalog()
            for description in ("Окрашенная хлопчатобумажная ткань", "Для пошива взрослой одежды: хлопчатобумажная ткань"):
                matches, _, question = find_candidates(catalog, description)
                self.assertEqual(matches, [], description)
                self.assertIn("плотность", question)
            accessory, _, question = find_candidates(catalog, "Чехол из хлопчатобумажной ткани")
            self.assertFalse(accessory)
            self.assertNotIn("плотность", question)
            for density, expected in [("191,99", low), ("192", low), ("192.01", high)]:
                facts = f"4-ниточная саржа; 85% хлопка; {density} г/м²; окрашенная после ткачества"
                matches, limited, notice = find_candidates(catalog, "Для одежды: хлопковая ткань", facts)
                self.assertEqual([r["code"] for r in matches], [expected["code"]], facts)
                self.assertFalse(limited)
                self.assertIsNone(notice)
            for answer in ("", "100% хлопка, 201 г, окрашенная, 3-ниточная саржа",
                           "окрашенная; 201 г/м²; полотняное переплетение",
                           "85% хлопка; 90% хлопка; 198 г/м²; окрашенная; 3-ниточная саржа",
                           "100% хлопка; 198–204 г/м²; окрашенная; 3-ниточная саржа",
                           "100% хлопка; 198 г/м²; 204 г/м²; окрашенная; 3-ниточная саржа",
                           "100% хлопка; 198 г/м²; не окрашенная; 3-ниточная саржа",
                           "84,9% хлопка; 198 г/м²; окрашенная; 3-ниточная саржа",
                           "100% хлопка; 198 г/м²; окрашенная набивная; 3-ниточная саржа"):
                matches, _, prompt = find_candidates(catalog, "Рулон хлопчатобумажной ткани", answer)
                self.assertFalse(matches, answer)
                self.assertTrue(prompt, answer)
            for finish, weave, expected in [("отбеленная", "3-ниточная саржа", bleached), ("окрашенная", "полотняное переплетение", plain)]:
                facts = f"Хлопок 100%; 200 г/м2; {finish}; {weave}"
                matches, _, _ = find_candidates(catalog, "Ткань из хлопка", facts)
                self.assertEqual([r["code"] for r in matches], [expected["code"]])


class StoredPurposeTests(unittest.TestCase):
    def test_legacy_text_lookalike_is_literal_and_recorded_answer_roundtrips(self):
        from app.services.local_pilot_invoice import PilotDrafts, _USE_RECORD

        detail = _USE_RECORD + '["деталь",{"decision":"listed","source_label":"для детских учреждений"}]'
        fact = {"decision": "other", "source_label": "для детских учреждений"}
        with tempfile.TemporaryDirectory() as scratch:
            drafts = PilotDrafts(Path(scratch))
            draft = drafts.create("u", [{"line": 1, "description": "Подставки", "quantity": 2, "unit": "шт"}])
            ident = draft["draft_id"]
            first = drafts.choose("u", ident, 1, "1100000009", detail)["lines"][0]
            self.assertEqual(first["clarification"], detail)
            self.assertNotIn("intended_use", first)
            drafts.choose("u", ident, 1, "1100000009", detail, fact)
            row = drafts.read("u", ident)["lines"][0]
            self.assertEqual(row["clarification"], detail)
            self.assertEqual(row["intended_use"], fact)
