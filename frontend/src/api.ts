export type ChargeStatus = "pending" | "processing" | "charged" | "failed" | "sent";

export interface Me {
  business_name: string;
  grow_mode: "mock" | "live";
}

export interface ClientInput {
  name: string;
  contact_name: string | null;
  phone: string;
  email: string | null;
  invoice_name: string | null;
  tax_id: string | null;
  address: string | null;
  notes: string | null;
  active: boolean;
  /** Every invoice of this kindergarten is sent to the business's printer as soon as it arrives. */
  auto_print: boolean;
  /** ...and on WhatsApp to the kindergarten's phone (on by default). */
  auto_whatsapp: boolean;
}

export interface Client extends ClientInput {
  id: number;
  has_card_token: boolean;
  /** The last Grow card page ended without a saved token: why (null when nothing went wrong). */
  card_error: string | null;
  created_at: string;
}

export interface ClientBrief {
  id: number;
  name: string;
  contact_name: string | null;
  phone: string;
  email: string | null;
  active: boolean;
  auto_print: boolean;
  auto_whatsapp: boolean;
  has_card_token: boolean;
}

/** One charge in Grow, with its own invoice. A bill above the card's limit has several. */
export interface ChargePart {
  id: number;
  amount: number | null;
  status: ChargeStatus;
  invoice_error: string | null;
  has_invoice: boolean;
  invoice_key: string | null;
  grow_transaction_id: string | null;
}

/** A bill: one line on the billing page. An action on it covers all its parts. */
export interface Charge {
  id: number;
  month: string;
  /** 1: the month's regular bill; 2 and up: more bills in the same month. */
  bill_no: number;
  /** What is charged: produce_amount + goods_amount. */
  amount: number | null;
  /** Fruit and vegetables: no VAT. */
  produce_amount: number | null;
  /** General products: the price already includes VAT. */
  goods_amount: number | null;
  /** What was charged so far; less than `amount` when only some of the parts went through. */
  charged_amount: number;
  /** The VAT rate (percent) when it was charged; null before. */
  vat_percent: number | null;
  status: ChargeStatus;
  error: string | null;
  invoice_error: string | null;
  /** Every part has its invoice. */
  has_invoice: boolean;
  invoice_key: string | null;
  parts: ChargePart[];
  /** Direct WhatsApp send from the business's number. */
  wa_state: "queued" | "sending" | "failed" | null;
  wa_error: string | null;
  /** When the last WhatsApp send failed; each failure pops up once per device. */
  wa_failed_at: string | null;
  grow_transaction_id: string | null;
  /** When the last attempt failed; each failure pops up once per device. */
  failed_at: string | null;
  /** Last time the invoice was emailed to the kindergarten (an extra copy; the status stays). */
  emailed_at: string | null;
  emailed_to: string | null;
  /** Automatic print (the kindergarten's auto_print): when it was sent to the printer, or why not. */
  printed_at: string | null;
  print_error: string | null;
  charged_at: string | null;
  sent_at: string | null;
  updated_at: string;
  client: ClientBrief;
}

export interface ChargeDetail extends Charge {
  next_unsent_id: number | null;
}

export interface MonthSummary {
  clients: number;
  total_amount: number;
  pending_count: number;
  processing_count: number;
  charged_count: number;
  charged_amount: number;
  failed_count: number;
  sent_count: number;
  sending_count: number;
}

/** Israel's VAT rate as the server's daily check last found it. */
export interface Vat {
  percent: number;
  /** When the rate last changed. */
  changed_at: string | null;
  checked_at: string | null;
  /** Checks have been failing for a while: the rate may be out of date. */
  stale: boolean;
}

export interface MonthData {
  month: string;
  rows: Charge[];
  summary: MonthSummary;
  vat: Vat;
  /** The most a card takes in one charge; a bigger bill is split. */
  charge_limit: number;
}

export interface ChargeParts {
  produce_amount: number | null;
  goods_amount: number | null;
}

