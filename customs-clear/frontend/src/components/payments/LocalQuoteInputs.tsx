import React from 'react';

const units = { kg: 'кг', pcs: 'шт.', l: 'л', m2: 'м²', m3: 'м³', t: 'т' } as const;
const modes = { percent: 'Процент от стоимости', specific: 'За единицу', combined_max: 'Процент, но не менее', combined_min: 'Процент, но не более', combined_add: 'Процент плюс сумма', motorhome: 'Сравнить две суммы по ЕТТ для одного автодома' } as const;
type Mode = keyof typeof modes;
type Unit = keyof typeof units;
export type LocalInputs = { mode: Mode; unit: Unit; measureConfirmed?: boolean; rateCurrency: string; amount: string; measure: string; fxDate: string; fx: Record<string, string> };
export const initialLocalInputs: LocalInputs = { mode: 'percent', unit: 'kg', amount: '', rateCurrency: 'RUB', measure: '', fxDate: '', fx: {} };

function numberField(value: string | undefined, label: string, positive: boolean) {
  const raw = (value ?? '').trim().replace(',', '.');
  const result = Number(raw);
  if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw) || !Number.isFinite(result) || (positive && result <= 0)) {
    throw new Error('Проверьте поле «' + label + '».');
  }
  return result;
}

function currencies(data: LocalInputs, invoice: string) {
  return [...new Set([invoice, ...(data.mode === 'motorhome' ? ['EUR'] : data.mode === 'percent' ? [] : [data.rateCurrency])])].filter(c => c !== 'RUB');
}

export function localQuoteFields(data: LocalInputs, invoice: string, percent?: number) {
  const ccy = currencies(data, invoice);
  if (ccy.length && !data.fxDate) throw new Error('Укажите дату ручного курса.');
  const exchange = ccy.length ? { fx_date: data.fxDate, manual_fx: Object.fromEntries(ccy.map(c => [c, numberField(data.fx[c], 'Курс ' + c, true)])) } : {};
  if (data.mode === 'motorhome') return { ...exchange, compare_motorhome_duty: true };
  if (data.mode === 'percent') return { ...exchange, duty_rate: percent };
  if (data.mode !== 'specific' && percent === undefined) throw new Error('Укажите процент для комбинированной ставки.');
  const measure = numberField(data.measure, 'Количество в единицах ставки', true);
  return {
    ...exchange,
    formula: { kind: data.mode, currency: data.rateCurrency, unit: data.unit, amount: numberField(data.amount, 'Сумма за единицу', false), percent: data.mode === 'specific' ? null : percent },
    ...(data.unit === 'kg' ? {net_weight_kg: measure} : {extra_quantity: measure}),
  };
}

export type InvoiceMeasure = { quantity: number | null; unit: string };
const invoiceUnits: Record<string, Unit> = {
  'шт': 'pcs', 'шт.': 'pcs', pcs: 'pcs', 'кг': 'kg', kg: 'kg', 'т': 't', t: 't',
  'л': 'l', l: 'l', 'м2': 'm2', 'м²': 'm2', m2: 'm2', 'м3': 'm3', 'м³': 'm3', m3: 'm3',
};

export function LocalQuoteInputs({data, invoice, set, source, allowMotorhome}: {data: LocalInputs; invoice: string; set: (next: LocalInputs) => void; source?: InvoiceMeasure; allowMotorhome?: boolean}) {
  const canUseQuantity = source?.quantity != null && Number.isFinite(source.quantity) && source.quantity > 0
    && invoiceUnits[source.unit.trim().toLowerCase()] === data.unit;
  const change = <K extends keyof LocalInputs>(key: K, value: LocalInputs[K]) => set({...data, [key]: value});
  return <>
    <label>Форма ручной ставки<select className="cc-input block" value={data.mode} onChange={e => change('mode', e.target.value as Mode)}>
      {Object.entries(modes).filter(([key]) => key !== 'motorhome' || allowMotorhome).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select></label>
    {data.mode === 'motorhome' && <p className="text-xs sm:col-span-2">Для одного нового автомобиля с искровым ДВС, оборудованного для проживания. Введите количество 1, рабочий объём от 1 001 до 1 500 см³ и курс евро на дату операции. Сравнение справочное.</p>}
    {data.mode !== 'percent' && data.mode !== 'motorhome' && <>
      <label>Сумма за единицу<input className="cc-input block" inputMode="decimal" value={data.amount} onChange={e => change('amount', e.target.value)} /></label>
      <label>Валюта ставки<select className="cc-input block" value={data.rateCurrency} onChange={e => change('rateCurrency', e.target.value)}>
        {['RUB','USD','EUR','CNY'].map(c => <option key={c}>{c}</option>)}</select></label>
      <label>Единица ставки<select className="cc-input block" value={data.unit} onChange={e => set({...data, unit: e.target.value as Unit, measure: '', measureConfirmed:false})}>
        {Object.entries(units).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>Количество для ставки, {units[data.unit]}<input className="cc-input block" inputMode="decimal" value={data.measure} onChange={e => set({...data,measure:e.target.value,measureConfirmed:false})} /></label>
      {canUseQuantity && <button type="button" className="text-sm underline" onClick={() => set({...data,measure:String(source?.quantity),measureConfirmed:true})}>
        {data.unit === 'kg' ? 'Подтвердить массу нетто' : 'Использовать количество из инвойса'} · {source?.quantity} {source?.unit}
      </button>}
    </>}
    {currencies(data, invoice).map(c => <label key={c}>Ручной курс в рублях за 1 {c}
      <input className="cc-input block" inputMode="decimal" value={data.fx[c] || ''} onChange={e => change('fx', {...data.fx, [c]:e.target.value})}/></label>)}
    {currencies(data, invoice).length > 0 && <label>Дата ручного курса<input className="cc-input block" type="date" value={data.fxDate} onChange={e => change('fxDate', e.target.value)}/></label>}
  </>;
}
