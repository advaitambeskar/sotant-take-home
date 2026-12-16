import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date
from io import BytesIO
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook
from psycopg import sql
from psycopg.conninfo import make_conninfo

from agents.vendor_import import HeaderMapping, HeaderMappingError, VendorModelError, map_headers
from backend import vendor_store
from backend.main import app
from backend.vendor_source import (
    SHEETS_MIME,
    XLSX_MIME,
    VendorSourceError,
    WorkbookLimitError,
    download_workbook,
    parse_drive_link,
    read_worksheet,
)
from backend.vendors import prepare_contacts

SHEETS_URL = "https://docs.google.com/spreadsheets/d/sheets_file/edit#gid=123"
XLSX_URL = "https://drive.google.com/file/d/xlsx_file/view?resourcekey=0-resource"
HEADERS = ["Name", "Company Name", "Contact Email", "Category", "Products", "Notes"]


def workbook_bytes(*rows: list) -> bytes:
    workbook = Workbook()
    workbook.active.title = "Suppliers"
    for row in rows:
        workbook.active.append(row)
    workbook.create_sheet("Other tab").append(["Ignore this worksheet"])
    contents = BytesIO()
    workbook.save(contents)
    workbook.close()
    return contents.getvalue()


def drive_responses(mime_type: str, contents: bytes) -> list:
    metadata = Mock()
    metadata.json.return_value = {"mimeType": mime_type, "capabilities": {"canDownload": True}}
    downloaded = Mock()
    downloaded.iter_content.return_value = [contents[:100], contents[100:]]
    return [nullcontext(metadata), nullcontext(downloaded)]


