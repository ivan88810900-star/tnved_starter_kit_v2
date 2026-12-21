"""Payment preview for the local pilot. Only the disposable public SQLite copy is writable."""
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal, NamedTuple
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
from .services.local_ntm_rules import beverage_excise_check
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
    unit: Literal["kg", "pcs", "l", "l_pure", "m2", "m3", "t"]
    percent: float | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def check_percent(self):
        if (self.kind == "specific") != (self.percent is None):
            raise ValueError("Процент задаётся только для комбинированной пошлины")
        return self

    def label(self):
        unit = {"kg":"кг", "pcs":"шт.", "l":"л", "l_pure":"л 100% спирта", "m2":"м²", "m3":"м³", "t":"т"}[self.unit]
        amount = str(self.amount).removesuffix(".0").replace(".", ",") + f" {self.currency}/{unit}"
        if self.percent is None:
            return amount
        join = {"combined_add":"плюс", "combined_max":"но не менее", "combined_min":"но не более"}[self.kind]
        return str(self.percent).removesuffix(".0").replace(".", ",") + f" % {join} {amount}"


class MotorhomeRow(NamedTuple):
    lower_cm3: int
    upper_cm3: int
    page: int
    external_charging: bool | None = None  # None for combustion-only vehicles.


# Physical pages of the pinned chapter 87; the lower displacement bound is exclusive.
_MOTORHOME_ROWS = {
    "8703221091": MotorhomeRow(1000, 1500, 27), "8703231100": MotorhomeRow(1500, 3000, 28),
    "8703403091": MotorhomeRow(1000, 1500, 36, False), "8703405101": MotorhomeRow(1500, 3000, 38, False),
    "8703603091": MotorhomeRow(1000, 1500, 54, True), "8703605101": MotorhomeRow(1500, 3000, 56, True),
}


_BEET_REFINING_HALF = {"1701121001": 1, "1701121009": 2}
_BEET_PDF = "dfd21c0be4bad3d6306a8298a20ad4ff6df4f4a207bbae82236a89772136ea36"
_BEET_SOURCE = "https://eec.eaeunion.org/comission/department/catr/ett/ru.2022/ru.17_2022_08.03.2026.pdf"


class BeetSugarPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    net_kg: float = Field(gt=0, strict=True)
    polarization: float = Field(gt=0, lt=99.5, strict=True)
    product_confirmed: bool = Field(strict=True)


