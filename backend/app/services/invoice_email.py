"""Emails a bill's invoices (as one A4 PDF) to the kindergarten's address, from the owner's Gmail
through the Gmail relay (services/relay.py)."""

import base64
from decimal import Decimal
from html import escape

from ..config import settings
from ..models import Charge
from . import relay
from .billing import month_label
from .printer import invoice_pdf

# Version 2 of tools/print-relay.gs is the first that emails anyone but the printer.
RELAY_VERSION = 2


def _money(amount: Decimal) -> str:
    text = f"{amount:,.2f}".removesuffix(".00")
    return f"{text} ₪"


def compose(rows: list[Charge]) -> tuple[str, str, str]:
    """Subject, plain text and HTML of the email with the invoices of these rows (parts of one bill)."""
    ch, many = rows[0], len(rows) > 1
    client = ch.client
    month = month_label(ch.month)
    business = settings.business_name
    greeting = f"שלום {client.contact_name}," if client.contact_name else "שלום,"
    line = f"מצורפות {len(rows)} החשבוניות" if many else "מצורפת החשבונית"
    line += f" של {client.name} לחודש {month}"
    amounts = [r.amount for r in rows if r.amount]
    if amounts:
        line += f", על סך {_money(sum(amounts))}"
    if many:
        line += f" ({' + '.join(_money(a) for a in amounts)})"
    line += "."
    subject = f"{'חשבוניות' if many else 'חשבונית'} לחודש {month} · {business}"
    text = f"{greeting}\n\n{line}\n\nתודה,\n{business}\n"
    paragraphs = "".join(
        f'<p style="margin:0 0 14px">{part}</p>'
        for part in (escape(greeting), escape(line), f"תודה,<br>{escape(business)}")
    )
    html = (
        '<div dir="rtl" style="font-family:Arial,Helvetica,sans-serif;font-size:15px;'
        f'line-height:1.6;color:#241a15;text-align:right">{paragraphs}</div>'
    )
    return subject, text, html


def send(rows: list[Charge], pngs: list[bytes], to: str) -> None:
    """Raises relay.RelayError."""
    subject, text, html = compose(rows)
    relay.post(
        {
            "action": "email",
            "to": to,
            "sender": settings.business_name,
            "subject": subject,
            "text": text,
            "html": html,
            "filename": f"paprika-invoice-{rows[0].month}.pdf",
            # Not "pdf": a relay script older than version 2 would print a request that has one.
            "attachment": base64.b64encode(invoice_pdf(pngs)).decode("ascii"),
        },
        failed="שליחת המייל נכשלה",
        needs_version=RELAY_VERSION,
    )
