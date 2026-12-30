import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, type Charge, type MonthData, type Vat } from "../api";
import { CHARGES_STARTED, reportCharges } from "../components/ChargeAlerts";
import { Chevron } from "../components/Chevron";
import { AlertIcon, CheckIcon, MailIcon, PlusIcon, PrinterIcon, SearchIcon, WhatsAppIcon } from "../components/icons";
import { InvoiceImage, invoiceFileName, readyParts, useInvoiceTabs } from "../components/Invoices";
import { Modal } from "../components/Modal";
import { MonthBoard, type StripCell } from "../components/MonthBoard";
import { StatusBadge } from "../components/StatusBadge";
import { toast, toastError } from "../components/toast";
import {
  currentMonth,
  formatMoney,
  formatMoneyWhole,
  formatPhone,
  formatShortDateTime,
  formatSum,
  monthLabel,
  parseMoney,
  shiftMonth,
  splitAmount,
  vatPart,
} from "../format";
import { matchesClient } from "../search";
import { localPhone, openWhatsAppModal, refreshWhatsApp, useWhatsApp } from "../whatsapp";

type Filter = "all" | "pending" | "failed" | "charged";

// The WhatsApp run's filters come first.
const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "הכל" },
  { key: "charged", label: "חויבו" },
  { key: "failed", label: "נכשלו" },
  { key: "pending", label: "לא חויבו" },
];

const MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

/** Keeps an email address (left to right) whole inside a Hebrew sentence. */
const isolate = (text: string) => `\u2068${text}\u2069`;

function matchesFilter(row: Charge, filter: Filter): boolean {
  if (filter === "all") return true;
  if (filter === "pending") return row.status === "pending" || row.status === "processing";
  // A sent invoice was charged first, so "charged" covers both.
  if (filter === "charged") return row.status === "charged" || row.status === "sent";
  return row.status === filter;
}

// Same rule as the backend's charge-all: an inactive kindergarten is never charged with the rest.
const isChargeable = (r: Charge) =>
  r.client.active && (r.status === "pending" || r.status === "failed") && (r.amount ?? 0) > 0;

/** What a charge of this row would take now: the rest, when some of its parts already went through. */
const leftToCharge = (r: Charge) => Math.round(((r.amount ?? 0) - r.charged_amount) * 100) / 100;

const isDone = (r: Charge) => r.status === "charged" || r.status === "sent";
/** Some of the bill's parts went through and the rest didn't. */
const isPartial = (r: Charge) => !isDone(r) && r.charged_amount > 0;

const BILL_NAMES = ["", "", "חיוב שני", "חיוב שלישי", "חיוב רביעי"];
const billName = (r: Charge) => BILL_NAMES[r.bill_no] ?? `חיוב ${r.bill_no}`;

/** The rows that offer another charge: each kindergarten's last one, once all of them went through. */
function rowsToAddTo(rows: Charge[]): Set<number> {
  const last = new Map<number, Charge>();
  const open = new Set<number>();
  for (const r of rows) {
    if (!isDone(r)) open.add(r.client.id);
    if (r.bill_no > (last.get(r.client.id)?.bill_no ?? 0)) last.set(r.client.id, r);
  }
  const offered = [...last.values()].filter((r) => !open.has(r.client.id) && r.client.active && r.client.has_card_token);
  return new Set(offered.map((r) => r.id));
}

