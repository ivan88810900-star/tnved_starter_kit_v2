import { parseManualDutyPercent } from '../../utils/dutyRate';
import React from 'react';
import { initialLocalInputs, LocalQuoteInputs, localQuoteFields, type InvoiceMeasure } from './LocalQuoteInputs';
import { Calculator } from 'lucide-react';
import { QuoteTariffReference, LocalQuoteComparison, feeBasisLabels, powertrainLabels, type FeeBasis, type VehiclePowertrain, invoiceQuoteProof, recheckInvoiceReceipt, saveQuoteFile, type InvoiceQuoteContext, type MeasureSource, type Receipt } from './LocalQuoteComparison';
import {
  fetchPaymentQuote,
  type PaymentLineStatus,
  type PaymentQuoteLineItem,
  type PaymentQuoteResponse,
} from '../../api/paymentQuote';
import { getUserFacingApiError } from '../../api/error';

const STATUS_LABELS: Record<PaymentLineStatus, string> = {
  applied: 'Рассчитано',
  not_applicable: 'Не применяется',
  manual_override: 'Вручную',
  manual_review_required: 'Ручная проверка',
  unknown: 'Не определено',
  not_configured: 'Нет данных',
  embargo: 'Эмбарго',
};

const STATUS_CLASS: Record<PaymentLineStatus, string> = {
  applied: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  not_applicable: 'bg-slate-50 text-slate-600 border-slate-200',
  manual_override: 'bg-blue-50 text-blue-800 border-blue-200',
  manual_review_required: 'bg-amber-50 text-amber-900 border-amber-200',
  unknown: 'bg-orange-50 text-orange-900 border-orange-200',
  not_configured: 'bg-gray-50 text-gray-700 border-gray-200',
  embargo: 'bg-red-50 text-red-800 border-red-200',
};

const WARNING_CLASS = {
  info: 'border-blue-200 bg-blue-50 text-blue-800',
  warning: 'border-amber-200 bg-amber-50 text-amber-900',
  error: 'border-red-200 bg-red-50 text-red-800',
} as const;

function formatRub(value: number | null | undefined): string {
  if (value == null) return '—';
  return `${value.toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ₽`;
}

function formatRateLabel(raw?: string | null): string | null {
  if (!raw?.trim()) return null;
  return raw.trim().replace(/^(\d+(?:[.,]\d+)?)\s*%$/, (_, amount: string) =>
    amount.replace(/\.0$/, '').replace('.', ',') + ' %');
}

function LineAmount({ item }: { item: PaymentQuoteLineItem }) {
  const uncertain = ['manual_review_required', 'unknown', 'not_configured'].includes(item.status);
  if (uncertain) {
    return (
      <span className="font-mono text-sm font-semibold text-amber-800" title="Сумма не определена">
        —
      </span>
    );
  }
  return <span className="font-mono text-sm font-semibold text-gray-900">{formatRub(item.amount_rub)}</span>;
}

type Props = {
  hsCode: string;
  description?: string;
  className?: string;
  localPreview?: boolean;
  invoiceMeasure?: InvoiceMeasure;
  invoiceContext?: InvoiceQuoteContext;
};

