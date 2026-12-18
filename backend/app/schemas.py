import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import Charge

MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


def normalize_phone(value: str) -> str:
    """Store Israeli numbers in local form: 0501234567."""
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("972"):
        digits = "0" + digits[3:]
    if not re.fullmatch(r"0\d{8,9}", digits):
        raise ValueError("מספר טלפון לא תקין")
    return digits


# One address, no spaces or lists: invoices are emailed to it (services/invoice_email.py).
EMAIL_PATTERN = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


class ClientIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    contact_name: str | None = Field(default=None, max_length=200)
    phone: str
    email: str | None = Field(default=None, max_length=200)
    invoice_name: str | None = Field(default=None, max_length=200)
    tax_id: str | None = Field(default=None, max_length=20)
    address: str | None = Field(default=None, max_length=300)
    notes: str | None = None
    active: bool = True
    # Every invoice of this kindergarten is printed automatically when it arrives.
    auto_print: bool = False
    # ...and sent on WhatsApp to the kindergarten's phone automatically.
    auto_whatsapp: bool = True

    @field_validator("name", "contact_name", "email", "invoice_name", "tax_id", "address", "notes", mode="before")
    @classmethod
    def strip_blank(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: str) -> str:
        return normalize_phone(v)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str | None) -> str | None:
        if v is not None and not EMAIL_PATTERN.fullmatch(v):
            raise ValueError("כתובת מייל לא תקינה")
        return v


class ClientOut(ClientIn):
    model_config = ConfigDict(from_attributes=True)

    # An address saved before it was checked is still shown, so it can be fixed.
    @field_validator("email")
    @classmethod
    def check_email(cls, v: str | None) -> str | None:
        return v

    id: int
    has_card_token: bool
    grow_card_transaction_id: str | None = None
    card_error: str | None = None  # the last card page ended without a token: why
    created_at: datetime


class ClientBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    contact_name: str | None
    phone: str
    email: str | None
    active: bool
    auto_print: bool
    auto_whatsapp: bool
    has_card_token: bool


def _float(value) -> float | None:
    return float(value) if value is not None else None


class ChargeOut(BaseModel):
    id: int
    month: str
    amount: float | None  # what is charged: produce_amount + goods_amount
    produce_amount: float | None  # fruit and vegetables, no VAT
    goods_amount: float | None  # general products, VAT included
    vat_percent: float | None  # the VAT rate when it was charged (None before)
    status: str
    error: str | None
    invoice_error: str | None
    has_invoice: bool
    invoice_key: str | None  # changes when the invoice image is replaced (cache busting)
    wa_state: str | None  # direct WhatsApp send: queued / sending / failed
    wa_error: str | None
    wa_failed_at: datetime | None  # each WhatsApp failure pops up once per device, keyed by it
    grow_transaction_id: str | None
    failed_at: datetime | None
    emailed_at: datetime | None
    emailed_to: str | None
    printed_at: datetime | None  # automatic print (the kindergarten's auto_print)
    print_error: str | None
    charged_at: datetime | None
    sent_at: datetime | None
    updated_at: datetime
    client: ClientBrief

    @classmethod
    def of(cls, ch: Charge) -> "ChargeOut":
        return cls(
            id=ch.id,
            month=ch.month,
            amount=_float(ch.amount),
            produce_amount=_float(ch.produce_amount),
            goods_amount=_float(ch.goods_amount),
            vat_percent=_float(ch.vat_percent),
            status=ch.status,
            error=ch.error,
            invoice_error=ch.invoice_error,
            has_invoice=bool(ch.invoice_image),
            invoice_key=ch.invoice_image,
            wa_state=ch.wa_state,
            wa_error=ch.wa_error,
            wa_failed_at=ch.wa_failed_at,
            grow_transaction_id=ch.grow_transaction_id,
            failed_at=ch.failed_at,
            emailed_at=ch.emailed_at,
            emailed_to=ch.emailed_to,
            printed_at=ch.printed_at,
            print_error=ch.print_error,
            charged_at=ch.charged_at,
            sent_at=ch.sent_at,
            updated_at=ch.updated_at,
            client=ClientBrief.model_validate(ch.client),
        )


