"""The Gmail relay: a small Google Apps Script in the owner's Gmail (tools/print-relay.gs) that
sends mail for the site, since Render's free plan blocks outgoing mail (SMTP). It prints invoices
(by emailing the Brother printer) and emails invoices to kindergartens. Called over HTTPS with a
shared secret (PRINT_RELAY_SECRET) that is also pasted into the script."""

import logging

import httpx

from ..config import settings

log = logging.getLogger(__name__)

NOT_CONFIGURED = "השליחה דרך Gmail עוד לא מוגדרת: חסרים PRINT_RELAY_URL ו-PRINT_RELAY_SECRET בשרת"
OLD_SCRIPT = (
    "הסקריפט ב-Gmail ישן ולא יודע לשלוח מיילים לגנים. מדביקים בו את הגרסה החדשה של "
    "tools/print-relay.gs ומפרסמים גרסה חדשה (DEPLOY.md, סעיף 7)."
)


class RelayError(RuntimeError):
    """A message for the owner, in Hebrew."""


def post(payload: dict, *, failed: str, needs_version: int = 1) -> None:
    """Send one request to the relay. `failed` starts the message shown when the script refuses.
    The script answers with its `version` (missing before version 2)."""
    if not (settings.print_relay_url and settings.print_relay_secret):
        raise RelayError(NOT_CONFIGURED)
    try:
        # Apps Script answers a POST with a redirect to the result, which is fetched with GET.
        res = httpx.post(
            settings.print_relay_url,
            json={"secret": settings.print_relay_secret, **payload},
            follow_redirects=True,
            timeout=60,
        )
        res.raise_for_status()
        answer = res.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Gmail relay failed: %s", exc)
        raise RelayError("לא הצלחנו להגיע לשירות השליחה של Gmail. נסו שוב.") from None
    if answer.get("version", 1) < needs_version:
        log.warning("Gmail relay is version %s, needs %s", answer.get("version", 1), needs_version)
        raise RelayError(OLD_SCRIPT)
    if not answer.get("ok"):
        log.warning("Gmail relay refused: %s", answer.get("error"))
        raise RelayError(f"{failed}: {answer.get('error') or 'שגיאה לא ידועה'}")
