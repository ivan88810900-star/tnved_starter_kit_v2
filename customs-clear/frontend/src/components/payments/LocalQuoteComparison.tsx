import React from 'react';
import { isAxiosError } from 'axios';
import { localDutyDisplay } from '../tnved/localDutyDisplay';
import { api } from '../../api/client';
import { fetchPaymentQuote, type PaymentQuoteLineItem, type PaymentQuoteRequest, type PaymentQuoteResponse } from '../../api/paymentQuote';

export type InvoiceQuoteContext = { line: number; reference: string; endpoint: string; draftId: string };
export type MeasureSource = 'invoice' | 'manual' | 'unused';
type Formula = { kind: string; amount: number; unit: string; currency: string; percent?: number | null };
export const powertrainLabels = {
  unknown: 'Тип установки не установлен',
  combustion: 'Только ДВС',
  electric: 'Только электрическая тяга (электромобиль)',
  series_hybrid: 'Последовательный гибрид',
  other_hybrid: 'Иной тип гибрида',
} as const;
export type VehiclePowertrain = keyof typeof powertrainLabels;

export const feeBasisLabels = {
  unconfirmed: 'Условия декларации не подтверждены',
  ordinary_single_line_import: 'Обычный ввоз в РФ по п. 1 ПП № 1637. Одна товарная позиция, введена общая стоимость декларации',
  annex1_single_line_import: 'Ввоз по п. 4 ПП № 1637. Одна позиция приложения № 1, стандартная декларация, без льгот и исключений',
  other_declaration: 'Несколько товарных позиций, экспресс-груз или другая процедура',
} as const;
export type FeeBasis = keyof typeof feeBasisLabels;

export type QuoteInputs = PaymentQuoteRequest & { excise?: number; sugar_preview?: {net_kg: number; polarization: number; product_confirmed: boolean}; compare_motorhome_duty?: boolean; external_charging?: boolean | null; motorhome_configuration_confirmed?: boolean | null; formula?: Formula; extra_quantity?: number; fx_date?: string; manual_fx?: Record<string, number>; customs_fee_basis?: string; vehicle_powertrain?: VehiclePowertrain; electric_motor_30min_kw?: number[]; operation_date?: string | null };
export type Receipt = {
  format: 'tariff.local-quote.v1'; status: 'Предварительный расчёт'; invoice_line: number | null;
  invoice_ref?: string; invoice_proof?: string; measure_source?: MeasureSource; inputs: QuoteInputs; result: PaymentQuoteResponse;
};

export async function invoiceQuoteProof(context: InvoiceQuoteContext, inputs: QuoteInputs, source: MeasureSource, proof?: string) {
  const { data } = await api.post<{line_ref: string; proof: string}>(context.endpoint, { inputs, measure_source: source, proof });
  if (data.line_ref !== context.reference || !/^[a-f0-9]{64}$/.test(data.proof)) throw new Error('Строка инвойса изменилась.');
  return data.proof;
}

export function saveQuoteFile(object: unknown, filename: string) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(object, null, 2) + '\n'], {type: 'application/json;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const units: Record<string, string> = {kg: 'кг', pcs: 'шт.', m2: 'м²', m3: 'м³', l: 'л', l_pure: 'л 100% спирта', t: 'т'};
const kinds: Record<string, string> = {percent:'Процент от стоимости', specific:'За единицу', combined_max:'Процент, но не менее', combined_min:'Процент, но не более', combined_add:'Процент плюс сумма'};
const origins: Record<MeasureSource, string> = {invoice:'Подтверждено из инвойса', manual:'Введено вручную', unused:'Количество для ставки не используется'};
const statuses: Record<string, string> = {applied:'Рассчитано', manual_override:'Вручную', not_applicable:'Не применяется', manual_review_required:'Ручная проверка', unknown:'Не определено', not_configured:'Нет данных', embargo:'Эмбарго'};
const money = (v: number | null | undefined) => v == null ? 'Не определено' : v.toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})+' ₽';
const object = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v);
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const optionalMoney = (v: unknown) => v === null || finite(v);

function ettReference(result: PaymentQuoteResponse) {
  return result.sources?.find(source => source.component === 'ett_reference');
}

