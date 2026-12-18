from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session, contains_eager, joinedload

from ..auth import require_auth
from ..db import get_db
from ..models import Charge, ChargeStatus, Client, InvoiceImage, WhatsAppSession
from ..schemas import (
    MONTH_PATTERN,
    ChargeAlerts,
    ChargeDetail,
    ChargeOut,
    ChargeUpdate,
    MonthOut,
    MonthSummary,
    SentUpdate,
    StartedOut,
    VatOut,
)
from ..services import billing, invoice_email, invoices, printer, relay, vat, whatsapp

router = APIRouter(tags=["charges"], dependencies=[Depends(require_auth)])

Month = Annotated[str, Path(pattern=MONTH_PATTERN)]
DONE = billing.DONE


def _load(db: Session, charge_id: int) -> Charge:
    ch = db.get(Charge, charge_id, options=[joinedload(Charge.client)], populate_existing=True)
    if ch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "החיוב לא נמצא")
    return ch


def _summary(rows: list[ChargeOut]) -> MonthSummary:
    def count(*statuses: str) -> int:
        return sum(1 for r in rows if r.status in statuses)

    return MonthSummary(
        clients=len(rows),
        total_amount=sum(r.amount or 0 for r in rows),
        pending_count=count(ChargeStatus.PENDING),
        processing_count=count(ChargeStatus.PROCESSING),
        charged_count=count(*DONE),
        charged_amount=sum(r.amount or 0 for r in rows if r.status in DONE),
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
        .order_by(Client.name)
    ).all()
    out = [ChargeOut.of(r) for r in rows]
    return MonthOut(month=month, rows=out, summary=_summary(out), vat=_vat(db))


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
    ids = billing.claim_month(db, month)
    background.add_task(billing.process_many, ids)
    return StartedOut(started=len(ids))


# A failure older than this doesn't pop up on a device that hasn't shown it yet.
ALERT_DAYS = 7


@router.get("/charge-alerts", response_model=ChargeAlerts)
def charge_alerts(db: Session = Depends(get_db)):
    """Recently failed charges and failed WhatsApp sends, for the pop-ups on every open device
    (each device remembers which it has shown), and how many charges and sends are still running."""
    since = datetime.now(timezone.utc) - timedelta(days=ALERT_DAYS)
    failed = db.scalars(
        select(Charge)
        .options(joinedload(Charge.client))
        .where(Charge.status == ChargeStatus.FAILED, Charge.failed_at > since)
        .order_by(Charge.failed_at)
    ).all()
    wa_failed = db.scalars(
        select(Charge)
        .options(joinedload(Charge.client))
        .where(Charge.wa_state == "failed", Charge.wa_failed_at > since)
        .order_by(Charge.wa_failed_at)
    ).all()
    processing = db.scalar(select(func.count()).where(Charge.status == ChargeStatus.PROCESSING))
    sending = db.scalar(select(func.count()).where(Charge.wa_state.in_(("queued", "sending"))))
    return ChargeAlerts(
        processing=processing or 0,
        sending=sending or 0,
        failed=[ChargeOut.of(ch) for ch in failed],
        wa_failed=[ChargeOut.of(ch) for ch in wa_failed],
    )


@router.get("/charges/{charge_id}", response_model=ChargeDetail)
def get_charge(charge_id: int, db: Session = Depends(get_db)):
    ch = _load(db, charge_id)
    # Next row in the same month that is charged but not yet sent, for "send next".
    unsent = db.execute(
        select(Charge.id, Client.name)
        .join(Charge.client)
        .where(Charge.month == ch.month, Charge.status == ChargeStatus.CHARGED, Charge.id != ch.id)
        .order_by(Client.name)
    ).all()
    after = [cid for cid, name in unsent if name > ch.client.name]
    next_id = after[0] if after else (unsent[0][0] if unsent else None)
    return ChargeDetail(**ChargeOut.of(ch).model_dump(), next_unsent_id=next_id)


@router.patch("/charges/{charge_id}", response_model=ChargeOut)
def update_charge(charge_id: int, body: ChargeUpdate, db: Session = Depends(get_db)):
    ch = _load(db, charge_id)
    if ch.status not in ChargeStatus.EDITABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, "אי אפשר לשנות סכום אחרי חיוב")
    ch.produce_amount = _money(body.produce_amount)
    ch.goods_amount = _money(body.goods_amount)
    parts = [a for a in (ch.produce_amount, ch.goods_amount) if a is not None]
    ch.amount = sum(parts, Decimal("0.00")) if parts else None
    if ch.amount is None and ch.status == ChargeStatus.FAILED and ch.grow_unique_id is None:
        # Clearing the amount of a row that failed before reaching Grow (no card, a clear
        # decline) starts it over. A row with an outstanding Grow identifier keeps its status
        # and message: its outcome may be unknown, and the retry must reuse that identifier.
        ch.status, ch.error = ChargeStatus.PENDING, None
    db.commit()
    return ChargeOut.of(ch)


