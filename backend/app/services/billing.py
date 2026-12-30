"""Monthly billing flow: create rows, claim them, charge through Grow, attach the invoice image."""

import json
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import case, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from ..config import settings
from ..db import SessionLocal
from ..models import Charge, ChargeStatus, Client, GrowInvoiceNotice, InvoiceImage
from . import bills, invoices, printer, relay, vat, whatsapp
from .grow import (
    DUPLICATE_UNIQUE_ID,
    MAX_UNIQUE_ID,
    VAT_EXEMPT,
    VAT_INCLUDED,
    ChargeFailed,
    ChargeLine,
    ChargeRequest,
    ChargeResult,
    CustomerInfo,
    InvoiceNotReady,
    clean,
    dump_raw,
    get_gateway,
)

log = logging.getLogger(__name__)

DONE = bills.DONE
INVOICE_WAITING = "Grow עוד לא שלח את החשבונית. כשהיא תגיע, היא תופיע כאן לבד. אפשר גם להעלות אותה."
INVOICE_FAILED = "לא הצלחנו להפוך את החשבונית מ-Grow לתמונה. אפשר להעלות אותה ידנית."
# How long the background check keeps looking for a missing invoice. It never asks Grow:
# it picks up a link that came in Grow's notification and retries a download that failed.
INVOICE_RETRY_DAYS = 14
NOTICE_MATCH_DAYS = 60

# The row keeps its transactionUniqueIdentifier, so charging again is safe: if the first
# attempt went through, Grow refuses the second and we look the first one up instead.
UNKNOWN_OUTCOME = "החיבור ל-Grow נקטע ולא ידוע אם החיוב עבר. אפשר לחייב שוב: אם הוא כבר עבר, Grow לא יחייבו פעמיים."
NOT_FOUND_AFTER_DUPLICATE = "הניסיון הקודם לא עבר ב-Grow. אפשר לחייב שוב."
STOPPED = "החלק הזה עוד לא חויב, כי החלק שלפניו לא הושלם."
NOT_STARTED = "השרת הופעל מחדש לפני שהחיוב יצא. אפשר לחייב שוב."
PARTS_MISMATCH = "הסכומים בשורה לא מסתדרים. הקלידו אותם שוב ונסו לחייב."
# The invoice's two lines: fresh fruit and vegetables carry no VAT; general products are typed
# with VAT already included.
PRODUCE = "פירות וירקות"
GOODS = "מוצרים כלליים"
HEBREW_MONTHS = [
    "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
    "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר",
]


def month_label(month: str) -> str:
    year, mon = month.split("-")
    return f"{HEBREW_MONTHS[int(mon) - 1]} {year}"


def shift_month(month: str, delta: int) -> str:
    year, mon = map(int, month.split("-"))
    index = year * 12 + (mon - 1) + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def charge_lines(ch: Charge, part: int = 1, parts: int = 1) -> list[ChargeLine]:
    """The invoice's lines for this row: one for each of its two amounts. An invoice of a bill that
    was split says which part it is."""
    label = month_label(ch.month)
    if parts > 1:
        label += f", חלק {part} מתוך {parts}"
    lines = []
    if ch.produce_amount:
        lines.append(ChargeLine(f"{PRODUCE}, {label}", ch.produce_amount, VAT_EXEMPT))
    if ch.goods_amount:
        lines.append(ChargeLine(f"{GOODS}, {label}", ch.goods_amount, VAT_INCLUDED))
    return lines


def charge_description(ch: Charge, lines: list[ChargeLine]) -> str:
    """The transaction's description; it names the month, which invoice_matches relies on."""
    if len(lines) == 1:
        return lines[0].description
    return f"{PRODUCE} ו{GOODS}, {month_label(ch.month)}"


