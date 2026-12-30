# פפריקה – ניהול חיובים חודשיים

Monthly billing site for Paprika fruit & vegetables: kindergartens, monthly amounts,
one-click charging through Grow, and sending each invoice image on WhatsApp.

Stack: React + Vite (frontend, served by nginx) · FastAPI · PostgreSQL · Docker Compose.

## Run

```bash
cp .env.example .env      # then change every "change-me"
docker compose up -d --build
```

Open http://localhost:8080 and log in with `ADMIN_PASSWORD` from `.env`.

With `SEED_DEMO=true` an empty database is filled with demo kindergartens.
To start over: `docker compose down -v` (deletes the database and invoice images).

## Login

One password (`ADMIN_PASSWORD`), or the device's fingerprint / face check (WebAuthn passkeys,
[backend/app/routers/passkeys.py](backend/app/routers/passkeys.py)). After a password login on a
phone, the site offers to enable the fingerprint; from then on that phone's login page starts with
**כניסה עם טביעת אצבע**, and the password still works everywhere. **טביעת אצבע** in the top bar
lists the registered devices and removes a lost one. Only public keys are stored (`passkeys` table).

A login lasts `SESSION_HOURS` (default 12). Passkeys are bound to the site's domain, taken from
`PUBLIC_URL` (or the request's `Origin` when it is empty, e.g. locally); a new domain means
enabling the fingerprint again. Browsers allow passkeys only over HTTPS or on `localhost`.

## How it works

0. **בית** – dashboard: this month's progress, revenue tiles, revenue by month
   (6/12/24 months, chart or table) and the top kindergartens of the year.
   With `SEED_DEMO=true`, 11 months of sent charges are added so the chart has data.
1. **גנים** – add kindergartens one by one or import a CSV (Hebrew headers; a template
   is downloadable on the page). Each one needs a saved Grow card token to be charged.
2. **חיובים** – pick the month, type each kindergarten's two amounts, press
   **חיוב כל הגנים**. **פירות וירקות** carries no VAT; **מוצרים כלליים** is typed with VAT
   already included. The row shows what will be charged (their sum) and the VAT inside it, and
   each part goes to Grow as its own invoice line with its VAT type (see **VAT** below). Rows are claimed atomically (`pending/failed → processing`) so
   nothing is charged twice; the page refreshes while the charges run.
   A bill above `CHARGE_LIMIT` (default ₪3,000, the most the kindergartens' cards take at once) is
   split into several charges, each with its own invoice (see **Split bills** below). A kindergarten
   that was already charged can be charged again in the same month with **חיוב נוסף** on its row.
   A charge that fails pops up an alert with the kindergarten and Grow's reason: at the side of
   the screen on a computer, across the top on a phone. It follows a running "charge all" on every
   page, and when the site opens it shows failures from the last 7 days that this device hasn't
   shown yet (each device remembers which it showed, keyed by `charges.failed_at`).
3. After a successful charge the invoice is fetched and stored as one PNG (see **Invoices**).
   Click the thumbnail to see it; **הורדה** saves it.
4. Once WhatsApp is linked (**וואטסאפ** in the top bar, see below), each invoice is sent by itself,
   as soon as it arrives after the charge, from the business's own WhatsApp to the kindergarten's
   phone (`clients.auto_whatsapp`, on by default; untick **שליחה אוטומטית בוואטסאפ** on the
   kindergarten's card to stop it; once per charge, `charges.wa_auto_at`). A send that fails, for
   example because WhatsApp is not linked, pops up like a failed charge, with a button that opens
   the link dialog; charging while WhatsApp is not linked warns first.
   **שליחה בוואטסאפ** sends the image by hand the same way.
   **שליחת כל החשבוניות** sends the whole month, a few seconds apart. A sent row becomes
   **נשלח**; a failed one shows why and offers **שליחה חוזרת**.
   Without a linked WhatsApp, the button opens the send page instead: on a phone over HTTPS
   it opens the share sheet with the image attached; otherwise download + open chat.
5. **הדפסה** (next to the invoice, and in its preview) emails the invoice as an A4 PDF to the
   business's Brother printer (Brother Email Print). The mail leaves from the owner's Gmail through
   a Google Apps Script ([tools/print-relay.gs](tools/print-relay.gs)), since Render's free plan
   blocks SMTP; the printer's address is fixed in that script. Setup: DEPLOY.md, section 7.
   A kindergarten with **הדפסה אוטומטית** ticked on its card (in **גנים**, when adding or editing it)
   needs no button: its invoice goes to the printer by itself as soon as it arrives after a charge
   (`clients.auto_print`; once per charge, `charges.printed_at`). The row then shows **נשלח למדפסת**,
   or the reason the send failed.
6. A kindergarten with an email address (optional, on its card in **גנים**) gets an email button
   next to the invoice: it sends the invoice as an A4 PDF to that address, through the same Gmail
   script (version 2 or later). It is an extra copy: the row's status and its WhatsApp send stay as
   they are. An emailed row shows **נשלח במייל**, and sending again asks first.

## Invoices

For a token charge, Grow gives the invoice link only in its dashboard's "invoice created"
webhook, which Grow's support turns on (see [DEPLOY.md](DEPLOY.md)). There is nothing to ask
Grow for: `createTransactionWithToken` takes no `invoiceNotifyUrl` in Grow's docs, and
`getTransactionInfo` has no invoice field and answers token charges with error 716. So:

1. Grow's notification is kept in `grow_invoice_notices` even when it arrives before our
   charge request has returned, and matched by `transactionId`, `transactionCode` or `asmachta`.
2. A background check looks again every 3 minutes for the first hour, then every 30 minutes,
   for two weeks: it picks up a notification matched late and retries a download that failed.
   **הבאת חשבונית** runs it at once. It never calls Grow.
3. Grow's sandbox has sent no invoice notification so far, so a sandbox charge waits for **העלאה**.

The link is turned into a picture: a PDF or image is converted; a web page is searched for its
PDF, and otherwise printed by headless Chromium. If Grow's invoice never comes, **העלאה** takes
the owner's own PDF or photo of it.

## Split bills

A bill is one or more rows in `charges` ([backend/app/services/bills.py](backend/app/services/bills.py)):
`bill_no` tells the month's bills of a kindergarten apart (1 is the regular one, 2 and up were added
with **חיוב נוסף**), and `part_no` the parts of a bill. Every part is its own Grow transaction with
its own identifier, invoice line text ("חלק 1 מתוך 2") and invoice. The API returns a bill as one
line with its `parts`, and an action on it (charge, WhatsApp, print, email) covers all of them.

- The split happens when the charge starts: full charges of ₪3,000 and then the rest.
- Parts are charged in order, and the first that fails stops the others. After a clear decline
  what is left becomes one amount again; if nothing was charged it can be edited. A part that went
  through is never charged again: the row shows **חויב חלקית**, with buttons to charge the rest or
  give it up.
- The automatic WhatsApp send and print wait until every part has its invoice, and then go out
  together: the photos one after the other with one message, and one print job (and one email PDF).
- An invoice is matched by its total, so a line on one part's invoice is not mistaken for another part.

## VAT

Grow works out the VAT on each invoice line by itself (`productData[i][vatType]`: 3 = exempt
for fruit and vegetables, 1 = price includes VAT for general products), so nothing the app
charges depends on the rate. The app uses it only to show the VAT inside general products, and
keeps the rate of each charge (`charges.vat_percent`) so old months show what they were.

The rate is checked once a day ([backend/app/services/vat.py](backend/app/services/vat.py)).
No official source can be read by a server (gov.il answers 403, Wikidata still says 17%), so it
reads the opening sentence of Hebrew Wikipedia's VAT article ("עומד שיעור המע"מ על 18 אחוזים").
A new rate replaces the old one only when a check at least 20 hours later still finds it; a failed
check keeps the last rate and is tried again 6 hours later, and after a week without a good
check the billing page says so. Between checks the checker sleeps without touching the database,
so Neon can scale to zero. Until
the first check, `VAT_PERCENT` (default 18) is used. Charges from before the split have all of
their amount as fruit and vegetables, as they were sent to Grow.

## WhatsApp

Sending uses [wacli](https://github.com/openclaw/wacli) (unofficial, WhatsApp Web protocol),
installed in the backend image at a pinned version checked by SHA-256. The owner links it
once from **וואטסאפ** in the top bar: with a pairing code typed in WhatsApp (works on the
same phone) or a QR code (when the site is open on a computer). It appears in WhatsApp under
Linked devices and can be removed there or with **ניתוק**.

wacli's session (`session.db`) is copied into the database (`whatsapp_session`) after every
run and written back on startup, so a redeploy doesn't unlink it. One wacli process runs at
a time. Only a little chat history is kept on the server while linking (1 day, one message per
chat, at most 5,000 messages / 20MB), and a new link starts without it. If that first sync stops
early (for example at the cap) after the phone approved, the link is kept anyway.

If the server restarts in the middle of a charge, that row becomes **נכשל** with a
note to check Grow before charging again.

## Grow

`GROW_MODE=mock` simulates Grow end to end (fake transactions, sample invoice).
`GROW_MODE=live` uses `LiveGrowGateway` in [backend/app/services/grow.py](backend/app/services/grow.py):

| Step | Grow API |
|---|---|
| Save a card (once per kindergarten) | `createPaymentProcess` with `chargeType=3`, `saveCardToken=1`; Grow then sends the browser to `/card-saved`, which returns to the app. Grow posts the token to `/api/grow/notify` (client id + HMAC in `cField1`/`cField2`). When that notification comes without `cardToken` (seen in production), the token is looked up with `getPaymentProcessInfo`, and if Grow has none the reason is kept on the client (`card_error`) and shown in the app. |
| Approve | Never: Grow asked not to approve a token-only save (`chargeType=3`), and token charges are not approved either |
| Monthly charge | `createTransactionWithToken`, `paymentType=2`, with only `transactionUniqueIdentifier` (kept across a retry after an unknown outcome, so Grow refuses to charge twice; on error 1010 the earlier attempt is looked up). One `productData` line per part, with its `vatType`: documented in Grow's changelog for the payment call, not yet confirmed by Grow for token charges |
| Invoice | Grow posts `invoiceUrl` to `/api/grow/invoice-notify`; the PDF/image is turned into the PNG sent on WhatsApp |

Webhook URLs carry `?key=GROW_WEBHOOK_KEY`; the access log shows it as `key=***`.
Still to confirm with Grow: that token charges get an invoice automatically, and that the
"invoice created" webhook is sent for them.

Docs: https://developers.grow.business

## Going online

Hosted setup (free, HTTPS): Netlify (frontend, proxies `/api/*`) + Render (API, `render.yaml`)
+ Neon (Postgres). Step-by-step guide in Hebrew: [DEPLOY.md](DEPLOY.md).

Invoice images are stored in Postgres (`invoice_images`), so the API keeps no state on disk.

## Development without Docker

```bash
cd backend && pip install -r requirements.txt && uvicorn app.main:app --reload   # needs DATABASE_URL, SECRET_KEY, ADMIN_PASSWORD
cd frontend && npm install && npm run dev                                        # proxies /api to :8000
```
