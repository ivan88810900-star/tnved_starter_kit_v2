"""Protected invoice lines and catalog choices for the local pilot only."""
import hashlib
import hmac
import io
import json
import math
from threading import Lock
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from openpyxl import Workbook
from pydantic import BaseModel, Field, StringConstraints

from .auth import SECRET_KEY
from ..local_pilot_payments import LocalQuoteRequest, catalog_code_issue, pilot_catalog_reader
from ..security import require_authenticated_user
from ..services.declaration_draft_service import normalize_declaration_line
from ..services.extractor import extract_invoice_and_packing_from_files
from ..services.local_catalog_candidates import (
    CatalogCandidateIndex, context_only, _FOOD_PREPARATION, _PART_CHECK, _SEAT_PART, _TYRE_LOAD,
    exclude_unconfirmed_seat_floor, read_label_text,
)
from ..services.tnved_recovery_store import TnvedRecoveryStore
from ..services.local_pilot_invoice import MAX_CLARIFICATION, PRODUCT_QUESTIONS, _positive_label, _stored_detail, PilotDrafts, find_candidates, invoice_source_fields, narrow_candidates


class TextLine(BaseModel):
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1200)]


class TreeAnswers(BaseModel):
    clarification: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_CLARIFICATION)] = ""
    answers: list[Annotated[str, Field(pattern=r"^[0-9a-f]{24}$")]] = Field(default_factory=list, max_length=24)


class InvoiceQuoteBinding(BaseModel):
    inputs: LocalQuoteRequest
    measure_source: Literal["invoice", "manual", "unused"]
    proof: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def _proof(values) -> str:
    data = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hmac.new(SECRET_KEY.encode(), data.encode(), hashlib.sha256).hexdigest()


class ExplicitChoice(TreeAnswers):
    code: str | None = Field(pattern=r"^[0-9]{10}$")


def _draft_owner(user: dict = Depends(require_authenticated_user)) -> str:
    if user["role"] not in {"admin", "declarant"}:
        raise HTTPException(403, "Для работы с черновиком нужна роль декларанта.")
    return user["username"]


class InvoiceSelection(BaseModel, extra="forbid"):
    draft_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    line: int = Field(strict=True, ge=1)
    line_ref: str = Field(pattern=r"^[a-f0-9]{64}$")


class PilotInvoiceRouter(APIRouter):
    # Use the same owner, edition and line revision as the calculator.
    checked_line: Callable[[str, str, int, str], tuple[dict, str]]

    def requirements_line(self, user: dict, selection: InvoiceSelection, code: str, description: str) -> dict:
        item, reference = self.checked_line(_draft_owner(user), selection.draft_id, selection.line, code)
        if not hmac.compare_digest(selection.line_ref, reference) or description != item["description"]:
            raise HTTPException(409, "Строка инвойса изменилась. Проверьте её и подтвердите условия заново.")
        return item


