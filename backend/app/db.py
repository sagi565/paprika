from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

# prepare_threshold=None: no server-side prepared statements, so pooled URLs (PgBouncer) work too.
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args={"prepare_threshold": None})
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db


# Columns added after the first deploy. create_all() makes new tables but never alters
# existing ones, so these are added here (idempotent, PostgreSQL).
NEW_COLUMNS = (
    "ALTER TABLE clients ADD COLUMN IF NOT EXISTS card_consent_at TIMESTAMPTZ",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS grow_unique_id BIGINT",
    "ALTER TABLE clients ADD COLUMN IF NOT EXISTS grow_card_transaction_id VARCHAR(100)",
    # Old 13-digit (millisecond) identifiers are rejected by Grow (error 1013); start again.
    "UPDATE charges SET grow_unique_id = NULL WHERE grow_unique_id > 4294967295",
    "CREATE UNIQUE INDEX IF NOT EXISTS charges_grow_unique_id ON charges (grow_unique_id)",
    # transactionUniqueIdentifier values: never repeated; on startup moved to at least the
    # current Unix time (fits Grow's 32-bit limit until 2106), so a reset database can't reuse one.
    "CREATE SEQUENCE IF NOT EXISTS grow_unique_id_seq",
    "SELECT setval('grow_unique_id_seq', GREATEST((SELECT last_value FROM grow_unique_id_seq),"
    " extract(epoch from now())::bigint))",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS invoice_checked_at TIMESTAMPTZ",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS wa_state VARCHAR(20)",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS wa_error TEXT",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS wa_message_id VARCHAR(100)",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS failed_at TIMESTAMPTZ",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS emailed_at TIMESTAMPTZ",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS emailed_to VARCHAR(200)",
    "ALTER TABLE clients ADD COLUMN IF NOT EXISTS auto_print BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS printed_at TIMESTAMPTZ",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS print_error TEXT",
    "ALTER TABLE clients ADD COLUMN IF NOT EXISTS auto_whatsapp BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS wa_failed_at TIMESTAMPTZ",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS wa_auto_at TIMESTAMPTZ",
    "ALTER TABLE clients ADD COLUMN IF NOT EXISTS card_error TEXT",
    "ALTER TABLE grow_invoice_notices ADD COLUMN IF NOT EXISTS document_text TEXT",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS produce_amount NUMERIC(10, 2)",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS goods_amount NUMERIC(10, 2)",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS vat_percent NUMERIC(5, 2)",
    # Before the split, every charge was one line, "פירות וירקות": its amount is that part.
    "UPDATE charges SET produce_amount = amount"
    " WHERE amount IS NOT NULL AND produce_amount IS NULL AND goods_amount IS NULL",
    # A month can have several bills per kindergarten, and a bill several parts (services/bills.py).
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS bill_no INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE charges ADD COLUMN IF NOT EXISTS part_no INTEGER NOT NULL DEFAULT 1",
    "CREATE UNIQUE INDEX IF NOT EXISTS charges_bill_part_key ON charges (client_id, month, bill_no, part_no)",
    "ALTER TABLE charges DROP CONSTRAINT IF EXISTS charges_client_id_month_key",
)


def add_missing_columns() -> None:
    with engine.begin() as conn:
        for statement in NEW_COLUMNS:
            conn.execute(text(statement))