class LocalQuoteRequest(PaymentQuoteRequest):
    # Local receipt inputs must also serialize as finite JSON values.
    model_config = ConfigDict(allow_inf_nan=False)

    sugar_preview: BeetSugarPreview | None = None
    compare_motorhome_duty: bool = Field(default=False, strict=True)
    motorhome_configuration_confirmed: bool | None = Field(default=None, strict=True)
    external_charging: bool | None = Field(default=None, strict=True)
    customs_fee_basis: Literal[
        "unconfirmed", "ordinary_single_line_import", "annex1_single_line_import", "other_declaration"
    ] = "unconfirmed"
    operation_date: date | None = None
    vehicle_is_new: bool | None = Field(default=None, strict=True)
    engine_volume: int | None = Field(default=None, gt=0, strict=True)
    vehicle_category_m1: bool | None = Field(default=None, strict=True)
    engine_power_kw: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    vehicle_powertrain: Literal["unknown", "combustion", "electric", "series_hybrid", "other_hybrid"] = "unknown"
    electric_motor_30min_kw: list[Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)]] | None = Field(default=None, min_length=1)
    formula: LocalDutyFormula | None = None
    fx_date: date | None = None
    manual_fx: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def check_piece_count(cls, data):
        if not isinstance(data, dict):
            return data
        formula = data.get("formula")
        unit = formula.get("unit") if isinstance(formula, dict) else getattr(formula, "unit", None)
        if unit != "pcs":
            return data
        # Check decimal text before float conversion can round a fraction to an integer.
        try:
            count = Decimal(str(data.get("extra_quantity")))
        except InvalidOperation:
            raise ValueError("Укажите целое положительное количество в штуках") from None
        if not count.is_finite() or not 0 < count <= 2**53 - 1 or count != count.to_integral_value():
            raise ValueError("Укажите целое положительное количество в штуках")
        return data

    @field_validator("manual_fx", mode="before")
    @classmethod
    def finite_exchange_rates(cls, rates):
        if not isinstance(rates, dict) or any(k not in {"USD","EUR","CNY"} or isinstance(v,bool)
                or not isinstance(v,(int,float)) or not isfinite(v) or v <= 0 for k,v in rates.items()):
            raise ValueError("Укажите положительный курс за единицу валюты")
        return rates

    @model_validator(mode="after")
    def check_inputs(self):
        if self.electric_motor_30min_kw is not None and self.vehicle_powertrain not in {"electric", "series_hybrid", "other_hybrid"}:
            raise ValueError("Для 30-минутной мощности укажите электрическую или гибридную установку")
        if self.formula and self.duty_rate is not None:
            raise ValueError("Укажите одну форму ставки")
        required = {self.invoice_currency.strip().upper()}
        if self.formula:
            required.add(self.formula.currency)
            if self.formula.unit == "l_pure" and (self.extra_quantity is None or self.extra_quantity <= 0):
                raise ValueError("Укажите документированный объём в литрах 100% спирта")
        if self.sugar_preview:
            half = _BEET_REFINING_HALF.get(self.hs_code.replace(" ", ""))
            if not half or not self.sugar_preview.product_confirmed:
                raise ValueError("Подтвердите по документам твёрдый свекловичный сахар-сырец без добавок для рафинирования")
            if not self.operation_date or half != (1 if self.operation_date.month <= 6 else 2):
                raise ValueError("Дата операции должна приходиться на полугодие выбранного кода")
            if self.fx_date != self.operation_date:
                raise ValueError("Укажите ручной курс доллара США на дату операции")
            if self.formula or self.duty_rate is not None or self.compare_motorhome_duty:
                raise ValueError("Для сверки весовой ставки выберите одну форму расчёта")
            if self.extra_quantity is not None or (self.net_weight_kg is not None and self.net_weight_kg != self.sugar_preview.net_kg):
                raise ValueError("Проверьте документированную массу нетто в килограммах")
            required.add("USD")
        if self.compare_motorhome_duty:
            scope = _MOTORHOME_ROWS.get(self.hs_code.replace(" ", ""))
            if scope is None or self.vehicle_is_new is not True or self.quantity != 1:
                raise ValueError("Для сравнения укажите один новый автомобиль для проживания в проверенной позиции ЕТТ")
            if self.engine_volume is None or not scope.lower_cm3 < self.engine_volume <= scope.upper_cm3:
                raise ValueError(f"Для этой позиции нужен документированный объём двигателя свыше {scope.lower_cm3} и не более {scope.upper_cm3} см³")
            if scope.external_charging is not None:
                if self.motorhome_configuration_confirmed is not True or self.vehicle_powertrain != "other_hybrid":
                    raise ValueError("Подтвердите по документам жилое оборудование и совместный привод от искрового ДВС и электродвигателей")
                if self.external_charging is not scope.external_charging:
                    raise ValueError("Сверьте возможность зарядки от внешнего источника с выбранной позицией ЕТТ")
                if self.engine_power_kw is None or self.electric_motor_30min_kw is None:
                    raise ValueError("Укажите мощность ДВС и 30-минутную мощность каждого тягового электродвигателя")
                electric = sum(Decimal(str(kw)) for kw in self.electric_motor_30min_kw)
                if Decimal(str(self.engine_power_kw)) <= electric:
                    raise ValueError("Для этой позиции мощность ДВС должна превышать сумму 30-минутных мощностей тяговых электродвигателей")
            elif self.vehicle_powertrain not in {"unknown", "combustion"} or self.external_charging is True:
                raise ValueError("Для этой позиции требуется только поршневой ДВС с искровым зажиганием")
            if self.formula is not None or self.duty_rate is not None:
                raise ValueError("Сравнение печатных альтернатив и ручная ставка выбираются отдельно")
            if self.operation_date is None or self.fx_date != self.operation_date:
                raise ValueError("Укажите дату операции и ручной курс на эту же дату")
            required.add("EUR")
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


