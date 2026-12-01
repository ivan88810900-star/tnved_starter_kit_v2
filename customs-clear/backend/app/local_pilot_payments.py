"""Payment preview for the local pilot. Only the disposable public SQLite copy is writable."""
from datetime import date
from typing import Literal
from math import isfinite
import re
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import event, inspect
from sqlalchemy.schema import CreateTable

from .api.calculator import CalculatorRequest, compute_checked
from .services.payment_quote_service import build_payment_quote
from .services.customs_fees import calculate_customs_fee
from .services.payment_engine import _FallbackDutyRule
from .schemas.payment_quote import PaymentQuoteAssumption, PaymentQuoteLineItem
from .db import Base, engine
from .schemas.payment_quote import PaymentQuoteRequest, PaymentQuoteResponse
from .services.tnved_presentation import PresentationIntegrityError
from .services.tnved_recovery_store import SourceTextProvenanceError, TnvedRecoveryStore


class LocalDutyFormula(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["specific", "combined_add", "combined_max", "combined_min"]
    amount: float = Field(ge=0, strict=True)
    currency: Literal["RUB", "USD", "EUR", "CNY"]
    unit: Literal["kg", "pcs", "l", "m2", "m3", "t"]
    percent: float | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def check_percent(self):
        if (self.kind == "specific") != (self.percent is None):
            raise ValueError("Процент задаётся только для комбинированной пошлины")
        return self

    def label(self):
        unit = {"kg":"кг", "pcs":"шт.", "l":"л", "m2":"м²", "m3":"м³", "t":"т"}[self.unit]
        amount = str(self.amount).removesuffix(".0").replace(".", ",") + f" {self.currency}/{unit}"
        if self.percent is None:
            return amount
        join = {"combined_add":"плюс", "combined_max":"но не менее", "combined_min":"но не более"}[self.kind]
        return str(self.percent).removesuffix(".0").replace(".", ",") + f" % {join} {amount}"


class LocalQuoteRequest(PaymentQuoteRequest):
    customs_fee_basis: Literal[
        "unconfirmed", "ordinary_single_line_import", "annex1_single_line_import", "other_declaration"
    ] = "unconfirmed"
    operation_date: date | None = None
    vehicle_is_new: bool | None = Field(default=None, strict=True)
    engine_volume: int | None = Field(default=None, gt=0, strict=True)
    vehicle_category_m1: bool | None = Field(default=None, strict=True)
    engine_power_kw: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    formula: LocalDutyFormula | None = None
    fx_date: date | None = None
    manual_fx: dict[str, float] = Field(default_factory=dict)

    @field_validator("manual_fx", mode="before")
    @classmethod
    def finite_exchange_rates(cls, rates):
        if not isinstance(rates, dict) or any(k not in {"USD","EUR","CNY"} or isinstance(v,bool)
                or not isinstance(v,(int,float)) or not isfinite(v) or v <= 0 for k,v in rates.items()):
            raise ValueError("Укажите положительный курс за единицу валюты")
        return rates

    @model_validator(mode="after")
    def check_inputs(self):
        if self.formula and self.duty_rate is not None:
            raise ValueError("Укажите одну форму ставки")
        required = {self.invoice_currency.strip().upper()}
        if self.formula:
            required.add(self.formula.currency)
        required.discard("RUB")
        if set(self.manual_fx) != required or bool(required) != bool(self.fx_date):
            raise ValueError("Для каждой валюты укажите ручной курс и его дату")
        return self


# Printed code prefixes in Annex 1 to Resolution 1637, PDF pages 7–16.
_DECLARATION_FEE_ANNEX = (
    "844331", "844332", "8471", "847330", "847350", "8517130000",  # p. 7
    "8517140000", "851761000", "851762000", "851769", "851771", "851810", "851822000", "851840", "8518500000", "851920", "8519300000", "851981", "851989",  # p. 8
    "852110", "852190000", "852351", "852560000", "852610000", "852691", "852692000", "852712", "852713", "8527190000", "852721", "852729000",  # p. 9
    "852791", "852792", "8527990000", "852842", "852849", "852859", "852869", "852871", "852872", "8528730000",  # p. 10
    "853110", "853620", "8544700000", "9006300000", "9006400000", "900653", "900659000", "900669000", "9007100000", "9007200000", "9008500000", "9010500000", "9010600000", "901210",  # p. 11
    "9014100000", "901420", "9014800000", "901510", "901520", "901540", "901580", "901600", "901710", "901720", "902410", "902480", "902511",  # p. 12
    "902519", "902580", "902610", "902620", "902680", "902710", "9027200000", "9027300000", "9027500000",  # p. 13
    "902790", "9028100000", "9028200000", "902830", "902910000", "902920", "9030100000", "903020", "9030310000", "903033",  # p. 14
    "903039000", "9030400000", "903089", "9031200000", "9031410000", "903149", "903180", "903210", "9032200000", "9032810000", "9032890000",  # p. 15
    "9101910000", "9102120000", "9102190000", "9102910000", "910400000", "9106100000", "9106900000", "950450000",  # p. 16
)


def describe_declaration_fee(req: LocalQuoteRequest, result: PaymentQuoteResponse) -> None:
    if result.status == "EMBARGO":
        return
    item = next((row for row in result.line_items if row.code == "customs_fee"), None)
    if item is None:
        return
    effective = date(2026, 1, 1)
    amount = None
    if req.operation_date is None:
        reason = "Укажите дату операции для выбора редакции."
    elif req.operation_date < effective:
        reason = "На указанную дату шкала из постановления № 1638 ещё не действовала."
    elif req.operation_date > date(2026, 12, 1):
        reason = "Для даты после 01.12.2026 требуется сверка редакции."
    elif req.customs_fee_basis == "other_declaration":
        reason = "Сверьте сбор для всей декларации с учётом процедуры. Для экспресс-грузов проверьте также индивидуальную накладную."
    elif req.customs_fee_basis == "annex1_single_line_import":
        if result.hs_code.startswith(_DECLARATION_FEE_ANNEX):
            amount = 73_860.0
            reason = "Ручной сценарий коммерческого ввоза, одна позиция из приложения № 1. По абзацу 1 пункта 4 сбор относится ко всей декларации. Применимость и отсутствие исключений требуют подтверждения."
        else:
            reason = "Код выбранной позиции отсутствует в приложении № 1. Уточните основание для сбора по декларации."
    elif result.hs_code.startswith(_DECLARATION_FEE_ANNEX):
        reason = "Код указан в приложении № 1. Проверьте специальный порядок по пункту 4 и его исключения."
    elif req.customs_fee_basis != "ordinary_single_line_import":
        reason = "Нужны общая стоимость декларации и основание для общей шкалы ввоза по пункту 1."
    else:
        reason = "Сценарий пользователя по пункту 1: обычный ввоз, одна позиция, введена стоимость всей декларации. Проверьте применимость общей шкалы на дату операции."
        # Use the declared RUB total as shown, to kopeck precision.
        amount = calculate_customs_fee(result.customs_value_rub) if result.customs_value_rub > 0 else None
        if amount is None:
            reason = "Для общей шкалы нужна положительная заявленная стоимость в рублях с точностью до копейки."
    item.amount_rub = amount
    item.status = "manual_override" if item.amount_rub is not None else "manual_review_required"
    item.reason = reason
    item.source = "ПП РФ № 1637 в редакции ПП РФ № 1638, пункты 1 и 4, приложение № 1."
    if result.legal_basis is not None:
        result.legal_basis["customs_fee"] = reason
    result.sources.append({
        "component": "customs_fee", "name": "ПП РФ № 1637 в редакции ПП РФ № 1638",
        "url": "https://publication.pravo.gov.ru/document/0001202411290098",
        "amendment_url": "https://publication.pravo.gov.ru/document/0001202510250001",
        "amendment_effective": effective.isoformat(), "verified_rate": False,
        "operation_date": req.operation_date.isoformat() if req.operation_date else None,
    })
    result.total_partial_rub = round(sum(x.amount_rub for x in result.line_items if x.amount_rub is not None), 2)
    result.status = "REVIEW_REQUIRED"
    result.total_payable_rub = None


def describe_vehicle_fee(req: LocalQuoteRequest, result: PaymentQuoteResponse) -> None:
    # The pilot builds an empty, read-only economic store. The common engine uses
    # vehicle age and displacement, but no dated fee table is pinned for admission.
    if result.status == "EMBARGO" or result.hs_code[:4] not in {"8701", "8702", "8703", "8704", "8705", "8711"}:
        return
    source_url = "https://www.nalog.gov.ru/rn77/about_fts/about_nalog/16602625/"
    effective = date(2025, 12, 1)
    if req.operation_date is None:
        timing = "Укажите дату операции для выбора редакции."
        source_status = "DATE_UNKNOWN"
    elif req.operation_date < effective:
        timing = "На указанную дату требуется проверить более раннюю редакцию."
        source_status = "BEFORE_AMENDMENT"
    else:
        timing = "Сверьте редакцию и коэффициент на дату операции."
        if req.vehicle_category_m1 is None:
            timing += " Уточните по документам, относится ли ТС к категории М1."
        elif req.vehicle_category_m1 and req.engine_power_kw is None:
            timing += " Для категории М1 укажите мощность двигателя в кВт по документам."
        source_status = "ON_OR_AFTER_AMENDMENT"
    missing = " Уточните, новое ли транспортное средство." if req.vehicle_is_new is None else ""
    reason = f"{timing}{missing} В локальном профиле отсутствует подтверждённый коэффициент."
    if req.vehicle_category_m1 is not None:
        result.assumptions.append(PaymentQuoteAssumption(key="declared_vehicle_m1",
            label="Категория по данным пользователя", value="М1" if req.vehicle_category_m1 else "Другая категория"))
    if req.engine_power_kw is not None:
        power = str(req.engine_power_kw).removesuffix(".0").replace(".", ",")
        result.assumptions.append(PaymentQuoteAssumption(key="declared_engine_power_kw",
            label="Мощность по данным пользователя", value=f"{power} кВт"))
    result.line_items = [item for item in result.line_items if item.code != "recycling_fee"]
    result.line_items.append(PaymentQuoteLineItem(code="recycling_fee", label="Утилизационный сбор",
        status="manual_review_required", amount_rub=None, reason=reason,
        source="ПП РФ №1291; сведения о поправке №1713 — письмо ФНС от 07.11.2025 № СД-4-3/10006@."))
    result.sources.append({"name":"Письмо ФНС об утилизационном сборе", "url":source_url,
        "operation_date":req.operation_date.isoformat() if req.operation_date else None,
        "amendment_url":"https://publication.pravo.gov.ru/document/0001202511010019",
        "amendment_effective":effective.isoformat(), "source_date_status":source_status,
        "scope":"Условия поправки и заполнение формы. Коэффициент для указанного ТС не установлен.",
        "component":"recycling_fee", "verified_rate":False})
    result.total_partial_rub = round(sum(x.amount_rub for x in result.line_items if x.amount_rub is not None), 2)
    result.status = "REVIEW_REQUIRED"
    result.total_payable_rub = None


def catalog_code_issue(store: TnvedRecoveryStore, code: str) -> dict | None:
    if not re.fullmatch(r"[0-9]{2,10}", code):
        raise HTTPException(422, "Для расчёта нужен товарный код ТН ВЭД.")
    row = store.lookup(code)
    if row is None:
        raise HTTPException(404, "Код отсутствует в локальном справочнике.")
    if len(code) == 10 and row["code"] == code and row["kind"] == "coded" and not store.has_children(code):
        return None
    return {
        "status": "CLARIFICATION_NEEDED", "hs_code": code,
        "message": "Выберите конечную товарную позицию в справочнике.",
        "suggested_codes": [],
    }


@contextmanager
def pilot_catalog_reader(catalog: Path, check_snapshot: Callable[[], None]):
    try:
        check_snapshot()
        with TnvedRecoveryStore(catalog) as store:
            yield store
        check_snapshot()
    except (OSError, sqlite3.Error, SourceTextProvenanceError, PresentationIntegrityError) as exc:
        raise HTTPException(503, "Не удалось проверить товар по локальному справочнику.") from exc


def pilot_payment_router(catalog: Path, check_snapshot: Callable[[], None], scratch_db: Path) -> APIRouter:
    if engine.url.drivername != "sqlite" or engine.url.database != str(scratch_db):
        raise RuntimeError("Expected the pilot's disposable SQLite copy")
    # Start with an empty economic store. The retained ETT rows remain exclusively
    # in their pinned, read-only chapter databases and are never admitted as rates.
    with engine.begin() as connection:
        existing = set(inspect(connection).get_table_names())
        if existing != {"tr_ts_acts"}:
            raise RuntimeError("Unexpected contents of the public registry copy")
        for table in Base.metadata.sorted_tables:
            if table.name not in existing:
                connection.execute(CreateTable(table))

    @event.listens_for(engine, "checkout")
    def read_only_checkout(dbapi_connection, _record, _proxy):
        dbapi_connection.execute("PRAGMA query_only=ON")

    router = APIRouter()

    @router.post("/api/calculator/calculate", include_in_schema=False)
    @router.post("/api/calculator/compute")
    async def compute(req: CalculatorRequest):
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            # The pilot has no history service. Discard the normal form's save flag.
            preview = req.model_copy(update={"hs_code": req.hs_code.strip().replace(" ", ""), "save_history": False})
            return await compute_checked(preview, lambda code: catalog_code_issue(store, code))

    @router.post("/api/payments/quote", response_model=PaymentQuoteResponse)
    async def quote(req: LocalQuoteRequest):
        with pilot_catalog_reader(catalog, check_snapshot) as store:
            code = req.hs_code.strip().replace(" ", "")
            issue = catalog_code_issue(store, code)
            if issue:
                raise HTTPException(422, issue["message"])
            payload = req.model_dump(exclude={"customs_fee_basis", "manual_fx", "fx_date", "formula", "operation_date", "vehicle_category_m1", "engine_power_kw"}, exclude_none=True)
            payload["hs_code"] = code
            f = req.formula
            rule = _FallbackDutyRule(code, f.kind, f.percent, f.amount, f.currency, f.unit) if f else None
            try:
                result = build_payment_quote(payload, preview_rule=rule, preview_rates={"RUB": 1.0, **req.manual_fx})
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            describe_declaration_fee(req, result)
            describe_vehicle_fee(req, result)
            if f:
                for item in result.line_items:
                    if item.code == "duty" and item.status == "manual_override":
                        item.rate_label = f.label()
            if req.manual_fx:
                for currency, rate in sorted(req.manual_fx.items()):
                    result.assumptions.append(PaymentQuoteAssumption(key=f"manual_fx_{currency}",
                        label=f"Ручной курс {currency} на {req.fx_date}", value=f"{rate:g} RUB за 1 {currency}"))
            if f or req.manual_fx:
                result.total_payable_rub = None
                if result.status != "EMBARGO":
                    result.status = "REVIEW_REQUIRED"
            return result

    return router
