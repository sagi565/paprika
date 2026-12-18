import logging
import re
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from .config import settings
from .db import Base, SessionLocal, add_missing_columns, engine
from .routers import auth, charges, clients, dashboard, grow_webhook, passkeys, whatsapp as whatsapp_router
from .seed import seed_demo, seed_demo_history
from .services import vat, whatsapp
from .services.billing import recover_interrupted, start_invoice_watcher
from .services.invoices import import_legacy_files

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

_KEY_PARAM = re.compile(r"([?&]key=)[^&\s]*")


class HideWebhookKey(logging.Filter):
    """Grow calls our webhooks with ?key=<GROW_WEBHOOK_KEY>; keep it out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_KEY_PARAM.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        return True


# uvicorn has set up its loggers by the time it imports this module.
logging.getLogger("uvicorn.access").addFilter(HideWebhookKey())


def prepare_database() -> None:
    """Startup work that needs the database: tables and new columns, rows a restart cut off,
    the saved WhatsApp session."""
    Base.metadata.create_all(engine)
    add_missing_columns()
    with SessionLocal() as db:
        recover_interrupted(db)
        whatsapp.recover_interrupted(db)
        import_legacy_files(db)
        if settings.seed_demo:
            seed_demo(db)
            seed_demo_history(db)
    whatsapp.restore_session()


# When the database can't be reached at startup, the API starts anyway and keeps trying, so a
# deploy still goes through and the site comes back by itself once the database answers. On
# 18/12/2026 Neon paused the project for the rest of the month (free plan hours used up), and
# a deploy that needed the database on startup could only fail.
DB_RETRY_SECONDS = 60


@asynccontextmanager
async def lifespan(app: FastAPI):
    stopping = threading.Event()
    stops: list[threading.Event] = []

    def start_background_work() -> None:
        stops.append(start_invoice_watcher())
        stops.append(vat.start_checker())

    def wait_for_database() -> None:
        # Every step of prepare_database can safely run again, so any failure is retried.
        while not stopping.wait(DB_RETRY_SECONDS):
            try:
                prepare_database()
            except OperationalError as exc:
                log.warning("Database still unreachable, trying again in %s s: %s", DB_RETRY_SECONDS, exc.orig)
                continue
            except Exception:
                log.exception("Preparing the database failed; trying again in %s s", DB_RETRY_SECONDS)
                continue
            log.info("Database reachable again; startup finished")
            if not stopping.is_set():
                start_background_work()
            return

    try:
        prepare_database()  # normally done before the first request is served
    except OperationalError as exc:
        log.error("Database unreachable at startup; starting without it and retrying: %s", exc.orig)
        threading.Thread(target=wait_for_database, name="wait-for-database", daemon=True).start()
    else:
        start_background_work()
    yield
    stopping.set()
    for stop in stops:
        stop.set()


app = FastAPI(
    title="Paprika billing",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

for module in (auth, passkeys, clients, charges, dashboard, grow_webhook, whatsapp_router):
    app.include_router(module.router, prefix="/api")


@app.get("/api/health")
def health():
    return {"ok": True}