def pilot_invoice_router(catalog: Path, check_snapshot: Callable[[], None], scratch: Path, *, drafts: PilotDrafts | None = None) -> PilotInvoiceRouter:
    if drafts is None:
        drafts = PilotDrafts(scratch)
    router = PilotInvoiceRouter(prefix="/api/local-invoice/drafts")
    owner_dep = Depends(_draft_owner)
    index = None
    index_lock = Lock()

    def accepted_index(store):
        nonlocal index
        if not isinstance(store, TnvedRecoveryStore) or not store.navigation_enabled:
            return None
        with index_lock:
            if index is None:
                index = CatalogCandidateIndex.open(catalog, _positive_label)
        return index

    @router.post("/label-text")
    async def label_text(file: UploadFile, owner: str = owner_dep):
        if file.size is None or file.size > 4 * 1024 * 1024:
            raise HTTPException(413, "Максимальный размер фотографии — 4 МБ.")
        from starlette.concurrency import run_in_threadpool
        return {"text": await run_in_threadpool(read_label_text, await file.read())}


    @router.post("")
    def create(body: TextLine, owner: str = owner_dep):
        return drafts.create(owner, [{"line": 1, "description": body.description, "quantity": None, "unit": ""}])

    @router.post("/upload")
    async def upload(file: UploadFile, owner: str = owner_dep):
        if not (file.filename or "").casefold().endswith(".xlsx"):
            raise HTTPException(422, "Загрузите инвойс в формате .xlsx.")
        if file.size is None or file.size > 4 * 1024 * 1024:
            raise HTTPException(413, "Максимальный размер инвойса — 4 МБ.")
        try:
            with zipfile.ZipFile(file.file) as workbook:
                members = workbook.infolist()
                if len(members) > 500 or sum(m.file_size for m in members) > 16 * 1024 * 1024:
                    raise HTTPException(413, "Рабочая книга превышает допустимый объём.")
        except zipfile.BadZipFile as exc:
            raise HTTPException(422, "Не удалось прочитать рабочую книгу .xlsx.") from exc
        await file.seek(0)
        result = await extract_invoice_and_packing_from_files(file)
        extracted_items = result["invoice"]["items"]
        await file.seek(0)
        source = invoice_source_fields(file.file, {int(item["line"]) for item in extracted_items})
        rows = []
        for extracted in extracted_items:
            item = normalize_declaration_line(extracted)
            desc = item["description"]
            if not desc or desc.casefold() == "nan":
                continue
            if len(desc) > 1200 or not math.isfinite(item["quantity"]):
                raise HTTPException(422, "Проверьте описание и количество в строке инвойса.")
            cells = source.get(item["line"], {})
            rows.append({"line": item["line"], "description": desc, "quantity": None, "unit": "", **cells})
        return drafts.create(owner, rows)

    @router.get("")
    def saved(response: Response, owner: str = owner_dep, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
        response.headers["Cache-Control"] = "private, no-store"
        return drafts.saved(owner, offset, limit)

    def present_line(store, item):
        code = item["selected_code"]
        if not code:
            return item
        try:
            missing = catalog_code_issue(store, code) is not None
        except HTTPException as error:
            if error.status_code != 404:
                raise
            missing = True
        source = item.get("selection_source")
        if not missing and (not source or source["path"] == store.lookup(code)["path"]):
            # An old keyword match may identify a machine or a whole vehicle.
            # Check the described article too, even outside the expected heading.
            index = accepted_index(store)
            if index is not None:
                title = item["description"]
                review = index.seat_floor_candidates(title, item["clarification"])
                supported = (any(row["code"] == code for row in review[0]) if review is not None
                             else bool(exclude_unconfirmed_seat_floor([{"code": code}], title)))
                if not supported:
                    return {**item, "selected_code": None, "edition_review": {
                        "kind": "article_use", "previous_code": code, "previous_source": source,
                        "reason": "Уточните вид товара и назначение поставки."}}
            # Older drafts may have lost a fractional count or treated plating
            # as evidence of the base material. Recheck ordinary and mixed sets
            # against the current rules without rewriting the saved history.
            if index is not None and code.startswith(("8211", "8215")):
                review = index.cutlery_set_candidates(item["description"], item["clarification"])
                if review is not None and not any(row["code"] == code for row in review[0]):
                    return {**item, "selected_code": None, "edition_review": {
                        "kind": "mixed_composition", "previous_code": code, "previous_source": source,
                        "reason": "Проверьте состав набора, количество предметов, материал и покрытие каждого прибора."}}
                # Older keyword searches could save any individual utensil
                # from the heading without checking its material or coating.
                # A code entered verbatim is a separate, explicit lookup.
                if (review is None and "".join(item["description"].split()) != code
                        and any(row["code"] == code for row in index.single_cutlery)):
                    single = index.single_cutlery_candidates(item["description"], item["clarification"])
                    if not single or not any(row["code"] == code for row in single[0]):
                        return {**item, "selected_code": None, "edition_review": {
                            "kind": "single_article", "previous_code": code, "previous_source": source,
                            "reason": "Проверьте вид прибора, форму поставки, материал и покрытие."}}
            # Reuse the same eligibility rules on every read, including export,
            # handoff and receipt binding. Never rewrite the historical draft.
            title = item["description"]
            # An unrefined historical choice can name an article outside
            # today's ranking. Check its own path, never a display page.
            unconfirmed = (index is not None and "".join(title.split()) != code
                           and not index.names_article(title, index.by_code.get(code, {"path": []})))
            if item["clarification"] or context_only(title) or unconfirmed:
                matches, _, _ = find_candidates(store, item["description"], item["clarification"], index)
                if not any(row["code"] == code for row in matches):
                    return {**item, "selected_code": None, "edition_review": {
                        "kind": "article_use", "previous_code": code, "previous_source": source,
                        "reason": "Уточнение не подтверждает вид товара. Проверьте название и назначение."}}
            return item
        return {**item, "selected_code": None, "edition_review": {
            "previous_code": code, "previous_source": source,
            "reason": "Код отсутствует среди конечных позиций текущего справочника." if missing else
                      "Путь или наименование выбранной позиции изменились в текущем справочнике."}}

    def present_draft(draft):
        if not any(item["selected_code"] for item in draft["lines"]):
            return draft
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            return {**draft, "lines": [present_line(store, item) for item in draft["lines"]]}

    @router.get("/{draft_id}")
    def restore(draft_id: str, response: Response, owner: str = owner_dep):
        response.headers["Cache-Control"] = "private, no-store"
        return present_draft(drafts.read(owner, draft_id))

    # These reviews can be resolved with the current product questions.
    article_reviews = {"mixed_composition", "single_article", "article_use"}

    def checked_line(owner, draft_id, line, code):
        item = drafts.line(owner, draft_id, line)
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            current = present_line(store, item)
        if review := current.get("edition_review"):
            if review.get("kind") in article_reviews:
                raise HTTPException(409, review["reason"] + " Подтвердите код в инвойсе.")
            raise HTTPException(409, "Редакция справочника изменилась. Подтвердите действующий код в инвойсе.")
        if current["selected_code"] != code:
            raise HTTPException(409, "Выбор кода для этой строки отсутствует или изменился. Откройте инвойс ещё раз.")
        return item, _proof(["tariff.invoice.line.v1", owner, draft_id, line, item])

    router.checked_line = checked_line

    @router.get("/{draft_id}/lines/{line}/handoff")
    def handoff(draft_id: str, line: int, response: Response, code: str = Query(pattern=r"^[0-9]{10}$"),
                purpose: Literal["calculator", "requirements"] = "calculator", owner: str = owner_dep):
        item, reference = checked_line(owner, draft_id, line, code)
        response.headers["Cache-Control"] = "private, no-store"
        if purpose == "requirements":
            return {"code": code, "line_ref": reference, "description": item["description"],
                    "clarification": item["clarification"]}
        source_confirmed = item["quantity_confirmed_source"] == 1
        return {"code": code, "line_ref": reference, "quantity": item["quantity"] if source_confirmed else None,
                "unit": item["unit"] if source_confirmed else "",
                **{key: item[key] for key in ("unit_price", "line_total", "currency")}}

    @router.post("/{draft_id}/lines/{line}/quote-binding")
    def bind_quote(draft_id: str, line: int, body: InvoiceQuoteBinding, response: Response, owner: str = owner_dep):
        inputs = body.inputs
        item, reference = checked_line(owner, draft_id, line, inputs.hs_code)
        sugar = inputs.sugar_preview
        if bool(inputs.formula or sugar) != (body.measure_source != "unused"):
            raise HTTPException(422, "Сверьте источник количества и форму ставки.")
        # The quote engine requires a positive operand in the chosen unit.
        # An invoice count or area cannot stand in for net weight, even if
        # its numeric value happens to match a manually entered measurement.
        if inputs.formula:
            unit = inputs.formula.unit
            quantity = inputs.net_weight_kg if unit == "kg" else inputs.extra_quantity
            if quantity is None or quantity <= 0:
                raise HTTPException(422, "Укажите массу нетто в кг." if unit == "kg" else
                                    "Укажите количество в единицах ставки.")
        elif sugar:
            unit, quantity = "kg", sugar.net_kg
        if body.measure_source == "invoice":
            units = {"шт": "pcs", "шт.": "pcs", "pcs": "pcs", "кг": "kg", "kg": "kg", "т": "t", "t": "t",
                     "л": "l", "l": "l", "л 100% спирта": "l_pure", "м2": "m2", "м²": "m2", "m2": "m2", "м3": "m3", "м³": "m3", "m3": "m3"}
            if (item["quantity_confirmed_source"] != 1 or quantity != item["quantity"]
                    or units.get(item["unit"].strip().lower()) != unit):
                raise HTTPException(422, "Единица или количество расходятся с исходной строкой инвойса.")
        proof = _proof(["tariff.invoice.quote.v1", reference, body.measure_source, inputs.model_dump(mode="json", exclude_unset=True)])
        if body.proof is not None and not hmac.compare_digest(proof, body.proof):
            raise HTTPException(409, "Квитанция относится к другой строке или её исходные данные изменены.")
        response.headers["Cache-Control"] = "private, no-store"
        return {"line_ref": reference, "proof": proof}

    @router.get("/{draft_id}/export.xlsx")
    def export(draft_id: str, owner: str = owner_dep):
        draft = present_draft(drafts.read(owner, draft_id))
        book = Workbook()
        sheet = book.active
        sheet.title = "Инвойс"
        with_purpose = any(line.get("intended_use") for line in draft["lines"])
        headers = ["Описание", "Количество", "Единица", "Подтвержденный код", "Уточнение", "Состояние"]
        if with_purpose:
            headers += ["Назначение по источнику", "Ответ пользователя"]
        money_keys = ("unit_price", "line_total", "currency")
        with_money = any(row[key] is not None for row in draft["lines"] for key in money_keys)
        if with_money:
            headers += ["Цена за единицу", "Сумма строки", "Валюта"]
        with_previous = any(line.get("edition_review") or line.get("previous_selection") for line in draft["lines"])
        if with_previous:
            headers += ["Предыдущий код", "Источник предыдущего кода"]
        sheet.append(headers)
        for item in draft["lines"]:
            row = [item["description"], item["quantity"], item["unit"], item["selected_code"],
                   item["clarification"], "Выбран" if item["selected_code"] else "Ожидает выбора"]
            pending = item.get("edition_review")
            if pending:
                row[5] = {
                    "article_use": "Уточните вид товара и назначение поставки. Выберите код заново",
                    "mixed_composition": "Уточните состав набора и выберите код заново",
                    "single_article": "Проверьте вид, форму поставки, материал и покрытие. Выберите код заново",
                }.get(pending.get("kind"), "Требуется повторный выбор в текущей редакции")
            if with_purpose:
                purpose = item.get("intended_use") or {}
                labels = {"listed": "Подтверждено указанное назначение", "other": "Подтверждено другое назначение",
                          "unknown": "Назначение не установлено"}
                row += [purpose.get("source_label"), labels.get(purpose.get("decision"))]
            if with_money:
                row.extend(item[key] for key in money_keys)
            if with_previous:
                previous = pending or item.get("previous_selection") or {}
                source = previous.get("previous_source")
                row += [previous.get("previous_code"), f"{source['url']}#page={source['page']}" if source else None]
            sheet.append(row)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        for column, width in {"A": 64, "B": 15, "C": 12, "D": 23, "E": 52, "F": 22}.items():
            sheet.column_dimensions[column].width = width
        for cell in sheet[1][6:]:
            sheet.column_dimensions[cell.column_letter].width = max(16, len(cell.value) + 5)
        sheet.freeze_panes = "A2"
        data = io.BytesIO()
        book.save(data)
        book.close()
        return Response(data.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="tariff-invoice.xlsx"', "Cache-Control": "no-store"})

    def evaluate(store, item, body, owner, draft_id):
        index = accepted_index(store)
        current = present_line(store, item)
        previous = current.get("edition_review") or (current.get("previous_selection") if not current["selected_code"] else None)
        # Only catalog changes need the edition-to-edition mapping.
        if previous and previous.get("kind") in article_reviews:
            previous = None
        split = index.split_candidates(previous["previous_code"], previous.get("previous_source"), item["description"]) if index and previous else []
        if split:
            limited, notice = False, None
            # An old parent number does not establish the article or its use.
            if any(row["code"].startswith(("940191", "940199")) for row in split):
                review = index.seat_floor_candidates(item["description"], body.clarification)
                allowed, notice = review if review is not None else ([], _SEAT_PART)
                child_codes = {child["code"] for child in split}
                split = [row for row in allowed if row["code"] in child_codes]
                if not split and not notice:
                    notice = _PART_CHECK
            composition = index.invoice_composition(item["description"], body.clarification)
            if composition is not None:
                allowed, notice = composition
                allowed_codes = {row["code"] for row in allowed}
                split = [row for row in split if row["code"] in allowed_codes]
            matches = index.require_intended_use([{**row, "needs_branch": True} for row in split],
                                                 item["description"], body.clarification)
        elif previous:
            # An unavailable historical article is not a new, unclassified line.
            # Ordinary keyword hits cannot establish continuity across editions.
            matches, limited = [], False
            notice = ("Соответствие прежней позиции действующему справочнику не установлено. "
                      "Сверьте название и путь в двух редакциях по первоисточникам.")
        else:
            matches, limited, notice = find_candidates(store, item["description"], body.clarification, index)
        scope = _proof(["tariff.invoice.intended-use.v1", owner, draft_id, item["line"], item["description"], body.clarification])
        candidates, question = narrow_candidates(matches, body.answers, purpose_scope=scope)
        # A broad, verbatim label can have more than 40 paths. Render only the
        # first page after building the question from every matching parent.
        page_size = 40
        page = []
        # A branch in the accepted tree is mandatory even when an older
        # search result did not carry the per-row needs_branch hint.
        pending = bool(question and (index is not None or body.clarification))
        for row in candidates[:page_size]:
            source = index.sources.get(row["code"]) if index else None
            page.append({**row, "source": source, "selectable": not pending and not (question and row.get("needs_branch"))})
        if notice == _TYRE_LOAD and body.answers:
            # The user has already confirmed a range. Keep the final path confirmation.
            notice = None
        if notice == _TYRE_LOAD and question and len(candidates) > 1:
            question["text"] = "Или выберите диапазон по маркировке шины"
        elif question and not question.get("kind") and len(candidates) > 1 and any(row.get("needs_branch") for row in candidates):
            question["explanation"] = "Торговое название подходит к нескольким позициям. Сверьте назначение и материалы с описанием изготовителя."
        notes = index.food_notes_source if index and (notice == _FOOD_PREPARATION or any(
            row["code"].startswith("2008") for row in candidates)) else None
        note_label = "Группа 20 · примечания 2 и 3, стр. 2–3" if notes else None
        if index and notice in index.note_sources:
            notes, note_label = index.note_sources[notice]
        elif index and len(candidates) == 1 and candidates[0].get("branch_explanation"):
            notes, note_label = index.note_sources.get(_PART_CHECK, (None, None))
        return {"chapter_notes_label": note_label, "candidates": page, "chapter_notes_url": notes, "question": question, "limited": limited or len(candidates) > page_size,
                "selected_code": current["selected_code"], "edition_review": current.get("edition_review"), "product_question": notice if notice in PRODUCT_QUESTIONS else None,
                "notice": None if notice in PRODUCT_QUESTIONS else notice}

    @router.post("/{draft_id}/candidates")
    def preview(draft_id: str, offset: int = Query(0, ge=0), limit: int = Query(12, ge=1, le=20), owner: str = owner_dep):
        lines = drafts.read(owner, draft_id)["lines"]
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            results = [{"line": item["line"], **evaluate(store, item, TreeAnswers(clarification=item["clarification"]), owner, draft_id)}
                       for item in lines[offset:offset + limit]]
        return {"lines": results, "total": len(lines), "next_offset": offset + limit if offset + limit < len(lines) else None}

    def inspect_line(draft_id: str, number: int, owner: str, body: TreeAnswers) -> dict:
        line = drafts.line(owner, draft_id, number)
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            return evaluate(store, line, body, owner, draft_id)

    @router.post("/{draft_id}/lines/{line}/candidates")
    def candidates(draft_id: str, line: int, body: TreeAnswers, owner: str = owner_dep):
        return inspect_line(draft_id, line, owner, body)

    @router.put("/{draft_id}/lines/{line}/choice")
    def choose(draft_id: str, line: int, body: ExplicitChoice, owner: str = owner_dep):
        item = drafts.line(owner, draft_id, line)
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            suggestions = evaluate(store, item, body, owner, draft_id)
        previous = suggestions.get("edition_review") or item.get("previous_selection")
        source = None
        if body.code is None:
            question = suggestions.get("question") or {}
            if question.get("kind") != "unresolved_use":
                raise HTTPException(422, "Сначала укажите, что назначение не установлено.")
            purpose = question["intended_use"]
        else:
            selected = next((c for c in suggestions["candidates"] if c["code"] == body.code and c["selectable"]), None)
            if selected is None:
                raise HTTPException(422, "Выберите конечный код из кандидатов этой строки.")
            purpose = selected.get("intended_use")
            if selected.get("source"):
                source = {**selected["source"], "path": selected["path"]}
        previous = {k: previous[k] for k in ("previous_code", "previous_source")} if previous else None
        expected = (item["selected_code"], _stored_detail(item["clarification"], item.get("intended_use"),
                                                           item.get("selection_source"), item.get("previous_selection")))
        return present_draft(drafts.choose(owner, draft_id, line, body.code, body.clarification, purpose,
                                          source=source, previous=previous, expected=expected))

    return router