function referenceLabel(result: PaymentQuoteResponse): React.ReactNode {
  const row = ettReference(result);
  if (!row) return 'Редакция ЕТТ в квитанции не указана';
  const duty = object(row.display) ? row.display : localDutyDisplay(String(row.original_duty_text), String(row.pdf_sha256));
  const mark = duty.note ? ' · сноска ' + String(duty.note) : '';
  // The PDF text layer may put a superscript before the unit (e.g. "2\nm").
  // Use the same source-bound rendering as the product card, retaining raw receipt data.
  const unit = String((object(row.display) ? row.display.unit : undefined) ?? row.original_supplementary_unit ?? '').trim();
  const quantity = unit && !/^[-–—]$/.test(unit) ? ' · доп. единица ' + unit : '';
  const revision = String(row.source_revision ?? '').trim();
  const page = 'стр. ' + String(row.page_number);
  const label = String(duty.text) + mark + quantity;
  // Some editions are identified solely by the PDF digest. Keep it accessible
  // without forcing both comparison columns to be 64 characters wide.
  if (revision === row.pdf_sha256 && /^[a-f0-9]{64}$/i.test(revision)) {
    return <>{label} · {page}
      <details className="text-xs text-cargo-mid">
        <summary className="cursor-pointer">Источник ставки</summary>
        <span className="break-all">SHA-256 PDF · {revision}</span>
      </details>
    </>;
  }
  return [label, revision, page].filter(Boolean).join(' · ');
}

export function QuoteTariffReference({result}: {result: PaymentQuoteResponse}) {
  if (!ettReference(result)) return null;
  return <details className="mt-1 text-xs"><summary>Справочная ставка ЕТТ</summary>
    <div>{referenceLabel(result)}</div><p>Применимость ставки требует проверки.</p></details>;
}

function parseReceipt(value: unknown): Receipt {
  if (!object(value) || value.format !== 'tariff.local-quote.v1' || value.status !== 'Предварительный расчёт'
      || !object(value.inputs) || !object(value.result)) throw new Error('Не удалось прочитать квитанцию Tariff.');
  const x=value.inputs, r=value.result;
  if (typeof x.hs_code!=='string' || !/^\d{10}$/.test(x.hs_code) || r.hs_code!==x.hs_code || !finite(x.customs_value)
      || (r.sources != null && (!Array.isArray(r.sources) || !r.sources.every(object)))
      || !Array.isArray(r.line_items) || r.line_items.length>60 || !optionalMoney(r.total_payable_rub) || !optionalMoney(r.total_partial_rub)
      || typeof r.status!=='string' || (value.invoice_line!==null && !(Number.isSafeInteger(value.invoice_line) && Number(value.invoice_line)>0))
      || !r.line_items.every(i=>object(i) && typeof i.code==='string' && typeof i.label==='string'
        && typeof i.status==='string' && Object.hasOwn(statuses,i.status) && optionalMoney(i.amount_rub))
      || new Set(r.line_items.map(i=>i.code)).size !== r.line_items.length
      || (x.formula!=null && (!object(x.formula) || typeof x.formula.kind!=='string' || !Object.hasOwn(kinds,x.formula.kind)
        || typeof x.formula.unit!=='string' || !Object.hasOwn(units,x.formula.unit) || typeof x.formula.currency!=='string' || !finite(x.formula.amount)))
      || (x.sugar_preview!=null && (!object(x.sugar_preview) || !finite(x.sugar_preview.net_kg) || x.sugar_preview.net_kg<=0
        || !finite(x.sugar_preview.polarization) || x.sugar_preview.polarization<=0 || x.sugar_preview.polarization>=99.5 || x.sugar_preview.product_confirmed!==true))
      || (x.excise!=null && (!finite(x.excise) || x.excise<0))
      || (x.manual_fx!=null && (!object(x.manual_fx) || !Object.values(x.manual_fx).every(finite)))) {
    throw new Error('Код, параметры или суммы квитанции повреждены.');
  }
  return value as unknown as Receipt;
}

const number = (value: unknown) => typeof value==='number' ? value.toLocaleString('ru-RU',{maximumFractionDigits:12}) : '—';

