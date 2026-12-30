from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, func, select, tuple_
from sqlalchemy.orm import Session, contains_eager, joinedload

from ..auth import require_auth
from ..config import settings
from ..db import get_db
from ..models import Charge, ChargeStatus, Client, InvoiceImage, WhatsAppSession
from ..schemas import (
    MONTH_PATTERN,
    ChargeAlerts,
    ChargeDetail,
    ChargeOut,
    ChargeUpdate,
    ExtraCharge,
    MonthOut,
    MonthSummary,
    SentUpdate,
    StartedOut,
    VatOut,
)
from ..services import billing, bills, invoice_email, invoices, relay, vat, whatsapp

router = APIRouter(tags=["charges"], dependencies=[Depends(require_auth)])

Month = Annotated[str, Path(pattern=MONTH_PATTERN)]
DONE = bills.DONE


def _load(db: Session, charge_id: int) -> Charge:
    ch = db.get(Charge, charge_id, options=[joinedload(Charge.client)], populate_existing=True)
    if ch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "החיוב לא נמצא")
    return ch


def _bill(db: Session, charge_id: int, lock: bool = False) -> list[Charge]:
    """Every part of the bill this row belongs to."""
    return bills.rows_of(db, _load(db, charge_id), lock=lock)


def _out(db: Session, charge_id: int) -> ChargeOut:
    return ChargeOut.of(_bill(db, charge_id))


def _summary(rows: list[ChargeOut]) -> MonthSummary:
    def count(*statuses: str) -> int:
        return sum(1 for r in rows if r.status in statuses)

    return MonthSummary(
        clients=len({r.client.id for r in rows}),
        total_amount=sum(r.amount or 0 for r in rows),
        pending_count=count(ChargeStatus.PENDING),
        processing_count=count(ChargeStatus.PROCESSING),
        charged_count=count(*DONE),
        charged_amount=sum(r.charged_amount for r in rows),
        failed_count=count(ChargeStatus.FAILED),
        sent_count=count(ChargeStatus.SENT),
        sending_count=sum(1 for r in rows if r.wa_state in ("queued", "sending")),
    )


@router.get("/months/{month}/charges", response_model=MonthOut)
def get_month(month: Month, db: Session = Depends(get_db)):
    billing.ensure_month_rows(db, month)
    rows = db.scalars(
        select(Charge)
        .join(Charge.client)
        .options(contains_eager(Charge.client))
        .where(Charge.month == month, billing.LISTED)
        .order_by(Client.name, *bills.ORDER)
    )
    out = [ChargeOut.of(bill) for bill in bills.group(rows)]
    return MonthOut(
        month=month, rows=out, summary=_summary(out), vat=_vat(db), charge_limit=float(settings.charge_limit)
    )


def _vat(db: Session) -> VatOut:
    row = vat.state(db)
    return VatOut(
        percent=float(row.percent),
        changed_at=row.changed_at,
        checked_at=row.checked_at,
        stale=vat.is_stale(row),
    )


@router.post("/months/{month}/charge-all", response_model=StartedOut)
def charge_all(month: Month, background: BackgroundTasks, db: Session = Depends(get_db)):
    claimed = billing.claim_month(db, month)
    background.add_task(billing.process_many, claimed)
    return StartedOut(started=len(claimed))


# A failure older than this doesn't pop up on a device that hasn't shown it yet.
ALERT_DAYS = 7


@router.get("/charge-alerts", response_model=ChargeAlerts)
def charge_alerts(db: Session = Depends(get_db)):
    """Recently failed charges and failed WhatsApp sends, for the pop-ups on every open device
    (each device remembers which it has shown), and how many charges and sends are still running."""
    since = datetime.now(timezone.utc) - timedelta(days=ALERT_DAYS)

    def recent(*conditions) -> list[ChargeOut]:
        """The bills with such a row, whole."""
        keys = select(Charge.client_id, Charge.month, Charge.bill_no).where(*conditions)
        rows = db.scalars(
            select(Charge)
            .options(joinedload(Charge.client))
            .where(tuple_(Charge.client_id, Charge.month, Charge.bill_no).in_(keys))
            .order_by(Charge.updated_at)
        )
        return [ChargeOut.of(bill) for bill in bills.group(rows)]

    processing = db.scalar(select(func.count()).where(Charge.status == ChargeStatus.PROCESSING))
    sending = db.scalar(select(func.count()).where(Charge.wa_state.in_(("queued", "sending"))))
    return ChargeAlerts(
        processing=processing or 0,
        sending=sending or 0,
        failed=recent(Charge.status == ChargeStatus.FAILED, Charge.failed_at > since),
        wa_failed=recent(Charge.wa_state == "failed", Charge.wa_failed_at > since),
    )


