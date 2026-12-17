import base64
from datetime import UTC, datetime
from email.errors import HeaderParseError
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
            # Skip absent headers: strict getaddresses returns [("", "")] for the whole list if any value is empty.
            participants.update(address.casefold() for _, address in getaddresses(
                [headers[name] for name in ("from", "to", "cc", "bcc") if headers.get(name)]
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


def send_payload(
    delivery: dict, documents: list[dict], parent: dict | None, *, vendor_sender: str | None = None,
) -> dict[str, str]:
    if sum(len(document["content"]) for document in documents) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=413, detail="Gmail attachments must total 25 MB or less.")
    try:
        message = EmailMessage(policy=SMTP)
        message["From"] = Address(addr_spec=vendor_sender) if vendor_sender else mailbox("GOOGLE_DEMO_EMAIL")
        message["To"] = Address(addr_spec=delivery["recipient"])
        message["Subject"] = parent["subject"] if parent else delivery["subject"]
        message["Message-ID"] = delivery["internet_message_id"]
        if parent:
            message["In-Reply-To"] = parent["internet_message_id"]
            references = (parent.get("references") or "").split()
            message["References"] = " ".join([*references, parent["internet_message_id"]])
        if vendor_sender:
            message["Auto-Submitted"] = "auto-replied"
        message.set_content(delivery["body"])
        for document in documents:
            message.add_attachment(document["content"], maintype="application", subtype="pdf", filename=document["filename"])
        raw = message.as_bytes()
    except (HeaderParseError, ValueError) as error:
        raise HTTPException(status_code=422, detail="Review the recipient, subject, and filenames before sending.") from error
    return {"raw": base64.urlsafe_b64encode(raw).decode("ascii")}


def send_message(payload: dict[str, str], *, vendor_mailbox: bool = False) -> dict:
    failure = "Gmail did not confirm delivery. The worker will check Sent for this message."
    response = google_request(
        "POST", f"{GMAIL_USER_URL}/messages/send", failure, payload=payload, vendor_mailbox=vendor_mailbox,
    )
    try:
        sent = response.json()
        return {"provider_id": sent["id"], "thread_id": sent["threadId"]}
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail=failure) from error


def find_message(internet_message_id: str, *, vendor_mailbox: bool, sent_only: bool = False) -> dict | None:
    query = f"rfc822msgid:{internet_message_id.strip('<>')}"
    failure = "Could not find the buyer message in the demo vendor inbox."
    if sent_only:
        query = f"in:sent {query}"
        failure = "Could not check Gmail Sent for this delivery."
    response = google_request(
        "GET", f"{GMAIL_USER_URL}/messages", failure,
        params={"q": query, "maxResults": "1"}, vendor_mailbox=vendor_mailbox,
    )
    try:
        sent = next(iter(response.json().get("messages", [])), None)
        if sent:
            return {"provider_id": sent["id"], "thread_id": sent["threadId"]}
        return None
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned unreadable delivery results.") from error


def find_sent(internet_message_id: str, *, vendor_mailbox: bool = False) -> dict | None:
    return find_message(internet_message_id, vendor_mailbox=vendor_mailbox, sent_only=True)


def require_send_as(alias: str) -> None:
    response = google_request("GET", f"{GMAIL_USER_URL}/settings/sendAs", "Could not check Gmail Send mail as.")
    try:
        verified = any(row["sendAsEmail"].casefold() == alias and row.get("verificationStatus") == "accepted"
                       for row in response.json()["sendAs"])
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned unreadable Send mail as settings.") from error
    if not verified:
        raise HTTPException(status_code=503, detail="Verify the demo alias in Gmail's Send mail as settings.")


def reply_parent(provider_id: str) -> dict:
    response = google_request(
        "GET", f"{GMAIL_USER_URL}/messages/{quote(provider_id, safe='')}", "Could not load the Gmail reply headers.",
        params={"format": "metadata"},
    )
    try:
        headers = {entry["name"].casefold(): entry["value"] for entry in response.json()["payload"]["headers"]}
        return {"subject": headers["subject"], "internet_message_id": headers["message-id"],
                "references": headers.get("references")}
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=502, detail="Gmail returned unreadable reply headers.") from error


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