function facts(receipt: Receipt): Record<string, React.ReactNode> {
  const x=receipt.inputs, f=x.formula, source=receipt.measure_source;
  const qty=f?.unit==='kg' ? x.net_weight_kg : x.extra_quantity;
  const fields: Record<string, React.ReactNode> = {
    'Строка инвойса': receipt.invoice_line == null ? '—' : String(receipt.invoice_line),
    'Код ТН ВЭД': x.hs_code,
    'Таможенная стоимость': number(x.customs_value)+' '+(x.invoice_currency || 'RUB'),
    'Справочная строка ЕТТ': referenceLabel(receipt.result),
    'Форма ставки': x.sugar_preview ? 'Свекловичный сахар · ставка за 1000 кг' : x.compare_motorhome_duty ? 'Сравнение двух сумм по ЕТТ для одного автодома' : kinds[f?.kind ?? 'percent'],
    'Ставка, %': number(f?.percent ?? x.duty_rate),
    'Сумма за единицу': f ? number(f.amount)+' '+f.currency+'/'+units[f.unit] : '—',
    'Количество для ставки': f ? number(qty)+' '+(f.unit === 'kg' ? 'кг нетто' : units[f.unit]) : '—',
    'Источник количества': source && Object.hasOwn(origins,source) ? origins[source] : 'В файле не указан',
  };
  if (x.sugar_preview) {
    fields['Количество для ставки'] = number(x.sugar_preview.net_kg) + ' кг нетто';
    fields['Поляризация сухого вещества'] = number(x.sugar_preview.polarization) + '°';
    fields['Состав и назначение по документам'] = x.sugar_preview.product_confirmed ? 'Подтверждены' : 'Требуют подтверждения';
  }
  if (x.excise != null || ['2009611007','2204219800'].includes(x.hs_code)) {
    fields['Ручная сумма акциза'] = x.excise == null ? 'Не указана' : money(x.excise);
  }
  if (x.country) fields['Страна']=String(x.country);
  if (x.quantity!=null) fields['Иное количество товара']=number(x.quantity);
  if (x.manual_fx) fields['Ручные курсы']=Object.entries(x.manual_fx).map(([c,v])=>c+' · '+number(v)+' RUB').join(', ');
  if (x.fx_date) fields['Дата курса']=String(x.fx_date);
  if (typeof x.external_charging === 'boolean') fields['Зарядка от внешнего источника'] = x.external_charging ? 'Предусмотрена' : 'Не предусмотрена';
  if (x.motorhome_configuration_confirmed) fields['Жилое оборудование и совместный привод от искрового ДВС и электротяги'] = 'Подтверждено по документам';
  if (x.vehicle_powertrain) {
    fields['Силовая установка ТС'] = powertrainLabels[x.vehicle_powertrain] ?? 'Не установлена';
  }
  if (Array.isArray(x.electric_motor_30min_kw)) {
    fields['30-минутная мощность каждого тягового электродвигателя, кВт'] = x.electric_motor_30min_kw.map(number).join(' + ');
  }
  if (x.customs_fee_basis) {
    fields['Основание таможенного сбора'] = Object.hasOwn(feeBasisLabels, x.customs_fee_basis)
      ? feeBasisLabels[x.customs_fee_basis as FeeBasis] : 'Неизвестное основание';
  }
  const labels: Record<string,string> = {operation_date:'Дата операции',vehicle_is_new:'Новое ТС',engine_volume:'Объём двигателя, см³',
    engine_power_kw:'Мощность, кВт',vehicle_category_m1:'Категория М1',live_animal_breeding_status:'Племенной статус'};
  for(const [key,label] of Object.entries(labels)) {
    const value=(x as unknown as Record<string,unknown>)[key];
    if(value!=null) fields[label]=typeof value==='boolean' ? value?'Да':'Нет' : String(value);
  }
  return fields;
}

function valued(i?: PaymentQuoteLineItem) {
  return i && (i.status==='applied' || i.status==='manual_override') && i.amount_rub!=null ? i.amount_rub : null;
}