export function Billing() {
  const [params, setParams] = useSearchParams();
  const paramMonth = params.get("m");
  const month = paramMonth && MONTH_RE.test(paramMonth) ? paramMonth : currentMonth();
  const [data, setData] = useState<MonthData | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [confirming, setConfirming] = useState(false);

  // ?f=failed (from a failed-charge alert) opens on that filter; the parameter is then dropped,
  // so the same link works again after the filter was changed by hand.
  const paramFilter = params.get("f");
  useEffect(() => {
    if (!paramFilter) return;
    if (FILTERS.some((f) => f.key === paramFilter)) setFilter(paramFilter as Filter);
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("f");
        return next;
      },
      { replace: true },
    );
  }, [paramFilter, setParams]);

  const load = useCallback(async () => {
    try {
      const fresh = await api.month(month);
      setData(fresh);
      reportCharges(fresh.rows);
    } catch (err) {
      toastError(err);
    }
  }, [month]);

  useEffect(() => {
    setData(null);
    load();
  }, [load]);

  // Keep refreshing while charges or WhatsApp sends run in the background.
  useEffect(() => {
    if (!data?.summary.processing_count && !data?.summary.sending_count) return;
    const t = setTimeout(load, data.summary.processing_count ? 1500 : 2500);
    return () => clearTimeout(t);
  }, [data, load]);

  const setMonth = (m: string) => setParams(m === currentMonth() ? {} : { m });

  const rows = useMemo(
    () => (data?.rows ?? []).filter((r) => matchesFilter(r, filter) && matchesClient(r.client, query)),
    [data, filter, query],
  );
  const chargeable = useMemo(() => (data?.rows ?? []).filter(isChargeable), [data]);
  const sendable = useMemo(() => (data?.rows ?? []).filter(isSendable), [data]);
  const canAddTo = useMemo(() => rowsToAddTo(data?.rows ?? []), [data]);
  const [addingTo, setAddingTo] = useState<Charge | null>(null);
  const wa = useWhatsApp();
  const [confirmingSend, setConfirmingSend] = useState(false);

  // A failed send may mean WhatsApp was unlinked (e.g. removed on the phone): re-read its status.
  const failedSends = (data?.rows ?? []).filter((r) => r.wa_state === "failed").length;
  useEffect(() => {
    if (failedSends && !data?.summary.sending_count) refreshWhatsApp().catch(() => undefined);
  }, [failedSends, data?.summary.sending_count]);

  const startSendAll = async () => {
    setConfirmingSend(false);
    try {
      const { started } = await api.sendWhatsAppAll(month);
      toast(started ? `שולחים בוואטסאפ את החשבוניות של ${started} חיובים…` : "אין חשבוניות לשליחה");
      load();
    } catch (err) {
      toastError(err);
    }
  };

  const startChargeAll = async () => {
    setConfirming(false);
    try {
      const { started } = await api.chargeAll(month);
      toast(started ? `מחייבים ${started} גנים…` : "אין גנים לחיוב");
      if (started) window.dispatchEvent(new Event(CHARGES_STARTED));
      load();
    } catch (err) {
      toastError(err);
    }
  };

  const s = data?.summary;
  const cells: StripCell[] = (data?.rows ?? []).map((r) => ({ key: r.id, status: r.status, name: r.client.name }));

  return (
    <div className="stack">
      <div className="page-head">
        <div className="month-switch">
          {/* RTL: the previous month is on the right, the next on the left. */}
          <button className="icon-btn icon-btn-ring" onClick={() => setMonth(shiftMonth(month, -1))} aria-label="חודש קודם">
            <Chevron direction="right" />
          </button>
          <h1>{monthLabel(month)}</h1>
          <button className="icon-btn icon-btn-ring" onClick={() => setMonth(shiftMonth(month, 1))} aria-label="חודש הבא">
            <Chevron direction="left" />
          </button>
          {month !== currentMonth() && (
            <button className="btn btn-ghost btn-sm" onClick={() => setMonth(currentMonth())}>
              לחודש הנוכחי
            </button>
          )}
        </div>
        <div className="head-actions">
          {wa?.linked && (sendable.length > 0 || !!s?.sending_count) && (
            <button
              className="btn btn-whatsapp btn-charge"
              disabled={!sendable.length || !!s?.sending_count}
              onClick={() => setConfirmingSend(true)}
            >
              {s?.sending_count ? (
                <>
                  <span className="spinner" aria-hidden /> שולח בוואטסאפ…
                </>
              ) : (
                <>
                  <WhatsAppIcon /> שליחת כל החשבוניות <span className="btn-count">{sendable.length}</span>
                </>
              )}
            </button>
          )}
          <button
            className="btn btn-primary btn-charge"
            disabled={!chargeable.length || !!s?.processing_count}
            onClick={() => setConfirming(true)}
          >
            {s?.processing_count ? (
              <>
                <span className="spinner" aria-hidden /> מחייב…
              </>
            ) : (
              <>
                חיוב כל הגנים <span className="btn-count">{chargeable.length}</span>
              </>
            )}
          </button>
        </div>
      </div>

      {!s ? (
        <div className="sk sk-board" />
      ) : (
        <MonthBoard
          collected={formatMoneyWhole(s.charged_amount)}
          total={formatMoneyWhole(s.total_amount)}
          figures={[
            { label: "נשלחו", value: `${s.sent_count} מתוך ${s.charged_count}` },
            { label: "נכשלו", value: String(s.failed_count), tone: s.failed_count ? "bad" : undefined },
            { label: "גנים", value: String(s.clients) },
          ]}
          cells={cells}
          empty={
            <>
              עוד אין גנים לחיוב. <Link to="/clients">הוספת גנים</Link>
            </>
          }
        />
      )}

      {data && <VatLine vat={data.vat} />}

      <section className="panel table-panel">
        <div className="toolbar">
          <label className="search">
            <SearchIcon />
            <input
              type="search"
              placeholder="חיפוש גן, גננת או טלפון"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="חיפוש"
            />
          </label>
          <div className="chips" role="tablist" aria-label="סינון לפי סטטוס">
            {FILTERS.map((f) => (
              <button
                key={f.key}
                role="tab"
                aria-selected={filter === f.key}
                className={filter === f.key ? "chip chip-on" : "chip"}
                onClick={() => setFilter(f.key)}
              >
                {f.key !== "all" && <span className={`dot st-${f.key}`} aria-hidden />}
                {f.label}
                <span className="chip-count">{(data?.rows ?? []).filter((r) => matchesFilter(r, f.key)).length}</span>
              </button>
            ))}
          </div>
        </div>

        {!data ? (
          <RowsSkeleton />
        ) : data.rows.length === 0 ? (
          <div className="empty">
            <p>עוד אין גנים בחודש הזה. כל גן פעיל נכנס לכאן אוטומטית.</p>
            <Link to="/clients" className="btn">
              הוספת גנים
            </Link>
          </div>
        ) : rows.length === 0 ? (
          <div className="empty">
            <p>אין גנים שמתאימים לחיפוש או לסינון.</p>
            <button
              className="btn"
              onClick={() => {
                setQuery("");
                setFilter("all");
              }}
            >
              ניקוי החיפוש
            </button>
          </div>
        ) : (
          <div className="grid billing-grid">
            <div className="grid-row grid-head">
              <span className="c-name">גן</span>
              <span className="c-phone">טלפון</span>
              <span className="c-amount">סכום</span>
              <span className="c-status">סטטוס</span>
              <span className="c-date">תאריך ושעה</span>
              <span className="c-actions">חשבונית</span>
            </div>
            {rows.map((row) => (
              <ChargeRow
                key={row.id}
                row={row}
                vatPercent={data.vat.percent}
                limit={data.charge_limit}
                onAdd={canAddTo.has(row.id) ? () => setAddingTo(row) : undefined}
                onChanged={load}
              />
            ))}
          </div>
        )}
      </section>

      {addingTo && data && (
        <AddCharge
          to={addingTo}
          charged={data.rows.filter((r) => r.client.id === addingTo.client.id).reduce((sum, r) => sum + r.charged_amount, 0)}
          vatPercent={data.vat.percent}
          limit={data.charge_limit}
          onClose={() => setAddingTo(null)}
          onChanged={load}
        />
      )}
      {confirming && data && (
        <ConfirmChargeAll
          data={data}
          chargeable={chargeable}
          noWhatsApp={!!wa && !wa.linked && chargeable.some((r) => r.client.auto_whatsapp)}
          onCancel={() => setConfirming(false)}
          onConfirm={startChargeAll}
        />
      )}
      {confirmingSend && (
        <Modal
          title="שליחת כל החשבוניות"
          onClose={() => setConfirmingSend(false)}
          footer={
            <>
              <button className="btn" onClick={() => setConfirmingSend(false)}>
                ביטול
              </button>
              <button className="btn btn-whatsapp" onClick={startSendAll}>
                <WhatsAppIcon /> שליחה
              </button>
            </>
          }
        >
          <p className="lead">
            {sendable.reduce((sum, r) => sum + r.parts.length, 0)} חשבוניות יישלחו עכשיו בוואטסאפ מהמספר{" "}
            <bdi className="mono">{localPhone(wa?.phone ?? null)}</bdi>, כל אחת לטלפון של הגן שלה.
          </p>
          <p className="note">ההודעות יוצאות אחת אחרי השנייה, בהפרש של כמה שניות. אפשר לסגור את הדף בינתיים.</p>
        </Modal>
      )}
    </div>
  );
}

