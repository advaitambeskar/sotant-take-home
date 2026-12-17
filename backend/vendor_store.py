from collections.abc import Iterator
from datetime import datetime
from contextlib import contextmanager
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from agents.vendor_profile import VendorProfile, merge_profiles, profile_from_fields
from backend.vendor_source import CellValue, DriveSource

ProfileSource = Literal["seed", "import", "manual"]


class ExtraField(BaseModel):
    column: int
    header: str
    value: CellValue


class ContactFields(BaseModel):
    name: str
    company_name: str
    contact_email: str
    category: str
    extra_fields: list[ExtraField]
    source_row: int


class ImportContact(ContactFields):
    email_key: str


class StoredProfile(VendorProfile):
    source: ProfileSource
    updated_at: datetime


class Vendor(ContactFields):
    id: int
    source_url: str
    source_sheet: str
    suggested_category: str | None
    classification_status: Literal["pending", "suggested", "no_suggestion"]
    profile: StoredProfile | None = None


class ClassificationCounts(BaseModel):
    suggested: int
    pending: int
    no_suggestion: int


def connect(database_url: str) -> psycopg.Connection:
    return psycopg.connect(database_url, connect_timeout=3, row_factory=dict_row)


def initialize(database_url: str) -> None:
    with connect(database_url) as connection:
        # Serialize startup schema creation when more than one API process starts at once.
        connection.execute("SELECT pg_advisory_xact_lock(432809012771550901)")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS vendors (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                name TEXT NOT NULL,
                company_name TEXT NOT NULL,
                contact_email TEXT NOT NULL,
                email_key TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,
                extra_fields JSONB NOT NULL,
                source_file_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                source_sheet TEXT NOT NULL,
                source_row INTEGER NOT NULL CHECK (source_row > 0),
                suggested_category TEXT,
                classification_status TEXT NOT NULL DEFAULT 'pending',
                CHECK (
                    (classification_status = 'suggested' AND suggested_category IS NOT NULL)
                    OR
                    (classification_status IN ('pending', 'no_suggestion') AND suggested_category IS NULL)
                )
            )
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS vendors_source_classification_idx
            ON vendors (source_file_id, classification_status, id)
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS suppliers (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                company_key TEXT NOT NULL UNIQUE
            );
            CREATE OR REPLACE FUNCTION supplier_company_key(company_name TEXT) RETURNS TEXT
                LANGUAGE sql IMMUTABLE STRICT AS $$
                SELECT encode(sha256(convert_to(lower(btrim(regexp_replace(company_name, '[[:space:]]+', ' ', 'g'))), 'UTF8')), 'hex')
            $$;
            ALTER TABLE vendors ADD COLUMN IF NOT EXISTS supplier_id BIGINT REFERENCES suppliers(id);
            INSERT INTO suppliers (company_key)
                SELECT DISTINCT supplier_company_key(company_name) FROM vendors WHERE supplier_id IS NULL
                ON CONFLICT (company_key) DO NOTHING;
            UPDATE vendors v SET supplier_id = s.id FROM suppliers s
                WHERE v.supplier_id IS NULL AND s.company_key = supplier_company_key(v.company_name);
            CREATE OR REPLACE FUNCTION assign_vendor_supplier() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                normalized_name TEXT := supplier_company_key(NEW.company_name);
            BEGIN
                SELECT id INTO NEW.supplier_id FROM suppliers WHERE company_key = normalized_name;
                IF NEW.supplier_id IS NULL THEN
                    INSERT INTO suppliers (company_key) VALUES (normalized_name)
                        ON CONFLICT (company_key) DO NOTHING;
                    SELECT id INTO NEW.supplier_id FROM suppliers WHERE company_key = normalized_name;
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE OR REPLACE TRIGGER vendor_supplier
                BEFORE INSERT OR UPDATE OF company_name ON vendors
                FOR EACH ROW EXECUTE FUNCTION assign_vendor_supplier();
            ALTER TABLE vendors ALTER COLUMN supplier_id SET NOT NULL;
            CREATE INDEX IF NOT EXISTS vendors_supplier_idx ON vendors (supplier_id);
            CREATE TABLE IF NOT EXISTS vendor_profiles (
                supplier_id BIGINT PRIMARY KEY REFERENCES suppliers(id),
                capabilities TEXT NOT NULL DEFAULT '',
                certifications JSONB NOT NULL DEFAULT '[]',
                price_band_low NUMERIC(18, 2) CHECK (price_band_low >= 0),
                price_band_high NUMERIC(18, 2) CHECK (price_band_high >= price_band_low),
                currency TEXT NOT NULL DEFAULT 'GBP',
                warranty_months INTEGER CHECK (warranty_months >= 0),
                lead_time_days INTEGER CHECK (lead_time_days >= 0),
                region TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL CHECK (source IN ('seed', 'import', 'manual')),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            );
        """)


def insert_contacts(
    database_url: str, source: DriveSource, worksheet: str, contacts: list[ImportContact]
) -> int:
    if not contacts:
        return 0

    # Register supplier names before inserting contacts so imports keep the existing email lock order.
    ordered = sorted(contacts, key=lambda contact: contact.email_key)
    values = (
        (
            contact.name, contact.company_name, contact.contact_email, contact.email_key,
            contact.category, Jsonb([field.model_dump() for field in contact.extra_fields]),
            source.file_id, source.url, worksheet, contact.source_row,
        )
        for contact in ordered
    )
    with connect(database_url) as connection, connection.cursor() as cursor:
        cursor.execute("""
            INSERT INTO suppliers (company_key)
            SELECT DISTINCT supplier_company_key(name) FROM unnest(%s::text[]) AS names(name)
            ORDER BY 1 ON CONFLICT (company_key) DO NOTHING
        """, ([contact.company_name for contact in ordered],))
        cursor.executemany(
            """
            INSERT INTO vendors (
                name, company_name, contact_email, email_key, category,
                extra_fields, source_file_id, source_url, source_sheet, source_row
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (email_key) DO NOTHING
            """,
            values,
        )
        return cursor.rowcount


PROFILE_COLUMNS = (
    "capabilities", "certifications", "price_band_low", "price_band_high", "currency", "warranty_months",
    "lead_time_days", "region",
)


def list_contacts(database_url: str, before_id: int | None, limit: int) -> list[Vendor]:
    with connect(database_url) as connection:
        rows = connection.execute(
            """
            SELECT v.id, v.name, v.company_name, v.contact_email, v.category, v.extra_fields,
                   v.source_url, v.source_sheet, v.source_row, v.suggested_category, v.classification_status,
                   CASE WHEN p.supplier_id IS NOT NULL THEN to_jsonb(p) - 'supplier_id' END AS profile
            FROM vendors v LEFT JOIN vendor_profiles p ON p.supplier_id = v.supplier_id
            WHERE (%s::bigint IS NULL OR v.id < %s)
            ORDER BY v.id DESC LIMIT %s
            """,
            (before_id, before_id, limit),
        ).fetchall()
    return [Vendor.model_validate(row) for row in rows]


def _upsert_profile(
    connection: psycopg.Connection, supplier_id: int, profile: VendorProfile, source: ProfileSource,
) -> dict | None:
    values = profile.model_dump()
    values["certifications"] = Jsonb(values["certifications"])
    return connection.execute(
        f"""
        INSERT INTO vendor_profiles (supplier_id, {", ".join(PROFILE_COLUMNS)}, source)
        VALUES (%s, {", ".join(["%s"] * len(PROFILE_COLUMNS))}, %s)
        ON CONFLICT (supplier_id) DO UPDATE SET
            {", ".join(f"{column} = EXCLUDED.{column}" for column in PROFILE_COLUMNS)},
            source = EXCLUDED.source, updated_at = now()
        WHERE vendor_profiles.source <> 'manual' OR EXCLUDED.source = 'manual'
        RETURNING *
        """,
        (supplier_id, *(values[column] for column in PROFILE_COLUMNS), source),
    ).fetchone()


def sync_profiles(database_url: str, file_id: str, source: ProfileSource = "import") -> int:
    """Derive one profile per supplier from a source file's columns. Manual edits are never overwritten."""
    with connect(database_url) as connection:
        rows = connection.execute(
            "SELECT supplier_id, extra_fields FROM vendors WHERE source_file_id = %s ORDER BY id", (file_id,),
        ).fetchall()
        by_supplier: dict[int, list[VendorProfile]] = {}
        for row in rows:
            by_supplier.setdefault(row["supplier_id"], []).append(
                profile_from_fields((field["header"], field["value"]) for field in row["extra_fields"]))
        saved = 0
        for supplier_id, profiles in sorted(by_supplier.items()):
            profile = merge_profiles(profiles)
            if not profile.is_empty() and _upsert_profile(connection, supplier_id, profile, source):
                saved += 1
        return saved


def save_profile(database_url: str, vendor_id: int, profile: VendorProfile) -> StoredProfile | None:
    with connect(database_url) as connection:
        vendor = connection.execute("SELECT supplier_id FROM vendors WHERE id = %s", (vendor_id,)).fetchone()
        if vendor is None:
            return None
        row = _upsert_profile(connection, vendor["supplier_id"], profile, "manual")
    return StoredProfile.model_validate({key: value for key, value in row.items() if key != "supplier_id"})


@contextmanager
def pending_contacts(database_url: str, file_id: str, limit: int) -> Iterator[psycopg.ServerCursor]:
    with connect(database_url) as connection, connection.cursor("pending_vendor_contacts") as cursor:
        cursor.itersize = 25
        cursor.execute(
            """
            SELECT id, category, extra_fields
            FROM vendors
            WHERE source_file_id = %s AND classification_status = 'pending'
            ORDER BY id LIMIT %s
            """,
            (file_id, limit),
        )
        yield cursor


def existing_labels(database_url: str, file_id: str) -> list[str]:
    with connect(database_url) as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT suggested_category
            FROM vendors
            WHERE source_file_id = %s AND classification_status = 'suggested'
            ORDER BY suggested_category LIMIT 50
            """,
            (file_id,),
        ).fetchall()
    return [row["suggested_category"] for row in rows]


def save_suggestions(database_url: str, suggestions: list[tuple[int, str | None]]) -> None:
    with connect(database_url) as connection, connection.cursor() as cursor:
        cursor.executemany(
            """
            UPDATE vendors
            SET suggested_category = %s, classification_status = %s
            WHERE id = %s AND classification_status = 'pending'
            """,
            (
                (category, "suggested" if category is not None else "no_suggestion", vendor_id)
                for vendor_id, category in sorted(suggestions)
            ),
        )


def classification_counts(database_url: str, file_id: str) -> ClassificationCounts:
    with connect(database_url) as connection:
        row = connection.execute(
            """
            SELECT count(*) FILTER (WHERE classification_status = 'suggested') AS suggested,
                   count(*) FILTER (WHERE classification_status = 'pending') AS pending,
                   count(*) FILTER (WHERE classification_status = 'no_suggestion') AS no_suggestion
            FROM vendors
            WHERE source_file_id = %s
            """,
            (file_id,),
        ).fetchone()
    return ClassificationCounts.model_validate(row)
