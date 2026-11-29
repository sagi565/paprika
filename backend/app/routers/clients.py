import csv
import io
import logging
import re
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..auth import require_auth
from ..db import get_db
from ..models import Charge, Client
from ..schemas import CardSaveIn, CardSaveOut, ClientIn, ClientOut, ImportResult
from ..services.grow import ChargeFailed, CustomerInfo, get_gateway

log = logging.getLogger(__name__)
router = APIRouter(prefix="/clients", tags=["clients"], dependencies=[Depends(require_auth)])

MAX_IMPORT_BYTES = 1_000_000

# Accepted CSV headers (Hebrew or English) for each client field.
HEADER_ALIASES = {
    "name": ("name", "שם הגן", "שם", "גן"),
    "contact_name": ("contact_name", "שם הגננת", "גננת", "איש קשר"),
    "phone": ("phone", "טלפון", "נייד"),
    "email": ("email", "מייל", "אימייל"),
    "invoice_name": ("invoice_name", "שם לחשבונית"),
    "tax_id": ("tax_id", "ח.פ", 'ח"פ', "מספר עוסק"),
    "address": ("address", "כתובת"),
    "notes": ("notes", "הערות"),
    "auto_print": ("auto_print", "הדפסה אוטומטית"),
    "auto_whatsapp": ("auto_whatsapp", "שליחה אוטומטית בוואטסאפ"),
}


def _get_client(db: Session, client_id: int) -> Client:
    client = db.get(Client, client_id)
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "הגן לא נמצא")
    return client


def _name_taken(db: Session, name: str, exclude_id: int | None = None) -> bool:
    stmt = select(Client.id).where(func.lower(Client.name) == name.lower())
    if exclude_id is not None:
        stmt = stmt.where(Client.id != exclude_id)
    return db.scalar(stmt) is not None


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    field = str(err["loc"][0]) if err.get("loc") else ""
    label = HEADER_ALIASES.get(field, (field, field))[1]
    return f"{label}: {err['msg'].removeprefix('Value error, ')}"


_QUOTES = re.compile(r"[\"'`׳״]")
_PHONE_QUERY = re.compile(r"[\d\s()+\-]+")


def _normalize(text: str) -> str:
    return _QUOTES.sub("", text).casefold()


def _matches(client: Client, q: str) -> bool:
    """Every word of the query must appear in the kindergarten's or the teacher's name, and a
    number only as a whole number: "גן 8" finds גן 8, not גן 18 or גן 81. A query that is
    only a phone number (4+ digits, or starting with 0) also matches the phone.
    The frontend's matchesClient (src/search.ts) applies the same rules."""
    if _PHONE_QUERY.fullmatch(q):
        digits = re.sub(r"\D", "", q)
        if digits.startswith("972"):
            digits = "0" + digits[3:]
        if (len(digits) >= 4 or digits.startswith("0")) and digits in client.phone:
            return True
    text = _normalize(f"{client.name} {client.contact_name or ''}")
    return all(
        re.search(rf"(?<!\d){word}(?!\d)", text) if word.isdecimal() else word in text
        for word in _normalize(q).split()
    )


@router.get("", response_model=list[ClientOut])
def list_clients(q: str = "", include_inactive: bool = False, db: Session = Depends(get_db)):
    stmt = select(Client).order_by(Client.name)
    if not include_inactive:
        stmt = stmt.where(Client.active.is_(True))
    clients = db.scalars(stmt).all()
    q = q.strip()
    return [c for c in clients if _matches(c, q)] if q else clients


@router.post("", response_model=ClientOut, status_code=status.HTTP_201_CREATED)
def create_client(body: ClientIn, db: Session = Depends(get_db)):
    if _name_taken(db, body.name):
        raise HTTPException(status.HTTP_409_CONFLICT, "כבר קיים גן בשם הזה")
    client = Client(**body.model_dump())
    db.add(client)
    db.commit()
    return client


@router.get("/{client_id}", response_model=ClientOut)
def get_client(client_id: int, db: Session = Depends(get_db)):
    return _get_client(db, client_id)


@router.put("/{client_id}", response_model=ClientOut)
def update_client(client_id: int, body: ClientIn, db: Session = Depends(get_db)):
    client = _get_client(db, client_id)
    if _name_taken(db, body.name, exclude_id=client_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "כבר קיים גן בשם הזה")
    for key, value in body.model_dump().items():
        setattr(client, key, value)
    db.commit()
    return client