class WorkbookImportTests(unittest.TestCase):
    def test_downloads_both_drive_file_types(self):
        contents = workbook_bytes(HEADERS, ["Alice", "Pumps", "alice@example.com", "Pumps"])
        for url, mime_type in [(SHEETS_URL, SHEETS_MIME), (XLSX_URL, XLSX_MIME)]:
            with self.subTest(mime_type=mime_type), patch(
                "backend.vendor_source.google_response", side_effect=drive_responses(mime_type, contents),
            ) as request:
                self.assertEqual(download_workbook(parse_drive_link(url)), contents)
                download = request.call_args
                self.assertTrue(download.kwargs["stream"])
                self.assertFalse(download.kwargs["allow_redirects"])
                if mime_type == SHEETS_MIME:
                    self.assertTrue(download.args[1].endswith("/sheets_file/export"))
                    self.assertEqual(download.kwargs["params"], {"mimeType": XLSX_MIME})
                else:
                    self.assertTrue(download.args[1].endswith("/xlsx_file"))
                    self.assertEqual(download.kwargs["params"]["alt"], "media")
                    self.assertEqual(
                        download.kwargs["headers"]["X-Goog-Drive-Resource-Keys"], "xlsx_file/0-resource"
                    )

    def test_rejects_invalid_links_and_handles_denied_access(self):
        for link in [
            "http://drive.google.com/open?id=test",
            "https://drive.google.com.example.org/file/d/test/view",
            "https://user@drive.google.com/file/d/test/view",
            "https://drive.google.com/drive/folders/test",
            "https://drive.google.com/open?id=first&id=second",
        ]:
            with self.subTest(link=link), self.assertRaises(VendorSourceError):
                parse_drive_link(link)
        self.assertEqual(parse_drive_link("https://drive.google.com/open?id=test").file_id, "test")

        response = Mock()
        response.json.return_value = {"mimeType": XLSX_MIME, "capabilities": {"canDownload": False}}
        with patch("backend.vendor_source.google_response", return_value=nullcontext(response)) as request:
            with self.assertRaises(HTTPException) as denied:
                download_workbook(parse_drive_link(XLSX_URL))
            self.assertEqual(denied.exception.status_code, 403)
            request.assert_called_once()

    def test_rejects_oversized_or_unreadable_workbooks(self):
        with self.assertRaises(VendorSourceError):
            read_worksheet(b"not a workbook")
        contents = workbook_bytes(HEADERS, ["Alice", "Pumps", "alice@example.com", "Pumps"])
        with patch("backend.vendor_source.MAX_WORKBOOK_BYTES", 100), self.assertRaises(WorkbookLimitError):
            read_worksheet(contents)
        with patch("backend.vendor_source.MAX_COLUMNS", 3), self.assertRaises(WorkbookLimitError):
            read_worksheet(contents)
        with (
            patch("backend.vendor_source.MAX_DOWNLOAD_BYTES", 10),
            patch("backend.vendor_source.google_response", side_effect=drive_responses(XLSX_MIME, contents)),
            self.assertRaises(WorkbookLimitError),
        ):
            download_workbook(parse_drive_link(XLSX_URL))

    def test_keeps_source_rows_and_extra_cells_in_column_order(self):
        contents = workbook_bytes(
            [],
            ["CONTACT NAME", "supplier_name", "e-mail", "Vendor category", "Notes", "Notes", None],
            ["Alice", "Pumps", " Alice@Example.com ", "Pumps", False, date(2026, 1, 28), 42],
            ["Wrong", "Pumps", "invalid-address", "Pumps"],
            ["Duplicate", "Pumps", "alice@example.com", "Different category"],
        )
        worksheet = read_worksheet(contents)
        self.assertEqual(worksheet.name, "Suppliers")
        prepared = prepare_contacts(worksheet, map_headers(worksheet.headers))
        self.assertEqual((prepared.valid_count, prepared.invalid_count), (2, 1))
        self.assertEqual(prepared.row_errors[0].row, 4)
        self.assertEqual(len(prepared.contacts), 1)
        contact = prepared.contacts[0]
        self.assertEqual((contact.name, contact.email_key, contact.source_row), ("Alice", "alice@example.com", 3))
        self.assertEqual(
            [(field.column, field.header, field.value) for field in contact.extra_fields],
            [(5, "Notes", False), (6, "Notes", "2026-01-28T00:00:00"), (7, "", 42)],
        )

    def test_validates_inferred_heading_indexes(self):
        headers = ("Name", "Company Name", "Contact Email", "Trade sector")
        with patch(
            "agents.vendor_import.structured_response",
            return_value=HeaderMapping(name=None, company_name=None, contact_email=None, category=3),
        ) as model:
            self.assertEqual(map_headers(headers)["category"], 3)
            self.assertEqual(model.call_args.args[2]["available_headings_by_index"], {3: "Trade sector"})
        with patch(
            "agents.vendor_import.structured_response",
            return_value=HeaderMapping(name=None, company_name=None, contact_email=None, category=2),
        ), self.assertRaises(HeaderMappingError):
            map_headers(headers)
        with self.assertRaises(HeaderMappingError):
            map_headers((*headers, "Name"))


