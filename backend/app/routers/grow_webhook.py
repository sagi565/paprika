"""Grow's server-to-server notifications. Not behind login: Grow calls them.

Each URL carries ?key=<GROW_WEBHOOK_KEY>; we only ever give these URLs to Grow.
Grow posts form fields like data[cardToken] / data[customFields][cField1] (the docs
show them as JSON, so JSON bodies are accepted too).
"""

import hmac
import json
import logging
import re
from collections.abc import Iterator

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..config import settings
from ..db import SessionLocal, get_db
from ..models import Client, GrowInvoiceNotice
from ..services import billing
from ..services.grow import ChargeFailed, dump_raw, get_gateway, verify_card_signature

log = logging.getLogger(__name__)
router = APIRouter(prefix="/grow", tags=["grow"])

OK = {"ok": True}
SECRET_FIELDS = {"cardToken", "transactionToken", "processToken"}


def _check_key(key: str) -> None:
    if not settings.grow_webhook_key or not hmac.compare_digest(key, settings.grow_webhook_key):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "forbidden")


def _nest(items: list[tuple[str, str]]) -> dict:
    """data[customFields][cField1]=x  ->  {"data": {"customFields": {"cField1": "x"}}}"""
    result: dict = {}
    for key, value in items:
        parts = re.findall(r"[^\[\]]+", key)
        node = result
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = node[part] = {}
            node = child
        if parts:
            node[parts[-1]] = value
    return result


async def _read_payload(request: Request) -> dict | list:
    if "json" in request.headers.get("content-type", ""):
        return await request.json()
    form = await request.form()
    payload = _nest([(k, v) for k, v in form.multi_items() if isinstance(v, str)])
    if isinstance(payload.get("data"), str):  # data sent as a JSON string
        try:
            payload["data"] = json.loads(payload["data"])
        except ValueError:
            pass
    return payload


def _find(node, key: str):
    """First value for `key`, searching this level before nested ones."""
    if isinstance(node, dict):
        if key in node:
            return node[key]
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = _find(child, key)
        if found is not None:
            return found
    return None


def _redact(node):
    if isinstance(node, dict):
        return {k: ("***" if k in SECRET_FIELDS else _redact(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [_redact(v) for v in node]
    return node


NO_TOKEN_ERROR = (
    "דף הכרטיס הושלם ב-Grow, אבל Grow לא שלחו טוקן לשמירה (עסקה {transaction_id}). "
    "צריך לבדוק מול Grow שבחשבון ובדף הזה מופעלת שמירת טוקן."
)


@router.post("/notify")
async def grow_notify(
    request: Request, background: BackgroundTasks, key: str = "", db: Session = Depends(get_db)
):
    """After the card-save page is filled in: store the card token on the client.

    No approveTransaction: Grow says not to approve a token-only save (chargeType=3).
    Grow's production notification has come without cardToken (the sandbox included it), so
    then the token is looked up with getPaymentProcessInfo, and if Grow has none, the reason
    is kept on the client (card_error) so the app stops waiting and says what happened."""
    _check_key(key)
    payload = await _read_payload(request)
    log.info("Grow notify: %s", _redact(payload))

    client_id = str(_find(payload, "cField1") or "")
    signature = str(_find(payload, "cField2") or "")
    if not (client_id.isdigit() and verify_card_signature(int(client_id), signature)):
        log.warning("Grow notify ignored: bad client signature")
        return OK
    client = db.get(Client, int(client_id))
    if client is None:
        log.warning("Grow notify ignored: client %s does not exist", client_id)
        return OK
    if str(_find(payload, "status")) != "1":
        return OK

    transaction_id = str(_find(payload, "transactionId") or "") or None
    token = _find(payload, "cardToken")
    if token:
        _save_token(client, str(token), transaction_id)
        db.commit()
        return OK

    process_id = str(_find(payload, "processId") or "")
    process_token = str(_find(payload, "processToken") or "")
    if process_id and process_token:
        # Answer Grow now; the lookup takes a Grow round trip.
        background.add_task(_fetch_token, client.id, process_id, process_token, transaction_id)
    else:
        log.warning("Grow notify for client %s: no cardToken and no process to look it up", client_id)
        client.card_error = NO_TOKEN_ERROR.format(transaction_id=transaction_id or "?")
        db.commit()
    return OK


def _save_token(client: Client, token: str, transaction_id: str | None) -> None:
    client.grow_card_token = token
    client.grow_card_transaction_id = transaction_id
    client.card_error = None
    log.info("Saved Grow card token for client %s", client.id)


def _fetch_token(client_id: int, process_id: str, process_token: str, transaction_id: str | None) -> None:
    """The notification had no cardToken: ask Grow for the process's transactions."""
    try:
        token = get_gateway().find_card_token(process_id, process_token)
        error = None if token else NO_TOKEN_ERROR.format(transaction_id=transaction_id or "?")
    except ChargeFailed as exc:
        token, error = None, f"Grow לא מסרו את הטוקן של דף הכרטיס: {exc}"
    except Exception:
        log.exception("getPaymentProcessInfo failed for client %s", client_id)
        token, error = None, "לא הצלחנו לברר מול Grow אם נשמר טוקן. אפשר לנסות שוב."
    with SessionLocal() as db:
        client = db.get(Client, client_id)
        if client is None:
            return
        if token:
            _save_token(client, token, transaction_id)
            log.info("Card token for client %s came from getPaymentProcessInfo", client_id)
        else:
            log.warning("No card token for client %s (process %s): %s", client_id, process_id, error)
            client.card_error = error
        db.commit()


def _invoice_items(node) -> Iterator[dict]:
    if isinstance(node, dict):
        if "invoiceUrl" in node:
            yield node
            return
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from _invoice_items(child)


@router.post("/invoice-notify")
async def grow_invoice_notify(
    request: Request, background: BackgroundTasks, key: str = "", db: Session = Depends(get_db)
):
    """Grow issued an invoice: remember its link and turn it into the invoice image.

    Serves both the API's invoiceNotifyUrl ({transactionId, invoiceUrl, ...}) and the
    dashboard's "invoice created" webhook ({transactionCode, invoiceNumber, invoiceUrl}).
    """
    _check_key(key)
    payload = await _read_payload(request)
    log.info("Grow invoice notify: %s", _redact(payload))

    for item in _invoice_items(payload):
        url = str(item.get("invoiceUrl") or "")
        refs = billing.notice_refs(item)
        if not url.startswith("https://") or not refs:
            continue
        # Kept even without a matching charge: Grow may notify before our charge request returns,
        # and the charge picks it up when it is saved (billing._apply_notice).
        notice = GrowInvoiceNotice(
            refs=" ".join(sorted(refs))[:300],
            invoice_number=str(item.get("invoiceNumber") or "")[:100] or None,
            invoice_url=url,
        )
        db.add(notice)
        ch = billing.match_charge(db, refs)
        if ch is None:
            # The usual case for a token charge: Grow's webhook names it only by an encoded
            # transactionCode. Read the invoice and match it by what is printed on it.
            log.info("No charge has this invoice's identifiers (%s); matching by its contents", notice.refs)
            db.commit()
            background.add_task(billing.match_notice_by_contents, notice.id)
            continue
        notice.charge_id = ch.id
        raw = json.loads(ch.grow_payload or "{}")
        raw.update(invoice_url=url, invoice_number=notice.invoice_number)
        ch.grow_payload = dump_raw(raw)
        db.commit()
        background.add_task(billing.attach_invoice_by_id, ch.id)
    return OK