class ChargeDetail(ChargeOut):
    next_unsent_id: int | None = None


class MonthSummary(BaseModel):
    clients: int
    total_amount: float
    pending_count: int
    processing_count: int
    charged_count: int
    charged_amount: float
    failed_count: int
    sent_count: int
    sending_count: int  # queued for / in the middle of a direct WhatsApp send


class VatOut(BaseModel):
    """Israel's VAT rate as the daily check last found it (services/vat.py)."""

    percent: float
    changed_at: datetime | None  # when the rate last changed
    checked_at: datetime | None  # last check that read the rate
    stale: bool  # checks have been failing for a while: the rate may be out of date


class MonthOut(BaseModel):
    month: str
    rows: list[ChargeOut]
    summary: MonthSummary
    vat: VatOut


class ChargeAlerts(BaseModel):
    """Recent failed charges and failed WhatsApp sends, for the pop-up alerts on every open
    device, and how many charges and sends are still running (the site checks again until none are)."""

    processing: int
    sending: int
    failed: list[ChargeOut]
    wa_failed: list[ChargeOut]


class ChargeUpdate(BaseModel):
    """The two parts of a month's bill. An empty part is None; the charged amount is their sum."""

    produce_amount: float | None = Field(default=None, ge=0, le=1_000_000)
    goods_amount: float | None = Field(default=None, ge=0, le=1_000_000)


class SentUpdate(BaseModel):
    sent: bool


class StartedOut(BaseModel):
    started: int


class LoginIn(BaseModel):
    password: str


class MeOut(BaseModel):
    business_name: str
    grow_mode: str


class PasskeyCredentialIn(BaseModel):
    # The browser's PublicKeyCredential as JSON (base64url fields); checked by the webauthn library.
    credential: dict


class PasskeyOut(BaseModel):
    id: int
    credential_id: str  # base64url; lets the browser recognize its own entry ("this device")
    name: str
    created_at: datetime
    last_used_at: datetime | None


class MonthRevenue(BaseModel):
    month: str
    revenue: float
    charged_count: int


class CurrentMonth(BaseModel):
    month: str
    clients: int
    total_amount: float
    charged_amount: float
    charged_count: int
    pending_count: int
    failed_count: int
    to_send_count: int
    previous_revenue: float


class YearRevenue(BaseModel):
    year: int
    revenue: float
    average_month: float


class ClientCounts(BaseModel):
    active: int
    inactive: int
    without_card: int


class TopClient(BaseModel):
    id: int
    name: str
    revenue: float


class DashboardOut(BaseModel):
    months: list[MonthRevenue]
    current: CurrentMonth
    year: YearRevenue
    clients: ClientCounts
    top_clients: list[TopClient]


class ImportResult(BaseModel):
    created: int
    skipped: int
    errors: list[str]


class WhatsAppPairing(BaseModel):
    method: str
    qr: str | None
    qr_svg: str | None = None  # the QR as an SVG image, drawn on the server
    code: str | None
    connected: bool
    error: str | None
    done: bool


class WhatsAppStatus(BaseModel):
    available: bool  # wacli is installed on the server
    linked: bool
    phone: str | None
    linked_at: datetime | None
    pairing: WhatsAppPairing | None


class WhatsAppLinkIn(BaseModel):
    method: str = Field(pattern="^(qr|code)$")
    phone: str | None = None

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        local = normalize_phone(v)
        if not re.fullmatch(r"05\d{8}", local):
            raise ValueError("צריך את מספר הנייד שהוואטסאפ רשום עליו (05X)")
        return local


class CardSaveOut(BaseModel):
    has_card_token: bool
    url: str | None = None