@router.get("/charges/{charge_id}", response_model=ChargeDetail)
def get_charge(charge_id: int, db: Session = Depends(get_db)):
    rows = _bill(db, charge_id)
    first = rows[0]
    # Next bill in the same month that is charged but not yet sent, for "send next".
    unsent = db.scalars(
        select(Charge)
        .join(Charge.client)
        .options(contains_eager(Charge.client))
        .where(Charge.month == first.month, Charge.status == ChargeStatus.CHARGED, ~and_(*bills.same_bill(first)))
        .order_by(Client.name, Charge.bill_no, Charge.part_no)
    )
    waiting = [bill[0] for bill in bills.group(unsent)]
    after = [ch.id for ch in waiting if (ch.client.name, ch.bill_no) > (first.client.name, first.bill_no)]
    next_id = after[0] if after else (waiting[0].id if waiting else None)
    return ChargeDetail(**ChargeOut.of(rows).model_dump(), next_unsent_id=next_id)


@router.patch("/charges/{charge_id}", response_model=ChargeOut)
def update_charge(charge_id: int, body: ChargeUpdate, db: Session = Depends(get_db)):
    rows = _bill(db, charge_id, lock=True)
    ch = rows[0]
    if len(rows) > 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "החיוב כבר חולק לכמה חיובים, ואי אפשר לשנות את הסכום שלו")
    if ch.status not in ChargeStatus.EDITABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, "אי אפשר לשנות סכום אחרי חיוב")
    _set_amounts(ch, body)
    if ch.amount is None and ch.status == ChargeStatus.FAILED and ch.grow_unique_id is None:
        # Clearing the amount of a row that failed before reaching Grow (no card, a clear
        # decline) starts it over. A row with an outstanding Grow identifier keeps its status
        # and message: its outcome may be unknown, and the retry must reuse that identifier.
        ch.status, ch.error = ChargeStatus.PENDING, None
    db.commit()
    return ChargeOut.of(rows)


def _set_amounts(ch: Charge, body: ChargeUpdate) -> None:
    ch.produce_amount = _money(body.produce_amount)
    ch.goods_amount = _money(body.goods_amount)
    parts = [a for a in (ch.produce_amount, ch.goods_amount) if a is not None]
    ch.amount = sum(parts, Decimal("0.00")) if parts else None


def _money(value: float | None) -> Decimal | None:
    return Decimal(str(round(value, 2))) if value is not None else None


@router.post("/months/{month}/charges", response_model=ChargeOut, status_code=status.HTTP_201_CREATED)
def add_charge(month: Month, body: ExtraCharge, db: Session = Depends(get_db)):
    """Another bill in the same month for a kindergarten whose bills there were all charged. It is
    only added here; charging it is a separate request, like any other."""
    # The lock keeps a double tap from adding two.
    client = db.scalar(select(Client).where(Client.id == body.client_id).with_for_update())
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "הגן לא נמצא")
    if not client.active:
        raise HTTPException(status.HTTP_409_CONFLICT, "הגן מסומן כלא פעיל")
    rows = db.scalars(select(Charge).where(Charge.client_id == client.id, Charge.month == month)).all()
    if not rows or any(r.status not in DONE for r in rows):
        raise HTTPException(status.HTTP_409_CONFLICT, "לגן הזה יש החודש חיוב שעוד לא הושלם. קודם מסיימים אותו.")
    ch = Charge(client=client, month=month, bill_no=max(r.bill_no for r in rows) + 1, status=ChargeStatus.PENDING)
    _set_amounts(ch, body)
    if not ch.amount:
        raise HTTPException(status.HTTP_409_CONFLICT, "צריך להזין סכום לפני החיוב")
    db.add(ch)
    db.commit()
    return _out(db, ch.id)