const DAY = 24 * 60 * 60 * 1000;
const formatDay = (iso: string) => new Date(iso).toLocaleDateString("he-IL");

/** The VAT rate the server checks daily, and how the two amounts are typed. */
function VatLine({ vat }: { vat: Vat }) {
  const changedRecently = !!vat.changed_at && Date.now() - new Date(vat.changed_at).getTime() < 45 * DAY;
  return (
    <p className={vat.stale ? "vat-line note-warn" : "vat-line"}>
      <span>
        <strong>מע״מ {vat.percent}%</strong>
        {changedRecently && ` (עודכן ב-${formatDay(vat.changed_at!)})`}
      </span>
      <span>פירות וירקות בלי מע״מ · מוצרים כלליים כולל מע״מ</span>
      {vat.stale && (
        <span>
          <AlertIcon size={14} /> לא הצלחנו לבדוק את שיעור המע״מ
          {vat.checked_at ? ` מאז ${formatDay(vat.checked_at)}` : ""}. Grow מחשבים את המע״מ בחשבונית בעצמם.
        </span>
      )}
    </p>
  );
}

/** Charged, with an invoice image, not sent and not already on its way. */
const isSendable = (r: Charge) =>
  r.status === "charged" && r.has_invoice && r.wa_state !== "queued" && r.wa_state !== "sending";

function RowsSkeleton() {
  return (
    <div className="sk-rows" aria-busy="true" aria-label="טוען">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="sk-row">
          <span className="sk sk-line" style={{ width: "22%" }} />
          <span className="sk sk-line" style={{ width: "12%" }} />
          <span className="sk sk-line" style={{ width: "10%" }} />
          <span className="sk sk-line" style={{ width: "14%" }} />
        </div>
      ))}
    </div>
  );
}

/** The moment that matters for the row's current status. */
function rowTime(row: Charge): string | null {
  switch (row.status) {
    case "sent":
      return row.sent_at;
    case "charged":
      return row.charged_at;
    case "failed":
    case "processing":
      return row.updated_at;
    default:
      return null;
  }
}

interface RowProps {
  row: Charge;
  vatPercent: number;
  limit: number;
  /** Opens the dialog for another charge this month; missing where that isn't possible. */
  onAdd?: () => void;
  onChanged: () => void;
}