@unittest.skipUnless(os.getenv("VENDOR_TEST_DATABASE_URL"), "Set VENDOR_TEST_DATABASE_URL for PostgreSQL checks")
class VendorDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.environ["VENDOR_TEST_DATABASE_URL"]
        schema = sql.Identifier(f"vendor_test_{uuid4().hex}")
        with psycopg.connect(database_url) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

        def drop_test_schema():
            with psycopg.connect(database_url) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

        cls.addClassCleanup(drop_test_schema)
        cls.database_url = make_conninfo(database_url, options=f"-c search_path={schema.as_string()}")

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"DATABASE_URL": self.database_url}))
        self.client = self.enterContext(TestClient(app))
        with psycopg.connect(self.database_url) as connection:
            connection.execute("DELETE FROM vendors")

    def test_retry_fills_pending_suggestions_from_original_fields(self):
        original = workbook_bytes(
            HEADERS,
            ["Alice", "Pumps Ltd", "Alice@example.com", "Pumps", "Rotor repair sales@example.com", "Private note"],
            ["Bob", "Pumps Ltd", "bob@example.com", "Pumps", "Rotor repair", "Other private note"],
            ["Invalid", "Pumps Ltd", "broken", "Pumps"],
        )
        with (
            patch("backend.vendor_source.google_response", side_effect=drive_responses(SHEETS_MIME, original)),
            patch("backend.vendors.suggest_categories", side_effect=VendorModelError("Model unavailable.")),
        ):
            imported = self.client.post("/api/vendors/imports", json={"source_url": SHEETS_URL})
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(imported.json()["added"], 2)
        self.assertEqual(imported.json()["invalid"], 1)
        self.assertEqual(imported.json()["classification"]["pending"], 2)

        updated = workbook_bytes(HEADERS, ["Updated", "Other", "alice@example.com", "Irrelevant"])
        with (
            patch("backend.vendor_source.google_response", side_effect=drive_responses(SHEETS_MIME, updated)),
            patch("backend.vendors.suggest_categories", return_value=["Pump maintenance"]) as classifier,
        ):
            retry = self.client.post("/api/vendors/imports", json={"source_url": SHEETS_URL})
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual((retry.json()["added"], retry.json()["duplicates"]), (0, 1))
        self.assertEqual(retry.json()["classification"], {"suggested": 2, "pending": 0, "no_suggestion": 0})
        evidence = classifier.call_args.args[0]
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].details, (("products", "Rotor repair"),))

        page = self.client.get("/api/vendors?limit=1").json()
        second = self.client.get("/api/vendors", params={"cursor": page["next_cursor"]}).json()
        self.assertEqual([item["name"] for item in page["items"] + second["items"]], ["Bob", "Alice"])
        alice = second["items"][0]
        self.assertEqual(alice["source_url"], SHEETS_URL)
        self.assertEqual(alice["category"], "Pumps")
        self.assertEqual(alice["suggested_category"], "Pump maintenance")

    def test_concurrent_imports_keep_one_contact_per_email(self):
        sheets = workbook_bytes(
            HEADERS, ["Alice", "One", "ALICE@example.com", "Pumps"], ["Bob", "Two", "bob@example.com", "Pumps"]
        )
        xlsx = workbook_bytes(
            HEADERS, ["Bob", "Two", "BOB@example.com", "Pumps"], ["Alice", "One", "alice@example.com", "Pumps"]
        )
        with (
            patch("backend.vendors.download_workbook", side_effect=lambda source: {
                "sheets_file": sheets, "xlsx_file": xlsx,
            }[source.file_id]),
            patch("backend.vendors.suggest_categories", return_value=[None]),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            results = list(executor.map(
                lambda link: self.client.post("/api/vendors/imports", json={"source_url": link}),
                [SHEETS_URL, XLSX_URL],
            ))
        self.assertTrue(all(result.is_success for result in results), [result.text for result in results])
        self.assertEqual(sum(result.json()["added"] for result in results), 2)
        self.assertEqual(sum(result.json()["duplicates"] for result in results), 2)
        contacts = self.client.get("/api/vendors").json()["items"]
        self.assertEqual({contact["contact_email"].casefold() for contact in contacts}, {
            "alice@example.com", "bob@example.com",
        })

    def test_database_failure_rolls_back_the_batch(self):
        sheet = read_worksheet(workbook_bytes(
            HEADERS, ["Alice", "One", "alice@example.com", "Pumps"], ["Bob", "Two", "bob@example.com", "Pumps"]
        ))
        contacts = prepare_contacts(sheet, map_headers(sheet.headers)).contacts
        contacts[1] = contacts[1].model_copy(update={"source_row": 0})
        with self.assertRaises(psycopg.errors.CheckViolation):
            vendor_store.insert_contacts(self.database_url, parse_drive_link(XLSX_URL), sheet.name, contacts)
        self.assertEqual(self.client.get("/api/vendors").json()["items"], [])
