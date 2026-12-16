import json
import math
import re
from dataclasses import dataclass
from datetime import date, time
from io import BytesIO
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from fastapi import HTTPException
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from backend.google_auth import GOOGLE_TIMEOUT
from backend.google_workspace import google_response

MAX_DOWNLOAD_BYTES = 10_000_000
MAX_WORKBOOK_BYTES = 50_000_000
MAX_DATA_ROWS = 5_000
MAX_COLUMNS = 128
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEETS_MIME = "application/vnd.google-apps.spreadsheet"
DRIVE_API = "https://www.googleapis.com/drive/v3/files"
FILE_ID = r"[A-Za-z0-9_-]{1,256}"
SHEETS_PATH = re.compile(
    rf"/spreadsheets/(?:u/[0-9]+/)?d/({FILE_ID})(?:/(?:edit|view|preview|copy|export|htmlview))?/?"
)
DRIVE_PATH = re.compile(rf"/file/(?:u/[0-9]+/)?d/({FILE_ID})(?:/(?:view|preview|edit))?/?")
FILE_LINK_ERROR = "Paste an HTTPS link to a Google Sheet or XLSX file in Google Drive."
DRIVE_ACCESS_ERROR = "Could not read the file. Give the connected Google account download access."

CellValue = str | int | float | bool


class VendorSourceError(ValueError):
    pass


class WorkbookLimitError(VendorSourceError):
    pass


@dataclass(frozen=True)
class DriveSource:
    url: str
    file_id: str
    resource_key: str | None


@dataclass(frozen=True)
class SheetRow:
    number: int
    values: tuple[CellValue | None, ...]


@dataclass(frozen=True)
class VendorWorksheet:
    name: str
    headers: tuple[str, ...]
    rows: list[SheetRow]


def parse_drive_link(value: str) -> DriveSource:
    url = value.strip()
    has_whitespace = any(character.isspace() or ord(character) < 32 for character in url)
    if len(url) > 2_048 or has_whitespace or "\\" in url:
        raise VendorSourceError(FILE_LINK_ERROR)
    try:
        parts = urlsplit(url)
        query = parse_qs(parts.query, keep_blank_values=True)
    except ValueError as error:
        raise VendorSourceError(FILE_LINK_ERROR) from error

    host = parts.netloc.lower()
    if parts.scheme != "https" or host not in {"docs.google.com", "drive.google.com"}:
        raise VendorSourceError(FILE_LINK_ERROR)

    pattern = SHEETS_PATH if host == "docs.google.com" else DRIVE_PATH
    match = pattern.fullmatch(parts.path)
    file_id = match.group(1) if match else ""
    if host == "drive.google.com" and parts.path in {"/open", "/uc"}:
        ids = query.get("id", [])
        if len(ids) == 1 and re.fullmatch(FILE_ID, ids[0]):
            file_id = ids[0]
    if not file_id:
        raise VendorSourceError(FILE_LINK_ERROR)

    keys = query.get("resourcekey", [])
    if keys and (len(keys) != 1 or not re.fullmatch(FILE_ID, keys[0])):
        raise VendorSourceError(FILE_LINK_ERROR)
    return DriveSource(url, file_id, keys[0] if keys else None)