function ChargeRow({ row, vatPercent, limit, onAdd, onChanged }: RowProps) {
  const when = rowTime(row);
  const partial = isPartial(row);
  const ready = readyParts(row).length;
  return (
    <div className={`grid-row charge-row row-${row.status}`}>
      <div className="c-name">
        <span className="name">
          {row.client.name}
          {row.bill_no > 1 && <span className="bill-tag">{billName(row)}</span>}
        </span>
        {row.client.contact_name && <span className="sub">{row.client.contact_name}</span>}
      </div>
      <span className="c-phone mono">{formatPhone(row.client.phone)}</span>
      <div className="c-amount">
        <AmountCell row={row} vatPercent={vatPercent} limit={limit} onSaved={onChanged} />
        {onAdd && (
          <button className="add-charge" onClick={onAdd} aria-label={`חיוב נוסף החודש של ${row.client.name}`}>
            <PlusIcon size={15} /> חיוב נוסף
          </button>
        )}
      </div>
      <div className="c-status">
        <StatusBadge status={row.status} label={partial && row.status === "failed" ? "חויב חלקית" : undefined} />
        {row.status === "failed" && row.error && <span className="note note-bad">{row.error}</span>}
        {isDone(row) && !row.has_invoice && row.invoice_error && (
          <span className="note note-warn">
            {ready > 0 ? `הגיעו ${ready} מתוך ${row.parts.length} חשבוניות. השאר יופיעו כאן לבד.` : row.invoice_error}
          </span>
        )}
        {(row.status === "charged" || partial) && row.wa_state === "failed" && row.wa_error && (
          <span className="note note-bad">{row.wa_error}</span>
        )}
        {isDone(row) && row.emailed_at && (
          <span className="note note-ok">
            <MailIcon size={14} /> נשלח במייל
          </span>
        )}
        {isDone(row) && row.printed_at && (
          <span className="note note-ok" title={formatShortDateTime(row.printed_at)}>
            <PrinterIcon size={14} /> נשלח למדפסת
          </span>
        )}
        {isDone(row) && !row.printed_at && row.print_error && (
          <span className="note note-bad">{row.print_error}</span>
        )}
        {row.status === "pending" && !row.client.has_card_token && (
          <span className="note note-warn">
            <AlertIcon size={14} /> אין כרטיס שמור
          </span>
        )}
      </div>
      <span className="c-date mono">{when ? formatShortDateTime(when) : "—"}</span>
      <div className="c-actions">
        <RowActions row={row} onChanged={onChanged} />
      </div>
    </div>
  );
}

const toField = (n: number | null) => n?.toString() ?? "";

/** The two amounts as they are typed: fruit and vegetables (no VAT) and general products (VAT
 * included). What isn't a valid amount is `undefined`. */
function useAmounts(produceValue: number | null, goodsValue: number | null) {
  const [produce, setProduce] = useState(toField(produceValue));
  const [goods, setGoods] = useState(toField(goodsValue));
  const typedProduce = parseMoney(produce);
  const typedGoods = parseMoney(goods);
  return {
    produce: { text: produce, set: setProduce, value: typedProduce },
    goods: { text: goods, set: setGoods, value: typedGoods },
    valid: typedProduce !== undefined && typedGoods !== undefined,
    total: Math.round(((typedProduce ?? 0) + (typedGoods ?? 0)) * 100) / 100,
  };
}

function AmountFields({
  amounts,
  name,
  vatPercent,
  limit,
  onDone,
}: {
  amounts: ReturnType<typeof useAmounts>;
  name: string;
  vatPercent: number;
  limit: number;
  /** An amount was typed and left. */
  onDone?: () => void;
}) {
  const field = (label: ReactNode, value: { text: string; set: (v: string) => void }, aria: string) => (
    <label className="amount-field">
      <span className="amount-label">{label}</span>
      <span className="amount-input">
        <span aria-hidden>₪</span>
        <input
          inputMode="decimal"
          placeholder="0"
          value={value.text}
          onChange={(e) => value.set(e.target.value)}
          onBlur={onDone}
          onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          aria-label={`${aria} עבור ${name}`}
        />
      </span>
    </label>
  );
  const goodsNow = amounts.goods.value ?? 0;
  const split = amounts.valid && amounts.total > limit ? splitAmount(amounts.total, limit) : null;
  return (
    <div className="amount-parts amount-edit">
      {field("פירות וירקות", amounts.produce, "פירות וירקות")}
      {field(
        <>
          מוצרים כלליים <small>כולל מע״מ</small>
        </>,
        amounts.goods,
        "מוצרים כלליים כולל מע״מ",
      )}
      {amounts.valid && (goodsNow > 0 || split) && (
        <span className="amount-split">
          <span>
            לחיוב <strong>{formatMoney(amounts.total)}</strong>
          </span>
          {goodsNow > 0 && <span>מתוכם מע״מ {formatMoney(vatPart(goodsNow, vatPercent))}</span>}
          {split && (
            <span className="split-note">
              יחולק ל-{split.length} חיובים: <bdi>{formatSum(split)}</bdi>
            </span>
          )}
        </span>
      )}
    </div>
  );
}