export const SmartPaymentsBlock: React.FC<Props> = ({ hsCode, description, className, localPreview = false, invoiceMeasure, invoiceContext }) => {
  const [customsValue, setCustomsValue] = React.useState(localPreview ? '' : '100000');
  const [formula, setFormula] = React.useState(initialLocalInputs);
  const beverage = localPreview && ['2009611007','2204219800'].includes(hsCode);
  const [manualExcise, setManualExcise] = React.useState('');
  const [manualDuty, setManualDuty] = React.useState('');
  const [currency, setCurrency] = React.useState('RUB');
  const sugarSeason = hsCode === '1701121001' ? 'с 1 января по 30 июня' : hsCode === '1701121009' ? 'с 1 июля по 31 декабря' : undefined;
  const motorhomeRange = ['8703221091','8703403091','8703603091'].includes(hsCode) ? '1 001–1 500'
    : ['8703231100','8703405101','8703605101'].includes(hsCode) ? '1 501–3 000' : undefined;
  const compareHybrid = Boolean(motorhomeRange && /^8703(?:40|60)/.test(hsCode) && formula.mode === 'motorhome');
  const [hybridConfiguration, setHybridConfiguration] = React.useState(false);
  const [externalCharging, setExternalCharging] = React.useState('');
  const vehicle = localPreview && /^87(?:0[1-5]|11)/.test(hsCode);
  const [vehicleAge, setVehicleAge] = React.useState('');
  const [engineVolume, setEngineVolume] = React.useState('');
  const [categoryM1, setCategoryM1] = React.useState('');
  const [powertrain, setPowertrain] = React.useState<VehiclePowertrain>('unknown');
  const [motorPowers, setMotorPowers] = React.useState('');
  const powerDetails = localPreview && hsCode.startsWith('8703') && (categoryM1 === 'm1' || compareHybrid);
  const electricInput = powerDetails && ['electric', 'series_hybrid', 'other_hybrid'].includes(powertrain);
  const iceInput = !electricInput || powertrain === 'other_hybrid';
  const [powerKw, setPowerKw] = React.useState('');
  const [feeBasis,setFeeBasis] = React.useState<FeeBasis>('unconfirmed');
  const [operationDate, setOperationDate] = React.useState('');
  const [country, setCountry] = React.useState('');
  const [quantity, setQuantity] = React.useState('');
  const [liveAnimalBreedingStatus, setLiveAnimalBreedingStatus] = React.useState<
    'breeding' | 'non_breeding' | 'unknown'
  >('unknown');
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [receipt, setReceipt] = React.useState<Receipt>();
  const [quote, setQuote] = React.useState<PaymentQuoteResponse | null>(null);
  const [comparisonVersion, resetComparison] = React.useReducer(n => n + 1, 0);
  const mounted = React.useRef(false);
  React.useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  async function downloadReceipt() {
    if (!receipt || loading) return;
    if (invoiceContext) {
      setLoading(true);
      try {
        await recheckInvoiceReceipt(invoiceContext, receipt);
      } catch (reason) {
        if (!mounted.current) return;
        setReceipt(undefined);
        setQuote(null);
        resetComparison();
        setError(reason instanceof Error ? reason.message : 'Сверьте строку инвойса перед сохранением.');
        return;
      } finally {
        if (mounted.current) setLoading(false);
      }
    }
    if (mounted.current) saveQuoteFile(receipt,'Tariff-'+receipt.inputs.hs_code+'-расчёт.json');
  }
  const isLiveAnimalCode = /^010[2-5]\d{6}$/.test(hsCode.replace(/\D/g, ''));

  const loadQuote = React.useCallback(async () => {
    const rawValue = customsValue.trim().replace(/\s/g, '').replace(',', '.');
    const value = Number(rawValue);
    if (!Number.isFinite(value) || value <= 0 || (localPreview && !/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(rawValue))) {
      setError('Укажите таможенную стоимость больше 0.');
      return;
    }
    setLoading(true);
    setReceipt(undefined);
    setError(null);
    try {
      const qty = quantity.trim().replace(',', '.');
      if (localPreview && qty && (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(qty)
          || !Number.isFinite(Number(qty)) || Number(qty) <= 0 || Number(qty) > Number.MAX_SAFE_INTEGER)) {
        throw new Error('Проверьте количество товара.');
      }
      if (vehicle && engineVolume !== '' && (!/^\d+$/.test(engineVolume)
          || Number(engineVolume) < 1 || !Number.isSafeInteger(Number(engineVolume)))) {
        throw new Error('Укажите рабочий объём двигателя в целых кубических сантиметрах.');
      }
      const power = iceInput ? powerKw.trim().replace(',', '.') : '';
      const motorValues = electricInput && motorPowers.trim()
        ? motorPowers.trim().split(/\r?\n/).map(v => v.trim().replace(',', '.')) : [];
      if (motorValues.some(v => !/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(v) || !Number.isFinite(Number(v)) || Number(v) <= 0)) {
        throw new Error('Укажите положительную 30-минутную мощность каждого тягового электродвигателя на отдельной строке.');
      }
      if (vehicle && power && (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(power)
          || !Number.isFinite(Number(power)) || Number(power) <= 0)) {
        throw new Error('Укажите положительную мощность двигателя в кВт.');
      }
      const excise = beverage ? manualExcise.trim().replace(',', '.') : '';
      if (excise && (!/^\d+(?:\.\d{1,2})?$/.test(excise) || !Number.isSafeInteger(Math.round(Number(excise) * 100)))) {
        throw new Error('Укажите неотрицательную сумму акциза в рублях и копейках.');
      }
      const payload = {
        ...(excise !== '' && {excise: Number(excise)}),
        hs_code: hsCode,
        ...(localPreview && {operation_date: operationDate || null, customs_fee_basis: feeBasis}),
        ...(vehicle && {vehicle_is_new: vehicleAge ? vehicleAge === 'new' : null,
          engine_volume: engineVolume ? Number(engineVolume) : null,
          ...(powerDetails && powertrain !== 'unknown' && {vehicle_powertrain:powertrain}),
          ...(compareHybrid && {motorhome_configuration_confirmed: hybridConfiguration,
            external_charging: externalCharging === '' ? null : externalCharging === 'yes'}),
          ...(motorValues.length > 0 && {electric_motor_30min_kw:motorValues.map(Number)}),
          vehicle_category_m1: categoryM1 ? categoryM1 === 'm1' : null,
          engine_power_kw: power ? Number(power) : null}),
        ...(localPreview ? localQuoteFields(formula, currency, ['specific','motorhome','sugar'].includes(formula.mode) ? undefined : parseManualDutyPercent(manualDuty)) : {}),
        customs_value: value,
        invoice_currency: currency.trim().toUpperCase() || 'RUB',
        country: country.trim().toUpperCase() || null,
        description: description?.trim() || null,
        quantity: quantity.trim() ? parseFloat(quantity.replace(',', '.')) : null,
        live_animal_breeding_status: isLiveAnimalCode ? liveAnimalBreedingStatus : null,
      };
      const result = await fetchPaymentQuote(payload);
      if (import.meta.env.DEV && result.warnings.length > 0) {
        console.warn('[SmartPayments]', result.warnings);
      }
      if (localPreview) {
        const source: MeasureSource = ['percent','motorhome'].includes(formula.mode) ? 'unused' : formula.measureConfirmed ? 'invoice' : 'manual';
        const proof = invoiceContext ? await invoiceQuoteProof(invoiceContext, payload, source) : undefined;
        setReceipt({format:'tariff.local-quote.v1',status:'Предварительный расчёт',invoice_line:invoiceContext?.line??null,
          ...(invoiceContext && {invoice_ref:invoiceContext.reference,invoice_proof:proof,measure_source:source}),inputs:payload,result});
      }
      setQuote(result);
    } catch (e: unknown) {
      setQuote(null);
      setError(getUserFacingApiError(e, 'Не удалось получить расчёт платежей.'));
    } finally {
      setLoading(false);
    }
  }, [hsCode, localPreview, formula, manualDuty, beverage, manualExcise, customsValue, currency, country, quantity, description, vehicle, operationDate, feeBasis, invoiceContext, vehicleAge, engineVolume, categoryM1, compareHybrid, hybridConfiguration, externalCharging, powerKw, powerDetails, powertrain, motorPowers, electricInput, iceInput, isLiveAnimalCode, liveAnimalBreedingStatus]);

  React.useEffect(() => {
    setQuote(null);
    setError(null);
    setHybridConfiguration(false);
    setExternalCharging('');
    setFormula(current => current.mode === 'sugar' || (current.mode === 'motorhome' && !motorhomeRange) ? initialLocalInputs : current);
    if (!localPreview) void loadQuote();
  }, [hsCode, localPreview]); // eslint-disable-line react-hooks/exhaustive-deps -- пересчёт при смене кода

  return (
    <div className={`space-y-4 ${className ?? ''}`}>
      <div className="rounded-xl border border-blue-100 bg-gradient-to-br from-blue-50 to-white px-4 py-4">
        <div className="mb-3 flex items-center gap-2">
          <Calculator className="h-5 w-5 text-blue-700" aria-hidden />
          <h3 className="text-sm font-bold uppercase tracking-wide text-blue-800">Расчёт платежей</h3>
        </div>
        <p className="mb-4 text-xs text-slate-600">
          {localPreview ? 'Ставка из справочника не подставляется автоматически. Для предварительного расчёта введите ставку и, при необходимости, курс на выбранную дату.'
            : 'Пошлина, НДС, таможенный сбор и акциз по указанной таможенной стоимости.'}
        </p>

        <fieldset disabled={localPreview && loading} onChange={localPreview ? () => { setQuote(null); setError(null); } : undefined}>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <label className="block text-xs">
              <span className="mb-1 block font-medium text-slate-700">Таможенная стоимость</span>
              <input
                type="text"
                inputMode="decimal"
                value={customsValue}
                onChange={(e) => setCustomsValue(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </label>
            <label className="block text-xs">
              <span className="mb-1 block font-medium text-slate-700">Валюта</span>
              <select
                aria-label="Валюта инвойса"
                value={currency}
                onChange={(e) => setCurrency(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              >
                <option value="RUB">RUB</option>
                <option value="USD">USD</option>
                <option value="EUR">EUR</option>
                <option value="CNY">CNY</option>
              </select>
            </label>
            {localPreview && <>
              <label className="block text-xs">Дата операции<input type="date" className="cc-input mt-1 block" value={operationDate} onChange={e=>setOperationDate(e.target.value)} /></label>
              <label className="block text-xs">Основание для таможенного сбора<select className="cc-input mt-1 block" value={feeBasis}
                onChange={e=>setFeeBasis(e.target.value as typeof feeBasis)}>
                {(Object.keys(feeBasisLabels) as FeeBasis[]).map(basis => <option key={basis} value={basis}>{feeBasisLabels[basis]}</option>)}
              </select></label>
              {feeBasis === 'annex1_single_line_import' && <p className="text-xs sm:col-span-2">Подтвердите по документам коммерческий ввоз в РФ по обычной декларации на товары. Для случаев пунктов 8–10 выберите другую процедуру.</p>}
            </>}
            {beverage && <details className="text-xs"><summary>Ручной ввод акциза</summary>
              <label className="mt-2 block">Сумма акциза по вашим данным, ₽
                <input className="cc-input mt-1 block" inputMode="decimal" value={manualExcise} onChange={e => setManualExcise(e.target.value)} />
              </label>
              <p>Оставьте пустым, если сумма неизвестна. Введённая сумма используется только в предварительном расчёте.</p>
            </details>}
            {localPreview && <LocalQuoteInputs data={formula} invoice={currency} set={next => { setQuote(null); setError(null); setFormula(next); }} source={invoiceMeasure} motorhomeRange={motorhomeRange} sugarSeason={sugarSeason} />}
            {localPreview && !['specific','motorhome','sugar'].includes(formula.mode) && <label className="block text-xs">
              <span className="mb-1 block font-medium text-slate-700">Ручная ставка пошлины, %</span>
              <input inputMode="decimal" value={manualDuty} onChange={e => setManualDuty(e.target.value)}
                placeholder="Например, 7,55" className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm" />
            </label>}
            <label className="block text-xs">
              <span className="mb-1 block font-medium text-slate-700">Страна (ISO-2)</span>
              <input
                type="text"
                maxLength={2}
                placeholder="CN"
                value={country}
                onChange={(e) => setCountry(e.target.value.toUpperCase())}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm uppercase"
              />
            </label>
            <label className="block text-xs">
              <span className="mb-1 block font-medium text-slate-700">Количество</span>
              <input
                type="text"
                inputMode="decimal"
                placeholder="1"
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </label>
          </div>

          {vehicle && <details className="mt-3">
            <summary className="cursor-pointer">{formula.mode === 'motorhome' ? 'Данные транспортного средства для сравнения пошлин и проверки утилизационного сбора' : 'Данные транспортного средства для проверки утилизационного сбора'}</summary>
            <div className="mt-2 grid gap-2 sm:grid-cols-3">
              <label>Состояние ТС по документам<select className="cc-input block" value={vehicleAge} onChange={e => setVehicleAge(e.target.value)}>
                <option value="">Не указано</option><option value="new">Новое</option><option value="used">Бывшее в употреблении</option>
              </select></label>
              <label>Категория ТС по документам<select className="cc-input block" value={categoryM1} onChange={e => {setCategoryM1(e.target.value); setPowertrain('unknown'); setPowerKw(''); setMotorPowers('');}}>
                <option value="">Не указана</option><option value="m1">М1</option><option value="other">Другая категория</option>
              </select></label>
              {compareHybrid && <>
                <label className="sm:col-span-2"><input type="checkbox" checked={hybridConfiguration}
                  onChange={e => setHybridConfiguration(e.target.checked)} /> По документам автомобиль оборудован для проживания, его приводят в движение искровой ДВС и тяговые электродвигатели</label>
                <label>Зарядка от внешнего источника по документам<select className="cc-input block" value={externalCharging} onChange={e => setExternalCharging(e.target.value)}>
                  <option value="">Не установлено</option><option value="yes">Предусмотрена</option><option value="no">Не предусмотрена</option>
                </select></label>
              </>}
              {powerDetails && <label>Тип силовой установки<select className="cc-input block" value={powertrain} onChange={e => {
                setPowertrain(e.target.value as VehiclePowertrain); setPowerKw(''); setMotorPowers('');
              }}>
                {(Object.keys(powertrainLabels) as VehiclePowertrain[]).map(v => <option key={v} value={v}>{powertrainLabels[v]}</option>)}
              </select></label>}
              {iceInput && <label>{powerDetails && powertrain !== 'unknown' ? 'Суммарная документированная мощность ДВС, кВт' : 'Мощность двигателя, кВт'}
                <input inputMode="decimal" className="cc-input block" value={powerKw} onChange={e => setPowerKw(e.target.value)} />
              </label>}
              {electricInput && <label>Максимальная 30-минутная мощность каждого тягового электродвигателя, кВт
                <textarea className="cc-input block" rows={2} value={motorPowers} onChange={e => setMotorPowers(e.target.value)} />
                <span className="text-xs">По одной величине на строку из ОТТС, СБКТС, заключения об оценке или ЭПТС.</span>
              </label>}
              <label>Рабочий объём двигателя, см³<input inputMode="numeric" className="cc-input block" value={engineVolume} onChange={e => setEngineVolume(e.target.value)}/></label>
            </div>
          </details>}
          {isLiveAnimalCode ? (
            <label className="mt-3 block text-xs">
              <span className="mb-1 block font-medium text-slate-700">Племенной статус животного</span>
              <select
                value={liveAnimalBreedingStatus}
                onChange={(e) =>
                  setLiveAnimalBreedingStatus(
                    e.target.value as 'breeding' | 'non_breeding' | 'unknown',
                  )
                }
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm sm:max-w-md"
              >
                <option value="unknown">Не подтверждён — требуется проверка</option>
                <option value="non_breeding">Неплеменное — подтверждено документами</option>
                <option value="breeding">Племенное — подтверждено документами</option>
              </select>
              <span className="mt-1 block text-[11px] text-slate-500">
                Для неоднозначных кодов 0102–0105 ставка и итог не считаются окончательными без этого факта.
              </span>
            </label>
          ) : null}
        </fieldset>

        <button
          type="button"
          onClick={() => void loadQuote()}
          disabled={loading}
          className="mt-3 rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        >
          {loading ? 'Расчёт…' : 'Рассчитать'}
        </button>
      </div>

      {error ? (
        <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">{error}</div>
      ) : null}

      {quote ? (
        <div className="space-y-4">
          <div className="overflow-x-auto rounded-xl border border-slate-200">
            <table className="w-full min-w-[480px] text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-4 py-2 font-semibold">Платёж</th>
                  <th className="px-4 py-2 font-semibold">Статус</th>
                  <th className="px-4 py-2 text-right font-semibold">Сумма</th>
                </tr>
              </thead>
              <tbody>
                {quote.line_items.map((item) => {
                  const unconfirmed = localPreview && item.status === 'manual_review_required';
                  const rateLabel = unconfirmed ? null : formatRateLabel(item.rate_label);
                  return (
                    <tr key={item.code} className="border-t border-slate-100">
                      <td className="px-4 py-3 align-top">
                        <p className="font-medium text-slate-900">{item.label}</p>
                        {rateLabel ? (
                          <p className="mt-0.5 text-[11px] text-slate-500">Ставка: {rateLabel}</p>
                        ) : null}
                        {item.reason.trim() ? (
                          <p className="mt-1 text-xs leading-relaxed text-slate-700">{item.reason}</p>
                        ) : null}
                        {localPreview && item.code === 'duty' && <QuoteTariffReference result={quote}/>}
                        {localPreview && item.code === 'excise' && (quote.sources ?? []).filter(s => s.component === 'beverage_excise').map(s =>
                          <details key="beverage-excise" className="mt-1 text-xs"><summary>Что уточнить по товару</summary>
                            <p>{String(s.next_question)}</p></details>)}
                        {localPreview && item.code === 'recycling_fee' && (quote.sources ?? []).filter(s => s.component === item.code
                          && typeof s.url === 'string' && s.url.startsWith('https://www.nalog.gov.ru/')).map(s =>
                          <div className="text-xs" key={String(s.url)}>
                            <a className="underline" href={String(s.url)} target="_blank" rel="noreferrer">{String(s.name)}</a>
                            {typeof s.amendment_url === 'string' && s.amendment_url.startsWith('https://publication.pravo.gov.ru/') && <>
                              {' · '}<a className="underline" href={s.amendment_url} target="_blank" rel="noreferrer">{typeof s.power_locator === 'string' ? 'ПП № 1713 · ' + s.power_locator : 'Постановление №1713, п. 2'}</a>
                            </>}
                          </div>)}
                        {localPreview && item.code === 'customs_fee' && (quote.sources ?? []).filter(s => s.component === item.code)
                          .flatMap(s => [s.url, s.amendment_url]).filter((url,i,all): url is string => typeof url === 'string'
                            && ['https://publication.pravo.gov.ru/document/0001202510250001','https://publication.pravo.gov.ru/document/0001202411290098'].includes(url)
                            && all.indexOf(url) === i).map(url => <a className="mr-2 text-xs underline" key={url} href={url} target="_blank" rel="noreferrer">
                              {url.endsWith('2510250001') ? 'ПП РФ № 1638' : 'ПП РФ № 1637'}</a>)}
                        {item.source.trim() ? (
                          <p className="mt-1 text-[11px] leading-relaxed text-slate-500">
                            Источник: {item.source}
                          </p>
                        ) : null}
                      </td>
                      <td className="px-4 py-3 align-top">
                        <span
                          className={`inline-flex rounded-full border px-2 py-0.5 text-[10px] font-semibold ${STATUS_CLASS[item.status]}`}
                        >
                          {STATUS_LABELS[item.status]}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right align-top">
                        <LineAmount item={item} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
              <tfoot className="border-t-2 border-slate-200 bg-slate-50">
                <tr>
                  <td colSpan={2} className="px-4 py-3 font-semibold text-slate-800">
                    Итого к уплате
                  </td>
                  <td className="px-4 py-3 text-right font-mono text-base font-bold text-slate-900">
                    {quote.total_payable_rub != null ? (
                      formatRub(quote.total_payable_rub)
                    ) : (
                      <span className="text-sm font-normal text-amber-800" title="Есть неопределённые строки">
                        не определено
                        {quote.total_partial_rub != null ? (
                          <span className="mt-1 block text-[11px] font-normal text-slate-500">
                            частичная сумма: {formatRub(quote.total_partial_rub)}
                          </span>
                        ) : null}
                      </span>
                    )}
                  </td>
                </tr>
              </tfoot>
            </table>
          </div>

          {localPreview && receipt && <button type="button" className="cc-btn-secondary"
            disabled={loading} onClick={()=>void downloadReceipt()}>Сохранить предварительный расчёт (JSON)</button>}
          {quote.warnings.length > 0 ? (
            <section aria-labelledby="payment-warnings-heading" className="space-y-2">
              <h4 id="payment-warnings-heading" className="text-sm font-semibold text-slate-800">
                Требуют внимания
              </h4>
              <ul className="space-y-2">
                {quote.warnings.map((warning, index) => (
                  <li
                    key={`${warning.code}-${index}`}
                    className={`rounded-lg border px-3 py-2 text-xs leading-relaxed ${WARNING_CLASS[warning.severity]}`}
                  >
                    {warning.message}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {localPreview && (quote.sources ?? []).filter(s => s.component === 'beet_sugar_weight_preview').map(s =>
            <section key="beet-weight" aria-label="Сверка пошлины по массе нетто">
              <h4 className="text-sm font-semibold">Сверка пошлины по массе нетто</h4>
              <p>{String(s.net_kg)} кг × {String(s.rate_text)} · {String(s.amount_usd)} USD · {formatRub(Number(s.amount_rub))}</p>
              <p className="text-xs">Справочно. Применимость ставки на дату операции требует подтверждения.{' '}
                <a className="underline" href={String(s.url)} target="_blank" rel="noreferrer">ЕТТ, группа 17, стр. 2</a>{' · '}
                <a className="underline" href={String(s.notes_url)} target="_blank" rel="noreferrer">Примечания к сахару-сырцу, стр. 1</a></p>
            </section>)}

          {localPreview && (quote.sources ?? []).filter(s => s.component === 'motorhome_duty_comparison').map(s =>
            <section aria-label="Сравнение двух сумм пошлины" key="motorhome-duty">
              <h4 className="text-sm font-semibold">Сравнение двух сумм пошлины</h4>
              <p className="text-xs">{String(s.rate_text)}</p>
              <dl className="mt-1 grid grid-cols-2 gap-1 text-sm">
                <dt>Первая сумма</dt><dd>{formatRub(Number(s.first_rub))}</dd>
                <dt>Процент во втором варианте</dt><dd>{formatRub(Number(s.second_percent_rub))}</dd>
                <dt>Минимум по объёму двигателя</dt><dd>{formatRub(Number(s.volume_floor_rub))}</dd>
                <dt>Вторая сумма с учётом минимума</dt><dd>{formatRub(Number(s.second_rub))}</dd>
                <dt>{s.chosen === 'equal' ? 'Суммы равны' : 'Меньшая сумма'}</dt><dd>{formatRub(Number(s.lower_rub))}</dd>
              </dl>
              <p className="mt-1 text-xs">Справочно. Применимость ставки на дату операции требует подтверждения.{' '}
                {typeof s.url === 'string' && s.url.startsWith('https://eec.eaeunion.org/') &&
                  <a className="underline" href={s.url} target="_blank" rel="noreferrer">ЕТТ, группа 87, стр. {String(s.page)}</a>}</p>
            </section>)}

          {quote.assumptions.length > 0 ? (
            <section aria-labelledby="payment-assumptions-heading">
              <h4 id="payment-assumptions-heading" className="text-sm font-semibold text-slate-800">
                Принято в расчёте
              </h4>
              <dl className="mt-2 grid gap-2 sm:grid-cols-2">
                {quote.assumptions.map((assumption) => (
                  <div key={assumption.key} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs">
                    <dt className="font-medium text-slate-700">{assumption.label}</dt>
                    <dd className="mt-0.5 text-slate-600">{assumption.value}</dd>
                  </div>
                ))}
              </dl>
            </section>
          ) : null}

          {quote.legal_basis && Object.keys(quote.legal_basis).length > 0 ? (
            <section aria-labelledby="payment-legal-basis-heading">
              <h4 id="payment-legal-basis-heading" className="text-sm font-semibold text-slate-800">
                Правовые основания
              </h4>
              <ul className="mt-2 space-y-1 text-xs text-slate-600">
                {Object.entries(quote.legal_basis).map(([key, value]) => (
                  <li key={key}>{value}</li>
                ))}
              </ul>
            </section>
          ) : null}
        </div>
      ) : loading ? (
        <p className="text-sm text-slate-500">Формирование расчёта платежей…</p>
      ) : null}
      {localPreview && <LocalQuoteComparison key={comparisonVersion} context={invoiceContext} current={quote ? receipt : undefined}/>}
    </div>
  );
};
