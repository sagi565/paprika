import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { api, type Charge } from "../api";
import { currentMonth, formatMoney, monthLabel } from "../format";
import { openWhatsAppModal } from "../whatsapp";
import { AlertIcon, CloseIcon, WhatsAppIcon } from "./icons";
import { isPhone, useSwipe } from "./swipe";

// A failed charge, or a failed WhatsApp send of an invoice, pops up once on each device. The
// device remembers what it has shown, by row and failure time, so a retry that fails again pops
// up again and an old failure never does.
const SHOWN_KEY = "paprika:shown-failures";
const MAX_SHOWN = 300;
const RECENT_MS = 7 * 24 * 60 * 60 * 1000; // the server's ALERT_DAYS
// More failures than this at once become one alert that lists them.
const MAX_ALERTS = 3;
const SHOW_MS = 15000;
const POLL_MS = 3000;

/** Fired when charges start running in the background ("charge all"), so alerts follow them on any page. */
export const CHARGES_STARTED = "paprika:charges-started";

type Kind = "charge" | "whatsapp";

interface Alert {
  id: number;
  kind: Kind;
  charges: Charge[];
}

let alerts: Alert[] = [];
let nextId = 1;
let lastReport = 0;
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

// Browser storage can be missing (private windows); then this device just forgets on reload.
let memory: string[] = [];
function readShown(): string[] {
  try {
    const saved = JSON.parse(localStorage.getItem(SHOWN_KEY) ?? "[]");
    return Array.isArray(saved) ? saved : memory;
  } catch {
    return memory;
  }
}
function saveShown(keys: string[]) {
  memory = keys.slice(-MAX_SHOWN);
  try {
    localStorage.setItem(SHOWN_KEY, JSON.stringify(memory));
  } catch {
    /* kept in memory */
  }
}

const recent = (at: string | null) => !!at && Date.now() - Date.parse(at) < RECENT_MS;
const KINDS: { kind: Kind; key: (c: Charge) => string; matches: (c: Charge) => boolean }[] = [
  { kind: "charge", key: (c) => `${c.id}@${c.failed_at}`, matches: (c) => c.status === "failed" && recent(c.failed_at) },
  {
    kind: "whatsapp",
    key: (c) => `wa:${c.id}@${c.wa_failed_at}`,
    matches: (c) => (c.status === "charged" || c.charged_amount > 0) && c.wa_state === "failed" && recent(c.wa_failed_at),
  },
];

/** Pops up every failed charge and failed WhatsApp send in `rows` this device hasn't shown yet,
 * and returns how many. The billing page calls it with each refresh, so the alert comes with
 * the row turning red. */
export function reportCharges(rows: Charge[], fromWatcher = false): number {
  if (!fromWatcher) lastReport = Date.now();
  const shown = readShown(); // re-read: another tab may have shown some
  const seen = new Set(shown);
  let total = 0;
  for (const { kind, key, matches } of KINDS) {
    const fresh = rows.filter((r) => matches(r) && !seen.has(key(r)));
    if (!fresh.length) continue;
    shown.push(...fresh.map(key));
    const added =
      fresh.length > MAX_ALERTS
        ? [{ id: nextId++, kind, charges: fresh }]
        : fresh.map((c) => ({ id: nextId++, kind, charges: [c] }));
    alerts = [...alerts, ...added].slice(-MAX_ALERTS);
    total += fresh.length;
  }
  if (!total) return 0;
  saveShown(shown);
  emit();
  return total;
}

function dismiss(id: number) {
  alerts = alerts.filter((a) => a.id !== id);
  emit();
}

/** Looks for failures when the site opens, and keeps looking while charges run, on every page. */
function useFailureWatcher() {
  useEffect(() => {
    let timer: number | undefined;
    let alive = true;
    let running = false;
    const check = async () => {
      window.clearTimeout(timer);
      if (!alive) return;
      // The billing page refreshes the month itself while charges run, and reports what it sees.
      if (running && Date.now() - lastReport < POLL_MS + 1000) {
        timer = window.setTimeout(check, POLL_MS);
        return;
      }
      try {
        const res = await api.chargeAlerts();
        if (!alive) return;
        reportCharges([...res.failed, ...res.wa_failed], true);
        running = res.processing > 0 || res.sending > 0;
      } catch {
        /* the billing page shows failures too; try again only while charges run */
      }
      if (running && alive) timer = window.setTimeout(check, POLL_MS);
    };
    const onStarted = () => {
      running = true;
      timer = window.setTimeout(check, POLL_MS);
    };
    check();
    window.addEventListener(CHARGES_STARTED, onStarted);
    return () => {
      alive = false;
      window.clearTimeout(timer);
      window.removeEventListener(CHARGES_STARTED, onStarted);
    };
  }, []);
}