/** The bill's amounts: typed until it is charged, then what was charged and in how many parts. */
function AmountCell({ row, vatPercent, limit, onSaved }: Omit<RowProps, "onAdd" | "onChanged"> & { onSaved: () => void }) {
  const editable = (row.status === "pending" || row.status === "failed") && row.parts.length === 1;
  const percent = row.vat_percent ?? vatPercent;
  const amounts = useAmounts(row.produce_amount, row.goods_amount);
  const { produce, goods } = amounts;

  // Only the part that changed on the server is reset, so typing in the other field survives a reload.
  useEffect(() => produce.set(toField(row.produce_amount)), [row.produce_amount]);
  useEffect(() => goods.set(toField(row.goods_amount)), [row.goods_amount]);

  if (!editable) {
    if (row.amount == null) return <span className="amount">—</span>;
    const split = row.parts.length > 1;
    return (
      <div className="amount-parts">
        <span className="amount">{formatMoney(row.amount)}</span>
        {(split || !!row.goods_amount) && (
          <span className="amount-split">
            {split &&
              (isPartial(row) ? (
                <>
                  <span className="part-ok">
                    <CheckIcon size={13} /> חויבו {formatMoney(row.charged_amount)}
                  </span>
                  <span className="part-left">נשארו {formatMoney(leftToCharge(row))}</span>
                </>
              ) : (
                <span>
                  {row.parts.length} חיובים: <bdi>{formatSum(row.parts.map((p) => p.amount ?? 0))}</bdi>
                </span>
              ))}
            {!!row.goods_amount && (
              <>
                {!!row.produce_amount && <span>פירות וירקות {formatMoney(row.produce_amount)}</span>}
                <span>מוצרים כלליים {formatMoney(row.goods_amount)}</span>
                <span>מתוכם מע״מ {formatMoney(vatPart(row.goods_amount, percent))}</span>
              </>
            )}
          </span>
        )}
      </div>
    );
  }

  const save = async () => {
    if (produce.value === undefined || goods.value === undefined) {
      toast("סכום לא תקין", "error");
      if (produce.value === undefined) produce.set(toField(row.produce_amount));
      if (goods.value === undefined) goods.set(toField(row.goods_amount));
      return;
    }
    if (produce.value === row.produce_amount && goods.value === row.goods_amount) return;
    try {
      await api.updateAmounts(row.id, { produce_amount: produce.value, goods_amount: goods.value });
      onSaved();
    } catch (err) {
      toastError(err);
      produce.set(toField(row.produce_amount));
      goods.set(toField(row.goods_amount));
    }
  };

  return <AmountFields amounts={amounts} name={row.client.name} vatPercent={percent} limit={limit} onDone={save} />;
}

/** Charges a bill and says how it went. Several charges run in the background, and the page follows them. */
async function chargeBill(row: Charge) {
  const result = await api.chargeOne(row.id);
  if (result.status === "processing") {
    toast(`מחייבים את ${row.client.name}…`);
    window.dispatchEvent(new Event(CHARGES_STARTED));
  } else if (isDone(result)) toast(`${row.client.name} חויב`);
  // A failure pops up as a charge alert, like the ones from "charge all".
  else if (!reportCharges([result])) toast(result.error ?? "החיוב נכשל", "error");
}

/** Another charge in the same month for a kindergarten that was already charged. */
function AddCharge({
  to,
  charged,
  vatPercent,
  limit,
  onClose,
  onChanged,
}: {
  to: Charge;
  charged: number;
  vatPercent: number;
  limit: number;
  onClose: () => void;
  onChanged: () => void;
}) {
  const wa = useWhatsApp();
  const amounts = useAmounts(null, null);
  const [busy, setBusy] = useState(false);
  const ready = amounts.valid && amounts.total > 0;

  const charge = async () => {
    setBusy(true);
    try {
      const added = await api.addCharge(to.month, to.client.id, {
        produce_amount: amounts.produce.value ?? null,
        goods_amount: amounts.goods.value ?? null,
      });
      await chargeBill(added);
    } catch (err) {
      toastError(err);
    }
    // Even when the charge failed: the bill was added, and its row offers to try again or cancel.
    onChanged();
    onClose();
  };

  return (
    <Modal
      title={`חיוב נוסף · ${to.client.name}`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            ביטול
          </button>
          <button className="btn btn-primary" onClick={charge} disabled={busy || !ready}>
            {busy ? (
              <>
                <span className="spinner" aria-hidden /> מחייב…
              </>
            ) : (
              <>חיוב {ready && formatMoney(amounts.total)}</>
            )}
          </button>
        </>
      }
    >
      <p className="add-lead">
        עוד חיוב לחודש {monthLabel(to.month)}, עם חשבונית משלו. עד עכשיו חויבו החודש <strong>{formatMoney(charged)}</strong>.
      </p>
      <AmountFields amounts={amounts} name={to.client.name} vatPercent={vatPercent} limit={limit} />
      {to.client.auto_whatsapp && wa && !wa.linked && <NoWhatsAppWarning />}
    </Modal>
  );
}