/** Recently failed charges, and how many are still running. */
export interface ChargeAlerts {
  processing: number;
  /** WhatsApp sends queued or on their way. */
  sending: number;
  failed: Charge[];
  /** Charged rows whose last WhatsApp send failed. */
  wa_failed: Charge[];
}

export interface MonthRevenue {
  month: string;
  revenue: number;
  charged_count: number;
}

export interface Dashboard {
  months: MonthRevenue[];
  current: {
    month: string;
    clients: number;
    total_amount: number;
    charged_amount: number;
    charged_count: number;
    pending_count: number;
    failed_count: number;
    to_send_count: number;
    previous_revenue: number;
  };
  year: { year: number; revenue: number; average_month: number };
  clients: { active: number; inactive: number; without_card: number };
  top_clients: { id: number; name: string; revenue: number }[];
}

export interface ImportResult {
  created: number;
  skipped: number;
  errors: string[];
}

export interface CardSaveResult {
  has_card_token: boolean;
  url: string | null;
}

/** A device that logs in with its fingerprint or face check. */
export interface Passkey {
  id: number;
  credential_id: string;
  name: string;
  created_at: string;
  last_used_at: string | null;
}

/** The business's WhatsApp, linked to the server through wacli. */
export interface WhatsAppStatus {
  available: boolean;
  linked: boolean;
  phone: string | null;
  linked_at: string | null;
  pairing: {
    method: "qr" | "code";
    qr: string | null;
    qr_svg: string | null;
    code: string | null;
    connected: boolean;
    error: string | null;
    done: boolean;
  } | null;
}

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

export const UNAUTHORIZED_EVENT = "paprika:unauthorized";
/** Fired while waiting for a sleeping server (free hosting) to wake up. */
export const WAKING_EVENT = "paprika:waking";

// Free-tier hosting sleeps when idle; the proxy answers 502/503/504 until it is up.
const WAKE_STATUSES = new Set([502, 503, 504]);
const WAKE_RETRIES = 8;
const WAKE_DELAY_MS = 4000;
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function errorMessage(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail[0]?.msg) {
    return String(detail[0].msg).replace(/^Value error, /, "");
  }
  if (status === 502 || status === 503 || status === 504) return "השרת מתעורר. נסו שוב בעוד חצי דקה.";
  return status >= 500 ? "שגיאת שרת. נסו שוב." : "הבקשה נכשלה";
}

