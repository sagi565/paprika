from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://paprika:paprika@db:5432/paprika"
    secret_key: str
    admin_password: str
    cookie_secure: bool = False
    # How long a login lasts. Kept short, since logging in again is one fingerprint touch.
    session_hours: int = 12
    data_dir: Path = Path("/data")
    seed_demo: bool = False
    business_name: str = "פפריקה פירות וירקות"
    # Israel's VAT rate (percent) until the daily check (services/vat.py) has read one.
    vat_percent: Decimal = Decimal("18")

    # The most a kindergarten's card takes in one charge (shekels). A bigger bill is split into
    # several charges, each with its own invoice.
    charge_limit: Decimal = Field(default=Decimal("3000"), gt=0)

    # Public address of the site (e.g. https://paprika-fruits.netlify.app). Grow redirects
    # customers there and sends its server-to-server notifications to <public_url>/api/grow/...
    public_url: str = ""

    # "mock" simulates Grow end to end; "live" talks to Grow (sandbox or production by base URL).
    grow_mode: Literal["mock", "live"] = "mock"
    # Sandbox: https://sandbox.meshulam.co.il/api/light/server/1.0
    # Production: https://secure.meshulam.co.il/api/light/server/1.0
    grow_base_url: str = ""
    grow_user_id: str = ""
    grow_page_code: str = ""
    grow_api_key: str = ""
    # Secret in our webhook URLs, so only Grow (who got the URL from us) can call them.
    grow_webhook_key: str = ""

    # WhatsApp sending through wacli (https://github.com/openclaw/wacli), linked to the
    # business's own WhatsApp as a "linked device". The session itself is kept in the
    # database (whatsapp_session), so a redeploy doesn't unlink it.
    wacli_bin: str = "wacli"
    # Headless Chromium, used only when Grow's invoice link is a web page rather than a PDF.
    chromium_bin: str = "chromium"

    # Printing and emailing invoices: the mail is sent by a Google Apps Script in the owner's
    # Gmail (tools/print-relay.gs; Render's free plan blocks SMTP), to the Brother printer or to a
    # kindergarten. The script's web app URL, and a shared secret that is also pasted into it.
    print_relay_url: str = ""
    print_relay_secret: str = ""

    @field_validator("database_url")
    @classmethod
    def use_psycopg_driver(cls, v: str) -> str:
        # Hosted Postgres (Neon, Render) hands out postgres:// or postgresql:// URLs.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v.removeprefix(prefix)
        return v


settings = Settings()
