import logging
import os
from dataclasses import dataclass
from typing import Annotated

import psycopg
from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from openpyxl.cell.cell import ERROR_CODES
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from agents.vendor_import import (
    FIELD_ALIASES,
    ClassificationEvidence,
    HeaderMappingError,
    VendorModelError,
    classification_evidence,
    map_headers,
    normalize_heading,
    suggest_categories,
)
from backend import vendor_store
from backend.personas import procurement_writes
from backend.vendor_source import (
    MAX_DATA_ROWS,
    VendorSourceError,
    VendorWorksheet,
    WorkbookLimitError,
    download_workbook,
    parse_drive_link,
    read_worksheet,
)
from agents.vendor_profile import VendorProfile
from backend.vendor_store import ClassificationCounts, ExtraField, ImportContact, StoredProfile, Vendor

router = APIRouter(prefix="/api/vendors", tags=["Vendor rolodex"], dependencies=[Depends(procurement_writes)])
logger = logging.getLogger(__name__)
MAX_ROW_ERRORS = 25
MAX_CLASSIFICATION_GROUPS = 50


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_048)
    ]


class RowError(BaseModel):
    row: int
    reason: str


class ImportResult(BaseModel):
    worksheet: str
    added: int
    duplicates: int
    invalid: int
    row_errors: list[RowError]
    classification: ClassificationCounts | None
    classification_notice: str | None


class VendorPage(BaseModel):
    items: list[Vendor]
    next_cursor: int | None


@dataclass
class PreparedImport:
    contacts: list[ImportContact]
    valid_count: int
    invalid_count: int
    row_errors: list[RowError]


def require_database_url() -> str:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise HTTPException(
            status_code=503, detail="Set DATABASE_URL or start the app with Docker Compose."
        )
    return database_url


def prepare_contacts(sheet: VendorWorksheet, mapping: dict[str, int]) -> PreparedImport:
    contacts = {}
    row_errors = []
    valid = invalid = 0
    core_columns = set(mapping.values())
    for row in sheet.rows:
        fields = {}
        for field in FIELD_ALIASES:
            column = mapping[field]
            value = row.values[column] if column < len(row.values) else None
            fields[field] = str(value).strip() if value is not None else ""
        missing = [
            normalize_heading(field) for field, text in fields.items()
            if not text or text in ERROR_CODES
        ]
        if missing:
            invalid += 1
            if len(row_errors) < MAX_ROW_ERRORS:
                row_errors.append(RowError(row=row.number, reason=f"Enter a value for {', '.join(missing)}."))
            continue
        try:
            email = validate_email(fields["contact_email"], check_deliverability=False)
        except EmailNotValidError:
            invalid += 1
            if len(row_errors) < MAX_ROW_ERRORS:
                row_errors.append(RowError(row=row.number, reason="Enter a single valid contact email."))
            continue

        valid += 1
        email_key = email.normalized.casefold()
        if email_key in contacts:
            continue
        extra_fields = [
            ExtraField(
                column=column + 1,
                header=sheet.headers[column] if column < len(sheet.headers) else "",
                value=value,
            )
            for column, value in enumerate(row.values)
            if column not in core_columns and value is not None
        ]
        contacts[email_key] = ImportContact(
            **fields, extra_fields=extra_fields, source_row=row.number, email_key=email_key
        )
    return PreparedImport(list(contacts.values()), valid, invalid, row_errors)


def classify_pending(database_url: str, file_id: str) -> None:
    groups: dict[ClassificationEvidence, list[int]] = {}
    with vendor_store.pending_contacts(database_url, file_id, MAX_DATA_ROWS) as rows:
        for row in rows:
            evidence = classification_evidence(
                row["category"], ((field["header"], field["value"]) for field in row["extra_fields"])
            )
            if evidence not in groups and len(groups) >= MAX_CLASSIFICATION_GROUPS:
                break
            groups.setdefault(evidence, []).append(row["id"])

    if groups:
        labels = vendor_store.existing_labels(database_url, file_id)
        suggestions = suggest_categories(list(groups), labels)
        vendor_store.save_suggestions(
            database_url,
            [
                (vendor_id, category)
                for ids, category in zip(groups.values(), suggestions, strict=True)
                for vendor_id in ids
            ],
        )


@router.get("")
def list_vendors(
    cursor: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> VendorPage:
    database_url = require_database_url()
    try:
        vendors = vendor_store.list_contacts(database_url, cursor, limit + 1)
    except psycopg.Error as error:
        logger.warning("Vendor list failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="The vendor database is unavailable.") from error
    next_cursor = vendors[limit - 1].id if len(vendors) > limit else None
    return VendorPage(items=vendors[:limit], next_cursor=next_cursor)


@router.post("/imports")
def import_vendors(request: ImportRequest) -> ImportResult:
    database_url = require_database_url()
    try:
        source = parse_drive_link(request.source_url)
        sheet = read_worksheet(download_workbook(source))
        prepared = prepare_contacts(sheet, map_headers(sheet.headers))
        added = vendor_store.insert_contacts(database_url, source, sheet.name, prepared.contacts)
        vendor_store.sync_profiles(database_url, source.file_id)
    except WorkbookLimitError as error:
        raise HTTPException(status_code=413, detail=str(error)) from error
    except (VendorSourceError, HeaderMappingError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except VendorModelError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    except psycopg.Error as error:
        logger.warning("Vendor import failed (%s)", type(error).__name__)
        raise HTTPException(
            status_code=503, detail="Could not confirm the vendor import. Try submitting the link again."
        ) from error

    classification = None
    notice = None
    try:
        try:
            classify_pending(database_url, source.file_id)
        except VendorModelError as error:
            notice = f"{error} Re-import this file to retry pending suggestions."
        classification = vendor_store.classification_counts(database_url, source.file_id)
        if classification.pending and notice is None:
            notice = "Re-import this file to continue generating pending suggestions."
    except psycopg.Error as error:
        logger.warning("Vendor classification update failed (%s)", type(error).__name__)
        notice = "Vendors were saved. Re-import this file to retry pending suggestions."

    return ImportResult(
        worksheet=sheet.name, added=added, duplicates=prepared.valid_count - added,
        invalid=prepared.invalid_count, row_errors=prepared.row_errors,
        classification=classification, classification_notice=notice,
    )


class ProfileInput(VendorProfile):
    @model_validator(mode="after")
    def band_in_order(self) -> "ProfileInput":
        if (self.price_band_low is None) != (self.price_band_high is None):
            raise ValueError("Enter both ends of the price band, or neither.")
        if self.price_band_low is not None and self.price_band_low > self.price_band_high:
            raise ValueError("The low end of the price band can't exceed the high end.")
        return self


@router.put("/{vendor_id}/profile")
def save_vendor_profile(vendor_id: Annotated[int, Path(gt=0, le=2**63 - 1)], payload: ProfileInput) -> StoredProfile:
    database_url = require_database_url()
    try:
        saved = vendor_store.save_profile(database_url, vendor_id, VendorProfile(**payload.model_dump()))
    except psycopg.Error as error:
        logger.warning("Vendor profile update failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="The vendor database is unavailable.") from error
    if saved is None:
        raise HTTPException(status_code=404, detail="Vendor not found.")
    return saved