@router.delete("/charges/{charge_id}", status_code=status.HTTP_204_NO_CONTENT)
def drop_charge(charge_id: int, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Give up what is left to charge: an added bill, or the rest of a bill charged only in part.
    The month's regular bill always keeps its row; clearing its amount is enough."""
    rows = _bill(db, charge_id, lock=True)
    left = [r for r in rows if r.status not in DONE]
    if any(r.status == ChargeStatus.PROCESSING for r in left):
        raise HTTPException(status.HTTP_409_CONFLICT, "החיוב רץ עכשיו")
    if not left or (len(left) == len(rows) and rows[0].bill_no == 1):
        raise HTTPException(status.HTTP_409_CONFLICT, "אין כאן יתרה שאפשר לבטל")
    if any(r.grow_unique_id is not None for r in left):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "לא ידוע אם החיוב האחרון עבר, ולכן אי אפשר לבטל אותו. לחצו על חיוב חוזר: אם הוא כבר עבר, Grow לא יחייבו פעמיים.",
        )
    for row in left:
        db.delete(row)
    db.commit()
    kept = [r for r in rows if r not in left]
    if kept:
        # Without the part it waited for, the bill may now be complete.
        background.add_task(billing.invoice_arrived_by_id, kept[0].id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/charges/{charge_id}/charge", response_model=ChargeOut)
def charge_one(charge_id: int, background: BackgroundTasks, db: Session = Depends(get_db)):
    ch = _load(db, charge_id)
    if not ChargeOut.of(_bill(db, charge_id)).amount:
        raise HTTPException(status.HTTP_409_CONFLICT, "צריך להזין סכום לפני החיוב")
    ids = billing.claim_bill(db, ch)
    if not ids:
        raise HTTPException(status.HTTP_409_CONFLICT, "אי אפשר לחייב את השורה הזו כרגע")
    if len(ids) == 1:
        billing.process_bill(ids)
    else:
        # Several charges in a row may take longer than the proxy waits; the page follows the status.
        background.add_task(billing.process_bill, ids)
    return _out(db, charge_id)


@router.post("/charges/{charge_id}/invoice/refresh", response_model=ChargeOut)
def refresh_invoice(charge_id: int, db: Session = Depends(get_db)):
    done = [r for r in _bill(db, charge_id) if r.status in DONE]
    if not done:
        raise HTTPException(status.HTTP_409_CONFLICT, "אין חשבונית לפני חיוב")
    for ch in done:
        if not ch.invoice_image or len(done) == 1:
            billing.attach_invoice(db, ch)
    return _out(db, charge_id)


MAX_UPLOAD = 15 * 1024 * 1024


@router.post("/charges/{charge_id}/invoice/upload", response_model=ChargeOut)
async def upload_invoice(charge_id: int, file: UploadFile, db: Session = Depends(get_db)):
    """The owner's own copy of the invoice (PDF or photo), when Grow's doesn't arrive. It is this
    row's: in a bill of several parts, each part has its own."""
    ch = _load(db, charge_id)
    if ch.status not in DONE:
        raise HTTPException(status.HTTP_409_CONFLICT, "אפשר להעלות חשבונית רק אחרי חיוב")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "הקובץ גדול מדי (עד 15MB)")
    try:
        png = await run_in_threadpool(invoices.document_to_png, data)
    except invoices.NotADocument:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "צריך קובץ PDF או תמונה") from None
    except Exception:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "לא הצלחנו לקרוא את הקובץ") from None
    invoices.store_invoice(db, ch, png)
    ch.invoice_error = None
    if ch.wa_state == "failed":
        ch.wa_state, ch.wa_error = None, None
    db.commit()
    await run_in_threadpool(billing.invoice_arrived, db, ch)
    return _out(db, charge_id)