function RowActions({ row, onChanged }: { row: Charge; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const wa = useWhatsApp();
  const [warnNoWhatsApp, setWarnNoWhatsApp] = useState(false);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
      onChanged();
    }
  };

  const chargeOne = () => {
    // The invoice goes to the teacher by itself after the charge, but only through a linked WhatsApp.
    if (row.client.auto_whatsapp && wa && !wa.linked) setWarnNoWhatsApp(true);
    else doCharge();
  };

  const doCharge = () =>
    run(async () => {
      if (row.status === "failed" && unknown) {
        if (!window.confirm("ייתכן שהחיוב הקודם עבר. בדקתם ב-Grow שהגן לא חויב?")) return;
      }
      await chargeBill(row);
    });

  const unknown = !!row.error?.includes("לא ידוע");
  const partial = isPartial(row);
  const drop = () => {
    const question = partial
      ? `לוותר על ${formatMoney(leftToCharge(row))} שעוד לא חויבו? מה שכבר חויב נשאר.`
      : `לבטל את החיוב הנוסף של ${row.client.name}?`;
    if (!window.confirm(question)) return;
    run(async () => {
      await api.dropCharge(row.id);
      toast(partial ? "היתרה בוטלה" : "החיוב הנוסף בוטל");
    });
  };

  switch (row.status) {
    case "pending":
    case "failed":
      return (
        <>
          <div className="charge-actions">
            {partial && readyParts(row).length > 0 && <InvoiceThumb row={row} onChanged={onChanged} />}
            <button className="btn btn-sm" disabled={busy || !row.amount} onClick={chargeOne}>
              {busy
                ? "מחייב…"
                : partial
                  ? `חיוב היתרה ${formatMoney(leftToCharge(row))}`
                  : row.status === "failed"
                    ? "חיוב חוזר"
                    : "חיוב"}
            </button>
            {(partial || row.bill_no > 1) && !unknown && (
              <button className="btn btn-sm btn-ghost" disabled={busy} onClick={drop}>
                {partial ? "ויתור" : "ביטול"}
              </button>
            )}
          </div>
          {warnNoWhatsApp && (
            <Modal
              title={`חיוב ${row.client.name}`}
              onClose={() => setWarnNoWhatsApp(false)}
              footer={
                <>
                  <button className="btn" onClick={() => setWarnNoWhatsApp(false)}>
                    ביטול
                  </button>
                  <button
                    className="btn btn-primary"
                    onClick={() => {
                      setWarnNoWhatsApp(false);
                      doCharge();
                    }}
                  >
                    חיוב בכל זאת
                  </button>
                </>
              }
            >
              <NoWhatsAppWarning />
            </Modal>
          )}
        </>
      );
    case "processing":
      return null;
    default:
      if (!row.has_invoice) return <MissingInvoice row={row} onChanged={onChanged} />;
      return (
        <div className="invoice-actions">
          <InvoiceThumb row={row} onChanged={onChanged} />
          <PrintAction row={row} compact />
          <EmailAction row={row} onChanged={onChanged} compact />
          <SendAction row={row} onChanged={onChanged} short={!!row.client.email} />
        </div>
      );
  }
}

/** "The invoice of X was sent", or "the 2 invoices of X were sent". */
const invoicesOf = (row: Charge) => {
  const count = readyParts(row).length;
  return count > 1 ? `${count} החשבוניות של ${row.client.name} נשלחו` : `החשבונית של ${row.client.name} נשלחה`;
};