# Rows the billing page lists: every active kindergarten's. An inactive one's only where money
# may have moved: charged, sent, mid-charge, or a failed attempt that may have reached Grow
# (only those keep grow_unique_id). Needs Charge joined to Client.
LISTED = or_(
    Client.active.is_(True),
    Charge.status.not_in(ChargeStatus.CHARGEABLE),
    Charge.grow_unique_id.is_not(None),
    Charge.part_no > 1,
)
ACTIVE_CLIENT = Charge.client_id.in_(select(Client.id).where(Client.active.is_(True)))


def ensure_month_rows(db: Session, month: str) -> None:
    """Every active client gets a (pending, no amount) row for the month."""
    have = set(db.scalars(select(Charge.client_id).where(Charge.month == month)))
    stmt = select(Client.id).where(Client.active.is_(True))
    if have:
        stmt = stmt.where(Client.id.not_in(have))
    missing = list(db.scalars(stmt))
    for client_id in missing:
        db.add(Charge(client_id=client_id, month=month, status=ChargeStatus.PENDING))
    if missing:
        try:
            db.commit()
        except IntegrityError:  # a concurrent request created them first
            db.rollback()


def _claim(db: Session, *conditions) -> list[list[int]]:
    """Atomically move chargeable rows to PROCESSING so nothing is charged twice, and split those
    above the card's limit. Returns the bills to charge, each as its rows' ids in order."""
    stmt = (
        update(Charge)
        .where(Charge.status.in_(ChargeStatus.CHARGEABLE), Charge.amount > 0, *conditions)
        .values(status=ChargeStatus.PROCESSING, error=None, updated_at=_now())
        .returning(Charge.id)
        .execution_options(synchronize_session=False)
    )
    ids = list(db.scalars(stmt))
    rows = db.scalars(
        select(Charge).where(Charge.id.in_(ids)).order_by(*bills.ORDER).execution_options(populate_existing=True)
    ).all()
    claimed = [row for ch in rows for row in (ch, *_split(db, ch))]
    db.flush()
    found = [[ch.id for ch in bill] for bill in bills.group(claimed)]
    db.commit()
    return found


def _split(db: Session, ch: Charge) -> list[Charge]:
    """Bring a claimed row down to the card's limit and add rows for the rest. The caller commits.

    A row with an outstanding Grow identifier is charged as it is: its first attempt may have gone
    through whole, and then Grow only confirms it."""
    if ch.amount <= settings.charge_limit or ch.grow_unique_id is not None:
        return []
    if (ch.produce_amount or 0) + (ch.goods_amount or 0) != ch.amount:
        return []  # process_charge refuses it
    first, *rest = bills.split_amounts(ch.produce_amount, ch.goods_amount, settings.charge_limit)
    last_part = db.scalar(select(func.max(Charge.part_no)).where(*bills.same_bill(ch)))
    _set_amounts(ch, *first)
    added = [
        Charge(
            client_id=ch.client_id,
            month=ch.month,
            bill_no=ch.bill_no,
            part_no=last_part + i,
            status=ChargeStatus.PROCESSING,
        )
        for i in range(1, len(rest) + 1)
    ]
    for row, amounts in zip(added, rest):
        _set_amounts(row, *amounts)
    db.add_all(added)
    return added


def _set_amounts(ch: Charge, produce: Decimal | None, goods: Decimal | None) -> None:
    ch.produce_amount, ch.goods_amount = produce, goods
    ch.amount = (produce or Decimal(0)) + (goods or Decimal(0))


def claim_bill(db: Session, ch: Charge) -> list[int]:
    """What is left to charge of the row's bill; empty when there is nothing."""
    found = _claim(db, *bills.same_bill(ch))
    return found[0] if found else []


def claim_month(db: Session, month: str) -> list[list[int]]:
    """The "charge all" button never charges an inactive kindergarten."""
    return _claim(db, Charge.month == month, ACTIVE_CLIENT)


def process_many(claimed: list[list[int]]) -> None:
    for charge_ids in claimed:
        process_bill(charge_ids)


def process_bill(charge_ids: list[int]) -> None:
    """Charge a bill's claimed rows in order. The first that doesn't go through stops the rest."""
    for i, charge_id in enumerate(charge_ids):
        if not process_charge(charge_id):
            _stop_bill(charge_id, charge_ids[i + 1 :])
            return


