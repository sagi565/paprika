/**
 * Remembers which kindergarten's Grow card page the app just opened on this device, so the
 * public /card-saved page (where Grow sends the browser afterwards) knows to come back to the
 * app, and the app knows which card to wait for. Kept in localStorage: the tab Grow opens in
 * shares it with the app, and on a phone the installed app is one window anyway.
 */
const KEY = "paprika.cardFill";
const MAX_AGE_MS = 2 * 60 * 60 * 1000;

export interface PendingCardFill {
  id: number;
  name: string;
  at: number;
}

export function rememberCardFill(client: { id: number; name: string }) {
  try {
    localStorage.setItem(KEY, JSON.stringify({ id: client.id, name: client.name, at: Date.now() }));
  } catch {
    /* private mode: the page then just shows the confirmation */
  }
}

export function peekCardFill(): PendingCardFill | null {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return null;
    const p = JSON.parse(raw) as PendingCardFill;
    if (typeof p.id !== "number" || Date.now() - p.at > MAX_AGE_MS) {
      localStorage.removeItem(KEY);
      return null;
    }
    return p;
  } catch {
    return null;
  }
}

export function forgetCardFill() {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
}

/** Reads the pending card fill and clears it: the app took over waiting for the token. */
export function takeCardFill(): PendingCardFill | null {
  const p = peekCardFill();
  if (p) forgetCardFill();
  return p;
}