def _money(value: float | None) -> Decimal | None:
    return Decimal(str(round(value, 2))) if value is not None else None


@router.post("/charges/{charge_id}/charge", response_model=ChargeOut)
def charge_one(charge_id: int, db: Session = Depends(get_db)):
    ch = _load(db, charge_id)
    if not ch.amount:
        raise HTTPException(status.HTTP_409_CONFLICT, "צריך להזין סכום לפני החיוב")
    if not billing.claim_one(db, charge_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "אי אפשר לחייב את השורה הזו כרגע")
    billing.process_charge(charge_id)
    return ChargeOut.of(_load(db, charge_id))


@router.post("/charges/{charge_id}/invoice/refresh", response_model=ChargeOut)
def refresh_invoice(charge_id: int, db: Session = Depends(get_db)):
    ch = _load(db, charge_id)
    if ch.status not in DONE:
        raise HTTPException(status.HTTP_409_CONFLICT, "אין חשבונית לפני חיוב")
    billing.attach_invoice(db, ch)
    return ChargeOut.of(_load(db, charge_id))


MAX_UPLOAD = 15 * 1024 * 1024


@router.post("/charges/{charge_id}/invoice/upload", response_model=ChargeOut)
async def upload_invoice(charge_id: int, file: UploadFile, db: Session = Depends(get_db)):
    """The owner's own copy of the invoice (PDF or photo), when Grow's doesn't arrive."""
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
    await run_in_threadpool(billing.invoice_arrived, db, ch, png)
    db.commit()
    return ChargeOut.of(_load(db, charge_id))


@router.post("/charges/{charge_id}/whatsapp", response_model=ChargeOut)
def send_whatsapp(charge_id: int, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Send this invoice from the business's WhatsApp to the kindergarten (in the background;
    the page follows wa_state)."""
    ch = _load(db, charge_id)
    if not ch.invoice_image:
        raise HTTPException(status.HTTP_409_CONFLICT, "אין עדיין תמונת חשבונית לשליחה")
    if ch.status == ChargeStatus.SENT:
        raise HTTPException(status.HTTP_409_CONFLICT, "החשבונית כבר נשלחה")
    _require_whatsapp(db)
    if whatsapp.claim(db, Charge.id == charge_id):
        background.add_task(whatsapp.send_charge, charge_id)
    return ChargeOut.of(_load(db, charge_id))


@router.post("/months/{month}/whatsapp-all", response_model=StartedOut)
def send_whatsapp_all(month: Month, background: BackgroundTasks, db: Session = Depends(get_db)):
    _require_whatsapp(db)
    ids = whatsapp.claim(db, Charge.month == month)
    if ids:
        background.add_task(whatsapp.send_many, ids)
    return StartedOut(started=len(ids))


@router.post("/charges/{charge_id}/print", status_code=status.HTTP_204_NO_CONTENT)
def print_invoice(charge_id: int, db: Session = Depends(get_db)):
    """Email the invoice to the business's Brother printer, which prints it."""
    ch = _load(db, charge_id)
    img = _invoice(db, charge_id)
    try:
        printer.send_to_printer(
            img.image,
            filename=f"invoice-{ch.month}-{ch.id}.pdf",
            subject=f"חשבונית {ch.client.name} {ch.month}",
        )
    except relay.RelayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    # Counts as this charge's print: an automatic print that hasn't happened yet is not needed.
    ch.printed_at, ch.print_error = datetime.now(timezone.utc), None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/charges/{charge_id}/email", response_model=ChargeOut)
def email_invoice(charge_id: int, db: Session = Depends(get_db)):
    """Email the invoice to the kindergarten's address. An extra copy: the row's status (and its
    WhatsApp send) stay as they are."""
    ch = _load(db, charge_id)
    if ch.status not in DONE:
        raise HTTPException(status.HTTP_409_CONFLICT, "אפשר לשלוח חשבונית רק אחרי חיוב")
    to = ch.client.email
    if not to:
        raise HTTPException(status.HTTP_409_CONFLICT, "לגן הזה אין כתובת מייל. מוסיפים אותה בדף הגנים.")
    img = _invoice(db, charge_id)
    try:
        invoice_email.send(ch, img.image, to)
    except relay.RelayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    ch.emailed_at, ch.emailed_to = datetime.now(timezone.utc), to
    db.commit()
    return ChargeOut.of(_load(db, charge_id))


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
    ch = _load(db, charge_id)
    if ch.status not in DONE:
        raise HTTPException(status.HTTP_409_CONFLICT, "אפשר לסמן כנשלח רק אחרי חיוב")
    if body.sent:
        ch.status, ch.sent_at = ChargeStatus.SENT, datetime.now(timezone.utc)
    else:
        ch.status, ch.sent_at = ChargeStatus.CHARGED, None
    db.commit()
    return ChargeOut.of(ch)
