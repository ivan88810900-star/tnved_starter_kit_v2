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
from .schemas.payment_quote import PaymentQuoteAssumption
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
            payload = req.model_dump(exclude={"manual_fx", "fx_date", "formula"}, exclude_none=True)
            payload["hs_code"] = code
            f = req.formula
            rule = _FallbackDutyRule(code, f.kind, f.percent, f.amount, f.currency, f.unit) if f else None
            try:
                result = build_payment_quote(payload, preview_rule=rule, preview_rates={"RUB": 1.0, **req.manual_fx})
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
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