/** Failed-charge alerts: on a computer at the side of the screen, on a phone at the top. */
export function ChargeAlerts() {
  useFailureWatcher();
  const items = useSyncExternalStore(subscribe, () => alerts);
  return (
    <div className="alerts" aria-label="התראות חיוב">
      {items.map((a) => (
        <AlertCard key={a.id} alert={a} />
      ))}
    </div>
  );
}

function AlertCard({ alert }: { alert: Alert }) {
  const [paused, setPaused] = useState(false);
  const [leaving, setLeaving] = useState(false);

  const close = () => {
    setLeaving(true);
    window.setTimeout(() => dismiss(alert.id), 180);
  };

  // Stays while the pointer or keyboard focus is on it.
  useEffect(() => {
    if (paused) return;
    const t = window.setTimeout(close, SHOW_MS);
    return () => window.clearTimeout(t);
  }, [paused]);

  // On phones it drops in from the top, so a flick up sends it back where it came from.
  const card = useRef<HTMLDivElement>(null);
  useSwipe(card, {
    direction: -1,
    canStart: () => isPhone() && !leaving,
    onProgress: (p) => {
      if (card.current) card.current.style.opacity = p > 0 ? String(1 - p * 0.7) : "";
    },
    onDismiss: () => dismiss(alert.id),
  });

  const { charges, kind } = alert;
  const wa = kind === "whatsapp";
  const first = charges[0];
  const one = charges.length === 1;
  const errorOf = (c: Charge) => (wa ? c.wa_error : c.error);
  const sameReason = charges.every((c) => errorOf(c) === errorOf(first));
  const reason = one || sameReason ? errorOf(first) : "הסיבה של כל גן מופיעה בדף החיובים.";
  // WhatsApp is not linked to the site (or was unlinked on the phone): offer to link it here.
  const notLinked = wa && charges.some((c) => /לא מחובר|התנתק/.test(c.wa_error ?? ""));
  const names = charges.map((c) => c.client.name);
  const sameMonth = charges.every((c) => c.month === first.month);
  const to = `/billing?${new URLSearchParams({
    ...(sameMonth && first.month !== currentMonth() ? { m: first.month } : {}),
    f: wa ? "charged" : "failed",
  })}`;
  const title = wa
    ? one
      ? `החשבונית של ${first.client.name} לא נשלחה בוואטסאפ`
      : `${charges.length} חשבוניות לא נשלחו בוואטסאפ`
    : one
      ? first.charged_amount > 0
        ? `החיוב של ${first.client.name} עבר רק בחלקו`
        : `החיוב של ${first.client.name} לא עבר`
      : `${charges.length} חיובים לא עברו`;

  return (
    <div
      ref={card}
      className={`alert-card${wa ? " alert-wa" : ""}${leaving ? " is-leaving" : ""}`}
      role="alert"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      <span className="alert-icon">{wa ? <WhatsAppIcon size={20} /> : <AlertIcon size={20} />}</span>
      <div className="alert-body">
        <strong className="alert-title">{title}</strong>
        {!one && (
          <span className="alert-names">
            {names.slice(0, 4).join(", ")}
            {names.length > 4 && ` ועוד ${names.length - 4}`}
          </span>
        )}
        {reason && <span className="alert-reason">{reason}</span>}
        <span className="alert-foot">
          {one && (
            <span className="alert-meta">
              {monthLabel(first.month)}
              {first.amount ? ` · ${formatMoney(first.amount)}` : ""}
              {!wa && first.charged_amount > 0 && ` · חויבו ${formatMoney(first.charged_amount)}`}
            </span>
          )}
          {notLinked ? (
            <button
              type="button"
              className="btn btn-sm btn-whatsapp alert-action"
              onClick={() => {
                close();
                openWhatsAppModal();
              }}
            >
              <WhatsAppIcon /> חיבור וואטסאפ
            </button>
          ) : (
            <Link className="alert-link" to={to} onClick={close}>
              לדף החיובים
            </Link>
          )}
        </span>
      </div>
      <button className="alert-close" onClick={close} aria-label="סגירת ההתראה">
        <CloseIcon size={18} />
      </button>
    </div>
  );
}
