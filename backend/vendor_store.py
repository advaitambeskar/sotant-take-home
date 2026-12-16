from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from backend.vendor_source import CellValue, DriveSource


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


class Vendor(ContactFields):
    id: int
    source_url: str
    source_sheet: str
    suggested_category: str | None
    classification_status: Literal["pending", "suggested", "no_suggestion"]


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


def insert_contacts(
    database_url: str, source: DriveSource, worksheet: str, contacts: list[ImportContact]
) -> int:
    if not contacts:
        return 0

    # A consistent key order prevents overlapping imports from acquiring conflicting locks in reverse.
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


def list_contacts(database_url: str, before_id: int | None, limit: int) -> list[Vendor]:
    with connect(database_url) as connection:
        rows = connection.execute(
            """
            SELECT id, name, company_name, contact_email, category, extra_fields,
                   source_url, source_sheet, source_row, suggested_category, classification_status
            FROM vendors
            WHERE (%s::bigint IS NULL OR id < %s)
            ORDER BY id DESC LIMIT %s
            """,
            (before_id, before_id, limit),
        ).fetchall()
    return [Vendor.model_validate(row) for row in rows]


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