/** Emails the bill's invoices to the business's Brother printer, which prints them. */
function PrintAction({ row, compact = false }: { row: Charge; compact?: boolean }) {
  const [busy, setBusy] = useState(false);

  const print = async () => {
    setBusy(true);
    try {
      await api.printInvoice(row.id);
      toast(`${invoicesOf(row)} למדפסת`);
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  };

  const label = `הדפסת החשבונית של ${row.client.name}`;
  return (
    <button
      className={compact ? "btn btn-sm btn-print-icon" : "btn"}
      disabled={busy}
      onClick={print}
      aria-label={compact ? label : undefined}
      title={compact ? "הדפסה" : undefined}
    >
      {busy ? <span className="spinner" aria-hidden /> : <PrinterIcon />}
      {!compact && (busy ? "שולח למדפסת…" : "הדפסה")}
    </button>
  );
}

/** Emails the invoice to the kindergarten, for one that has an address (set on the kindergartens
 * page). An extra copy: the row's status and its WhatsApp send stay as they are. */
function EmailAction({ row, onChanged, compact = false }: { row: Charge; onChanged: () => void; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const to = row.client.email;
  if (!to) return null;
  const sentTo = row.emailed_to ?? to;

  const send = async () => {
    if (row.emailed_at && !window.confirm(`החשבונית כבר נשלחה במייל ל-${isolate(sentTo)}. לשלוח שוב?`)) return;
    setBusy(true);
    try {
      await api.emailInvoice(row.id);
      toast(`${invoicesOf(row)} במייל`);
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
      onChanged();
    }
  };

  const label = row.emailed_at
    ? `נשלח במייל ל-${isolate(sentTo)}, ${formatShortDateTime(row.emailed_at)}. לחיצה שולחת שוב.`
    : `שליחת החשבונית במייל ל-${isolate(to)}`;
  if (compact) {
    return (
      <button
        className={row.emailed_at ? "btn btn-sm btn-print-icon btn-mail is-sent" : "btn btn-sm btn-print-icon btn-mail"}
        disabled={busy}
        onClick={send}
        aria-label={label}
        title={label}
      >
        {busy ? <span className="spinner" aria-hidden /> : <MailIcon />}
        {row.emailed_at && !busy && (
          <span className="mail-check" aria-hidden>
            <CheckIcon size={10} />
          </span>
        )}
      </button>
    );
  }
  return (
    <button className="btn" disabled={busy} onClick={send} title={label}>
      {busy ? <span className="spinner" aria-hidden /> : <MailIcon />}
      {busy ? "שולח מייל…" : row.emailed_at ? "שליחה שוב במייל" : "שליחה במייל"}
    </button>
  );
}

/** No invoice image yet: look again (a link Grow sent, a failed download), or upload the
 * owner's own copy (PDF or photo). */
function MissingInvoice({ row, onChanged }: { row: Charge; onChanged: () => void }) {
  const [busy, setBusy] = useState<"fetch" | "upload" | null>(null);

  const fetchAgain = async () => {
    setBusy("fetch");
    try {
      const updated = await api.refreshInvoice(row.id);
      if (updated.has_invoice) toast(`החשבונית של ${row.client.name} הגיעה`);
      // Still waiting is not an error; the text says what's going on.
      else toast(updated.invoice_error ?? "Grow עוד לא שלח את החשבונית");
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(null);
      onChanged();
    }
  };

  const upload = async (partId: number, file: File | undefined) => {
    if (!file) return;
    setBusy("upload");
    try {
      await api.uploadInvoice(partId, file);
      toast("החשבונית נשמרה");
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(null);
      onChanged();
    }
  };

  const missing = row.parts.filter((p) => !p.has_invoice);
  return (
    <div className="invoice-actions">
      {readyParts(row).length > 0 && <InvoiceThumb row={row} onChanged={onChanged} />}
      <button className="btn btn-sm" disabled={!!busy} onClick={fetchAgain}>
        {busy === "fetch" ? (
          <>
            <span className="spinner" aria-hidden /> בודק ב-Grow…
          </>
        ) : (
          "הבאת חשבונית"
        )}
      </button>
      {missing.map((part) => (
        <label
          key={part.id}
          className={busy ? "btn btn-sm btn-ghost is-disabled" : "btn btn-sm btn-ghost"}
          title="PDF או תמונה של החשבונית"
        >
          {busy === "upload" ? "מעלה…" : row.parts.length > 1 ? `העלאת ${row.parts.indexOf(part) + 1}` : "העלאה"}
          <input
            type="file"
            accept="application/pdf,image/*"
            className="visually-hidden"
            disabled={!!busy}
            aria-label={`העלאת חשבונית על ${formatMoney(part.amount ?? 0)} של ${row.client.name}`}
            onChange={(e) => {
              upload(part.id, e.target.files?.[0]);
              e.target.value = "";
            }}
          />
        </label>
      ))}
    </div>
  );
}

/** A label with a shorter form for phones and tablets (`short`), where a row with the email button has less room. */
function Label({ long, short }: { long: string; short?: string | false }) {
  if (!short) return <>{long}</>;
  return (
    <>
      <span className="label-long">{long}</span>
      <span className="label-short">{short}</span>
    </>
  );
}

/** Send from the business's WhatsApp when it is linked; otherwise the phone's share sheet (/send). */
function SendAction({ row, onChanged, short = false }: { row: Charge; onChanged: () => void; short?: boolean }) {
  const wa = useWhatsApp();
  const [busy, setBusy] = useState(false);

  if (row.status === "sent") return <SentLabel short={short} many={row.parts.length > 1} />;
  if (row.wa_state === "queued" || row.wa_state === "sending") {
    return (
      <span className="sending-label">
        <span className="spinner" aria-hidden /> {row.wa_state === "queued" ? "ממתין לשליחה…" : "שולח…"}
      </span>
    );
  }
  if (!wa?.linked) return <WhatsAppLink id={row.id} short={short} />;

  const send = async () => {
    setBusy(true);
    try {
      await api.sendWhatsApp(row.id);
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
      onChanged();
    }
  };

  return (
    <button className="btn btn-sm btn-whatsapp" disabled={busy} onClick={send}>
      <WhatsAppIcon />{" "}
      {row.wa_state === "failed" ? (
        <Label long="שליחה חוזרת" short={short && "שוב"} />
      ) : (
        <Label long="שליחה בוואטסאפ" short={short && "וואטסאפ"} />
      )}
    </button>
  );
}

function SentLabel({ short = false, many = false }: { short?: boolean; many?: boolean }) {
  return (
    <span className="sent-label">
      <CheckIcon /> <Label long={many ? "החשבוניות נשלחו" : "תמונת החשבונית נשלחה"} short={short && "נשלח בוואטסאפ"} />
    </span>
  );
}

function WhatsAppLink({ id, short = false }: { id: number; short?: boolean }) {
  return (
    <Link className="btn btn-sm btn-whatsapp" to={`/send/${id}`}>
      <WhatsAppIcon /> <Label long="שליחה בוואטסאפ" short={short && "וואטסאפ"} />
    </Link>
  );
}

/** The bill's invoices as one small stack; it opens them in one dialog, a tab for each. */
function InvoiceThumb({ row, onChanged }: { row: Charge; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const { ready, part, tabs } = useInvoiceTabs(row);
  if (!part) return null;
  const many = ready.length > 1;
  const label = many ? `הצגת ${ready.length} החשבוניות של ${row.client.name}` : `הצגת החשבונית של ${row.client.name}`;
  return (
    <>
      <button className={many ? "thumb-stack" : "thumb"} onClick={() => setOpen(true)} aria-label={label}>
        {many ? (
          <>
            {ready.slice(0, 2).map((p) => (
              <span key={p.id} className="thumb">
                <img src={api.invoiceThumbUrl(p.id, p.invoice_key)} alt="" loading="lazy" />
              </span>
            ))}
            <span className="thumb-count" aria-hidden>
              {ready.length}
            </span>
          </>
        ) : (
          <img src={api.invoiceThumbUrl(part.id, part.invoice_key)} alt="" loading="lazy" />
        )}
      </button>
      {open && (
        <Modal
          title={`${row.parts.length > 1 ? "חשבוניות" : "חשבונית"} · ${row.client.name}`}
          onClose={() => setOpen(false)}
          wide
          footer={
            <>
              <a className="btn" href={api.invoiceUrl(part.id, part.invoice_key)} download={invoiceFileName(row, part)}>
                הורדה
              </a>
              <PrintAction row={row} />
              <EmailAction row={row} onChanged={onChanged} />
              <SendAction row={row} onChanged={onChanged} />
            </>
          }
        >
          {tabs}
          <InvoiceImage row={row} part={part} />
        </Modal>
      )}
    </>
  );
}

/** Shown before a charge while WhatsApp is not linked: the invoices would not reach the teachers. */
function NoWhatsAppWarning() {
  return (
    <div className="note note-warn block wa-warning">
      <strong>שימו לב: הוואטסאפ לא מחובר לאתר.</strong>
      <span>
        אחרי החיוב החשבונית אמורה להישלח לבד לגננת מהוואטסאפ של העסק, אבל בלי חיבור היא לא תצא. אפשר לחבר עכשיו, או
        לחייב ולשלוח אחר כך.
      </span>
      <button type="button" className="btn btn-sm btn-whatsapp" onClick={openWhatsAppModal}>
        <WhatsAppIcon /> חיבור וואטסאפ
      </button>
    </div>
  );
}

function ConfirmChargeAll({
  data,
  chargeable,
  noWhatsApp,
  onCancel,
  onConfirm,
}: {
  data: MonthData;
  chargeable: Charge[];
  noWhatsApp: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const total = chargeable.reduce((sum, r) => sum + leftToCharge(r), 0);
  const split = chargeable.filter((r) => leftToCharge(r) > data.charge_limit);
  const noAmount = data.rows.filter((r) => r.status === "pending" && !r.amount);
  const noCard = chargeable.filter((r) => !r.client.has_card_token);
  return (
    <Modal
      title="חיוב כל הגנים"
      onClose={onCancel}
      footer={
        <>
          <button className="btn" onClick={onCancel}>
            ביטול
          </button>
          <button className="btn btn-primary" onClick={onConfirm}>
            {noWhatsApp ? "חיוב בכל זאת" : "חיוב"} {formatMoney(total)}
          </button>
        </>
      }
    >
      <p className="lead">
        {new Set(chargeable.map((r) => r.client.id)).size} גנים יחויבו עכשיו לחודש {monthLabel(data.month)}, בסך הכל <strong>{formatMoney(total)}</strong>.
      </p>
      {split.length > 0 && (
        <p className="note block note-info">
          מעל {formatMoney(data.charge_limit)}, ולכן יחולקו לכמה חיובים:{" "}
          {split
            .map((r) => `${r.client.name} (${splitAmount(leftToCharge(r), data.charge_limit).length} חיובים)`)
            .join(", ")}
        </p>
      )}
      {noWhatsApp && <NoWhatsAppWarning />}
      {noAmount.length > 0 && (
        <p className="note note-warn block">
          ל-{noAmount.length} גנים אין סכום, ולכן הם לא יחויבו: {noAmount.map((r) => r.client.name).join(", ")}
        </p>
      )}
      {noCard.length > 0 && (
        <p className="note note-bad block">
          אין כרטיס שמור, והחיוב ייכשל: {noCard.map((r) => r.client.name).join(", ")}
        </p>
      )}
    </Modal>
  );
}