def _stop_bill(failed_id: int, waiting_ids: list[int]) -> None:
    """After a clear decline, the parts that were not tried go back into the declined row: the bill
    is again one amount, which can be edited or charged (and split) again. When it is unknown
    whether the charge went through, its row must stay as it was sent, so they only stop."""
    if not waiting_ids:
        return
    with SessionLocal() as db:
        rows = db.scalars(
            select(Charge).where(Charge.id.in_([failed_id, *waiting_ids])).order_by(Charge.part_no).with_for_update()
        ).all()
        failed = next(ch for ch in rows if ch.id == failed_id)
        waiting = [ch for ch in rows if ch.id != failed_id and ch.status == ChargeStatus.PROCESSING]
        if failed.status == ChargeStatus.FAILED and failed.grow_unique_id is None:
            joined = [failed, *waiting]
            produce = sum((ch.produce_amount or Decimal(0) for ch in joined), Decimal(0))
            goods = sum((ch.goods_amount or Decimal(0) for ch in joined), Decimal(0))
            _set_amounts(failed, produce or None, goods or None)
            for ch in waiting:
                db.delete(ch)
        else:
            for ch in waiting:
                ch.status, ch.error = ChargeStatus.FAILED, STOPPED
        db.commit()


def process_charge(charge_id: int) -> bool:
    """Charge one claimed row; whether it went through. Uses its own session (runs in background tasks)."""
    with SessionLocal() as db:
        ch = db.get(Charge, charge_id, options=[joinedload(Charge.client)])
        if ch is None or ch.status != ChargeStatus.PROCESSING:
            return False
        gateway = get_gateway()
        card_token = ch.client.grow_card_token
        if not card_token:
            _fail(db, ch, "אין כרטיס שמור לגן הזה")
            return False
        bill = [part.id for part in bills.rows_of(db, ch)]
        lines = charge_lines(ch, bill.index(ch.id) + 1, len(bill))
        if not lines or sum(line.price for line in lines) != ch.amount:
            log.error("Charge %s: parts don't add up to its amount %s", ch.id, ch.amount)
            _fail(db, ch, PARTS_MISMATCH)
            return False
        if ch.grow_unique_id is None:
            # Saved before calling Grow, so a crash mid-request leaves it for the retry.
            _assign_unique_id(db, ch)
        try:
            result = gateway.charge_with_token(
                ChargeRequest(
                    charge_id=ch.id,
                    unique_id=ch.grow_unique_id,
                    card_token=card_token,
                    amount=ch.amount,
                    description=charge_description(ch, lines),
                    customer=CustomerInfo.of(ch.client),
                    lines=lines,
                )
            )
        except ChargeFailed as exc:
            if exc.code == DUPLICATE_UNIQUE_ID:
                return _resolve_duplicate(db, ch, card_token)
            # A clear decline: the next attempt is a new request with a new identifier.
            ch.grow_unique_id = None
            _fail(db, ch, str(exc))
            return False
        except Exception:
            log.exception("Grow charge failed unexpectedly (charge %s)", charge_id)
            _fail(db, ch, UNKNOWN_OUTCOME)
            return False

        _mark_charged(db, ch, result)
        return True


def _fail(db: Session, ch: Charge, error: str) -> None:
    ch.status, ch.error, ch.failed_at = ChargeStatus.FAILED, error, _now()
    db.commit()


def _assign_unique_id(db: Session, ch: Charge) -> None:
    """A transactionUniqueIdentifier never used before, even by a row that later cleared it
    (Grow refuses any value it has seen, whatever happened to that request)."""
    value = db.scalar(text("SELECT nextval('grow_unique_id_seq')"))
    if value > MAX_UNIQUE_ID:
        raise RuntimeError("Grow unique identifiers ran past 32 bits")
    ch.grow_unique_id = value
    db.commit()


