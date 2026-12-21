import React from 'react';

const units = { kg: 'кг', pcs: 'шт.', l: 'л', l_pure: 'л 100% спирта', m2: 'м²', m3: 'м³', t: 'т' } as const;
const modes = { percent: 'Процент от стоимости', specific: 'За единицу', combined_max: 'Процент, но не менее', combined_min: 'Процент, но не более', combined_add: 'Процент плюс сумма', sugar: 'Проверить сумму за 1000 кг свекловичного сахара', motorhome: 'Сравнить две суммы по ЕТТ для одного автодома' } as const;
type Mode = keyof typeof modes;
type Unit = keyof typeof units;
export type LocalInputs = { mode: Mode; unit: Unit; measureConfirmed?: boolean; sugarConfirmed?: boolean; polarization?: string; rateCurrency: string; amount: string; measure: string; fxDate: string; fx: Record<string, string> };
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
  return [...new Set([invoice, ...(data.mode === 'sugar' ? ['USD'] : data.mode === 'motorhome' ? ['EUR'] : data.mode === 'percent' ? [] : [data.rateCurrency])])].filter(c => c !== 'RUB');
}

export function localQuoteFields(data: LocalInputs, invoice: string, percent?: number) {
  const ccy = currencies(data, invoice);
  if (ccy.length && !data.fxDate) throw new Error('Укажите дату ручного курса.');
  const exchange = ccy.length ? { fx_date: data.fxDate, manual_fx: Object.fromEntries(ccy.map(c => [c, numberField(data.fx[c], 'Курс ' + c, true)])) } : {};
  if (data.mode === 'sugar') {
    if (!data.sugarConfirmed) throw new Error('Подтвердите состав и назначение по документам.');
    const polarization = numberField(data.polarization, 'Поляризация сухого вещества', true);
    if (polarization >= 99.5) throw new Error('Для сахара-сырца показание поляриметра должно быть менее 99,5°.');
    return {...exchange, sugar_preview: {net_kg: numberField(data.measure, 'Масса нетто, кг', true), polarization, product_confirmed: true}};
  }
  if (data.mode === 'motorhome') return { ...exchange, compare_motorhome_duty: true };
  if (data.mode === 'percent') return { ...exchange, duty_rate: percent };
  if (data.mode !== 'specific' && percent === undefined) throw new Error('Укажите процент для комбинированной ставки.');
  const measure = numberField(data.measure, data.unit === 'kg' ? 'Масса нетто, кг' : 'Количество в единицах ставки', true);
  if (data.unit === 'pcs' && (!Number.isSafeInteger(measure) || !/^\d+(?:[.,]0*)?$/.test(data.measure.trim()))) {
    throw new Error('Укажите целое положительное количество в штуках.');
  }
  return {
    ...exchange,
    formula: { kind: data.mode, currency: data.rateCurrency, unit: data.unit, amount: numberField(data.amount, 'Сумма за единицу', false), percent: data.mode === 'specific' ? null : percent },
    ...(data.unit === 'kg' ? {net_weight_kg: measure} : {extra_quantity: measure}),
  };
}

export type InvoiceMeasure = { quantity: number | null; unit: string };
const invoiceUnits: Record<string, Unit> = {
  'шт': 'pcs', 'шт.': 'pcs', pcs: 'pcs', 'кг': 'kg', kg: 'kg', 'т': 't', t: 't',
  'л': 'l', l: 'l', 'л 100% спирта': 'l_pure', 'м2': 'm2', 'м²': 'm2', m2: 'm2', 'м3': 'm3', 'м³': 'm3', m3: 'm3',
};