function normalizedResult(result: unknown) {
  // JSON property order is not part of a receipt. Include the full result,
  // including assumptions and notices an amount-only check would miss.
  return JSON.stringify(result, (_key, value: unknown) => {
    if (!object(value)) return value;
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]]));
  });
}

function comparison(a: Receipt,b: Receipt) {
  const uA=a.inputs.formula?.unit, uB=b.inputs.formula?.unit;
  const separateLines = a.invoice_line !== b.invoice_line;
  const basisChange = uA !== uB
    || a.inputs.formula?.kind !== b.inputs.formula?.kind
    || !!a.inputs.sugar_preview !== !!b.inputs.sugar_preview
    || !!a.inputs.compare_motorhome_duty !== !!b.inputs.compare_motorhome_duty;
  const feeBasisChange = a.inputs.customs_fee_basis !== b.inputs.customs_fee_basis
    || a.inputs.operation_date !== b.inputs.operation_date;
  const items=[...new Set([...a.result.line_items,...b.result.line_items].map(i=>i.code))].map(code=>{
    const left=a.result.line_items.find(i=>i.code===code), right=b.result.line_items.find(i=>i.code===code);
    const av=valued(left), bv=valued(right);
    const delta=!separateLines && av!=null && bv!=null && left?.status===right?.status && !(code==='duty' && basisChange) && !(code==='customs_fee' && feeBasisChange)
      ? Math.round((bv-av)*100)/100 : null;
    return {code,label:(left??right)!.label,left_status:left?.status??null,right_status:right?.status??null,left_rub:av,right_rub:bv,delta_rub:delta};
  });
  return {basis_change:basisChange,fee_basis_change:feeBasisChange,items};
}

export async function recheckInvoiceReceipt(binding: InvoiceQuoteContext, receipt: Receipt) {
  if (!receipt.invoice_proof || receipt.invoice_ref !== binding.reference ||
      receipt.invoice_line !== binding.line || !receipt.measure_source || !Object.hasOwn(origins,receipt.measure_source)) {
    throw new Error('Сверьте строку инвойса и исходные данные квитанции.');
  }
  try {
    await invoiceQuoteProof(binding,receipt.inputs,receipt.measure_source,receipt.invoice_proof);
  } catch (error) {
    const status = isAxiosError(error) ? error.response?.status : undefined;
    if (status === 409 || status === 404) {
      throw new Error(`Не удалось подтвердить строку № ${binding.line}. Сверьте выбранный код и данные строки в инвойсе. Выполните расчёт заново.`);
    }
    throw new Error(`Не удалось проверить строку № ${binding.line}. Повторите проверку перед сохранением.`);
  }
}