def _resolve_duplicate(db: Session, ch: Charge, card_token: str) -> bool:
    """Grow already saw this row's identifier: an earlier attempt reached it. Ask Grow how it ended.
    Returns whether it was charged."""
    try:
        found = get_gateway().find_token_charge(card_token, ch.grow_unique_id)
    except Exception:
        log.exception("Looking up an earlier Grow attempt failed (charge %s)", ch.id)
        _fail(db, ch, UNKNOWN_OUTCOME)
        return False
    if found is None:
        log.info("Earlier Grow attempt for charge %s did not complete", ch.id)
        ch.grow_unique_id = None
        _fail(db, ch, NOT_FOUND_AFTER_DUPLICATE)
        return False
    log.info("Charge %s was already charged in Grow (transaction %s)", ch.id, found.transaction_id)
    _mark_charged(db, ch, found)
    return True


def _mark_charged(db: Session, ch: Charge, result: ChargeResult) -> None:
    ch.status, ch.error = ChargeStatus.CHARGED, None
    ch.grow_transaction_id = result.transaction_id
    ch.grow_payload = dump_raw(result.raw)
    ch.charged_at = _now()
    ch.vat_percent = vat.current_percent(db)
    db.commit()
    attach_invoice(db, ch)
    wake_invoice_watcher()


# ---------- invoices ----------


def _refs(values) -> set[str]:
    return {str(v).strip() for v in values if v not in (None, "") and str(v).strip()}


def charge_refs(ch: Charge, raw: dict) -> set[str]:
    """Identifiers Grow may use for this charge in an invoice notification."""
    return _refs(
        [ch.grow_transaction_id, raw.get("transactionId"), raw.get("transactionCode"), raw.get("asmachta")]
    )


def notice_refs(item: dict) -> set[str]:
    return _refs([item.get("transactionId"), item.get("transactionCode"), item.get("asmachta")])


def match_charge(db: Session, refs: set[str]) -> Charge | None:
    """The charge an invoice notification belongs to."""
    if not refs:
        return None
    ch = db.scalar(select(Charge).where(Charge.grow_transaction_id.in_(refs)))
    if ch is not None:
        return ch
    recent = db.scalars(
        select(Charge).where(
            Charge.status.in_(DONE), Charge.charged_at > _now() - timedelta(days=NOTICE_MATCH_DAYS)
        )
    )
    for candidate in recent:
        if charge_refs(candidate, json.loads(candidate.grow_payload or "{}")) & refs:
            return candidate
    return None


# Matching by contents, one at a time: two parts of a bill can have the same amount, and their
# invoices, arriving together, must not both go to the same part.
_match_lock = threading.Lock()


def _apply_notice(db: Session, ch: Charge, raw: dict) -> None:
    """The invoice notification that belongs to this charge, if one came: by its identifiers, or,
    when none matches, by what is printed on the invoice.

    Grow's "invoice created" webhook names a token charge only by an encoded transactionCode
    (e.g. "daFMyGnTDh0rYZxv3D1Mqw==") that appears nowhere else, so for those the identifiers never
    match. The notification may also come before the charge was saved (Grow can be that fast)."""
    refs = charge_refs(ch, raw)
    notices = list(
        db.scalars(
            select(GrowInvoiceNotice)
            .where(
                or_(GrowInvoiceNotice.charge_id == ch.id, GrowInvoiceNotice.charge_id.is_(None)),
                GrowInvoiceNotice.received_at > _now() - timedelta(days=NOTICE_MATCH_DAYS),
            )
            .order_by(GrowInvoiceNotice.id.desc())
        )
    )
    for notice in notices:
        if notice.charge_id == ch.id or refs & set(notice.refs.split()):
            _use_notice(ch, notice, raw)
            return
    if ch.invoice_image:
        return
    unmatched = [n for n in notices if n.charge_id is None]
    read_notice_documents(db, unmatched)
    with _match_lock:
        for notice in unmatched:
            db.refresh(notice, ["charge_id"])
            if notice.charge_id is not None:
                continue
            owner = document_owner(db, notice.document_text)
            if owner is not None and owner.id == ch.id:
                log.info("Invoice %s matched to charge %s by its contents", notice.invoice_number, ch.id)
                _use_notice(ch, notice, raw)
                db.commit()
                return