async function request<T>(path: string, init: RequestInit = {}, attempt = 0): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  // Only reads are retried automatically; a POST (e.g. a charge) must never run twice.
  const retryable = (init.method ?? "GET") === "GET" && attempt < WAKE_RETRIES;
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { ...init, headers, credentials: "same-origin" });
  } catch {
    if (!retryable) throw new ApiError("אין חיבור לשרת. בדקו את האינטרנט ונסו שוב.", 0);
    res = new Response(null, { status: 503 });
  }
  if (WAKE_STATUSES.has(res.status) && retryable) {
    window.dispatchEvent(new Event(WAKING_EVENT));
    await sleep(WAKE_DELAY_MS);
    return request<T>(path, init, attempt + 1);
  }
  // A failed login attempt is not a lost session.
  if (res.status === 401 && !path.startsWith("/auth/login") && !path.startsWith("/auth/passkeys/login")) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ApiError(errorMessage(body, res.status), res.status);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const api = {
  me: () => request<Me>("/auth/me"),
  login: (password: string) => request<Me>("/auth/login", json("POST", { password })),
  logout: () => request<void>("/auth/logout", json("POST")),

  // WebAuthn options and credentials travel as JSON; passkey.ts converts them for the browser.
  passkeys: () => request<Passkey[]>("/auth/passkeys"),
  passkeyRegisterOptions: () => request<unknown>("/auth/passkeys/register/options", json("POST")),
  passkeyRegister: (credential: unknown) => request<Passkey>("/auth/passkeys/register", json("POST", { credential })),
  deletePasskey: (id: number) => request<void>(`/auth/passkeys/${id}`, json("DELETE")),
  passkeyLoginOptions: () => request<unknown>("/auth/passkeys/login/options", json("POST")),
  passkeyLogin: (credential: unknown) => request<Me>("/auth/passkeys/login", json("POST", { credential })),

  dashboard: (months: number) => request<Dashboard>(`/dashboard?months=${months}`),
  month: (month: string) => request<MonthData>(`/months/${month}/charges`),
  chargeAll: (month: string) => request<{ started: number }>(`/months/${month}/charge-all`, json("POST")),
  chargeAlerts: () => request<ChargeAlerts>("/charge-alerts"),
  charge: (id: number) => request<ChargeDetail>(`/charges/${id}`),
  updateAmounts: (id: number, parts: ChargeParts) => request<Charge>(`/charges/${id}`, json("PATCH", parts)),
  /** Another bill in the same month, for a kindergarten that was already charged. */
  addCharge: (month: string, clientId: number, parts: ChargeParts) =>
    request<Charge>(`/months/${month}/charges`, json("POST", { client_id: clientId, ...parts })),
  /** Gives up what is left to charge: an added bill, or the rest of one charged in part. */
  dropCharge: (id: number) => request<void>(`/charges/${id}`, json("DELETE")),
  chargeOne: (id: number) => request<Charge>(`/charges/${id}/charge`, json("POST")),
  refreshInvoice: (id: number) => request<Charge>(`/charges/${id}/invoice/refresh`, json("POST")),
  uploadInvoice: (id: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<Charge>(`/charges/${id}/invoice/upload`, { method: "POST", body: form });
  },
  markSent: (id: number, sent: boolean) => request<Charge>(`/charges/${id}/sent`, json("POST", { sent })),
  sendWhatsApp: (id: number) => request<Charge>(`/charges/${id}/whatsapp`, json("POST")),
  sendWhatsAppAll: (month: string) => request<{ started: number }>(`/months/${month}/whatsapp-all`, json("POST")),
  /** Emails the invoice to the business's Brother printer. */
  printInvoice: (id: number) => request<void>(`/charges/${id}/print`, json("POST")),
  /** Emails the invoice to the kindergarten's address. */
  emailInvoice: (id: number) => request<Charge>(`/charges/${id}/email`, json("POST")),

  whatsapp: () => request<WhatsAppStatus>("/whatsapp"),
  whatsappLink: (method: "qr" | "code", phone?: string) =>
    request<WhatsAppStatus>("/whatsapp/link", json("POST", { method, phone: phone ?? null })),
  whatsappCancel: () => request<WhatsAppStatus>("/whatsapp/link/cancel", json("POST")),
  whatsappLogout: () => request<WhatsAppStatus>("/whatsapp/logout", json("POST")),
  invoiceUrl: (id: number, key?: string | null) => `/api/charges/${id}/invoice.png${key ? `?v=${key}` : ""}`,
  invoiceThumbUrl: (id: number, key?: string | null) =>
    `/api/charges/${id}/invoice-thumb.png${key ? `?v=${key}` : ""}`,

  clients: (q: string, includeInactive: boolean) =>
    request<Client[]>(`/clients?${new URLSearchParams({ q, include_inactive: String(includeInactive) })}`),
  client: (id: number) => request<Client>(`/clients/${id}`),
  createClient: (data: ClientInput) => request<Client>("/clients", json("POST", data)),
  updateClient: (id: number, data: ClientInput) => request<Client>(`/clients/${id}`, json("PUT", data)),
  deleteClient: (id: number) => request<void>(`/clients/${id}`, json("DELETE")),
  importClients: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<ImportResult>("/clients/import", { method: "POST", body: form });
  },
  saveCard: (id: number) => request<CardSaveResult>(`/clients/${id}/card`, json("POST")),
  removeCard: (id: number) => request<CardSaveResult>(`/clients/${id}/card`, json("DELETE")),
};