export function LocalQuoteComparison({context,current}: {context?: InvoiceQuoteContext; current?: Receipt}) {
  const [first,setFirst]=React.useState<Receipt>(),[second,setSecond]=React.useState<Receipt>();
  const [replayed,setReplayed]=React.useState<PaymentQuoteResponse>();
  const [compareLines,setCompareLines]=React.useState(false);
  const [archive,setArchive]=React.useState<Receipt>(),[busy,setBusy]=React.useState(false),[message,setMessage]=React.useState('');
  const summary=first&&second ? comparison(first,second) : undefined;
  // A retained slot can become stale while another tab edits the invoice.
  // Never leave the old totals actionable after a failed line check.
  function clearComparison() {
    setFirst(undefined);
    setSecond(undefined);
  }

  async function validate(receipt: Receipt, replay: boolean) {
    const line = receipt.invoice_line;
    if (!context || !line || !Number.isSafeInteger(line) || line < 1 || !receipt.invoice_ref || !receipt.invoice_proof
        || !receipt.measure_source || !Object.hasOwn(origins,receipt.measure_source)) {
      throw new Error('Для сравнения нужна квитанция выбранной строки инвойса.');
    }
    let binding = context;
    if (line !== context.line) {
      if (!compareLines) throw new Error('Для сравнения нужна квитанция этой выбранной строки инвойса.');
      // Always bind to the draft open on screen. Imported files never supply a URL or a draft ID.
      binding = {...context, line, reference: receipt.invoice_ref,
        endpoint: '/local-invoice/drafts/' + context.draftId + '/lines/' + line + '/quote-binding'};
    } else if (receipt.invoice_ref !== context.reference) {
      throw new Error('Квитанция не соответствует текущей строке инвойса. Проверьте код и исходные данные.');
    }
    try {
      await recheckInvoiceReceipt(binding,receipt);
    } catch (error) {
      clearComparison();
      throw error;
    }
    if(!replay) return receipt;
    const result=await fetchPaymentQuote(receipt.inputs);
    if (normalizedResult(ettReference(result)) !== normalizedResult(ettReference(receipt.result))) {
      setReplayed(result);
      throw new Error('Справочная строка ЕТТ в файле отличается от текущей. Сохранённая квитанция доступна для чтения.');
    }
    if(normalizedResult(result)!==normalizedResult(receipt.result)) throw new Error('Суммы или статусы файла расходятся с пересчётом. Файл доступен для чтения.');
    return {...receipt,result};
  }
  async function capture(slot: number) {
    if(!current) return;
    setBusy(true);setMessage('');setArchive(undefined);setReplayed(undefined);
    try {
      const value=await validate(current,false);
      const retained=slot===1 ? second : first;
      if (retained) await validate(retained,false);
      (slot===1?setFirst:setSecond)(value);
    }
    catch (error) {setMessage(error instanceof Error ? error.message : 'Откройте строку инвойса заново.');}
    finally {setBusy(false);}
  }
  async function load(file: File) {
    setMessage('');setArchive(undefined);setReplayed(undefined);setBusy(true);
    try {
      if(file.size>1024*1024) throw new Error('Максимальный размер файла — 1 МБ.');
      const raw:unknown=JSON.parse(await file.text());
      const paired=object(raw)&&raw.format==='tariff.local-quote-comparison.v1';
      const list=paired&&object(raw) ? raw.quotes : [raw];
      if(!Array.isArray(list)||list.length!==(paired?2:1)) throw new Error('В файле сравнения нужны две квитанции.');
      const receipts=list.map(parseReceipt);
      const verified:Receipt[]=[];
      for(const r of receipts) {
        setArchive(r);
        verified.push(await validate(r,true));
      }
      if (paired && object(raw)) {
        const expected = comparison(verified[0], verified[1]);
        if (raw.status !== 'Предварительное сравнение'
            || normalizedResult(raw.comparison) !== normalizedResult(expected)) {
          throw new Error('Статус или разница в файле расходятся с проверенными квитанциями. Откройте исходные квитанции отдельно.');
        }
      }
      const retained = first ?? second;
      if (!paired && retained) {
        setArchive(retained);
        await validate(retained,false);
      }
      setArchive(undefined);
      if(paired){setFirst(verified[0]);setSecond(verified[1]);}
      else if(first){setSecond(verified[0]);} else setFirst(verified[0]);
      setMessage('Исходные данные и результат проверены текущим локальным калькулятором.');
    } catch(e){setMessage(e instanceof Error && !(e instanceof SyntaxError) && !('isAxiosError' in e) ? e.message : 'Файл не прошёл проверку текущей строки и расчёта.');}
    finally {setBusy(false);}
  }
  async function download() {
    if(!first||!second||!summary)return;
    setBusy(true);setMessage('');
    try {
      await validate(first,false);
      await validate(second,false);
      saveQuoteFile({format:'tariff.local-quote-comparison.v1',status:'Предварительное сравнение',quotes:[first,second],comparison:summary},
        'Tariff-'+first.inputs.hs_code+'-сравнение.json');
    } catch (error) {setMessage(error instanceof Error ? error.message : 'Не удалось подтвердить сравнение.');}
    finally {setBusy(false);}
  }
  const fa=first?facts(first):{},fb=second?facts(second):{};
  return <details className="space-y-3 rounded border p-3">
    <summary className="cursor-pointer font-medium">Сравнение и сохранённые расчёты</summary>
    {context && <>
      <label className="block text-sm"><input type="checkbox" checked={compareLines} disabled={busy} onChange={e => {
        setCompareLines(e.target.checked); clearComparison(); setArchive(undefined); setReplayed(undefined); setMessage('');
      }} /> Сопоставить две строки этого инвойса</label>
      <p className="text-sm">{compareLines ? 'Откройте сохранённые квитанции из этого инвойса. Для каждой строки проверяются выбранный код и исходные данные.'
        : 'Варианты для строки № ' + context.line + '. Зафиксируйте первый расчёт, измените параметры и рассчитайте второй.'}</p>
      <div className="flex flex-wrap gap-2">{[1,2].map(slot=><button type="button" key={slot} className="cc-btn-secondary"
        disabled={busy||!current?.invoice_proof} onClick={()=>void capture(slot)}>Зафиксировать вариант {slot}</button>)}</div>
    </>}
    <label className="block text-sm">Открыть квитанцию или сравнение (JSON)
      <input className="mt-1 block" type="file" accept=".json,application/json" disabled={busy}
        onChange={e=>{const f=e.target.files?.[0];e.target.value='';if(f)void load(f);}}/></label>
    {message&&<p role="status">{message}</p>}
    {archive&&<section aria-label="Квитанция для чтения" className="space-y-1 text-sm">
      <h4 className="font-medium">Квитанция для чтения · {archive.inputs.hs_code}</h4>
      <p>Сведения из файла. Привязка и результат для сравнения не подтверждены.</p>
      {Object.entries(facts(archive)).map(([k,v])=><div key={k}>{k} · {v}</div>)}
      {archive.result.line_items.map(i=><p key={i.code}>{i.label} · {statuses[i.status]} · {money(valued(i))}</p>)}
      <p>Итого к уплате · {money(archive.result.total_payable_rub)}</p>
      {replayed && <div aria-label="Пересчёт на текущей редакции">
        <div>Текущая справочная строка ЕТТ · {referenceLabel(replayed)}</div>
        {replayed.line_items.filter(i=>i.code==='duty').map(i=><p key={i.code}>Пошлина по введённым данным · {statuses[i.status]} · {money(valued(i))}</p>)}
        <p>Итого к уплате при пересчёте · {money(replayed.total_payable_rub)}</p>
      </div>}
    </section>}
    {(first||second)&&<div className="overflow-x-auto"><table className="w-full text-left text-sm">
      <thead><tr><th>Исходные данные</th><th>Вариант 1</th><th>Вариант 2</th></tr></thead>
      <tbody>{[...new Set([...Object.keys(fa),...Object.keys(fb)])].map(k=><tr key={k}><th className="pr-3 align-top">{k}</th><td className="pr-3 align-top">{fa[k]??'—'}</td><td className="align-top">{fb[k]??'—'}</td></tr>)}</tbody>
    </table></div>}
    {summary&&first&&second&&<section aria-label="Результаты сравнения" className="space-y-2">
      {first.invoice_line !== second.invoice_line && <p>Показаны отдельные товары. Суммы приведены по каждой строке.</p>}
      {summary.fee_basis_change&&<p>Дата операции или условия декларации различаются. Сравните основания таможенного сбора.</p>}
      {summary.basis_change&&<p>Изменилась единица или основа ставки. Разница пошлин не вычислена.</p>}
      <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr><th>Платёж</th><th>Вариант 1</th><th>Вариант 2</th><th>Разница 2 − 1</th></tr></thead>
        <tbody>{summary.items.map(i=><tr key={i.code}><th>{i.label}</th>
          <td>{money(i.left_rub)} · {i.left_status?statuses[i.left_status]:'Нет строки'}</td>
          <td>{money(i.right_rub)} · {i.right_status?statuses[i.right_status]:'Нет строки'}</td><td>{i.delta_rub==null?'—':money(i.delta_rub)}</td></tr>)}
          <tr><th>Частичная сумма</th><td>{money(first.result.total_partial_rub)}</td><td>{money(second.result.total_partial_rub)}</td><td>—</td></tr>
          <tr><th>Итого к уплате</th><td>{money(first.result.total_payable_rub)}</td><td>{money(second.result.total_payable_rub)}</td><td>—</td></tr>
        </tbody></table></div>
      <button type="button" className="cc-btn-secondary" disabled={busy} onClick={()=>void download()}>Сохранить сравнение (JSON)</button>
    </section>}
  </details>;
}