def _use_notice(ch: Charge, notice: GrowInvoiceNotice, raw: dict) -> None:
    notice.charge_id = ch.id
    raw["invoice_url"] = notice.invoice_url
    if notice.invoice_number:
        raw["invoice_number"] = notice.invoice_number


def read_notice_documents(db: Session, notices: list[GrowInvoiceNotice]) -> None:
    """Download each notice's invoice once and keep its text. A failed download is tried again
    next time. Commits, so a later failure in the caller doesn't throw the texts away."""
    changed = False
    for notice in notices:
        if notice.document_text is not None:
            continue
        try:
            notice.document_text = invoices.document_text(invoices.fetch_document(notice.invoice_url))
            changed = True
        except Exception as exc:
            log.warning("Could not read invoice %s (%s): %s", notice.invoice_number, notice.invoice_url, exc)
    if changed:
        db.commit()


# Letters and digits apart: the quantity column can stick to the description ("1דצמבר").
_WORD = re.compile(r"[^\W\d_]+|\d+")
_MONEY = re.compile(r"(?<![\d.,])\d[\d,]*\.\d{2}(?!\d)")


def _has_number(text: str, value: str) -> bool:
    """`value` stands alone in the text (so 1.00 is not found inside 11.00)."""
    return re.search(rf"(?<![\d.,]){re.escape(value)}(?![\d])", text) is not None


def _total(text: str) -> Decimal | None:
    """The invoice's total: the largest amount on it (its lines and VAT are never more)."""
    return max((Decimal(value.replace(",", "")) for value in _MONEY.findall(text)), default=None)


def invoice_matches(ch: Charge, text: str | None) -> bool:
    """Whether an invoice's text is this charge's: the total, the month (from the description
    and the lines, "פירות וירקות, <month> <year>"), and the kindergarten's phone or name.

    The text is compared as a set of words, because PDF text extraction can turn the order of
    Hebrew words around ("בדיקה שגיא" for "שגיא בדיקה")."""
    if not text or not ch.amount:
        return False
    words = set(_WORD.findall(text))
    if not set(month_label(ch.month).split()) <= words:
        return False
    # Not just any amount on it: a line of one part's invoice may equal the other part's total.
    if _total(text) != ch.amount:
        return False
    client = ch.client
    if client.phone and _has_number(text.replace("-", ""), client.phone):
        return True
    for name in (client.invoice_name, client.name):
        name_words = set(_WORD.findall(clean(name)))
        if name_words and name_words <= words:
            return True
    return False


def document_owner(db: Session, text: str | None) -> Charge | None:
    """The one charge still waiting for its invoice that this invoice's text matches. None when
    no charge, or charges of different kindergartens, match: an invoice is never given to the wrong
    one. Between equal charges of the same kindergarten and month, the earliest gets it."""
    if not text:
        return None
    waiting = db.scalars(
        select(Charge)
        .options(joinedload(Charge.client))
        .where(
            Charge.status.in_(DONE),
            Charge.invoice_image.is_(None),
            Charge.charged_at > _now() - timedelta(days=NOTICE_MATCH_DAYS),
            Charge.id.not_in(
                select(GrowInvoiceNotice.charge_id).where(GrowInvoiceNotice.charge_id.is_not(None))
            ),
        )
        .order_by(Charge.charged_at, Charge.id)
    ).all()
    matches = [ch for ch in waiting if invoice_matches(ch, text)]
    if len({(ch.client_id, ch.month) for ch in matches}) == 1:
        return matches[0]
    if matches:
        log.warning("An invoice matches several charges (%s); not attaching it", [ch.id for ch in matches])
    return None