@router.delete("/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_client(client_id: int, with_history: bool = False, db: Session = Depends(get_db)):
    """Delete a kindergarten. One with charges is normally only deactivated; `with_history`
    (for test kindergartens) also deletes its charges and invoice images, and only once the
    kindergarten is inactive, so real billing history can't go by accident."""
    client = _get_client(db, client_id)
    has_charges = db.scalar(select(Charge.id).where(Charge.client_id == client_id).limit(1)) is not None
    if has_charges and not with_history:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "לגן יש היסטוריית חיובים, ולכן אי אפשר למחוק אותו. אפשר לסמן אותו כלא פעיל."
        )
    if has_charges and client.active:
        raise HTTPException(status.HTTP_409_CONFLICT, "קודם מסמנים את הגן כלא פעיל, ורק אז מוחקים אותו עם החיובים.")
    if has_charges:
        # invoice_images go with their charge (ON DELETE CASCADE); Grow invoice notices keep a NULL link.
        db.execute(delete(Charge).where(Charge.client_id == client_id))
        log.warning("Deleted client %s together with its charges", client_id)
    db.delete(client)
    db.commit()


@router.post("/import", response_model=ImportResult)
def import_clients(file: UploadFile, db: Session = Depends(get_db)):
    raw = file.file.read(MAX_IMPORT_BYTES + 1)
    if len(raw) > MAX_IMPORT_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "הקובץ גדול מדי")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1255", errors="replace")  # Hebrew Excel exports

    reader = csv.DictReader(io.StringIO(text))
    mapping: dict[str, str] = {}
    for column in reader.fieldnames or []:
        key = next((k for k, aliases in HEADER_ALIASES.items() if column.strip().lower() in aliases), None)
        if key:
            mapping[column] = key
    if not {"name", "phone"} <= set(mapping.values()):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "בקובץ חייבות להיות עמודות 'שם הגן' ו'טלפון'")

    existing = {n.lower() for n in db.scalars(select(Client.name))}
    created, skipped, errors = 0, 0, []
    for line_no, row in enumerate(reader, start=2):
        data = {key: row.get(column) for column, key in mapping.items()}
        if not any((v or "").strip() for v in data.values()):
            continue
        try:
            parsed = ClientIn(**data)
        except ValidationError as exc:
            errors.append(f"שורה {line_no}: {_first_error(exc)}")
            continue
        if parsed.name.lower() in existing:
            skipped += 1
            continue
        db.add(Client(**parsed.model_dump()))
        existing.add(parsed.name.lower())
        created += 1
    db.commit()
    return ImportResult(created=created, skipped=skipped, errors=errors)


@router.post("/{client_id}/card", response_model=CardSaveOut)
def start_card_save(client_id: int, body: CardSaveIn | None = None, db: Session = Depends(get_db)):
    """Start saving the client's card in Grow. Mock mode saves a fake token immediately;
    live mode returns a Grow page URL to fill in. The token then arrives through Grow's
    notification (routers/grow_webhook.py). Grow requires the customer's consent first."""
    if not (body and body.terms):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "צריך לסמן שהגן קרא ואישר את התקנון")
    if not body.consent:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "צריך לסמן שהגן אישר לשמור את הכרטיס לחיובים עתידיים")
    client = _get_client(db, client_id)
    client.card_consent_at = datetime.now(timezone.utc)
    db.commit()
    try:
        result = get_gateway().start_card_save(client.id, CustomerInfo.of(client))
    except ChargeFailed as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except httpx.HTTPError:
        log.exception("Grow card-save request failed (client %s)", client_id)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "לא הצלחנו להתחבר ל-Grow. נסו שוב.") from None
    if result.token:
        client.grow_card_token = result.token
        db.commit()
    return CardSaveOut(has_card_token=client.has_card_token, url=result.url)


@router.delete("/{client_id}/card", response_model=CardSaveOut)
def remove_card(client_id: int, db: Session = Depends(get_db)):
    client = _get_client(db, client_id)
    client.grow_card_token = None
    db.commit()
    return CardSaveOut(has_card_token=False)
