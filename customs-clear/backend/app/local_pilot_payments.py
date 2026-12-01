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
            payload = req.model_dump(exclude={"manual_fx", "fx_date", "formula", "operation_date", "vehicle_category_m1", "engine_power_kw"}, exclude_none=True)
            payload["hs_code"] = code
            f = req.formula
            rule = _FallbackDutyRule(code, f.kind, f.percent, f.amount, f.currency, f.unit) if f else None
            try:
                result = build_payment_quote(payload, preview_rule=rule, preview_rates={"RUB": 1.0, **req.manual_fx})
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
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
