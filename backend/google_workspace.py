import base64
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from io import BytesIO
from typing import Annotated, Any
from urllib.parse import quote
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import AuthorizedSession
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator
from requests import RequestException, Response

from backend.google_auth import (
    GMAIL_USER_URL,
    GOOGLE_TIMEOUT,
    RECONNECT,
    VENDOR_RECONNECT,
    GoogleSetupError,
    google_setting,
    load_credentials,
)

router = APIRouter(prefix="/api/google", tags=["Google demo"])
logger = logging.getLogger(__name__)


class Vendor(BaseModel):
    name: str
    email: str


class SendEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

    @field_validator("subject")
    @classmethod
    def single_line_subject(cls, subject: str) -> str:
        if len(subject.splitlines()) != 1:
            raise ValueError("Use a single-line email subject.")
        return subject


class SentEmail(BaseModel):
    message_id: str
    thread_id: str


class ThreadMessage(BaseModel):
    message_id: str
    sender: str
    subject: str
    body: str


class GmailThread(BaseModel):
    thread_id: str
    messages: list[ThreadMessage]


def setting(name: str) -> str:
    try:
        return google_setting(name)
    except GoogleSetupError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


def mailbox(name: str) -> Address:
    try:
        return Address(addr_spec=setting(name))
    except (HeaderParseError, ValueError) as error:
        raise HTTPException(status_code=503, detail=f"Set {name} to a single email address.") from error


@contextmanager
def google_response(
    method: str,
    url: str,
    failure: str,
    *,
    params: dict[str, str] | None = None,
    payload: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    stream: bool = False,
    allow_redirects: bool = True,
    vendor_mailbox: bool = False,
) -> Iterator[Response]:
    reconnect = VENDOR_RECONNECT if vendor_mailbox else RECONNECT
    try:
        credentials = load_credentials(vendor_mailbox=vendor_mailbox)
        with AuthorizedSession(credentials, refresh_timeout=GOOGLE_TIMEOUT) as session:
            with session.request(
                method,
                url,
                params=params,
                json=payload,
                headers=headers,
                timeout=GOOGLE_TIMEOUT,
                stream=stream,
                allow_redirects=allow_redirects,
            ) as response:
                if response.status_code == 401:
                    raise HTTPException(status_code=503, detail=reconnect)
                if not 200 <= response.status_code < 300:
                    logger.warning("Google API %s request failed with HTTP %s", method, response.status_code)
                    status_code = response.status_code if response.status_code in (403, 404) else 502
                    raise HTTPException(status_code=status_code, detail=failure)
                yield response
    except GoogleSetupError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RefreshError as error:
        if not error.retryable:
            raise HTTPException(status_code=503, detail=reconnect) from error
        raise HTTPException(status_code=502, detail=failure) from error
    except (RequestException, TransportError) as error:
        raise HTTPException(status_code=502, detail=failure) from error


def google_request(
    method: str,
    url: str,
    failure: str,
    *,
    params: dict[str, str] | None = None,
    payload: dict[str, str] | None = None,
    vendor_mailbox: bool = False,
) -> Response:
    with google_response(method, url, failure, params=params, payload=payload, vendor_mailbox=vendor_mailbox) as response:
        return response


def cell_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def read_vendors(contents: bytes) -> list[Vendor]:
    workbook = load_workbook(BytesIO(contents), read_only=True, data_only=True)
    try:
        rows = iter(workbook.worksheets[0].values)
        headers = [cell_text(value).casefold() for value in next(rows, ())]
        name_column = headers.index("name")
        email_column = headers.index("email")
        vendors = []
        for row in rows:
            name = cell_text(row[name_column])
            email = cell_text(row[email_column])
            if name and email:
                vendors.append(Vendor(name=name, email=email))
            elif name or email:
                raise ValueError("Expected both a name and an email for each vendor.")
        return vendors
    finally:
        workbook.close()


def plain_text_body(part: dict[str, Any]) -> str:
    if part.get("filename"):
        return ""
    if part.get("mimeType") == "text/plain":
        encoded = part.get("body", {}).get("data", "")
        if encoded:
            padded = encoded + "=" * (-len(encoded) % 4)
            return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    for child in part.get("parts", []):
        text = plain_text_body(child)
        if text:
            return text
    return ""


@router.get("/drive/vendors")
def get_vendors() -> list[Vendor]:
    """Read vendor names and email addresses from the configured Drive workbook."""
    file_id = quote(setting("GOOGLE_DRIVE_FILE_ID"), safe="")
    response = google_request(
        "GET",
        f"https://www.googleapis.com/drive/v3/files/{file_id}",
        "Could not download the Drive workbook. Check the file ID, download access, and .xlsx format.",
        params={"alt": "media", "supportsAllDrives": "true"},
    )
    try:
        return read_vendors(response.content)
    except (
        BadZipFile, IndexError, InvalidFileException, KeyError, OSError, ParseError, ValueError
    ) as error:
        raise HTTPException(
            status_code=422,
            detail=(
                "Use an .xlsx workbook with name and email columns on the first sheet "
                "and both values for every vendor."
            ),
        ) from error


@router.post("/gmail/send")
def send_email(request: SendEmailRequest) -> SentEmail:
    """Send a test email to the single recipient configured in GOOGLE_TEST_RECIPIENT."""
    message = EmailMessage(policy=SMTP)
    message["From"] = mailbox("GOOGLE_DEMO_EMAIL")
    message["To"] = mailbox("GOOGLE_TEST_RECIPIENT")
    message["Subject"] = request.subject
    message.set_content(request.body)
    failure = "Gmail could not confirm the send. Check the Sent folder before retrying."
    response = google_request(
        "POST",
        f"{GMAIL_USER_URL}/messages/send",
        failure,
        payload={"raw": base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")},
    )
    try:
        sent = response.json()
        return SentEmail(message_id=sent["id"], thread_id=sent["threadId"])
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail=failure) from error


@router.get("/gmail/threads/{thread_id}")
def get_thread(thread_id: str) -> GmailThread:
    """Read the test RFQ and its replies using the thread ID returned by Send."""
    response = google_request(
        "GET",
        f"{GMAIL_USER_URL}/threads/{quote(thread_id, safe='')}",
        "Could not load the Gmail thread. Use the thread ID returned by Send.",
        params={"format": "full"},
    )
    try:
        thread = response.json()
        messages = []
        for message in thread["messages"]:
            payload = message["payload"]
            headers = {header["name"].casefold(): header["value"] for header in payload["headers"]}
            messages.append(
                ThreadMessage(
                    message_id=message["id"],
                    sender=headers.get("from", ""),
                    subject=headers.get("subject", ""),
                    body=plain_text_body(payload) or message.get("snippet", ""),
                )
            )
        return GmailThread(thread_id=thread["id"], messages=messages)
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned an unreadable thread.") from error