def describe_beverage_excise(req: LocalQuoteRequest, result: PaymentQuoteResponse) -> None:
    if result.status == "EMBARGO":
        return
    check = beverage_excise_check(result.hs_code, req.operation_date)
    if not check or check["status"] != "SOURCE_GAP":
        return
    excise = next(item for item in result.line_items if item.code == "excise")
    if req.excise is None:
        excise.amount_rub = None
        excise.rate_label = None
        excise.status = "manual_review_required"
        excise.reason = check["basis"]
    else:
        excise.reason = "Сумма акциза введена вручную. " + check["basis"]
    if result.legal_basis is not None:
        result.legal_basis["excise"] = excise.reason
    result.sources.append({"component": "beverage_excise", **check, "verified_rate": False})
    result.total_partial_rub = round(sum(item.amount_rub for item in result.line_items if item.amount_rub is not None), 2)
    result.total_payable_rub = None
    result.status = "REVIEW_REQUIRED"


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


def hybrid_power_condition(store: TnvedRecoveryStore, code: str) -> bool | None:
    item = store.lookup(code)
    if not item or not item.get("parent_id"):
        return None
    qualifier = "у которых мощность двигателя внутреннего сгорания больше максимальной 30-минутной мощности электрического двигателя"
    if item["label"] == qualifier:
        return True
    if item["label"] == "прочие":
        siblings = store.children(item["parent_id"])
        if {row["label"] for row in siblings} == {qualifier, "прочие"}:
            return False
    return None


def excludes_m1_category(store: TnvedRecoveryStore, code: str) -> bool:
    if not code.startswith("870380"):
        return False
    node = store.lookup(code)
    if not node or node["label"] != "прочие" or not node["parent_id"]:
        return False
    siblings = {s["label"] for s in store.children(node["parent_id"])}
    return siblings == {"легковые автомобили категории M1 или M1G", "прочие"}


def describe_m1_power(req: LocalQuoteRequest, result: PaymentQuoteResponse, greater_ice: bool | None) -> str:
    """Choose the documented power measure, without selecting a fee coefficient."""
    kind = req.vehicle_powertrain
    if kind == "unknown":
        return " Для категории М1 укажите мощность двигателя в кВт по документам." if req.engine_power_kw is None else ""
    prefixes = {
        "combustion": ("87032", "87033"),
        "electric": ("870380",),
        "series_hybrid": ("870380",),
        "other_hybrid": ("870340", "870350", "870360", "870370"),
    }
    if (not result.hs_code.startswith(prefixes[kind])
            or (kind == "series_hybrid" and result.hs_code in {"8703800003", "8703800004"})):
        return " Сверьте тип привода и выбранный код по документам автомобиля."
    values = []
    if kind in {"combustion", "other_hybrid"}:
        if req.engine_power_kw is None:
            return " Укажите документированную мощность ДВС в кВт."
        values.append(req.engine_power_kw)
    if kind != "combustion":
        if req.electric_motor_30min_kw is None:
            return " Нужна максимальная 30-минутная мощность каждого тягового электродвигателя по документам."
        values.extend(req.electric_motor_30min_kw)
    electric = [Decimal(str(value)) for value in req.electric_motor_30min_kw or []]
    if kind == "other_hybrid" and greater_ice is not None:
        ice = Decimal(str(req.engine_power_kw))
        # Chapter 87, additional EAEU note 9 sums the documented traction motor powers.
        if (ice > sum(electric)) != greater_ice:
            return " Сверьте соотношение мощности ДВС и электрической тяги с условием выбранной ветви ТН ВЭД."
    power = sum(Decimal(str(value)) for value in values)
    shown = format(power, "f")
    if "." in shown:
        shown = shown.rstrip("0").rstrip(".")
    result.assumptions.append(PaymentQuoteAssumption(key="recycling_power_basis_kw",
        label="Мощность для сверки строки утильсбора", value=shown.replace(".", ",") + " кВт"))
    if kind in {"electric", "series_hybrid"}:
        return " Для сверки взята сумма максимальных 30-минутных мощностей тяговых электродвигателей."
    if kind == "other_hybrid":
        return " Для сверки сложены мощность ДВС и максимальные 30-минутные мощности тяговых электродвигателей."
    return " Для сверки взята документированная мощность ДВС."


