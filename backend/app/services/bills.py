"""A bill: one thing a kindergarten pays for in a month, as one or more charges.

The kindergartens' cards refuse more than a set amount in one charge (settings.charge_limit), so a
bill above it is charged in parts: each part is its own Charge row, with its own Grow transaction
and invoice. A month usually has one bill per kindergarten (bill_no 1); the owner can add another
(bill_no 2, 3...). The site shows a bill as one line, and its invoices are sent and printed together.
"""

from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session, aliased, joinedload

from ..models import Charge, ChargeStatus

DONE = (ChargeStatus.CHARGED, ChargeStatus.SENT)
ORDER = (Charge.client_id, Charge.month, Charge.bill_no, Charge.part_no)


def key(ch: Charge) -> tuple[int, str, int]:
    return ch.client_id, ch.month, ch.bill_no


def group(rows: Iterable[Charge]) -> list[list[Charge]]:
    """The rows as bills, in the order they first appear, each with its parts in order."""
    found: dict[tuple, list[Charge]] = {}
    for ch in rows:
        found.setdefault(key(ch), []).append(ch)
    return [sorted(parts, key=lambda ch: ch.part_no) for parts in found.values()]


def same_bill(ch: Charge) -> tuple:
    """SQL conditions for the rows of this row's bill."""
    return Charge.client_id == ch.client_id, Charge.month == ch.month, Charge.bill_no == ch.bill_no


def rows_of(db: Session, ch: Charge, lock: bool = False) -> list[Charge]:
    """Every part of the row's bill, freshly read, in order. `lock` holds them until the commit."""
    stmt = (
        select(Charge)
        .options(joinedload(Charge.client))
        .where(*same_bill(ch))
        .order_by(Charge.part_no)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(of=Charge)
    return list(db.scalars(stmt))


def status_of(rows: list[Charge]) -> str:
    """One status for the whole bill. A bill that was charged only in part is still "failed"."""
    statuses = {ch.status for ch in rows}
    for status in (ChargeStatus.PROCESSING, ChargeStatus.FAILED, ChargeStatus.PENDING, ChargeStatus.CHARGED):
        if status in statuses:
            return status
    return ChargeStatus.SENT


def is_complete(rows: list[Charge]) -> bool:
    """Every part was charged and has its invoice."""
    return bool(rows) and all(ch.status in DONE and ch.invoice_image for ch in rows)


def in_complete_bill():
    """is_complete as an SQL condition on Charge."""
    other = aliased(Charge)
    return ~exists().where(
        other.client_id == Charge.client_id,
        other.month == Charge.month,
        other.bill_no == Charge.bill_no,
        or_(other.status.not_in(DONE), other.invoice_image.is_(None)),
    )


def split_amounts(
    produce: Decimal | None, goods: Decimal | None, limit: Decimal
) -> list[tuple[Decimal | None, Decimal | None]]:
    """(fruit and vegetables, general products) of each charge, none above the limit: full charges
    first and the rest in the last one, fruit and vegetables before general products.
    The billing page shows the same split while typing (frontend/src/format.ts, splitAmount)."""
    left = [produce or Decimal(0), goods or Decimal(0)]
    parts = []
    while sum(left) > 0:
        room, taken = limit, []
        for i, amount in enumerate(left):
            take = min(amount, room)
            left[i] -= take
            room -= take
            taken.append(take or None)
        parts.append((taken[0], taken[1]))
    return parts