def download_workbook(source: DriveSource) -> bytes:
    file_url = f"{DRIVE_API}/{source.file_id}"
    headers = {}
    if source.resource_key:
        headers["X-Goog-Drive-Resource-Keys"] = f"{source.file_id}/{source.resource_key}"

    with google_response(
        "GET",
        file_url,
        DRIVE_ACCESS_ERROR,
        headers=headers,
        allow_redirects=False,
        params={
            "fields": "name,mimeType,size,trashed,capabilities(canDownload)",
            "supportsAllDrives": "true",
        },
    ) as response:
        try:
            metadata = response.json()
        except ValueError as error:
            raise HTTPException(status_code=502, detail="Google returned unreadable file details.") from error

    if not isinstance(metadata, dict) or not isinstance(metadata.get("mimeType"), str):
        raise HTTPException(status_code=502, detail="Google returned unreadable file details.")
    if metadata.get("trashed"):
        raise HTTPException(status_code=404, detail="The Drive file is in the bin.")
    capabilities = metadata.get("capabilities")
    if isinstance(capabilities, dict) and capabilities.get("canDownload") is False:
        raise HTTPException(status_code=403, detail=DRIVE_ACCESS_ERROR)

    mime_type = metadata["mimeType"]
    if mime_type == SHEETS_MIME:
        download_url = f"{file_url}/export"
        params = {"mimeType": XLSX_MIME}
    elif mime_type == XLSX_MIME or (
        mime_type == "application/octet-stream"
        and str(metadata.get("name", "")).lower().endswith(".xlsx")
    ):
        download_url = file_url
        params = {"alt": "media", "supportsAllDrives": "true"}
    else:
        raise VendorSourceError("The Drive file must be a Google Sheet or an XLSX workbook.")

    size = str(metadata.get("size", ""))
    if size.isascii() and size.isdecimal() and int(size) > MAX_DOWNLOAD_BYTES:
        raise WorkbookLimitError("The workbook exceeds the 10 MB download limit.")

    contents = bytearray()
    deadline = monotonic() + GOOGLE_TIMEOUT
    with google_response(
        "GET", download_url, "Could not download the workbook. Check access and file size.",
        params=params, headers=headers, stream=True, allow_redirects=False,
    ) as response:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if monotonic() > deadline:
                raise HTTPException(status_code=504, detail="The workbook download timed out. Try again.")
            if len(contents) + len(chunk) > MAX_DOWNLOAD_BYTES:
                raise WorkbookLimitError("The workbook exceeds the 10 MB download limit.")
            contents.extend(chunk)
    return bytes(contents)


def normalize_cell(value: object) -> CellValue | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.replace("\x00", "\ufffd") if value.strip() else None
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (bool, int)) or (isinstance(value, float) and math.isfinite(value)):
        return value
    return str(value)


def read_worksheet(contents: bytes) -> VendorWorksheet:
    if len(contents) > MAX_DOWNLOAD_BYTES:
        raise WorkbookLimitError("The workbook exceeds the 10 MB download limit.")

    try:
        with ZipFile(BytesIO(contents)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_WORKBOOK_BYTES:
                raise WorkbookLimitError("The expanded workbook exceeds the 50 MB limit.")

        workbook = load_workbook(BytesIO(contents), read_only=True, data_only=True, keep_links=False)
        try:
            if not workbook.worksheets:
                raise VendorSourceError("The workbook must contain a worksheet.")
            sheet = workbook.worksheets[0]
            sheet.reset_dimensions()
            headers = ()
            header_row = 1
            header_size = 0
            row_bytes = 0
            rows = []
            for number, raw_values in enumerate(sheet.values, start=1):
                if number - header_row > MAX_DATA_ROWS:
                    raise WorkbookLimitError("The first worksheet exceeds the 5,000 data-row limit.")
                values = [normalize_cell(value) for value in raw_values]
                while values and values[-1] is None:
                    values.pop()
                if not values:
                    continue
                if len(values) > MAX_COLUMNS:
                    raise WorkbookLimitError("The first worksheet exceeds the 128-column limit.")
                if not headers:
                    headers = tuple(str(value) if value is not None else "" for value in values)
                    header_row = number
                    header_size = len(json.dumps(headers, ensure_ascii=False).encode("utf-8"))
                    continue

                row_bytes += header_size + len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
                if row_bytes > MAX_WORKBOOK_BYTES:
                    raise WorkbookLimitError("The worksheet data exceeds the 50 MB limit.")
                rows.append(SheetRow(number, tuple(values)))
            if not headers:
                raise VendorSourceError("Put the column headings on the first nonblank row.")
            return VendorWorksheet(sheet.title, headers, rows)
        finally:
            workbook.close()
    except VendorSourceError:
        raise
    except (
        BadZipFile, DefusedXmlException, IndexError, InvalidFileException, KeyError,
        OSError, OverflowError, ParseError, RuntimeError, TypeError, ValueError,
    ) as error:
        raise VendorSourceError("The workbook could not be read. Save it as XLSX and try again.") from error