export function LocalQuoteInputs({data, invoice, set, source, motorhomeRange, sugarSeason}: {data: LocalInputs; invoice: string; set: (next: LocalInputs) => void; source?: InvoiceMeasure; motorhomeRange?: string; sugarSeason?: string}) {
  const hasQuantity = source?.quantity != null && Number.isFinite(source.quantity) && source.quantity > 0;
  const canUseQuantity = hasQuantity && invoiceUnits[source.unit.trim().toLowerCase()] === data.unit
    && (data.unit !== 'pcs' || Number.isSafeInteger(source.quantity));
  const change = <K extends keyof LocalInputs>(key: K, value: LocalInputs[K]) => set({...data, [key]: value});
  return <>
    <label>Форма ручной ставки<select className="cc-input block" value={data.mode} onChange={e => set({...data, mode: e.target.value as Mode, measure: '', measureConfirmed: false, sugarConfirmed: false, polarization: ''})}>
      {Object.entries(modes).filter(([key]) => (key !== 'motorhome' || motorhomeRange) && (key !== 'sugar' || sugarSeason)).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select></label>
    {data.mode === 'motorhome' && <p className="text-xs sm:col-span-2">Для одного нового автомобиля с искровым ДВС, оборудованного для проживания. Введите количество 1, рабочий объём {motorhomeRange} см³ и курс евро на дату операции. Сравнение справочное.</p>}
    {data.mode === 'sugar' && <>
      <p className="text-xs sm:col-span-2">Период выбранной позиции — {sugarSeason}. Введите массу нетто партии в кг и курс USD на дату операции.</p>
      <label className="sm:col-span-2"><input type="checkbox" checked={Boolean(data.sugarConfirmed)} onChange={e => change('sugarConfirmed', e.target.checked)} /> По документам это твёрдый свекловичный сахар-сырец без добавок для рафинирования</label>
      <label>Поляризация сухого вещества, °<input className="cc-input block" inputMode="decimal" value={data.polarization ?? ''} onChange={e => change('polarization', e.target.value)} /></label>
      <label>Масса нетто партии, кг<input className="cc-input block" inputMode="decimal" value={data.measure} onChange={e => set({...data,measure:e.target.value,measureConfirmed:false})} /></label>
      {source && source.quantity != null && source.quantity > 0 && invoiceUnits[source.unit.trim().toLowerCase()] === 'kg' &&
        <button type="button" className="text-sm underline" onClick={() => set({...data,measure:String(source.quantity),measureConfirmed:true})}>Подтвердить массу нетто из инвойса · {source.quantity} кг</button>}
    </>}
    {data.mode !== 'percent' && data.mode !== 'motorhome' && data.mode !== 'sugar' && <>
      {data.unit === 'l_pure' && <p className="text-xs sm:col-span-2">Введите подтверждённый документами объём чистого спирта. Объём напитка и число бутылок указываются отдельно.</p>}
      <label>Сумма за единицу<input className="cc-input block" inputMode="decimal" value={data.amount} onChange={e => change('amount', e.target.value)} /></label>
      <label>Валюта ставки<select className="cc-input block" value={data.rateCurrency} onChange={e => change('rateCurrency', e.target.value)}>
        {['RUB','USD','EUR','CNY'].map(c => <option key={c}>{c}</option>)}</select></label>
      <label>Единица ставки<select className="cc-input block" value={data.unit} onChange={e => set({...data, unit: e.target.value as Unit, measure: '', measureConfirmed:false})}>
        {Object.entries(units).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>{data.unit === 'kg' ? 'Масса нетто, кг' : 'Количество для ставки, ' + units[data.unit]}<input className="cc-input block" inputMode="decimal" value={data.measure} onChange={e => set({...data,measure:e.target.value,measureConfirmed:false})} /></label>
      {hasQuantity && !canUseQuantity && (
        <p className="text-sm text-cargo-mid sm:col-span-2">
          {source.unit.trim() ? 'Единица инвойса «' + source.unit.trim() + '».' : 'В инвойсе нет единицы измерения.'}{' '}
          {data.unit === 'kg' ? 'Введите массу нетто всей строки по документам.' :
            data.unit === 'pcs' ? 'Укажите по документам общее число штук во всей строке.' :
            'Введите по документам общее количество на всю строку в единицах ставки (' + units[data.unit] + ').'}
        </p>
      )}
      {canUseQuantity && <button type="button" className="text-sm underline" onClick={() => set({...data,measure:String(source?.quantity),measureConfirmed:true})}>
        {data.unit === 'kg' ? 'Подтвердить массу нетто' : 'Использовать количество из инвойса'} · {source?.quantity} {source?.unit}
      </button>}
    </>}
    {currencies(data, invoice).map(c => <label key={c}>Ручной курс в рублях за 1 {c}
      <input className="cc-input block" inputMode="decimal" value={data.fx[c] || ''} onChange={e => change('fx', {...data.fx, [c]:e.target.value})}/></label>)}
    {currencies(data, invoice).length > 0 && <label>Дата ручного курса<input className="cc-input block" type="date" value={data.fxDate} onChange={e => change('fxDate', e.target.value)}/></label>}
  </>;
}
