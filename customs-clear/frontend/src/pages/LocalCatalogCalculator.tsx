import { api } from '../api/client';
import { loginCompleted, logoutCompleted } from '../components/AuthBar';
import { isAxiosError } from 'axios';
import React from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { fetchRecoveredCode, formatCode, isRecoveredProduct, type RecoveredCodeDetail } from '../api/tnvedCatalog';
import { getUserFacingApiError } from '../api/error';
import { SmartPaymentsBlock } from '../components/payments/SmartPaymentsBlock';

type Selection = { draftId: string; line: number };
type InvoiceSource = { line_ref: string; code: string; quantity: number | null; unit: string; unit_price: string | null; line_total: string | null; currency: string | null };

function readSelection(value: unknown): Selection | undefined {
  if (!value || typeof value !== 'object' || !('draftId' in value) || !('line' in value)) return;
  if (typeof value.draftId === 'string' && /^[a-f0-9]{32}$/.test(value.draftId)
      && typeof value.line === 'number' && Number.isSafeInteger(value.line) && value.line > 0) {
    return {draftId: value.draftId, line: value.line};
  }
}

function ProductPreview({ code, selection }: { code: string; selection?: Selection }) {
  const [invoice, setInvoice] = React.useState<InvoiceSource>();
  const [invoiceError, setInvoiceError] = React.useState(false);
  const draftId = selection?.draftId, line = selection?.line;
  React.useEffect(() => {
    if (!draftId || !line) return;
    const stop = new AbortController();
    api.get<InvoiceSource>(`/local-invoice/drafts/${draftId}/lines/${line}/handoff`, {params: {code}, signal: stop.signal})
      .then(({data}) => {
        if (stop.signal.aborted) return;
        if (data.code === code) setInvoice(data);
        else setInvoiceError(true);
      }).catch(() => { if (!stop.signal.aborted) setInvoiceError(true); });
    return () => stop.abort();
  }, [code, draftId, line]);
  const [detail, setDetail] = React.useState<RecoveredCodeDetail>();
  const [error, setError] = React.useState('');
  React.useEffect(() => {
    let current = true;
    fetchRecoveredCode(code)
      .then(row => { if (current) setDetail(row); })
      .catch(reason => {
        if (!current) return;
        const status = isAxiosError(reason) ? reason.response?.status : undefined;
        if (status === 404) setError('Код не найден в локальном справочнике.');
        else if (status === 503) setError('Локальный справочник временно недоступен.');
        else setError(getUserFacingApiError(reason, 'Не удалось открыть позицию справочника.'));
      });
    return () => { current = false; };
  }, [code]);

  return <section className="space-y-4">
    <Link className="text-sm text-cargo-trust underline" to={detail ? `/tnved?code=${code}` : '/tnved'} state={selection ? {invoiceSelection: selection} : undefined}>
      {detail ? 'Вернуться к карточке' : 'Открыть справочник'}
    </Link>
    {error ? <p role="alert">{error}</p> : !detail ? <p role="status">Загрузка позиции…</p> : <>
      <h2 className="font-semibold">{formatCode(detail.code)} · {detail.name}</h2>
      {selection && <section aria-label="Исходная строка инвойса" className="rounded border p-3 text-sm">
        <h3 className="font-medium">Строка инвойса № {selection.line}</h3>
        {invoiceError ? <>
          <p role="alert">Строка недоступна или выбранный код изменился. Откройте инвойс и проверьте выбор.</p>
          <Link className="underline" to="/invoice">Открыть инвойс</Link>
        </>
          : invoice ? <>
            <p>Количество · {invoice.quantity == null ? 'не указано' : invoice.quantity + ' ' + invoice.unit}</p>
            {invoice.unit_price != null && <p>Цена за единицу · {invoice.unit_price} {invoice.currency}</p>}
            <p>Сумма строки · {invoice.line_total != null ? [invoice.line_total, invoice.currency].filter(Boolean).join(' ') : 'не указана'}</p>
            <p className="text-cargo-mid">Таможенную стоимость укажите отдельно с учётом условий поставки.</p>
          </> : <p role="status">Загрузка строки…</p>}
      </section>}
      {detail.code === code && isRecoveredProduct(detail)
        ? (!selection || invoice) && <SmartPaymentsBlock hsCode={code} description={detail.name} localPreview invoiceMeasure={invoice} invoiceContext={invoice && selection ? {
          line:selection.line, reference:invoice.line_ref, draftId:selection.draftId,
          endpoint:'/local-invoice/drafts/'+selection.draftId+'/lines/'+selection.line+'/quote-binding',
        } : undefined} />
        : <p>Выберите конечную товарную позицию в справочнике.</p>}
    </>}
  </section>;
}

export function LocalCatalogCalculator() {
  const [params] = useSearchParams();
  const selection = readSelection(useLocation().state?.invoiceSelection);
  const [session, refreshSession] = React.useReducer((n: number) => n + 1, 0);
  React.useEffect(() => {
    window.addEventListener(loginCompleted, refreshSession);
    window.addEventListener(logoutCompleted, refreshSession);
    return () => {
      window.removeEventListener(loginCompleted, refreshSession);
      window.removeEventListener(logoutCompleted, refreshSession);
    };
  }, []);
  const code = (params.get('code') ?? '').replace(/\s/g, '');
  if (!/^\d{2,10}$/.test(code)) return <Link className="text-cargo-trust underline" to="/tnved">Выбрать товар в справочнике</Link>;
  return <ProductPreview key={[code, selection?.draftId, selection?.line, session].join('-')} code={code} selection={selection} />;
}