def describe_vehicle_fee(req: LocalQuoteRequest, result: PaymentQuoteResponse, greater_ice: bool | None = None, *, excludes_m1: bool = False) -> None:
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
    elif req.operation_date > date(2026, 12, 1):
        timing = "Для даты после 01.12.2026 требуется сверить редакцию."
        source_status = "AFTER_REVIEW_DATE"
    else:
        timing = "Сверьте редакцию и коэффициент на дату операции."
        if req.vehicle_category_m1 is None:
            timing += " Уточните по документам, относится ли ТС к категории М1."
        elif req.vehicle_category_m1 and excludes_m1:
            timing += " Сверьте указанную категорию М1 с выбранной ветвью «прочие» вне категории M1 или M1G."
        elif req.vehicle_category_m1:
            timing += describe_m1_power(req, result, greater_ice)
        source_status = "ON_OR_AFTER_AMENDMENT"
    missing = " Уточните, новое ли транспортное средство." if req.vehicle_is_new is None else ""
    reason = f"{timing}{missing} В локальном профиле отсутствует подтверждённый коэффициент."
    if req.vehicle_category_m1 is not None:
        result.assumptions.append(PaymentQuoteAssumption(key="declared_vehicle_m1",
            label="Категория по данным пользователя", value="М1" if req.vehicle_category_m1 else "Другая категория"))
    if req.engine_power_kw is not None and req.vehicle_powertrain not in {"electric", "series_hybrid"}:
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
    if req.vehicle_powertrain != "unknown":
        result.sources[-1]["power_locator"] = "Изменения к ПП РФ № 1291, п. 2 подп. б, сноска 2, PDF с. 15"
    result.total_partial_rub = round(sum(x.amount_rub for x in result.line_items if x.amount_rub is not None), 2)
    result.status = "REVIEW_REQUIRED"
    result.total_payable_rub = None


def compare_motorhome_alternatives(req: LocalQuoteRequest, result: PaymentQuoteResponse, rate: dict | None) -> None:
    """Show both arithmetic alternatives, keeping them out of payable duty and downstream taxes."""
    display = (rate or {}).get("display") or {}
    code = result.hs_code
    scope = _MOTORHOME_ROWS.get(code)
    if (not scope or not rate or rate.get("hs_code") != code or rate.get("legal_status") != "UNVERIFIED"
            or rate.get("pdf_sha256") != "4c705ac9b62fd54b57ff40bb6aa88c17e2109a3bf3d00e706ded973e74071016"
            or rate.get("page_number") != scope.page or display.get("unit") != "шт" or display.get("note") or display.get("limitation")):
        raise HTTPException(503, "Нужна проверенная строка сохранённой редакции ЕТТ для сравнения сумм.")
    number = r"(\d+(?:,\d+)?)"
    match = re.fullmatch(number + r" %, либо " + number + r" %, но не менее " + number
                         + r" евро за 1 см³ объема двигателя, в зависимости от того, какая из исчисленных сумм таможенной пошлины ниже",
                         display.get("text", ""))
    raw = " ".join(rate.get("original_duty_text", "").split())
    # The PDF extractor either lifts the superscript onto a separate line or keeps it on the unit.
    inline_exponent = " евро за 1 см³ объема двигателя" in raw
    prefix, unit = ("", "см³") if inline_exponent else ("3 ", "см")
    raw_match = re.fullmatch(number + r", либо " + number + r", но не менее " + prefix + number
                             + " евро за 1 " + unit + " объема двигателя, в зависимости от того, какая из исчисленных сумм таможенной пошлины ниже", raw)
    if not match or not raw_match or match.groups() != raw_match.groups():
        raise HTTPException(503, "Не удалось сверить формулу двух альтернатив с сохранённой строкой ЕТТ.")
    first_percent, second_percent, eur_per_cm3 = (Decimal(n.replace(",", ".")) for n in match.groups())
    value_rub = Decimal(str(req.customs_value)) * Decimal(str(req.manual_fx.get(req.invoice_currency.strip().upper(), 1)))
    first = value_rub * first_percent / 100
    second_percent_amount = value_rub * second_percent / 100
    volume_floor = eur_per_cm3 * req.engine_volume * Decimal(str(req.manual_fx["EUR"]))
    second = max(second_percent_amount, volume_floor)
    # Compare unrounded values. Two decimal places are only for display and the receipt.
    result.sources.append({"component": "motorhome_duty_comparison", "name": "Сравнение по строке ЕТТ",
        "url": rate["source_url"] + f"#page={rate['page_number']}", "pdf_sha256": rate["pdf_sha256"], "page": rate["page_number"],
        "rate_text": display["text"], "legal_status": rate["legal_status"], "verified_rate": False,
        "first_rub": format(first, ".2f"), "second_percent_rub": format(second_percent_amount, ".2f"),
        "volume_floor_rub": format(volume_floor, ".2f"), "second_rub": format(second, ".2f"),
        "lower_rub": format(min(first, second), ".2f"),
        "chosen": "equal" if first == second else "first" if first < second else "second"})