@router.post("/charges/{charge_id}/whatsapp", response_model=ChargeOut)
def send_whatsapp(charge_id: int, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Send the bill's invoices from the business's WhatsApp to the kindergarten (in the background;
    the page follows wa_state). Of a bill charged only in part, the ones that are ready."""
    rows = [r for r in _bill(db, charge_id) if r.invoice_image]
    if not rows:
        raise HTTPException(status.HTTP_409_CONFLICT, "אין עדיין תמונת חשבונית לשליחה")
    if all(r.status == ChargeStatus.SENT for r in rows):
        raise HTTPException(status.HTTP_409_CONFLICT, "החשבונית כבר נשלחה")
    _require_whatsapp(db)
    ids = whatsapp.claim(db, *bills.same_bill(rows[0]))
    if ids:
        background.add_task(whatsapp.send_many, ids)
    return _out(db, charge_id)


@router.post("/months/{month}/whatsapp-all", response_model=StartedOut)
def send_whatsapp_all(month: Month, background: BackgroundTasks, db: Session = Depends(get_db)):
    _require_whatsapp(db)
    ids = whatsapp.claim(db, Charge.month == month, bills.in_complete_bill())
    if ids:
        background.add_task(whatsapp.send_many, ids)
    sent = db.scalars(select(Charge).where(Charge.id.in_(ids)))
    return StartedOut(started=len(bills.group(sent)))


@router.post("/charges/{charge_id}/print", status_code=status.HTTP_204_NO_CONTENT)
def print_invoice(charge_id: int, db: Session = Depends(get_db)):
    """Email the bill's invoices, as one PDF, to the business's Brother printer, which prints them."""
    rows = _with_invoice(db, charge_id)
    try:
        billing.print_rows(db, rows)
    except relay.RelayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    # Counts as these charges' print: an automatic print that hasn't happened yet is not needed.
    for ch in rows:
        ch.printed_at, ch.print_error = datetime.now(timezone.utc), None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/charges/{charge_id}/email", response_model=ChargeOut)
def email_invoice(charge_id: int, db: Session = Depends(get_db)):
    """Email the bill's invoices to the kindergarten's address. An extra copy: the row's status (and its
    WhatsApp send) stay as they are."""
    rows = _with_invoice(db, charge_id)
    to = rows[0].client.email
    if not to:
        raise HTTPException(status.HTTP_409_CONFLICT, "לגן הזה אין כתובת מייל. מוסיפים אותה בדף הגנים.")
    try:
        invoice_email.send(rows, [_invoice(db, ch.id).image for ch in rows], to)
    except relay.RelayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    for ch in rows:
        ch.emailed_at, ch.emailed_to = datetime.now(timezone.utc), to
    db.commit()
    return _out(db, charge_id)


def _with_invoice(db: Session, charge_id: int) -> list[Charge]:
    """The bill's parts that have an invoice."""
    rows = [r for r in _bill(db, charge_id) if r.status in DONE and r.invoice_image]
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "אין תמונת חשבונית")
    return rows


def _require_whatsapp(db: Session) -> None:
    if db.get(WhatsAppSession, 1) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, whatsapp.NOT_LINKED)


def _invoice(db: Session, charge_id: int) -> InvoiceImage:
    img = db.get(InvoiceImage, charge_id)
    if img is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "אין תמונת חשבונית")
    return img


# URLs carry ?v=<key>, so a replaced invoice gets a new URL and caching is safe.
IMAGE_CACHE = {"Cache-Control": "private, max-age=86400"}


@router.get("/charges/{charge_id}/invoice.png")
def invoice_image(charge_id: int, db: Session = Depends(get_db)):
    return Response(_invoice(db, charge_id).image, media_type="image/png", headers=IMAGE_CACHE)


@router.get("/charges/{charge_id}/invoice-thumb.png")
def invoice_thumbnail(charge_id: int, db: Session = Depends(get_db)):
    return Response(_invoice(db, charge_id).thumb, media_type="image/png", headers=IMAGE_CACHE)


@router.post("/charges/{charge_id}/sent", response_model=ChargeOut)
def mark_sent(charge_id: int, body: SentUpdate, db: Session = Depends(get_db)):
    done = [r for r in _bill(db, charge_id) if r.status in DONE]
    if not done:
        raise HTTPException(status.HTTP_409_CONFLICT, "אפשר לסמן כנשלח רק אחרי חיוב")
    for ch in done:
        if body.sent:
            ch.status, ch.sent_at = ChargeStatus.SENT, datetime.now(timezone.utc)
        else:
            ch.status, ch.sent_at = ChargeStatus.CHARGED, None
    db.commit()
    return _out(db, charge_id)
