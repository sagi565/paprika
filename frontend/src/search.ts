const QUOTES = /["'`׳״]/g;
const PHONE_QUERY = /^[\d\s()+-]+$/;

const normalize = (text: string) => text.replace(QUOTES, "").toLowerCase();

/** Every word of the query must appear in the kindergarten's or the teacher's name, and a
 * number only as a whole number: "גן 8" finds גן 8, not גן 18 or גן 81. A query that is
 * only a phone number (4+ digits, or starting with 0) also matches the phone.
 * Same rules as the backend's clients search (routers/clients.py, _matches). */
export function matchesClient(
  client: { name: string; contact_name?: string | null; phone: string },
  query: string,
): boolean {
  const q = query.trim();
  if (!q) return true;
  if (PHONE_QUERY.test(q)) {
    let digits = q.replace(/\D/g, "");
    if (digits.startsWith("972")) digits = "0" + digits.slice(3);
    if ((digits.length >= 4 || digits.startsWith("0")) && client.phone.includes(digits)) return true;
  }
  const text = normalize(`${client.name} ${client.contact_name ?? ""}`);
  return normalize(q)
    .split(/\s+/)
    .every((word) => (/^\d+$/.test(word) ? new RegExp(`(^|\\D)${word}(\\D|$)`).test(text) : text.includes(word)));
}