def describe_beet_sugar(req: LocalQuoteRequest, result: PaymentQuoteResponse, rate: dict | None) -> None:
    """Check the physical row before using its printed USD amount and weight basis."""
    display = (rate or {}).get("display") or {}
    label = "250 долларов США за 1000 кг"
    if (not rate or rate.get("hs_code") != result.hs_code or result.hs_code not in _BEET_REFINING_HALF
            or rate.get("source_url") != _BEET_SOURCE or rate.get("pdf_sha256") != _BEET_PDF
            or rate.get("page_number") != 2 or rate.get("legal_status") != "UNVERIFIED"
            or " ".join(rate.get("original_duty_text", "").split()) != label or display.get("text") != label
            or display.get("unit") != "–" or display.get("note") or display.get("limitation")):
        raise HTTPException(503, "Не удалось сверить ставку за 1000 кг с сохранённой строкой ЕТТ.")
    facts = req.sugar_preview
    net = Decimal(str(facts.net_kg))
    usd = net * Decimal(250) / Decimal(1000)
    rub = usd * Decimal(str(req.manual_fx["USD"]))
    result.sources.append({"component": "beet_sugar_weight_preview", "name": "Сверка суммы по массе нетто",
        "url": _BEET_SOURCE + "#page=2", "notes_url": _BEET_SOURCE + "#page=1", "pdf_sha256": _BEET_PDF,
        "page": 2, "legal_status": "UNVERIFIED", "verified_rate": False, "rate_text": label,
        "net_kg": facts.net_kg, "amount_usd": format(usd, ".2f"), "amount_rub": format(rub, ".2f")})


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


def pilot_payment_router(catalog: Path, check_snapshot: Callable[[], None], scratch_db: Path, saved_rate: Callable[[str], dict]) -> APIRouter:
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
            payload = req.model_dump(exclude={"sugar_preview", "compare_motorhome_duty", "motorhome_configuration_confirmed", "external_charging", "vehicle_powertrain", "electric_motor_30min_kw", "customs_fee_basis", "manual_fx", "fx_date", "formula", "operation_date", "vehicle_category_m1", "engine_power_kw"}, exclude_none=True)
            payload["hs_code"] = code
            f = req.formula
            rule = None
            if f:
                # Both volume bases use the explicitly supplied extra quantity. The engine
                # accepts a litre operand; preserve the chosen basis in the response label.
                engine_unit = "l" if f.unit == "l_pure" else f.unit
                rule = _FallbackDutyRule(code, f.kind, f.percent, f.amount, f.currency, engine_unit)
            try:
                result = build_payment_quote(payload, preview_rule=rule, preview_rates={"RUB": 1.0, **req.manual_fx})
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            describe_declaration_fee(req, result)
            describe_beverage_excise(req, result)
            greater_ice = hybrid_power_condition(store, code) if req.vehicle_powertrain == "other_hybrid" else None
            describe_vehicle_fee(req, result, greater_ice, excludes_m1=bool(req.vehicle_category_m1 and excludes_m1_category(store, code)))
            if f:
                for item in result.line_items:
                    if item.code == "duty" and item.status == "manual_override":
                        item.rate_label = f.label()
            # A pinned ETT row documents the reference edition. A manual calculation
            # must keep its own rate and status when that reference changes.
            rate = saved_rate(code)["rate"]
            if rate:
                result.sources.append({
                    "component": "ett_reference", "name": "Справочная строка ЕТТ",
                    **{key: rate[key] for key in ("hs_code", "source_revision", "pdf_sha256", "source_url",
                                                 "page_number", "line_number", "original_duty_text",
                                                 "original_supplementary_unit", "legal_status", "syntax_status")},
                    **({"display": rate["display"]} if "display" in rate else {}),
                    "verified_rate": False,
                })
            if req.compare_motorhome_duty and result.status != "EMBARGO":
                if _MOTORHOME_ROWS[code].external_charging is not None and greater_ice is not True:
                    raise HTTPException(503, "Требуется проверить условие мощности выбранной ветви справочника.")
                compare_motorhome_alternatives(req, result, rate)
            if req.sugar_preview and result.status != "EMBARGO":
                describe_beet_sugar(req, result, rate)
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
