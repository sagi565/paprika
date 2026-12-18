"""Israel's VAT rate, checked once a day.

The prices the owner types already include VAT, and Grow works out the VAT on its invoice by
itself, so the rate here is used only to show how much of a sum is VAT.

There is no official source a server can read: gov.il refuses automated requests (403) and
Wikidata still lists 17%. The check reads the opening of Hebrew Wikipedia's VAT article, which
states the current rate ("בישראל עומד שיעור המע"מ על 18 אחוזים"). A different rate replaces the
current one only when a check at least CONFIRM_AFTER later still finds it, so a short-lived
edit there changes nothing; a failed check keeps the last rate.
"""

import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..db import SessionLocal
from ..models import VatRate

log = logging.getLogger(__name__)

SOURCE_URL = "https://he.wikipedia.org/w/api.php"
SOURCE_PAGE = "מס ערך מוסף"
# The checker touches the database only when a check is due, so Neon (free plan: billed for every
# hour it is awake, asleep after 5 idle minutes) can sleep in between.
CHECK_EVERY = timedelta(hours=24)
RETRY_AFTER_ERROR = timedelta(hours=6)
CONFIRM_AFTER = timedelta(hours=20)
# A rate not confirmed for this long is shown with a warning.
STALE_AFTER = timedelta(days=7)
PLAUSIBLE = (Decimal("10"), Decimal("25"))

_LINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]")  # [[target|text]] -> text
_VAT = r"המע[\"״׳']?[מם]"
_NUMBER = r"(\d{1,2}(?:\.\d{1,2})?)\s*(?:%|אחוז)"
# Present tense only: the article also tells past rates ("עמד שיעור המע"מ על 17%").
_RATE = (
    re.compile(rf"עומד\s+שיעור\s+{_VAT}\s+(?:בישראל\s+)?על\s+{_NUMBER}"),
    re.compile(rf"שיעור\s+{_VAT}\s+(?:בישראל\s+)?עומד\s+על\s+{_NUMBER}"),
)


class VatSourceError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_percent(wikitext: str) -> Decimal:
    """The current rate stated in the article's text."""
    text = _LINK.sub(r"\1", wikitext)
    for pattern in _RATE:
        match = pattern.search(text)
        if match:
            percent = Decimal(match.group(1))
            if not PLAUSIBLE[0] <= percent <= PLAUSIBLE[1]:
                raise VatSourceError(f"implausible VAT rate in the source: {percent}%")
            return percent
    raise VatSourceError("the source no longer states the VAT rate in a known form")


def user_agent() -> str:
    """Wikimedia blocks clients whose User-Agent has no contact (a URL or an email), more so from
    cloud servers: the site's own address is the contact (https://w.wiki/4wJS)."""
    contact = settings.public_url.strip().rstrip("/")
    return f"paprika-billing/1.0 ({contact}; daily VAT rate check)" if contact else "paprika-billing/1.0 (daily VAT rate check)"


def fetch_percent() -> Decimal:
    res = httpx.get(
        SOURCE_URL,
        params={
            "action": "parse",
            "page": SOURCE_PAGE,
            "prop": "wikitext",
            "section": 0,  # the opening, which states the current rate
            "redirects": 1,
            "format": "json",
            "formatversion": 2,
        },
        headers={"User-Agent": user_agent()},
        timeout=20,
    )
    res.raise_for_status()
    wikitext = (res.json().get("parse") or {}).get("wikitext")
    if not isinstance(wikitext, str):
        raise VatSourceError("the source page was not found")
    return parse_percent(wikitext)


def state(db: Session) -> VatRate:
    row = db.get(VatRate, 1)
    if row is None:
        db.add(VatRate(id=1, percent=settings.vat_percent))
        try:
            db.commit()
        except IntegrityError:  # created at the same moment by another request
            db.rollback()
        row = db.get(VatRate, 1)
    return row


def current_percent(db: Session) -> Decimal:
    return state(db).percent


def is_stale(row: VatRate) -> bool:
    """The last good check is old (or there was none) and checks are failing."""
    if not row.check_error:
        return False
    last_good = row.checked_at or row.changed_at
    return last_good is None or _now() - last_good > STALE_AFTER


def vat_part(gross: Decimal, percent: Decimal) -> Decimal:
    """The VAT inside a price that includes it."""
    return (gross * percent / (100 + percent)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def check(db: Session, fetch=fetch_percent) -> VatRate:
    row = state(db)
    now = _now()
    row.attempted_at = now
    try:
        found = fetch()
    except Exception as exc:
        log.warning("VAT rate check failed: %s", exc)
        row.check_error = str(exc)[:500] or exc.__class__.__name__
        db.commit()
        return row
    row.checked_at, row.check_error = now, None
    if found == row.percent:
        row.pending_percent = row.pending_since = None
    elif found == row.pending_percent and now - row.pending_since >= CONFIRM_AFTER:
        log.info("VAT rate changed from %s%% to %s%%", row.percent, found)
        row.percent, row.changed_at = found, now
        row.pending_percent = row.pending_since = None
    elif found != row.pending_percent:
        log.info("VAT source shows %s%% (app has %s%%); switching if it still does tomorrow", found, row.percent)
        row.pending_percent, row.pending_since = found, now
    db.commit()
    return row


def next_due(row: VatRate) -> datetime:
    if row.attempted_at is None:
        return _now()
    return row.attempted_at + (RETRY_AFTER_ERROR if row.check_error else CHECK_EVERY)


def check_if_due() -> datetime:
    """Check the rate if a check is due. Returns when the next one is due."""
    with SessionLocal() as db:
        row = state(db)
        if next_due(row) <= _now():
            row = check(db)
        return next_due(row)


def start_checker() -> threading.Event:
    """Background thread: a check on startup if one is due, then it sleeps until the next is due
    (a day, or RETRY_AFTER_ERROR after a failure), reading the database only then.
    Set the returned event to stop it."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                due = check_if_due()
            except Exception:  # e.g. the database is unreachable
                log.exception("VAT rate check round failed")
                due = _now() + RETRY_AFTER_ERROR
            stop.wait(max((due - _now()).total_seconds(), 60.0))

    threading.Thread(target=loop, name="vat-checker", daemon=True).start()
    return stop