def match_notice_by_contents(notice_id: int) -> None:
    """For background tasks: an invoice notification no charge's identifiers matched. Read the
    invoice and give it to the charge it was printed for."""
    with SessionLocal() as db:
        notice = db.get(GrowInvoiceNotice, notice_id)
        if notice is None or notice.charge_id is not None:
            return
        read_notice_documents(db, [notice])
        with _match_lock:
            db.refresh(notice, ["charge_id"])
            if notice.charge_id is not None:
                return
            owner = document_owner(db, notice.document_text)
            if owner is None:
                log.info("Invoice %s matches no charge waiting for one", notice.invoice_number)
                return
            log.info("Invoice %s matched to charge %s by its contents", notice.invoice_number, owner.id)
            notice.charge_id = owner.id
            db.commit()
        attach_invoice(db, owner)


def attach_invoice(db: Session, ch: Charge) -> None:
    """Get the invoice from Grow and store it as a PNG. Never fails the charge."""
    ch.invoice_checked_at = _now()
    arrived = False
    try:
        raw = json.loads(ch.grow_payload or "{}")
        _apply_notice(db, ch, raw)
        source = get_gateway().find_invoice(ch.grow_transaction_id or "", raw)
        ch.grow_payload = dump_raw(raw)  # keeps the invoice link Grow gave us
        png = invoices.source_to_png(source)
        invoices.store_invoice(db, ch, png)
        ch.invoice_error = None
        db.commit()
        arrived = True
    except InvoiceNotReady:
        ch.grow_payload = dump_raw(raw)
        ch.invoice_error = INVOICE_WAITING
    except Exception:
        log.exception("Fetching invoice failed (charge %s)", ch.id)
        db.rollback()
        ch.invoice_checked_at = _now()
        # A parallel attempt (Grow's notification) may have stored it meanwhile.
        ch.invoice_error = None if ch.invoice_image else INVOICE_FAILED
    db.commit()
    if arrived:
        invoice_arrived(db, ch)


def invoice_arrived(db: Session, ch: Charge) -> None:
    """What happens by itself once a bill has the invoices of all its parts: the automatic print and
    the automatic WhatsApp send, each only if the kindergarten asked for it, and each once per
    charge, whichever way the invoice arrived (Grow's notification, the retry, the owner's upload).
    A bill still missing a part or an invoice waits, so its invoices go out together. Call it after
    the invoice was committed. Never raises."""
    try:
        # The lock lets only one of two invoices that arrive together find the bill complete first.
        rows = bills.rows_of(db, ch, lock=True)
        if not bills.is_complete(rows):
            db.commit()
            return
        client = rows[0].client
        to_print = [r for r in rows if client.auto_print and r.printed_at is None]
        for row in to_print:
            row.printed_at = _now()  # taken; put back if the print fails
        to_send = [
            r for r in rows if client.auto_whatsapp and r.wa_auto_at is None and r.status == ChargeStatus.CHARGED
        ]
        for row in to_send:
            row.wa_auto_at = _now()
        db.commit()
        if to_print:
            _auto_print(db, to_print)
        if to_send:
            whatsapp.auto_send(db, to_send)
    except Exception:
        log.exception("The automatic print and send failed (charge %s)", ch.id)
        db.rollback()


def invoice_arrived_by_id(charge_id: int) -> None:
    """For background tasks."""
    with SessionLocal() as db:
        ch = db.get(Charge, charge_id)
        if ch is not None:
            invoice_arrived(db, ch)


def print_rows(db: Session, rows: list[Charge]) -> None:
    """Send the rows' invoices to the business's printer as one job. Raises relay.RelayError."""
    first = rows[0]
    printer.send_to_printer(
        [db.get(InvoiceImage, row.id).image for row in rows],
        filename=f"invoice-{first.month}-{first.id}.pdf",
        subject=f"חשבונית {first.client.name} {first.month}",
    )


