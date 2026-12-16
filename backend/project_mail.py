import base64
from datetime import UTC, datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import getaddresses
from urllib.parse import quote

from fastapi import HTTPException

from backend.google_auth import GMAIL_USER_URL
from backend.google_workspace import google_request, mailbox, plain_text_body, setting

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024


def gmail_account() -> str:
    return setting("GOOGLE_DEMO_EMAIL").casefold()


def find_threads(email: str, page_token: str | None) -> dict:
    params = {"q": f"{{from:{email} to:{email}}}", "maxResults": "15"}
    if page_token:
        params["pageToken"] = page_token
    response = google_request(
        "GET", f"{GMAIL_USER_URL}/threads", "Could not search Gmail for this vendor.", params=params,
    )
    try:
        data = response.json()
        return {
            "items": [{"id": row["id"], "snippet": row.get("snippet", "")} for row in data.get("threads", [])],
            "next_page_token": data.get("nextPageToken"),
        }
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned unreadable search results.") from error


def attachment_parts(part: dict) -> list[dict]:
    attachments = []
    body = part.get("body", {})
    if part.get("filename") and body.get("attachmentId"):
        attachments.append({
            "id": body["attachmentId"], "name": part["filename"], "mime_type": part.get("mimeType", ""),
            "size": body.get("size", 0),
        })
    for subpart in part.get("parts", []):
        attachments.extend(attachment_parts(subpart))
    return attachments


def read_thread(thread_id: str, vendor_email: str, account: str) -> list[dict]:
    response = google_request(
        "GET", f"{GMAIL_USER_URL}/threads/{quote(thread_id, safe='')}",
        "Could not load this Gmail conversation.", params={"format": "full"},
    )
    result = []
    participants = set()
    try:
        for message in response.json()["messages"]:
            labels = message.get("labelIds", [])
            if "DRAFT" in labels:
                continue
            payload = message["payload"]
            headers = {entry["name"].casefold(): entry["value"] for entry in payload.get("headers", [])}
            participants.update(address.casefold() for _, address in getaddresses(
                [headers.get(name, "") for name in ("from", "to", "cc", "bcc")]
            ))
            senders = {address.casefold() for _, address in getaddresses([headers.get("from", "")])}
            result.append({
                "provider_id": message["id"],
                "internet_message_id": headers.get("message-id"),
                "direction": "outbound" if account in senders or "SENT" in labels else "inbound",
                "sender": headers.get("from", ""),
                "subject": headers.get("subject", ""),
                "body": plain_text_body(payload) or message.get("snippet", ""),
                "sent_at": datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC),
                "attachments": attachment_parts(payload),
            })
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned an unreadable conversation.") from error
    if vendor_email.casefold() not in participants:
        raise HTTPException(status_code=422, detail="Choose a Gmail conversation involving this vendor.")
    return result


def send_payload(delivery: dict, documents: list[dict], parent: dict | None) -> dict[str, str]:
    if sum(len(document["content"]) for document in documents) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=413, detail="Gmail attachments must total 25 MB or less.")
    try:
        message = EmailMessage(policy=SMTP)
        message["From"] = mailbox("GOOGLE_DEMO_EMAIL")
        message["To"] = Address(addr_spec=delivery["recipient"])
        message["Subject"] = parent["subject"] if parent else delivery["subject"]
        message["Message-ID"] = delivery["internet_message_id"]
        if parent:
            message["In-Reply-To"] = parent["internet_message_id"]
            message["References"] = parent["internet_message_id"]
        message.set_content(delivery["body"])
        for document in documents:
            message.add_attachment(document["content"], maintype="application", subtype="pdf", filename=document["filename"])
        raw = message.as_bytes()
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Review the recipient, subject, and filenames before sending.") from error
    return {"raw": base64.urlsafe_b64encode(raw).decode("ascii")}


def send_message(payload: dict[str, str]) -> dict:
    failure = "Gmail did not confirm delivery. The worker will check Sent for this message."
    response = google_request("POST", f"{GMAIL_USER_URL}/messages/send", failure, payload=payload)
    try:
        sent = response.json()
        return {"provider_id": sent["id"], "thread_id": sent["threadId"]}
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail=failure) from error


def find_sent(internet_message_id: str) -> dict | None:
    response = google_request(
        "GET", f"{GMAIL_USER_URL}/messages", "Could not check Gmail Sent for this delivery.",
        params={"q": f"in:sent rfc822msgid:{internet_message_id.strip('<>')}", "maxResults": "1"},
    )
    try:
        sent = next(iter(response.json().get("messages", [])), None)
        if sent:
            return {"provider_id": sent["id"], "thread_id": sent["threadId"]}
        return None
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned unreadable delivery results.") from error


def download_attachment(message_id: str, attachment_id: str) -> bytes:
    response = google_request(
        "GET", f"{GMAIL_USER_URL}/messages/{quote(message_id, safe='')}/attachments/{quote(attachment_id, safe='')}",
        "Could not fetch this Gmail attachment.",
    )
    try:
        encoded = response.json()["data"]
        return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned an unreadable attachment.") from error
