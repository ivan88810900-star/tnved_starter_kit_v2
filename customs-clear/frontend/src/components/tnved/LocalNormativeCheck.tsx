import { isAxiosError } from 'axios';
import { useCallback, useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { readSelection, type Selection } from '../../api/invoiceSelection';
import { loginCompleted, logoutCompleted, openLoginDialog } from '../AuthBar';
import { api } from '../../api/client';

type ArchiveAct = { act_code: string; short_name: string; source_revision: string };
type RuleMatch = { id: string; family: string; description: string; code_expression: string; conditions: string; exceptions?: string | null;
  document_types: string[]; document_expression?: string | null; locator: string; source_url: string; act_title: string; edition: string; valid_from?: string | null; valid_to?: string | null };
type SourceEntry = { id: string; title: string; jurisdiction: string; published?: string | null;
  adopted?: string | null; effective_from?: string | null; effective_rule?: string | null; locator: string; source_url: string;
  operation_date_status: string; observed_on?: string; public_record?: {registry_id: string; designation: string; nice_class: string; protection_until: string} };
type ApparelReview = {status: string; questions: string[]; limitations: string[]; routes: {rule_id: string; label: string; condition: string; source_url: string; locator: string; regulation_url: string; regulation_locator: string}[]};
type DocumentCheck = {key: string; label: string; status: 'SOURCE_CONFIRMED' | 'NEEDS_FACTS' | 'SOURCE_GAP';
  basis: string; next_question: string; source_url?: string};
const checkLabels = {SOURCE_CONFIRMED: 'Основание найдено в источнике', NEEDS_FACTS: 'Нужны сведения о поставке', SOURCE_GAP: 'Требуется исходный акт'};
type ProductRoutes = { status: string; document_checks?: DocumentCheck[]; sources?: {label: string; url: string}[]; questions: string[]; limitations: string[];
  routes: {rule_id: string; label: string; condition: string; locator: string; source_url: string; amendment_url?: string; amendment_locator?: string; regulation_url?: string; regulation_locator?: string}[] };
const dairyFields = {
  dairy_form: ['Продукт по составу и обработке', ['pasteurized_milk', 'Пастеризованное питьевое коровье молоко'], ['milk_powder', 'Сухое молоко'], ['dairy_ice_cream', 'Мороженое с молочными ингредиентами'], ['fruit_ice', 'Фруктовый лёд без ингредиентов животного происхождения'], ['other', 'Другой продукт']],
  dairy_consignment: ['Назначение партии', ['commercial_food', 'Коммерческая партия для питания людей'], ['personal_luggage', 'Личный багаж'], ['other', 'Другое назначение']],
  dairy_route: ['Маршрут поставки', ['third_country_to_ru', 'Прямой ввоз в Россию из Уругвая'], ['eaeu', 'Перемещение внутри ЕАЭС'], ['other', 'Другая страна или маршрут']],
  dairy_animal_share: ['Массовая доля всех ингредиентов животного происхождения', ['lt50', 'Менее 50 %'], ['ge50', '50 % и более']],
} as const;
type DairyField = keyof typeof dairyFields;
const electricalFields = {
  electrical_kind: ['Вид электротехники', ['personal_computer', 'Персональный компьютер'], ['household_vacuum', 'Бытовой пылесос'], ['network_router', 'Сетевой маршрутизатор'], ['other', 'Другой товар']],
  electrical_supply: ['Номинальное напряжение изделия', ['ac_in_range', '50–1000 В AC; максимум на всех входах и выходах до 1000 В AC и 1500 В DC'], ['dc_in_range', '75–1500 В DC; максимум на всех входах и выходах до 1000 В AC и 1500 В DC'], ['outside_range', 'Вне указанных диапазонов']],
  electrical_radio: ['Радиомодуль', ['present', 'Есть'], ['absent', 'Отсутствует']],
  electrical_crypto: ['Криптографические функции', ['present', 'Есть'], ['absent', 'Отсутствуют']],
  electrical_scope: ['Состояние и назначение', ['new_finished', 'Новое готовое изделие'], ['used', 'Бывшее в употреблении'], ['component', 'Компонент'], ['special', 'Специальное назначение']],
} as const;
type ElectricalField = keyof typeof electricalFields;
type RuleCorpus = { child_hygiene_review?: ProductRoutes | null; child_care_review?: ProductRoutes | null; toothbrush_review?: ProductRoutes | null; beverage_review?: ProductRoutes | null; curtain_review?: ProductRoutes | null; dairy_review?: ProductRoutes | null; fruit_review?: ProductRoutes | null; vehicle_review?: ProductRoutes | null; furniture_review?: ProductRoutes | null; electrical_review?: ProductRoutes | null; apparel_review?: ApparelReview | null; match_count: number; matches: RuleMatch[]; families?: { id: string; source_journal?: {scope: string; limitation: string; entries: SourceEntry[]} }[] };
const sourceDateLabels: Record<string, string> = {
  DATE_UNKNOWN: 'дата не установлена', BEFORE_PUBLICATION: 'до публикации', PENDING_EFFECT: 'до вступления в силу',
  BOUNDARY_REQUIRES_CONFIRMATION: 'границу действия нужно подтвердить', WITHIN_SOURCE_WINDOW: 'в пределах дат источника',
  BEFORE_SNAPSHOT: 'до даты выписки', ON_SNAPSHOT: 'на дату выписки', AFTER_SNAPSHOT: 'после даты выписки',
};
type Block = { rule_corpus?: RuleCorpus; hs_code: string; assessment: string; empty_message: string; notes: string[]; archive_acts: ArchiveAct[]; product_review?: { product_documents: { comparison?: string }; edition: { scope_limit?: string; scope?: {locator: string; source_url: string}; decisions: { number: number; label?: string; general_effective_date?: string | null; source_url: string }[]; limit: string }; questions: string[]; source_routes: { document_type: string; condition: string; locator: string; source_url: string }[] } };
type Reply = { items: { normative_block: Block }[] };

function RouteReferences({ route: r }: { route: ProductRoutes['routes'][number] }) {
  return <>
    {r.source_url.startsWith('https://') && <a className="underline" href={r.source_url} target="_blank" rel="noreferrer">{r.locator}</a>}
    {r.amendment_url?.startsWith('https://') && <p><a className="underline" href={r.amendment_url} target="_blank" rel="noreferrer">{r.amendment_locator ?? 'Поправка к перечню мебели · решение № 191'}</a></p>}
    {r.regulation_url?.startsWith('https://') && <p><a className="underline" href={r.regulation_url} target="_blank" rel="noreferrer">{r.regulation_locator}</a></p>}
  </>;
}

function ReviewRoutes({label, review, compact = false}: {label: string; review: ProductRoutes; compact?: boolean}) {
  return <section className="space-y-1" aria-label={label}>
    {review.questions.map(q => <p key={q}>{q}</p>)}
    {review.routes.map(r => <div key={r.rule_id + r.locator}>
      <strong>{r.label}</strong>
      {compact ? <details className="mt-1 space-y-1">
        <summary className="cursor-pointer font-medium">Что сверить по документам и где найти основание</summary>
        <p>{r.condition}</p>
        <RouteReferences route={r} />
      </details> : <> · {r.condition}{r.source_url.startsWith('https://') && ' · '}<RouteReferences route={r} /></>}
    </div>)}
    {review.sources?.filter(source => source.url.startsWith('https://') && !review.routes.some(r => r.source_url === source.url || r.regulation_url === source.url))
      .map(source => <p key={source.url}><a className="underline" href={source.url} target="_blank" rel="noreferrer">{source.label}</a></p>)}
    {review.document_checks?.length ? <details className="text-sm"><summary>Основания и недостающие документы</summary>
      <dl className="mt-2 space-y-2">{review.document_checks.map(check => <div key={check.key}>
        <dt className="font-medium">{check.label} · {checkLabels[check.status]}</dt>
        <dd>{check.basis} {check.next_question}</dd>
        {check.source_url?.startsWith('https://') && <dd><a href={check.source_url} target="_blank" rel="noreferrer" className="underline">Открыть источник</a></dd>}
      </div>)}</dl>
    </details> : null}
    {review.limitations.map(t => <p className="text-sm" key={t}>{t}</p>)}
  </section>;
}

const stainlessUseLabels: Record<string, string> = {
  '7323930000': 'Столовый прибор или кухонная принадлежность',
  '8215201000': 'Набор приборов без гальванического покрытия драгоценным металлом',
  '8215991000': 'Отдельный прибор или кухонная принадлежность без гальванического покрытия драгоценным металлом',
  '8215103000': 'Набор включает изделия с гальваническим покрытием драгоценным металлом и без него',
};

type SavedLine = Selection & { line_ref: string; code: string; description: string; clarification: string };

function InvoiceRequirements({ code, draftId, line }: Selection & { code: string }) {
  const [saved, setSaved] = useState<SavedLine>();
  const [changed, setChanged] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const reload = useCallback(() => {
    setSaved(undefined);
    setError('');
    setRefresh(n => n + 1);
  }, []);

  useEffect(() => {
    let controller: AbortController | undefined;
    const load = async () => {
      controller?.abort();
      controller = new AbortController();
      const { signal } = controller;
      try {
        const { data } = await api.get<Omit<SavedLine, keyof Selection>>(
          `/local-invoice/drafts/${draftId}/lines/${line}/handoff`,
          { params: { code, purpose: 'requirements' }, signal }
        );
        if (signal.aborted) return;
        if (data.code !== code || !/^[a-f0-9]{64}$/.test(data.line_ref)
            || typeof data.description !== 'string' || typeof data.clarification !== 'string') {
          throw new Error('Invalid invoice selection');
        }
        setSaved({ ...data, draftId, line });
        setError('');
      } catch (e) {
        if (signal.aborted) return;
        setSaved(undefined);
        setError(isAxiosError(e) && e.response?.status === 401
          ? 'Войдите, чтобы проверить сохранённую строку.'
          : 'Не удалось подтвердить строку. Проверьте выбор кода в инвойсе.');
      }
    };
    void load();
    window.addEventListener(loginCompleted, reload);
    window.addEventListener(logoutCompleted, reload);
    window.addEventListener('focus', load);
    return () => {
      controller?.abort();
      window.removeEventListener(loginCompleted, reload);
      window.removeEventListener(logoutCompleted, reload);
      window.removeEventListener('focus', load);
    };
  }, [draftId, line, code, refresh, reload]);

  if (error) return <div role="alert">{error} <button className="underline" onClick={reload}>Повторить</button></div>;
  if (!saved) return <p role="status">Сверяем строку инвойса…</p>;
  return <>
    {changed && <p role="status">Данные строки обновлены. Подтвердите условия заново.</p>}
    <RequirementsForm key={saved.line_ref} code={code} invoice={saved}
      onStale={() => { setChanged(true); reload(); }} onChecked={() => setChanged(false)} />
  </>;
}

export function LocalNormativeCheck({ code }: { code: string }) {
  const raw = useLocation().state?.invoiceSelection;
  if ((code === '9401200009' || code === '9401990009') && raw !== undefined) {
    const selection = readSelection(raw);
    if (!selection) return <p role="alert">Снова откройте товар из сохранённой строки инвойса.</p>;
    return <InvoiceRequirements key={[code, selection.draftId, selection.line].join('-')} code={code} {...selection} />;
  }
  return <RequirementsForm code={code} />;
}

function RequirementsForm({ code, invoice, onStale, onChecked }: {
  code: string; invoice?: SavedLine; onStale?: () => void; onChecked?: () => void;
}) {
  const [description, setDescription] = useState(invoice?.description ?? '');
  const ceramicTableware = /^(6911|691200)/.test(code);
  const ceramicArt = /^(6913|6914)/.test(code);
  const glassTableware = code.startsWith('7013');
  const enamelware = code === '7323940000' || code === '7323920000';
  const stainlessUse = stainlessUseLabels[code];
  const tablewareCode = ceramicTableware || ceramicArt || glassTableware || enamelware || !!stainlessUse;
  const [tablewareUse, setTablewareUse] = useState('unknown');
  const [age, setAge] = useState('unknown');
  const isBook = code === '4901990000' || code === '4903000000';
  const isStationery = code === '4820200000' || code === '4820103000';
  const asksProductKind = isBook || isStationery;
  const curtainCode = ['6303929000','5407613000','5903209000'].includes(code);
  const isCottonTwill = code === '5208330000' || code === '5209320000';
  const apparelCode = !curtainCode && /^(61|62|63|64)/.test(code);
  const [audience, setAudience] = useState('unknown');
  const [kind, setKind] = useState('unknown');
  const [layer, setLayer] = useState('unknown');
  const [months, setMonths] = useState('');
  const ageMonthsValid = months === '' || (/^\d{1,3}$/.test(months) && Number(months) <= 215);
  const showLayer = apparelCode && ['clothing','underwear','hosiery','outerwear'].includes(kind);
  const [textileUse, setTextileUse] = useState('unknown');
  const [textileStage, setTextileStage] = useState('unknown');
  const [textileDate, setTextileDate] = useState('');
  const [publication, setPublication] = useState('unknown');
  const [readerAge, setReaderAge] = useState('');
  const ageValid = readerAge === '' || (/^\d{1,2}$/.test(readerAge) && Number(readerAge) <= 18);
  const steelBath = code === '7324290000';
  const hygieneCode = steelBath || ['3922100000', '3924900009'].includes(code);
  // These headings also contain other goods. Purpose may exclude child-care list row 2.
  const basinCandidate = ['7324900009', '7326909409', '7615200000', '7616999008'].includes(code);
  const teatCode = code === '4014900000';
  const careCode = teatCode || hygieneCode || basinCandidate;
  const [careUse, setCareUse] = useState('unknown');
  const [careMaterial, setCareMaterial] = useState('unknown');
  const [careSupply, setCareSupply] = useState('unknown');
  const [careAge, setCareAge] = useState('');
  const childCare = careCode && ['feeding_teat', 'soother', 'child_bath', 'child_potty'].includes(careUse);
  const careAgeValid = !childCare || careAge === '' || (/^\d{1,3}$/.test(careAge) && Number(careAge) <= 216);
  const toothbrushCode = code === '9603210000';
  const [brushUse, setBrushUse] = useState('unknown');
  const [brushSupply, setBrushSupply] = useState('unknown');
  const [brushAge, setBrushAge] = useState('');
  const childBrush = toothbrushCode && brushUse === 'child_manual';
  const brushAgeValid = !childBrush || brushAge === '' || (/^\d{1,2}$/.test(brushAge) && Number(brushAge) <= 18);
  const beverageCode = ['2009611007', '2204219800'].includes(code);
  const [beverageForm, setBeverageForm] = useState('unknown');
  const [beverageRoute, setBeverageRoute] = useState('unknown');
  const dairyCode = ['0401209109', '0402101100', '2105001000'].includes(code);
  const [dairy, setDairy] = useState<Partial<Record<DairyField, string>>>({});
  const showAnimalShare = code === '2105001000' && dairy.dairy_form === 'dairy_ice_cream';
  const fruitCode = ['0805102000', '2007911000', '2008309009'].includes(code);
  const [fruitForm, setFruitForm] = useState('unknown');
  const [fruitConsignment, setFruitConsignment] = useState('unknown');
  const [fruitOrigin, setFruitOrigin] = useState('unknown');
  const seatCode = code === '9401200009';
  const headrestCode = code === '9401990009';
  const seating = seatCode || headrestCode;
  const vehicleCode = seating || code === '8703221099' || code === '8708705009';
  const [headrestCategory, setHeadrestCategory] = useState('unknown');
  const [vehicleKind, setVehicleKind] = useState('unknown');
  const [vehicleContext, setVehicleContext] = useState('unknown');
  const [seatConfiguration, setSeatConfiguration] = useState('unknown');
  const furnitureCode = code === '9403500009';
  const [furnitureUse, setFurnitureUse] = useState('unknown');
  const [furnitureState, setFurnitureState] = useState('unknown');
  const electricalCode = ['8471300000', '8508110000', '8517620009'].includes(code);
  const [electrical, setElectrical] = useState<Partial<Record<ElectricalField, string>>>({});
  const [direction, setDirection] = useState('unknown');
  const [operationDate, setOperationDate] = useState('');
  const [country, setCountry] = useState('');
  const [documentType, setDocumentType] = useState(seating ? '' : 'СГР');
  const [documentNumber, setDocumentNumber] = useState('');
  const [busy, setBusy] = useState(false);
  const [block, setBlock] = useState<Block>();
  const [message, setMessage] = useState('');

  const [needsLogin, setNeedsLogin] = useState(false);

  const check = useCallback(async () => {
    setNeedsLogin(false);
    setBusy(true);
    setBlock(undefined);
    setMessage('');
    try {
      const { data } = await api.post<Reply>('/non_tariff/normative-block', { items: [{
        hs_code: code, description: invoice?.description ?? description.trim(),
        ...(invoice && {invoice_selection: {draft_id: invoice.draftId, line: invoice.line, line_ref: invoice.line_ref}}),
        operation_direction: direction, operation_date: operationDate || null,
        ...(careCode && {care_use: careUse, care_material: childCare ? careMaterial : 'unknown',
          care_supply: childCare ? careSupply : 'unknown', child_care_age_months: childCare && careAge !== '' ? Number(careAge) : null}),
        ...(toothbrushCode && {toothbrush_use: brushUse,
          toothbrush_supply: childBrush ? brushSupply : 'unknown',
          toothbrush_age_years: childBrush && brushAge !== '' ? Number(brushAge) : null}),
        ...(beverageCode && {beverage_form: beverageForm, beverage_route: beverageRoute}),
        ...(dairyCode && {...dairy, dairy_animal_share: showAnimalShare ? dairy.dairy_animal_share : undefined}),
        ...(fruitCode && {fruit_form: fruitForm, fruit_consignment: fruitConsignment, fruit_origin: fruitOrigin}),
        ...(vehicleCode && {vehicle_kind: vehicleKind, vehicle_context: vehicleContext}),
        ...(seatCode && {seat_configuration: seatConfiguration}),
        ...(headrestCode && {headrest_category: headrestCategory}),
        ...(furnitureCode && {furniture_use: furnitureUse, furniture_state: furnitureState}),
        ...(electricalCode && electrical),
        ...(tablewareCode && { tableware_use: tablewareUse, tableware_age: age }),
        ...(apparelCode && {apparel_audience: audience, apparel_kind: kind, apparel_layer: showLayer ? layer : 'unknown',
          apparel_age_months: audience === 'child' && months !== '' ? Number(months) : null}),
        ...((isCottonTwill || curtainCode) && { textile_use: textileUse, textile_stage: textileStage, textile_release_date: textileDate || null }),
        ...(asksProductKind && { publication_kind: publication, reader_age_years: readerAge === '' ? null : Number(readerAge) }),
        country: country.trim() || null, permits: documentNumber.trim() ? [{ type: documentType, number: documentNumber.trim() }] : [] }] });
      const result = data.items[0]?.normative_block;
      if (result?.hs_code !== code || result.assessment !== 'INSUFFICIENT_EVIDENCE') {
        throw new Error('Unexpected local assessment');
      }
      setBlock(result);
      onChecked?.();
    } catch (error) {
      const status = isAxiosError(error) ? error.response?.status : undefined;
      if (invoice && status && [401, 403, 404, 409].includes(status)) {
        onStale?.();
        return;
      }
      setNeedsLogin(status === 401);
      setMessage(status === 401 ? 'Для проверки нужен вход.'
        : status === 503 ? 'Проверка недоступна в этом профиле.'
        : 'Не удалось получить результат. Повторите проверку.');
    } finally {
      setBusy(false);
    }
  }, [code, invoice, onStale, onChecked, careCode, careUse, childCare, careMaterial, careSupply, careAge, toothbrushCode, brushUse, childBrush, brushSupply, brushAge, beverageCode, beverageForm, beverageRoute, dairyCode, dairy, showAnimalShare, fruitCode, fruitForm, fruitConsignment, fruitOrigin, vehicleCode, vehicleKind, vehicleContext, seatCode, seatConfiguration, headrestCode, headrestCategory, furnitureCode, furnitureUse, furnitureState, electricalCode, electrical, description, direction, operationDate, country, documentType, documentNumber, tablewareCode, tablewareUse, age, apparelCode, audience, kind, showLayer, layer, months, curtainCode, isCottonTwill, textileUse, textileStage, textileDate, asksProductKind, publication, readerAge]);

  useEffect(() => {
    if (!needsLogin) return;
    const repeat = () => { void check(); };
    window.addEventListener(loginCompleted, repeat);
    return () => window.removeEventListener(loginCompleted, repeat);
  }, [needsLogin, check]);

  function clearAssessment() {
    setBlock(undefined);
    setMessage('');
    setNeedsLogin(false);
  }

  const operationFields = <>
    <label className="mt-2 block">Направление операции
      <select className="cc-input mt-1 block" value={direction} disabled={busy}
        onChange={e => { setDirection(e.target.value); clearAssessment(); }}>
        <option value="unknown">Не указано</option><option value="import">Ввоз</option><option value="export">Вывоз</option>
      </select>
    </label>
    <label className="mt-2 block">Дата операции
      <input className="cc-input mt-1 block" type="date" value={operationDate} disabled={busy}
        onChange={e => { setOperationDate(e.target.value); clearAssessment(); }} />
    </label>
  </>;

  return <div className="space-y-2">
    {invoice ? <section aria-label="Данные инвойса" className="space-y-1 break-words">
      <h4 className="font-medium">Инвойс · строка {invoice.line}</h4>
      <p>{invoice.description}</p>
      {invoice.clarification && <p>Уточнение · {invoice.clarification}</p>}
      <p className="text-xs text-cargo-mid">Исправьте сведения в инвойсе. Условия ниже подтвердите по документам.</p>
    </section> : <label className="block">Характеристики товара
      <input className="cc-input mt-1 w-full" value={description} maxLength={1000} disabled={busy}
        onChange={e => {
          setDescription(e.target.value);
          if (seating) {
            setHeadrestCategory('unknown');
            setVehicleKind('unknown');
            setVehicleContext('unknown');
            setSeatConfiguration('unknown');
          }
          clearAssessment();
        }} />
    </label>}
    {careCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>{basinCandidate ? 'Назначение изделия для проверки строки 2 перечня' : 'Предмет ухода за ребёнком'}</legend>
      <label>Назначение изделия по маркировке
        <select className="cc-input mt-1 block" value={careUse}
          onChange={e => {setCareUse(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлено</option>
          {hygieneCode && <>
            <option value="child_bath">Новая детская ванночка для купания</option>
            {steelBath
              ? <option value="household_basin">Универсальный хозяйственный таз по описанию изготовителя</option>
              : <option value="child_potty">Новый переносной детский горшок для туалета</option>}
          </>}
          {basinCandidate && <option value="household_basin">Универсальный хозяйственный таз по описанию изготовителя</option>}
          {teatCode && <>
            <option value="feeding_teat">Новая соска для кормления</option>
            <option value="soother">Новая соска-пустышка</option>
          </>}
          <option value="adult">Изделие для взрослых</option>
          <option value="medical">Разработано и изготовлено для медицинских целей</option><option value="used">Бывшее в употреблении</option>
          <option value="custom">Изготовлено по индивидуальному заказу</option><option value="other">Другое изделие</option>
        </select>
      </label>
      {childCare && <>
        <label>Материал изделия
          <select className="cc-input mt-1 block" value={careMaterial} onChange={e => {setCareMaterial(e.target.value); clearAssessment();}}>
            <option value="unknown">Не установлен</option>
            {hygieneCode ? <>
              {steelBath
                ? <option value="pressed_steel">Штампованный стальной лист по спецификации изготовителя</option>
                : <option value="polypropylene">Полипропилен по спецификации изготовителя</option>}
              <option value="metal">{steelBath ? 'Металл, вид и способ производства не установлены' : 'Металл'}</option>
            </> : <>
              <option value="vulcanized_rubber">Вулканизованная резина, кроме твёрдой</option>
              <option value="rubber_latex">Резиновый латекс</option><option value="silicone">Силикон</option>
            </>}
            <option value="other">Другой материал</option>
          </select>
        </label>
        <label>Возраст ребёнка по маркировке, месяцев
          <input className="cc-input mt-1 block" inputMode="numeric" maxLength={3} value={careAge}
            aria-invalid={!careAgeValid} onChange={e => {setCareAge(e.target.value); clearAssessment();}} />
          {!careAgeValid && <span role="alert">Укажите целое число от 0 до 216.</span>}
        </label>
        <label>Выпуск изделия
          <select className="cc-input mt-1 block" value={careSupply} onChange={e => {setCareSupply(e.target.value); clearAssessment();}}>
            <option value="unknown">Не установлен</option><option value="series">Серийный выпуск</option>
            <option value="batch">Отдельная партия</option>
          </select>
        </label>
      </>}
    </fieldset>}
    {toothbrushCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>Зубная щётка</legend>
      <label>Назначение по маркировке
        <select className="cc-input mt-1 block" value={brushUse}
          onChange={e => {setBrushUse(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлено</option><option value="child_manual">Новая ручная детская</option>
          <option value="adult">Для взрослых</option><option value="denture">Для зубных протезов</option>
          <option value="medical">Медицинское изделие</option><option value="used">Бывшая в употреблении</option>
          <option value="custom">Индивидуальный заказ</option><option value="electric">Электрическая</option>
        </select>
      </label>
      {childBrush && <>
        <label>Возраст пользователя, лет
          <input className="cc-input mt-1 block" inputMode="numeric" maxLength={2} value={brushAge}
            aria-invalid={!brushAgeValid} onChange={e => {setBrushAge(e.target.value); clearAssessment();}} />
          {!brushAgeValid && <span role="alert">Укажите целое число от 0 до 18.</span>}
        </label>
        <label>Выпуск продукции
          <select className="cc-input mt-1 block" value={brushSupply}
            onChange={e => {setBrushSupply(e.target.value); clearAssessment();}}>
            <option value="unknown">Не установлен</option><option value="series">Серийный выпуск</option>
            <option value="batch">Отдельная партия</option>
          </select>
        </label>
      </>}
    </fieldset>}
    {beverageCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>Виноградный напиток и условия ввоза</legend>
      <label>Вид напитка по документам
        <select className="cc-input mt-1 block" value={beverageForm} onChange={e => {setBeverageForm(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлен</option><option value="ordinary_grape_juice">Обычный виноградный сок</option>
          <option value="specialized_juice">Специализированная соковая продукция</option><option value="still_grape_wine">Тихое виноградное вино</option>
        </select>
      </label>
      <label>Маршрут партии напитка
        <select className="cc-input mt-1 block" value={beverageRoute} onChange={e => {setBeverageRoute(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлен</option><option value="commercial_chile_to_ru">Коммерческий ввоз из Чили в Россию</option>
          <option value="personal">Личный ввоз</option><option value="other">Другой маршрут</option>
        </select>
      </label>
    </fieldset>}
    {dairyCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>Молочная продукция и условия ввоза</legend>
      {(Object.keys(dairyFields) as DairyField[]).filter(field => field !== 'dairy_animal_share' || showAnimalShare).map(field => {
        const [label, ...options] = dairyFields[field];
        return <label key={field}>{label}
          <select className="cc-input mt-1 block" value={dairy[field] ?? 'unknown'}
            onChange={e => {setDairy({...dairy, [field]: e.target.value}); clearAssessment();}}>
            <option value="unknown">Не установлено</option>
            {options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select>
        </label>;
      })}
    </fieldset>}
    {fruitCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>Цитрусовые и условия ввоза</legend>
      <label>Продукт по документам
        <select className="cc-input mt-1 block" value={fruitForm} onChange={e => {setFruitForm(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлено</option><option value="fresh_whole">Целые свежие сладкие апельсины</option>
          <option value="dried">Сушёные плоды</option><option value="cooked_jam">Уваренный цитрусовый джем, подтверждённое содержание сахара более 30 мас. %</option>
          <option value="preserved_citrus">Дольки без добавок спирта и сахара по ЕТТ (показатель по примечаниям 2–3 не более 9 %), первичная упаковка нетто менее 4,5 кг</option>
          <option value="other">Другой продукт</option>
        </select>
      </label>
      <label>Способ ввоза
        <select className="cc-input mt-1 block" value={fruitConsignment} onChange={e => {setFruitConsignment(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлен</option><option value="commercial_food">Коммерческая грузовая партия пищевого продукта</option>
          <option value="passenger_baggage">Багаж пассажира</option><option value="postal">Почта или экспресс-груз</option><option value="other">Другой способ</option>
        </select>
      </label>
      <label>Происхождение и маршрут поставки
        <select className="cc-input mt-1 block" value={fruitOrigin} onChange={e => {setFruitOrigin(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлены</option><option value="EG">Выращено и отгружено из Египта напрямую в РФ</option>
          <option value="other_third_country">Другая третья страна или маршрут</option><option value="eaeu">Перемещение внутри ЕАЭС</option>
        </select>
      </label>
    </fieldset>}
    {vehicleCode && <fieldset className="grid min-w-0 gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>{seatCode ? 'Автомобильное сиденье' : headrestCode ? 'Часть сиденья' : 'Транспортное средство или запасная часть'}</legend>
      {headrestCode && vehicleKind !== 'vehicle_headrest' && <p className="text-sm sm:col-span-2">
        Код охватывает разные части сидений. Здесь можно проверить отдельный подголовник. Встроенный проверяйте с сиденьем, комплект — по составу.
      </p>}
      <label className="min-w-0">Товар по документации изготовителя
        <select className="cc-input mt-1 block" value={vehicleKind} onChange={e => {
          setVehicleKind(e.target.value);
          setHeadrestCategory('unknown');
          setVehicleContext('unknown');
          setSeatConfiguration('unknown');
          clearAssessment();
        }}>
          <option value="unknown">Не установлено</option>
          {headrestCode ? <option value="vehicle_headrest">Отдельный готовый подголовник сиденья</option>
            : seatCode ? <option value="vehicle_seat">Готовое сиденье автомобиля</option> : <>
            <option value="m1_passenger">Легковой автомобиль категории M1</option>
            <option value="replacement_wheel">Сменное колесо без шины</option>
          </>}
          <option value="other">{headrestCode ? 'Комплект, встроенная или другая деталь' : seatCode ? 'Часть сиденья или другой товар' : 'Другой товар'}</option>
        </select>
      </label>
      <label className="min-w-0">Условия поставки
        <select className="cc-input mt-1 block" value={vehicleContext}
          disabled={(seatCode && vehicleKind !== 'vehicle_seat') || (headrestCode && vehicleKind !== 'vehicle_headrest')}
          onChange={e => {setVehicleContext(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлены</option>
          {!seating && <>
            <option value="series">Серийный тип, обычный коммерческий ввоз</option>
            <option value="single">Единичное ТС для собственных нужд физлица</option>
          </>}
          <option value="replacement">{headrestCode ? 'Новый, для замены' : seatCode ? 'Новое, для замены' : 'Новая отдельная запасная часть для эксплуатируемого автомобиля'}</option>
          <option value="assembly">Компонент для сборки</option>
          <option value="used_component">{headrestCode ? 'Бывший в употреблении или восстановленный' : seatCode ? 'Бывшее в употреблении или восстановленное' : 'Бывший в употреблении компонент'}</option>
          <option value="temporary">Временный ввоз</option><option value="special">Специальное назначение</option>
          <option value="other">Другой случай</option>
        </select>
      </label>
      {headrestCode && vehicleKind === 'vehicle_headrest' && <>
        <label className="min-w-0 sm:col-span-2">Категория автомобиля по документам
          <select className="cc-input mt-1 block" value={headrestCategory}
            onChange={e => {setHeadrestCategory(e.target.value); clearAssessment();}}>
            <option value="unknown">Не установлена</option>
            <option value="m1">Легковой автомобиль M1</option>
            <option value="other">Другая категория</option>
          </select>
        </label>
        {vehicleContext === 'replacement' && <p className="text-sm sm:col-span-2">
          Отдельная запасная часть для автомобиля, который уже эксплуатируется.
        </p>}
      </>}
      {seatCode && vehicleKind === 'vehicle_seat' && <label className="min-w-0 sm:col-span-2">
        Комплектность по документации изготовителя
        <select className="cc-input mt-1 block" value={seatConfiguration}
          onChange={e => {setSeatConfiguration(e.target.value); clearAssessment();}}>
          <option value="unknown">Не уточнена</option>
          <option value="complete">Одно готовое сиденье без подголовника</option>
          <option value="integrated">Одно сиденье со встроенным подголовником</option>
          <option value="separate">Отдельная деталь или комплект изделий</option>
        </select>
      </label>}
      {seatCode && vehicleContext === 'replacement' && seatConfiguration !== 'separate' && <p className="text-sm sm:col-span-2">
        Отдельная запасная часть для автомобиля, который уже эксплуатируется.
      </p>}
    </fieldset>}
    {furnitureCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>Шкаф по документации изготовителя</legend>
      <label>Назначение шкафа
        <select className="cc-input mt-1 block" value={furnitureUse} onChange={e => {setFurnitureUse(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлено</option><option value="household_wardrobe">Бытовая мебель для взрослых</option>
          <option value="child_wardrobe">Детская мебель</option><option value="preschool_wardrobe">Для дошкольного учреждения</option>
          <option value="school_wardrobe">Для учебного заведения</option><option value="other">Другое назначение</option>
        </select>
      </label>
      <label>Состояние и комплектность
        <select className="cc-input mt-1 block" value={furnitureState} onChange={e => {setFurnitureState(e.target.value); clearAssessment();}}>
          <option value="unknown">Не установлены</option><option value="new_complete">Новое готовое изделие</option>
          <option value="new_disassembled">Полный комплект в разобранном виде</option><option value="part">Отдельная деталь</option>
          <option value="used">Бывший в употреблении шкаф</option><option value="exhibition">Выставочный или рекламный образец</option>
          <option value="individual_order">Изделие по индивидуальному заказу</option><option value="other">Другой случай</option>
        </select>
      </label>
    </fieldset>}
    {electricalCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <legend>Электротехника по документам изготовителя</legend>
      <p className="text-sm sm:col-span-2">Для предельного напряжения учитываются все входы и выходы изделия, кроме импульса искрового разряда.</p>
      {(Object.keys(electricalFields) as ElectricalField[]).map(field => {
        const [label, ...options] = electricalFields[field];
        return <label key={field}>{label}
          <select className="cc-input mt-1 block" value={electrical[field] ?? 'unknown'}
            onChange={e => {setElectrical({...electrical, [field]: e.target.value}); clearAssessment();}}>
            <option value="unknown">Не установлено</option>
            {options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select>
        </label>;
      })}
    </fieldset>}
    {apparelCode && <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
      <label>Для кого изготовлен товар
        <select className="cc-input mt-1 block" value={audience} onChange={e => {setAudience(e.target.value); setMonths(''); clearAssessment();}}>
          <option value="unknown">Не указано</option><option value="adult">Для взрослых</option><option value="child">Для детей или подростков</option>
        </select>
      </label>
      <label>Вид изделия по документам изготовителя
        <select className="cc-input mt-1 block" value={kind} onChange={e => {setKind(e.target.value); setLayer('unknown'); clearAssessment();}}>
          <option value="unknown">Не указан</option><option value="clothing">Одежда, вид нужно уточнить</option>
          <option value="underwear">Нательное или купальное бельё</option><option value="hosiery">Чулочно-носочные изделия</option>
          <option value="outerwear">Обычная одежда второго или третьего слоя</option><option value="footwear">Обычная неваляная обувь</option>
          <option value="coarse_felt_footwear">Грубошерстная валяная обувь</option><option value="bed_linen">Постельное бельё</option>
          <option value="special">Специальное, защитное или ортопедическое изделие</option><option value="other">Другой вид</option>
        </select>
      </label>
      {showLayer && <label>Слой одежды по документам
        <select className="cc-input mt-1 block" value={layer} onChange={e => {setLayer(e.target.value); clearAssessment();}}>
          <option value="unknown">Не указан</option><option value="first">Первый</option><option value="second">Второй</option><option value="third">Третий</option>
        </select>
      </label>}
      {audience === 'child' && <label>Возраст по маркировке, полных месяцев
        <input className="cc-input mt-1 block" inputMode="numeric" value={months} maxLength={3} aria-invalid={!ageMonthsValid}
          onChange={e => {setMonths(e.target.value); clearAssessment();}}/>
        {!ageMonthsValid && <span role="alert">Укажите целое число от 0 до 215.</span>}
      </label>}
    </fieldset>}
    {curtainCode && <fieldset className="space-y-2" disabled={busy}><legend>Назначение и состояние текстиля</legend>
      <label>Назначение по документам изготовителя<select className="cc-input block" value={textileUse} onChange={e => {setTextileUse(e.target.value);clearAssessment();}}>
        <option value="unknown">Не установлено</option><option value="adult_home_furnishing">Новая бытовая штора или ткань для пошива штор и портьер для взрослых</option>
        <option value="technical">Техническое назначение по документации изготовителя</option><option value="child">Для детей</option>
      </select></label>
      <label>Форма поставки<select className="cc-input block" value={textileStage} onChange={e => {setTextileStage(e.target.value);clearAssessment();}}>
        <option value="unknown">Не установлена</option><option value="finished_curtain">Готовая штора</option>
        <option value="finished_fabric_roll">Готовая ткань в рулоне</option><option value="raw_for_finishing">Материал для дальнейшей отделки</option>
      </select></label>
    </fieldset>}
    {isCottonTwill && <fieldset className="space-y-2" disabled={busy}>
      <label className="block">Назначение текстиля по сведениям изготовителя
        <select className="cc-input mt-1 block" value={textileUse} onChange={e => { setTextileUse(e.target.value); clearAssessment(); }}>
          <option value="unknown">Не указано</option>
          <option value="adult_clothing">Для одежды взрослых</option>
          <option value="child_clothing">Для детской одежды</option>
          <option value="technical">Техническое назначение</option>
        </select>
      </label>
      <label className="block">В каком виде поставляется товар
        <select className="cc-input mt-1 block" value={textileStage} onChange={e => { setTextileStage(e.target.value); clearAssessment(); }}>
          <option value="unknown">Не указано</option>
          <option value="finished_fabric_roll">Готовая ткань в рулоне</option>
          <option value="greige_for_finishing">Суровая ткань для дальнейшей отделки</option>
          <option value="raw_fibre">Необработанное волокно</option>
          <option value="finished_article">Готовое изделие</option>
        </select>
      </label>
      <label className="block">Дата выпуска в обращение, если известна
        <input className="cc-input mt-1 block" type="date" value={textileDate}
          onChange={e => { setTextileDate(e.target.value); clearAssessment(); }} />
      </label>
    </fieldset>}
    {asksProductKind && <fieldset className="space-y-2" disabled={busy}>
      <label className="block">{isStationery ? 'Назначение по сведениям изготовителя' : 'Вид издания по сведениям издателя'}
        <select className="cc-input mt-1 block" value={publication} onChange={e => { setPublication(e.target.value); clearAssessment(); }}>
          <option value="unknown">Не указан</option>
          {isStationery ? <>
            <option value="school_exercise_book">Бумажная тетрадь для самостоятельных записей детей и подростков</option>
            <option value="office_notepad">Офисный блокнот для взрослых</option>
          </> : <>
            <option value="child_printed_book">Детская печатная книга для чтения</option>
            <option value="child_picture_book">Детская книжка-картинка</option>
            <option value="child_coloring_book">Детская книга для раскрашивания</option>
            <option value="textbook">Учебник или учебное пособие</option>
            <option value="toy_book">Игрушка в форме книги</option>
          </>}
          {code !== '4903000000' && <option value="printed_workbook">Печатное учебное пособие с готовыми заданиями</option>}
        </select>
      </label>
      <label className="block">{isStationery ? 'Минимальный возраст по маркировке, лет' : 'Минимальный возраст читателя по сведениям издателя, лет'}
        <input className="cc-input mt-1 block" type="text" inputMode="numeric" maxLength={2} value={readerAge} aria-invalid={!ageValid}
          onChange={e => { setReaderAge(e.target.value); clearAssessment(); }} />
      </label>
      {!ageValid && <p role="alert">Укажите целое число от 0 до 18 или оставьте поле пустым.</p>}
    </fieldset>}
    {tablewareCode && <fieldset className="space-y-2" disabled={busy}>
      {stainlessUse && <legend>Коррозионностойкая сталь · выпуск в обращение в России</legend>}
      {stainlessUse && <p className="text-sm">Если материал, покрытие или рынок сбыта не подтверждены, оставьте «Не указано».</p>}
      <label className="block">Назначение по маркировке изготовителя
        <select className="cc-input mt-1 block" value={tablewareUse} onChange={e => { setTablewareUse(e.target.value); setAge('unknown'); clearAssessment(); }}>
          <option value="unknown">Не указано</option>
          {ceramicTableware && <>
            <option value="adult_ceramic_food">Столовая или кухонная пищевая керамическая посуда для взрослых</option>
            <option value="child_food_ceramic">Детская пищевая керамическая посуда</option>
          </>}
          {(ceramicTableware || ceramicArt) && <option value="food_decorative_ceramic">Подарочное или декоративное керамическое изделие для пищевых продуктов</option>}
          {(ceramicTableware || code.startsWith('6914')) && <option value="adult_artistic_ceramic">Художественная пищевая керамическая посуда или стопки для взрослых</option>}
          {glassTableware && <>
            <option value="child_food_glass">Детская стеклянная посуда для еды или питья</option>
            <option value="heat_resistant_colorless_glass">Хозяйственная посуда из бесцветного жаростойкого стекла</option>
            <option value="glass_ceramic_cookware">Хозяйственная посуда из ситалла</option>
          </>}
          {stainlessUse ? <>
            {code === '7323930000' && <option value="stainless_tableware">Хозяйственная посуда</option>}
            <option value={code === '8215103000' ? 'stainless_mixed_plated_set' : 'stainless_cutlery'}>{stainlessUse}</option>
            <option value="other_household_item">Другое изделие вне указанных назначений</option>
          </> : enamelware ? <>
            <option value="enameled_steel_household">Хозяйственная посуда из эмалированной стали для выпуска в обращение в РФ</option>
            <option value="enameled_cast_iron_household">Хозяйственная посуда из эмалированного чугуна для выпуска в обращение в РФ</option>
            <option value="other_household_item">Другое хозяйственное изделие, назначение посуды исключено</option>
          </> : <option value="non_food">Изделие без пищевого назначения</option>}
          {code === '7013371000' && <option value="child_drinking_cup">Изготовитель подтвердил назначение детской чашки, поильника или аналогичного изделия для питья</option>}
        </select>
      </label>
      {tablewareUse !== 'unknown' && tablewareUse !== 'other_household_item' && <label className="block">Для какого возраста предназначено изделие
        <select className="cc-input mt-1 block" value={age} onChange={e => { setAge(e.target.value); clearAssessment(); }}>
          <option value="unknown">Возраст не указан</option>
          <option value="under_3">До 3 лет</option>
          <option value="exactly_3">Ровно 3 года</option>
          <option value="over_3">Дети старше 3 лет, включая подростков</option>
          <option value="adult">Для взрослых</option>
        </select>
      </label>}
    </fieldset>}
    {seating && operationFields}
    <details>
      <summary className="cursor-pointer">{seating ? 'Страна и реквизиты документа' : 'Операция, страна и реквизиты для проверки'}</summary>
      {!seating && operationFields}
      <div className="mt-2 space-y-2">
        <label className="block">Страна происхождения
          <input className="cc-input mt-1 w-full" maxLength={100} value={country} disabled={busy} onChange={e => { setCountry(e.target.value); clearAssessment(); }} />
        </label>
        <label className="block">Вид документа
          <select value={documentType} className="cc-input mt-1 block" disabled={busy} onChange={e => {
              setDocumentType(e.target.value);
              if (seating) setDocumentNumber('');
              clearAssessment();
            }}>
            {seating && <option value="">Не указан</option>}
            <option value="СГР">Свидетельство о государственной регистрации</option>
            <option value="ДС">Декларация о соответствии</option>
            <option value="СС">Сертификат соответствия</option>
          </select>
        </label>
        <label className="block">Номер {documentType}, если известен
          <input className="cc-input mt-1 w-full" maxLength={160} autoComplete="off" value={documentNumber} disabled={busy || !documentType} onChange={e => { setDocumentNumber(e.target.value); clearAssessment(); }} />
        </label>
      </div>
    </details>
    <button type="button" disabled={busy || !ageValid || !ageMonthsValid || !brushAgeValid || !careAgeValid} onClick={check} className="rounded border px-3 py-1">
      {busy ? 'Идёт проверка…' : 'Проверить требования к товару'}
    </button>
    <div role="status" className="space-y-1">
      {message && <p>{message}{needsLogin && <> <button type="button" className="underline" onClick={openLoginDialog}>Войти и проверить</button></>}</p>}
      {block && <>
        <p className="font-medium">{seating && block.rule_corpus?.vehicle_review?.status === 'CONDITIONAL_ROUTE'
          ? 'Возможный документ по перечню. Применимость к поставке не подтверждена.'
          : block.empty_message}</p>
        {block.rule_corpus?.child_hygiene_review && <ReviewRoutes label="Документы для детской ванночки или горшка" review={block.rule_corpus.child_hygiene_review} />}
        {block.rule_corpus?.child_care_review && <ReviewRoutes label="Основания для проверки детских сосок" review={block.rule_corpus.child_care_review} />}
        {block.rule_corpus?.toothbrush_review && <ReviewRoutes label="Документы для детской зубной щётки" review={block.rule_corpus.toothbrush_review} />}
        {block.rule_corpus?.beverage_review && <ReviewRoutes label="Документы для виноградного сока и вина" review={block.rule_corpus.beverage_review} />}
        {block.rule_corpus?.curtain_review && <ReviewRoutes label="Документы для штор и тканей" review={block.rule_corpus.curtain_review} />}
        {block.rule_corpus?.dairy_review && <ReviewRoutes label="Документы для ввоза молочной продукции" review={block.rule_corpus.dairy_review} />}
        {block.rule_corpus?.fruit_review && <ReviewRoutes label="Фитосанитарные условия ввоза цитрусовых" review={block.rule_corpus.fruit_review} />}
        {block.rule_corpus?.vehicle_review && <ReviewRoutes
          label={headrestCode ? 'Условия для отдельного подголовника' : seatCode ? 'Условия для автомобильного сиденья' : 'Условия для автомобиля и колеса'}
          review={block.rule_corpus.vehicle_review} compact={seating} />}
        {block.rule_corpus?.furniture_review && <ReviewRoutes label="Условия для мебели" review={block.rule_corpus.furniture_review} />}
        {block.rule_corpus?.electrical_review && <ReviewRoutes label="Условия для электротехники" review={block.rule_corpus.electrical_review} />}
        {block.rule_corpus?.apparel_review && <section className="space-y-1" aria-label="Требования к изделию">
          {block.rule_corpus.apparel_review.questions.map(q => <p key={q}>{q}</p>)}
          {block.rule_corpus.apparel_review.routes.map(r => <div key={r.rule_id}>
            <strong>{r.label}</strong><p>{r.condition}</p>
            {r.source_url.startsWith('https://') && <a className="underline" href={r.source_url} target="_blank" rel="noreferrer">{r.locator}</a>}
            {r.regulation_url.startsWith('https://') && <p><a className="underline" href={r.regulation_url} target="_blank" rel="noreferrer">{r.regulation_locator}</a></p>}
          </div>)}
          {block.rule_corpus.apparel_review.limitations.map(t => <p className="text-sm" key={t}>{t}</p>)}
        </section>}
        {block.rule_corpus && <section aria-label="Совпадения с нормативными перечнями">
          {block.rule_corpus.match_count > 0 ? <details>
            <summary className="cursor-pointer">Совпадения с перечнями ({block.rule_corpus.match_count})</summary>
            <p className="my-2 text-sm">Совпадение по коду предварительное. Сверьте назначение товара, исключения и редакцию на дату операции.</p>
            <ul className="space-y-3">{block.rule_corpus.matches.map(rule => <li key={rule.id}>
              <strong>{rule.description}</strong> · {rule.code_expression}
              {rule.exceptions && <p>Исключения · {rule.exceptions}</p>}
              <details className="my-1">
                <summary className="cursor-pointer">Условия и документы в источнике</summary>
                <p>{rule.conditions}</p>
                {rule.document_types.length > 0 && <p>В перечне указано · {rule.document_expression || rule.document_types.join(', ')}</p>}
                <p className="text-xs">{rule.edition}
                  {rule.valid_from && <> · с <time dateTime={rule.valid_from}>{rule.valid_from.split('-').reverse().join('.')}</time></>}
                  {rule.valid_to && <> по <time dateTime={rule.valid_to}>{rule.valid_to.split('-').reverse().join('.')}</time></>}
                  {!rule.valid_from && <> · дата вступления требует проверки</>}
                </p>
              </details>
              {rule.source_url.startsWith('https://') && <a className="underline" href={rule.source_url} target="_blank" rel="noreferrer">{rule.act_title} · {rule.locator}</a>}
            </li>)}</ul>
          </details> : <p>В подключённых перечнях совпадений по коду нет. Покрытие требований неполное.</p>}
        </section>}
        {block.rule_corpus?.families?.some(f => f.source_journal?.entries.length) && <details>
          <summary className="cursor-pointer">Редакции актов и открытые выписки</summary>
          {block.rule_corpus.families.map(f => f.source_journal && <section key={f.id} className="mt-3">
            <h4 className="font-medium">{f.source_journal.scope}</h4>
            <p>{f.source_journal.limitation}</p>
            <ul className="mt-2 space-y-2">{f.source_journal.entries.map(e => <li key={e.id}>
              <strong>{e.title}</strong> · {e.jurisdiction}
              {e.observed_on && <p>Выписка от {e.observed_on}</p>}
              {e.published && <p>Опубликовано {e.published}</p>}
              {e.effective_from && <p>Вступление в силу · {e.effective_from}</p>}
              {e.effective_rule && <p>{e.effective_rule}</p>}
              {e.public_record && <p>{e.public_record.designation} · № {e.public_record.registry_id} · класс МКТУ {e.public_record.nice_class}
                {e.public_record.protection_until && <> · срок защиты по выписке до {e.public_record.protection_until}</>}</p>}
              <p>Дата операции относительно источника · {sourceDateLabels[e.operation_date_status] ?? 'требует проверки'}</p>
              {e.source_url.startsWith('https://') && <a className="underline" href={e.source_url} rel="noreferrer" target="_blank">{e.locator}</a>}
            </li>)}</ul>
          </section>)}
        </details>}
        {block.notes.map(note => <p key={note}>{note}</p>)}
        {block.product_review && <section className="space-y-2">
          {block.product_review.product_documents.comparison === 'NUMBER_MATCH_ONLY' && <p>Номер найден в локальной выписке. Соответствие документа товару и поставке требует проверки.</p>}
          {block.product_review.product_documents.comparison === 'NO_NUMBER_IN_LOCAL_EXCERPT' && <p>В подключённой локальной выписке этот номер не найден.</p>}
          {block.product_review.product_documents.comparison === 'EXCERPT_NOT_CONFIGURED' && <p>В этом профиле локальная выписка для сверки номера не подключена.</p>}
          {block.product_review.questions.length > 0 && <><h4 className="font-medium">Что уточнить</h4><ul className="list-disc pl-5">{block.product_review.questions.map(q => <li key={q}>{q}</li>)}</ul></>}
          <details><summary className="cursor-pointer">Условия по официальным источникам</summary>
            <ul className="space-y-2 pt-2">{block.product_review.source_routes.map(r => <li key={r.document_type + r.locator}>
              <strong>{r.document_type}</strong> · {r.condition}
              {r.source_url.startsWith('https://') && <> · <a className="underline" href={r.source_url} target="_blank" rel="noreferrer">{r.locator}</a></>}
            </li>)}</ul>
            {block.product_review.edition.scope_limit && <p className="mt-2">{block.product_review.edition.scope_limit}
              {block.product_review.edition.scope?.source_url.startsWith('https://') && <> · <a className="underline" href={block.product_review.edition.scope.source_url} target="_blank" rel="noreferrer">{block.product_review.edition.scope.locator}</a></>}
            </p>}
            {block.product_review.edition.decisions.length > 0 && <>
              <p className="mt-2 font-medium">Общие даты вступления в силу</p>
              <ul>{block.product_review.edition.decisions.map(d => <li key={d.source_url + d.number}>
                <a className="underline" href={d.source_url} target="_blank" rel="noreferrer">{d.label || 'Решение № ' + d.number}</a> · {d.general_effective_date ? <time dateTime={d.general_effective_date}>{d.general_effective_date.split('-').reverse().join('.')}</time> : 'дата требует проверки'}
              </li>)}</ul>
            </>}
            <p>{block.product_review.edition.limit}</p>
          </details>
        </section>}
        {block.archive_acts.length > 0 && <ul>{block.archive_acts.map(act =>
          <li key={act.act_code}>Архивная карточка {act.act_code} · {act.short_name} · {act.source_revision}</li>)}</ul>}
      </>}
    </div>
  </div>;
}