def _auto_print(db: Session, rows: list[Charge]) -> None:
    """The automatic print (clients.auto_print). A failure is kept on the rows (print_error)."""
    ids = [row.id for row in rows]
    error = None
    try:
        print_rows(db, rows)
    except relay.RelayError as exc:
        log.warning("Automatic print failed (charges %s): %s", ids, exc)
        error = f"ההדפסה האוטומטית נכשלה: {exc}"
    except Exception:
        log.exception("Automatic print failed unexpectedly (charges %s)", ids)
        error = "ההדפסה האוטומטית נכשלה"
    for row in rows:
        row.print_error = error
        if error:
            row.printed_at = None
    db.commit()
    if not error:
        log.info("Invoices of charges %s sent to the printer automatically", ids)


def attach_invoice_by_id(charge_id: int) -> None:
    """For background tasks (e.g. Grow's invoice notification)."""
    with SessionLocal() as db:
        ch = db.get(Charge, charge_id)
        if ch is not None and not ch.invoice_image:
            attach_invoice(db, ch)


def retry_missing_invoices() -> datetime | None:
    """Look again for invoices that haven't come: every few minutes in the first hour after
    the charge, then every half hour, for two weeks. Returns when the next look is due, or None
    when no charge is waiting for its invoice."""
    now = _now()
    next_due: datetime | None = None
    with SessionLocal() as db:
        rows = db.scalars(
            select(Charge).where(
                Charge.status.in_(DONE),
                Charge.invoice_image.is_(None),
                Charge.charged_at > now - timedelta(days=INVOICE_RETRY_DAYS),
            )
        ).all()
        for ch in rows:
            gap = timedelta(minutes=3) if now - ch.charged_at < timedelta(hours=1) else timedelta(minutes=30)
            if ch.invoice_checked_at is None or now - ch.invoice_checked_at >= gap:
                attach_invoice(db, ch)
                if ch.invoice_image:
                    continue
            due = (ch.invoice_checked_at or now) + gap
            next_due = due if next_due is None else min(next_due, due)
    return next_due


# The database (Neon) is billed for every hour it is awake and goes to sleep after 5 minutes
# without a query. So the watcher sleeps until a missing invoice is next due, instead of asking
# every minute: that kept the database awake around the clock and used up the free plan's
# monthly hours in December 2026, which took the whole site down.
WATCHER_IDLE_WAIT = timedelta(hours=6)  # a check now and then even when nothing is missing
WATCHER_ERROR_WAIT = timedelta(minutes=30)  # after a failed round (e.g. the database is down)
_watcher_wake = threading.Event()


def wake_invoice_watcher() -> None:
    """A charge has just been made: check its invoice on schedule instead of at the next idle round."""
    _watcher_wake.set()


class _WatcherStop(threading.Event):
    """Setting it also wakes the sleeping watcher, so it stops at once."""

    def set(self) -> None:
        super().set()
        _watcher_wake.set()


def start_invoice_watcher() -> threading.Event:
    """Background thread for retry_missing_invoices: a round right away, then each time one is
    due. Set the returned event to stop it."""
    stop = _WatcherStop()

    def loop() -> None:
        while not stop.is_set():
            _watcher_wake.clear()  # before the round, so a wake during it is not lost
            try:
                due = retry_missing_invoices()
            except Exception:
                log.exception("Invoice retry round failed")
                due = _now() + WATCHER_ERROR_WAIT
            latest = _now() + WATCHER_IDLE_WAIT
            wait = (min(due, latest) if due else latest) - _now()
            _watcher_wake.wait(max(wait.total_seconds(), 1.0))

    threading.Thread(target=loop, name="invoice-watcher", daemon=True).start()
    return stop


def recover_interrupted(db: Session) -> None:
    """Rows left PROCESSING by a crash/restart: we can't know if Grow charged those it was asked to."""
    db.execute(
        update(Charge)
        .where(Charge.status == ChargeStatus.PROCESSING)
        .values(
            status=ChargeStatus.FAILED,
            # The identifier is saved before Grow is called; without one, nothing was sent.
            error=case((Charge.grow_unique_id.is_(None), NOT_STARTED), else_=UNKNOWN_OUTCOME),
            failed_at=_now(),
        )
    )
    db.commit()
