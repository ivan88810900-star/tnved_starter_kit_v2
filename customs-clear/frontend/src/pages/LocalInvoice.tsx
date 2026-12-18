import { isAxiosError } from 'axios';
import { FormEvent, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { loginCompleted, logoutCompleted, openLoginDialog } from '../components/AuthBar';

type IntendedUse = { decision: 'listed' | 'other' | 'unknown'; source_label: string };
const purposeText = {listed: 'Подтверждено указанное назначение', other: 'Подтверждено другое назначение', unknown: 'Назначение не установлено'};

type PreviousSelection = { previous_code: string; previous_source?: { url: string; page: number } | null; reason?: string };
type Line = { edition_review?: PreviousSelection; previous_selection?: PreviousSelection; unit_price?: string | null; line_total?: string | null; currency?: string | null; intended_use?: IntendedUse; clarification?: string; line: number; description: string; quantity?: number | null; unit?: string | null; selected_code: string | null };
type Draft = { draft_id: string; lines: Line[] };
type SavedPage = { items: { draft_id: string; first_description: string; line_count: number }[]; next_offset: number | null };
type Match = { code: string; label: string; path: string[]; evidence?: string[]; selectable?: boolean;
  source?: { url: string; page: number; sha256: string } | null };
type Preview = { lines: (Choice & { line: number })[]; next_offset: number | null };
type Choice = { chapter_notes_label?: string | null; chapter_notes_url?: string | null; product_question?: string | null; notice?: string; candidates: Match[]; question: { kind?: string; text: string; explanation?: string; options: { value: string; label: string }[] } | null; limited: boolean; selected_code: string | null };

function errorText(error: unknown) {
  const detail = isAxiosError(error) && error.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  return 'Действие не выполнено. Проверьте вход и повторите попытку.';
}

function InvoiceLine({ draftId, item, preview, onClose, onSaved }: { draftId: string; item: Line; preview?: Choice; onClose: () => void; onSaved: (line: Line) => void }) {
  const [choices, setChoices] = useState<Choice>();
  const [clarification, setClarification] = useState(item.clarification || '');
  const [submitted, setSubmitted] = useState(item.clarification || '');
  const [answers, setAnswers] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [needsSearch, setNeedsSearch] = useState(false);
  const localEdit = useRef(false);
  const request = useRef<AbortController>();
  const previous = item.edition_review ?? item.previous_selection;
  const path = '/local-invoice/drafts/' + draftId + '/lines/' + item.line;

  useEffect(() => {
    if (preview && !localEdit.current) {
      setNeedsSearch(false);
      setChoices(preview);
      setAnswers([]);
      setSubmitted(item.clarification || '');
      setClarification(item.clarification || '');
      setError('');
    }
  }, [preview, item.clarification]);

  useEffect(() => () => request.current?.abort(), []);

  function closeEditor(saved: Line) {
    request.current?.abort();
    request.current = undefined;
    localEdit.current = false;
    setChoices(undefined);
    setAnswers([]);
    setClarification(saved.clarification || '');
    setSubmitted(saved.clarification || '');
    setNeedsSearch(false);
    setError('');
    setBusy(false);
    onClose();
  }

  async function search(next: string[], detail = submitted) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    localEdit.current = true;
    setBusy(true);
    setError('');
    try {
      const { data } = await api.post<Choice>(path + '/candidates', { answers: next, clarification: detail }, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setNeedsSearch(false);
      setSubmitted(detail);
      setAnswers(next);
      setChoices(data);
    } catch (e) {
      if (!controller.signal.aborted) setError(errorText(e));
    } finally {
      if (request.current === controller) {
        request.current = undefined;
        setBusy(false);
      }
    }
  }

  async function save(code: string | null) {
    if (busy || needsSearch || clarification.trim() !== submitted) return;
    localEdit.current = true;
    setBusy(true);
    setError('');
    try {
      const { data } = await api.put<Draft>(path + '/choice', { code, answers, clarification: submitted });
      const saved = data.lines.find(row => row.line === item.line);
      if (!saved) throw new Error('Missing invoice line');
      closeEditor(saved);
      onSaved(saved);
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }

  return <section className="space-y-3 rounded-lg border border-cargo-border p-4" aria-label={'Строка ' + item.line}>
    <h3 className="font-semibold">{item.description}</h3>
    {item.quantity != null && <p>{item.quantity} {item.unit}</p>}
    {(item.unit_price != null || item.line_total != null || item.currency) && <details>
      <summary className="cursor-pointer text-sm">Суммы в исходном инвойсе</summary>
      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 text-sm">
        <dt>Цена за единицу</dt><dd>{item.unit_price ?? 'Не указана'}</dd>
        <dt>Сумма строки</dt><dd>{item.line_total ?? 'Не указана'}</dd>
        <dt>Валюта</dt><dd>{item.currency ?? 'Не указана'}</dd>
      </dl>
    </details>}
    {previous && <p className="text-sm">
      Предыдущий код · {previous.previous_code}. {item.edition_review && <>{item.edition_review.reason} Подтвердите новый выбор по документам. </>}
      {previous.previous_source?.url.startsWith('https://eec.eaeunion.org/') && <a className="underline"
        href={previous.previous_source.url + '#page=' + previous.previous_source.page} target="_blank" rel="noreferrer">
        Источник предыдущего выбора · стр. {previous.previous_source.page}
      </a>}
    </p>}
    {item.selected_code ? <div className="space-y-1">
      <p>{choices ? 'Сохранённый код' : 'Выбранный код'} · <Link className="underline" aria-label={item.selected_code} title="Ставка и требования"
        to={'/tnved?code=' + item.selected_code} state={{ invoiceSelection: { draftId, line: item.line } }}>
        {item.selected_code} · <span>Ставка и требования</span>
      </Link></p>
      <Link className="underline" to={'/calculator?code=' + item.selected_code}
        state={{ invoiceSelection: { draftId, line: item.line } }}>Открыть калькулятор</Link>
    </div> : <p>Код ещё не выбран</p>}
    {item.intended_use && <p className="text-sm">Назначение по источнику · {item.intended_use.source_label}. {purposeText[item.intended_use.decision]}.</p>}
    {item.clarification && <p className="text-sm text-cargo-mid">{choices ? 'Сохранённое уточнение' : 'Уточнение'} · {item.clarification}</p>}
    {!choices && <button type="button" disabled={busy} className="cc-btn-secondary" onClick={() => void search([])}>{item.selected_code ? 'Изменить выбор' : 'Подобрать код'}</button>}
    {choices && <div className="space-y-3">
      {(choices.product_question || choices.limited || choices.question?.explanation || submitted || item.selected_code || needsSearch) && <form className="space-y-2" onSubmit={e => { e.preventDefault(); void search([], clarification.trim()); }}>
        <label className="block">{choices.product_question || 'Уточнение вида изделия'}
          <input className="cc-input mt-1 block" maxLength={240} value={clarification} onChange={e => {
            localEdit.current = true;
            setClarification(e.target.value);
            setAnswers([]);
            setError('');
            setNeedsSearch(true);
          }} disabled={busy} />
        </label>
        <button className="cc-btn-secondary" disabled={busy || !needsSearch}>Применить уточнение</button>
      </form>}
      <button type="button" className="underline" disabled={busy && !request.current}
        onClick={() => closeEditor(item)}>Отменить изменения</button>
      {needsSearch ? <p role="status" className="text-sm">Примените уточнение, чтобы обновить варианты.</p> : <>
      {choices.chapter_notes_url?.startsWith('https://eec.eaeunion.org/') && <a href={choices.chapter_notes_url}
        className="block w-fit text-sm underline" target="_blank" rel="noopener noreferrer">{choices.chapter_notes_label || "Примечания к позиции"}</a>}
      {clarification.trim() === submitted && choices.question && <fieldset disabled={busy}>
        <legend className="font-medium">{choices.question.text}</legend>
        {choices.question.kind === 'unresolved_use' && <button type="button" className="cc-btn-secondary" onClick={() => void save(null)}>Сохранить без выбранного кода</button>}
        {choices.question.explanation && <p>{choices.question.explanation}</p>}
        <div className="mt-2 flex flex-wrap gap-2">{choices.question.options.map(o => <button type="button" className="cc-btn-secondary" key={o.value} onClick={() => void search([...answers, o.value])}>{o.label}</button>)}</div>
      </fieldset>}
      {answers.length > 0 && <button className="underline" disabled={busy} onClick={() => void search(answers.slice(0, -1))}>Вернуться к предыдущему ответу</button>}
      {choices.limited && <p>Показана часть совпадений. Уточните характеристики товара.</p>}
      {!choices.candidates.length && !choices.question && !choices.product_question && <p>{choices.notice || 'По описанию в справочнике не удалось подобрать код.'}</p>}
      <ul className="divide-y divide-cargo-border">{choices.candidates.map(c => <li key={c.code} className="space-y-1 py-2">
        <Link to={'/tnved?code=' + c.code} className="font-medium underline">{c.code} · {c.label}</Link>
        <p className="text-sm text-cargo-mid">{c.path.join(' › ')}</p>
        {c.evidence?.length ? <p className="text-sm text-cargo-mid">Совпадения с описанием · {c.evidence.join(', ')}</p> : null}
        {c.source && c.source.url.startsWith('https://eec.eaeunion.org/') && <p className="text-sm">
          <a className="underline" href={c.source.url + '#page=' + c.source.page} target="_blank" rel="noopener noreferrer">
            Официальный PDF ЕЭК · стр. {c.source.page}
          </a>
        </p>}
        {c.selectable !== false && <button type="button" className="cc-btn-secondary" disabled={busy || clarification.trim() !== submitted} onClick={() => void save(c.code)}>Выбрать {c.code}</button>}
      </li>)}</ul>
      </>}
    </div>}
    {error && <p role="alert">{error}</p>}
  </section>;
}

function DraftEditor({ username }: { username: string }) {
  const storageKey = 'tariff:local-invoice:' + username;
  const [draft, setDraft] = useState<Draft>();
  const [busy, setBusy] = useState(true);
  const [message, setMessage] = useState('');
  const [description, setDescription] = useState('');
  const [file, setFile] = useState<File>();
  const [saved, setSaved] = useState<SavedPage>();
  const [previews, setPreviews] = useState<Record<number, Choice>>({});
  const closedDuringBatch = useRef<Set<number>>();
  useEffect(() => {
    const controller = new AbortController();
    const id = sessionStorage.getItem(storageKey);
    if (!id) { setBusy(false); return; }
    api.get<Draft>('/local-invoice/drafts/' + encodeURIComponent(id), { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setDraft(data); })
      .catch(e => {
        if (controller.signal.aborted) return;
        if (isAxiosError(e) && e.response?.status === 404) {
          sessionStorage.removeItem(storageKey);
          setMessage('Предыдущий локальный черновик недоступен. Можно начать новый.');
        } else setMessage(errorText(e));
      }).finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [storageKey]);

  useEffect(() => {
    if (draft) return;
    const controller = new AbortController();
    api.get<SavedPage>('/local-invoice/drafts', { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setSaved(data); })
      .catch(e => { if (!controller.signal.aborted) setMessage(errorText(e)); });
    return () => controller.abort();
  }, [draft, username]);

  async function loadMore() {
    if (saved?.next_offset == null) return;
    setBusy(true);
    try {
      const { data } = await api.get<SavedPage>('/local-invoice/drafts', { params: { offset: saved.next_offset } });
      setSaved({ items: [...saved.items, ...data.items], next_offset: data.next_offset });
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  }

  async function openSaved(id: string) {
    setBusy(true);
    setMessage('');
    try {
      const { data } = await api.get<Draft>('/local-invoice/drafts/' + encodeURIComponent(id));
      sessionStorage.setItem(storageKey, data.draft_id);
      setPreviews({});
      setDraft(data);
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  }

  function forgetPreview(line: number) {
    // A batch request started before this line was saved or cancelled may
    // still return. Its other lines remain available for review.
    closedDuringBatch.current?.add(line);
    setPreviews(old => {
      if (!(line in old)) return old;
      const next = { ...old };
      delete next[line];
      return next;
    });
  }

  async function reviewAll() {
    if (!draft) return;
    const closed = new Set<number>();
    closedDuringBatch.current = closed;
    setBusy(true);
    setMessage('');
    try {
      let offset: number | null = 0;
      while (offset !== null) {
        const { data }: { data: Preview } = await api.post<Preview>(
          '/local-invoice/drafts/' + draft.draft_id + '/candidates', null, { params: { offset } });
        setPreviews(previous => ({ ...previous, ...Object.fromEntries(data.lines.filter(row => !closed.has(row.line)).map(row => [row.line, row])) }));
        offset = data.next_offset;
      }
    } catch (e) { setMessage(errorText(e)); }
    finally {
      closedDuringBatch.current = undefined;
      setBusy(false);
    }
  }

  async function download() {
    if (!draft) return;
    setBusy(true);
    setMessage('');
    try {
      const { data } = await api.get<Blob>('/local-invoice/drafts/' + draft.draft_id + '/export.xlsx', { responseType: 'blob' });
      const url = URL.createObjectURL(data);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'tariff-invoice.xlsx';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  }

  async function readPhoto(photo: File) {
    setBusy(true);
    setMessage('');
    try {
      const form = new FormData();
      form.set('file', photo);
      const { data } = await api.post<{ text: string }>('/local-invoice/drafts/label-text', form);
      setDescription(data.text);
      setMessage('Проверьте распознанный текст перед открытием черновика.');
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setMessage('');
    try {
      const form = new FormData();
      if (file) form.set('file', file);
      const { data } = file
        ? await api.post<Draft>('/local-invoice/drafts/upload', form)
        : await api.post<Draft>('/local-invoice/drafts', { description: description.trim() });
      sessionStorage.setItem(storageKey, data.draft_id);
      setPreviews({});
      setDraft(data);
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  }

  return <div className="space-y-5">
    {draft ? <>
      <div className="flex items-center justify-between"><h2 className="font-semibold">Позиции инвойса</h2>
        <button className="underline" disabled={busy} onClick={() => { setPreviews({}); sessionStorage.removeItem(storageKey); setDraft(undefined); setFile(undefined); setDescription(''); setMessage(''); }}>Начать новый инвойс</button></div>
      <div className="flex flex-wrap gap-3">
        <button className="cc-btn-secondary" disabled={busy} onClick={() => void reviewAll()}>Подобрать по всем строкам</button>
        <button className="cc-btn-secondary" disabled={busy} onClick={() => void download()}>Скачать результат XLSX</button>
      </div>
      {draft.lines.map(item => <InvoiceLine key={draft.draft_id + '-' + item.line} draftId={draft.draft_id} item={item} preview={previews[item.line]} onClose={() => forgetPreview(item.line)} onSaved={saved => { setDraft(current => current?.draft_id === draft.draft_id ? { ...current, lines: current.lines.map(row => row.line === saved.line ? saved : row) } : current); }} />)}
    </> : <form className="max-w-2xl space-y-4" onSubmit={create}>
      {saved && saved.items.length > 0 && <section aria-label="Сохранённые инвойсы" className="space-y-2">
        <h2 className="font-semibold">Сохранённые инвойсы</h2>
        <ul className="space-y-1">{saved.items.map(item => <li key={item.draft_id}>
          <button type="button" className="underline" disabled={busy} onClick={() => void openSaved(item.draft_id)}>
            {item.first_description} · строк {item.line_count}
          </button>
        </li>)}</ul>
        {saved.next_offset !== null && <button type="button" className="underline" disabled={busy} onClick={() => void loadMore()}>Показать ещё</button>}
      </section>}
      <label className="block">Файл инвойса (.xlsx)<input type="file" accept=".xlsx" disabled={busy} className="mt-1 block" onChange={e => setFile(e.target.files?.[0])} /></label>
      {!file && <label className="block">Прочитать текст с фото этикетки на этом Mac
        <input type="file" accept="image/jpeg,image/png" disabled={busy} className="mt-1 block" onChange={e => {
          const photo = e.target.files?.[0];
          e.target.value = '';
          if (photo) void readPhoto(photo);
        }} />
      </label>}
      {!file && <label className="block">Или описание позиции<textarea className="cc-input mt-1 w-full" rows={3} value={description} onChange={e => setDescription(e.target.value)} /></label>}
      <button type="submit" disabled={busy || (!file && !description.trim())} className="cc-btn-primary">Открыть черновик</button>
    </form>}
    {message && <p role="alert">{message}</p>}
  </div>;
}

export function LocalInvoice() {
  const [user, setUser] = useState<string | null>();
  const [role, setRole] = useState<string>();
  const [backedUp, setBackedUp] = useState(false);
  const [available, setAvailable] = useState<boolean>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      setError('');
      Promise.all([api.get<{enabled: boolean; draft_backup?: boolean}>('/local-invoice/profile', { signal: controller.signal }),
        api.get('/auth/me', { signal: controller.signal }).catch(e => {
          if (isAxiosError(e) && [401, 404, 405].includes(e.response?.status || 0)) return { data: {} };
          throw e;
        })]).then(([profile, session]) => {
        if (controller.signal.aborted) return;
        setAvailable(profile.data.enabled);
        setBackedUp(profile.data.draft_backup === true);
        setRole(session.data.role);
        setUser(session.data.authenticated ? session.data.username : null);
      }).catch(() => { if (!controller.signal.aborted) setError('Не удалось открыть локальный профиль инвойсов.'); });
    };
    refresh();
    const logout = () => { setUser(null); };
    window.addEventListener(loginCompleted, refresh);
    window.addEventListener(logoutCompleted, logout);
    return () => { controller.abort(); window.removeEventListener(loginCompleted, refresh); window.removeEventListener(logoutCompleted, logout); };
  }, [attempt]);
  return <section className="cc-page space-y-4">
    <h1 className="text-2xl font-semibold">Инвойс</h1>
    {error ? <p role="alert">{error} <button className="underline" onClick={() => setAttempt(attempt + 1)}>Повторить</button></p>
      : available === undefined ? <p role="status">Загрузка…</p>
      : !available ? <p>Для работы с инвойсом откройте локальный профиль с входом.{window.location.hostname === '127.0.0.1' && window.location.port === '18016' && <> <a className="underline" href="http://127.0.0.1:18018/invoice">Открыть инвойс</a></>}</p>
      : !user ? <button className="cc-btn-primary" onClick={openLoginDialog}>Войти для работы с инвойсом</button>
      : role !== 'admin' && role !== 'declarant' ? <p>Для работы с черновиком войдите как декларант или администратор.</p>
      : <><p className="text-sm text-cargo-mid">{backedUp
        ? 'Черновики сохраняются вместе с частной резервной копией на этом Mac.'
        : 'Черновик хранится временно на этом Mac. После остановки профиля восстановление зависит от сохранности его файла.'}</p><DraftEditor key={user} username={user} /></>}
  </section>;
}
