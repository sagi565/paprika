from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, LargeBinary, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class ChargeStatus:
    PENDING = "pending"
    PROCESSING = "processing"
    CHARGED = "charged"
    FAILED = "failed"
    SENT = "sent"

    CHARGEABLE = (PENDING, FAILED)
    EDITABLE = (PENDING, FAILED)


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    contact_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(200))
    invoice_name: Mapped[str | None] = mapped_column(String(200))
    tax_id: Mapped[str | None] = mapped_column(String(20))
    address: Mapped[str | None] = mapped_column(String(300))
    notes: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(default=True)
    # Print every invoice of this kindergarten on the business's printer as soon as it arrives
    # (services/billing.invoice_arrived).
    auto_print: Mapped[bool] = mapped_column(default=False, server_default="false")
    # Send every invoice of this kindergarten on WhatsApp to its phone as soon as it arrives
    # (services/whatsapp.auto_send). On by default.
    auto_whatsapp: Mapped[bool] = mapped_column(default=True, server_default="true")
    # Grow card token. Never sent to the browser.
    grow_card_token: Mapped[str | None] = mapped_column(String(200))
    # When Grow's card page was last opened for this kindergarten (from the app).
    card_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Grow transaction of the card-save page (the one that is approved; asked for by Grow's review).
    grow_card_transaction_id: Mapped[str | None] = mapped_column(String(100))
    # Why the last card page ended without a saved token (Grow's notification came without one),
    # shown instead of waiting forever. Cleared when a token is saved or the page is opened again.
    card_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    charges: Mapped[list["Charge"]] = relationship(back_populates="client")

    @property
    def has_card_token(self) -> bool:
        return bool(self.grow_card_token)


class Charge(Base):
    """One charge in Grow, with its own invoice: a client's bill for a month, or one part of it
    (see services/bills.py)."""

    __tablename__ = "charges"
    __table_args__ = (
        UniqueConstraint("client_id", "month", "bill_no", "part_no", name="charges_bill_part_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), index=True)
    month: Mapped[str] = mapped_column(String(7), index=True)  # YYYY-MM
    # 1 is the month's regular bill; 2 and up are more bills the owner added in the same month.
    bill_no: Mapped[int] = mapped_column(default=1, server_default="1")
    # A bill above the card's limit per charge is charged in parts: 1, 2...
    part_no: Mapped[int] = mapped_column(default=1, server_default="1")
    # The two parts the owner types: fresh fruit and vegetables (no VAT), and general products
    # (the price already includes VAT). Each is its own line on Grow's invoice.
    produce_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    goods_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # What is charged: produce_amount + goods_amount, kept in step by the API.
    amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # The VAT rate (percent) when the row was charged, to show the VAT part of an old charge as it
    # was. Grow works out the invoice's VAT by itself; this is only for showing it in the app.
    vat_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    status: Mapped[str] = mapped_column(String(20), default=ChargeStatus.PENDING, index=True)
    error: Mapped[str | None] = mapped_column(Text)
    grow_transaction_id: Mapped[str | None] = mapped_column(String(100))
    grow_payload: Mapped[str | None] = mapped_column(Text)  # raw JSON from Grow
    # transactionUniqueIdentifier of the current attempt. Kept when the outcome is unknown, so a
    # retry sends the same value and Grow refuses to charge twice; cleared after a clear decline.
    grow_unique_id: Mapped[int | None] = mapped_column(BigInteger)
    invoice_image: Mapped[str | None] = mapped_column(String(200))  # key of the InvoiceImage row
    invoice_error: Mapped[str | None] = mapped_column(Text)
    # Last time we asked Grow for the invoice (the background retry spaces its attempts by it).
    invoice_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Direct WhatsApp send: None, "queued", "sending" or "failed" (success moves the row to SENT).
    wa_state: Mapped[str | None] = mapped_column(String(20))
    wa_error: Mapped[str | None] = mapped_column(Text)
    wa_message_id: Mapped[str | None] = mapped_column(String(100))
    # When the last WhatsApp send failed. Each failure pops up once on every open device (keyed by it).
    wa_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the automatic send (clients.auto_whatsapp) was queued: once per charge.
    wa_auto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the last attempt failed. Each failure pops up once on every open device (keyed by it).
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last time the invoice was emailed to the kindergarten, and to which address. Separate from
    # the WhatsApp send: email is an extra copy, so it doesn't change the row's status.
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    emailed_to: Mapped[str | None] = mapped_column(String(200))
    # Automatic print (clients.auto_print): when the invoice was sent to the printer, or why it
    # wasn't. Done once per charge, whichever way the invoice arrived.
    printed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    print_error: Mapped[str | None] = mapped_column(Text)
    charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    client: Mapped[Client] = relationship(back_populates="charges")


class InvoiceImage(Base):
    """Invoice PNG + thumbnail. Kept in the database because hosted disks (Render) are wiped on deploy."""

    __tablename__ = "invoice_images"

    charge_id: Mapped[int] = mapped_column(ForeignKey("charges.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(32))
    image: Mapped[bytes] = mapped_column(LargeBinary)
    thumb: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GrowInvoiceNotice(Base):
    """An invoice Grow told us about. Kept even when no charge matches yet: Grow can send it
    before our own request for the charge has returned, and it is matched when the charge is saved."""

    __tablename__ = "grow_invoice_notices"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Every identifier the notice carries (transactionId, transactionCode, asmachta), space-separated.
    refs: Mapped[str] = mapped_column(String(300))
    invoice_number: Mapped[str | None] = mapped_column(String(100))
    invoice_url: Mapped[str] = mapped_column(Text)
    charge_id: Mapped[int | None] = mapped_column(ForeignKey("charges.id", ondelete="SET NULL"), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The invoice's text, read once from its PDF, to match it by what is printed on it (amount,
    # month, phone or name) when no identifier matches. "" when the document has no text.
    document_text: Mapped[str | None] = mapped_column(Text)


class VatRate(Base):
    """Israel's VAT rate as the app last found it (services/vat.py). One row, id 1."""

    __tablename__ = "vat_rate"

    id: Mapped[int] = mapped_column(primary_key=True)
    percent: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    # When the rate last changed (None: still the starting value from the settings).
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last check that read a rate, and last check at all (successful or not).
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why the last check failed (cleared by a successful one).
    check_error: Mapped[str | None] = mapped_column(Text)
    # A different rate seen by a check, and since when. It replaces `percent` only when a check
    # a day later still sees it, so a short-lived edit of the source changes nothing.
    pending_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WhatsAppSession(Base):
    """The business's WhatsApp link (wacli's session.db). One row, id 1."""

    __tablename__ = "whatsapp_session"

    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str | None] = mapped_column(String(30))  # the linked number, e.g. 972501234567
    data: Mapped[bytes] = mapped_column(LargeBinary)  # tar.gz of the wacli session files
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Passkey(Base):
    """A device that logs in with its own fingerprint or face check instead of the password (WebAuthn).

    Only the public key is kept here; the private key never leaves the phone (or its Google/iCloud account).
    """

    __tablename__ = "passkeys"

    id: Mapped[int] = mapped_column(primary_key=True)
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(BigInteger, default=0)
    name: Mapped[str] = mapped_column(String(100))  # e.g. "אייפון", from the browser at registration
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
