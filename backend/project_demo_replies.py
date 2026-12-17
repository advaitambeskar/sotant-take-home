import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from random import choice
from uuid import uuid4

from fastapi import HTTPException
from psycopg import Connection

from backend import contract_signature as signature
from backend import project_mail as mail
from backend import project_negotiations as negotiations
from backend import project_store as store
from backend.vendor_store import connect

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
CONFIRMATION_WINDOW = timedelta(minutes=5)
REPLY_ID_SUFFIX = "@demo.sotant.local>"
SCENARIOS = {
    "complete_quote": "Quote the unit price, lead time, and warranty.",
    "partial_quote": "Quote the unit price and lead time, and say that the warranty is still being confirmed.",
    "clarification": "Ask one specific question about an open technical or ordering detail before quoting.",
    "decline": "Politely decline to quote because the request is outside your current supply capacity.",
}


@dataclass(frozen=True)
class Config:
    mode: str
    vendor_email: str


def load_config(buyer_email: str) -> Config | None:
    mode = os.getenv("DEMO_VENDOR_MODE", "off").strip().casefold() or "off"
    if mode == "off":
        return None
    if mode not in ("alias", "mailbox"):
        raise ValueError("Set DEMO_VENDOR_MODE to off, alias, or mailbox.")
    vendor_email = os.getenv("DEMO_VENDOR_EMAIL", "").strip().casefold()
    try:
        buyer = Address(addr_spec=buyer_email)
        vendor = Address(addr_spec=vendor_email)
    except (HeaderParseError, ValueError) as error:
        raise ValueError("Set GOOGLE_DEMO_EMAIL and DEMO_VENDOR_EMAIL to single Gmail addresses.") from error
    if buyer.domain != "gmail.com" or vendor.domain != "gmail.com":
        raise ValueError("Set GOOGLE_DEMO_EMAIL and DEMO_VENDOR_EMAIL to Gmail addresses.")
    vendor_name, _, tag = vendor.username.partition("+")
    same_mailbox = buyer.username.replace(".", "") == vendor_name.replace(".", "")
    if "+" in buyer.username:
        raise ValueError("Set GOOGLE_DEMO_EMAIL to the buyer's primary Gmail address.")
    if mode == "alias" and (not same_mailbox or not tag):
        raise ValueError("Set DEMO_VENDOR_EMAIL to a plus address for the buyer's Gmail account.")
    if mode == "mailbox" and (same_mailbox or tag):
        raise ValueError("Set DEMO_VENDOR_EMAIL to the primary address of a separate Gmail inbox.")
    return Config(mode, vendor_email)


def enqueue(db: Connection, config: Config, record: dict, delivery: dict, sent: dict, draft_kind: str) -> None:
    if (record["closed_at"] or delivery["recipient"].casefold() != config.vendor_email
            or draft_kind not in ("rfq_draft", "follow_up", "reply_follow_up", "negotiation", "contract_signature")):
        return
    eligible = ("contract_signature",) if draft_kind == "contract_signature" else tuple(SCENARIOS)
    if draft_kind == "reply_follow_up":
        eligible = ("complete_quote", "partial_quote", "clarification")
    db.execute("""
        INSERT INTO project_demo_replies
            (delivery_id, rfq_id, buyer_thread_id, buyer_provider_id, vendor_email, mode, scenario, internet_message_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (delivery_id) DO NOTHING
    """, (delivery["id"], record["id"], sent["thread_id"], sent["provider_id"], config.vendor_email, config.mode,
          choice(eligible), f"<{uuid4().hex}{REPLY_ID_SUFFIX}"))


def match_incoming(db: Connection, rfq_id: int, account: str, thread_id: str, messages: list[dict]) -> dict:
    message_ids = [row["internet_message_id"] for row in messages
                   if (row.get("internet_message_id") or "").endswith(REPLY_ID_SUFFIX)]
    if not message_ids:
        return {}
    rows = db.execute("""
        SELECT reply.internet_message_id, reply.vendor_email, delivery.attempted_at, delivery.contract_id, reply.delivery_id,
               imported.provider_id AS imported_id
        FROM project_demo_replies reply JOIN project_deliveries delivery ON delivery.id = reply.delivery_id
        LEFT JOIN project_messages imported ON imported.rfq_id = reply.rfq_id
            AND imported.provider_account = delivery.account AND imported.internet_message_id = reply.internet_message_id
        WHERE reply.rfq_id = %s AND delivery.account = %s AND reply.buyer_thread_id = %s
            AND reply.send_started_at IS NOT NULL AND reply.internet_message_id = ANY(%s)
    """, (rfq_id, account, thread_id, message_ids)).fetchall()
    return {row["internet_message_id"]: row for row in rows}


def claim(database_url: str, account: str, config: Config) -> dict | None:
    with connect(database_url) as db:
        return db.execute("""
            WITH candidate AS (
                SELECT reply.delivery_id
                FROM project_demo_replies reply JOIN project_deliveries delivery ON delivery.id = reply.delivery_id
                WHERE reply.status IN ('queued', 'sending') AND reply.next_check <= now()
                    AND delivery.account = %s AND reply.vendor_email = %s AND reply.mode = %s
                    AND NOT EXISTS (
                        SELECT 1 FROM project_demo_replies earlier
                        WHERE earlier.rfq_id = reply.rfq_id AND earlier.status IN ('queued', 'sending')
                            AND earlier.vendor_email = reply.vendor_email AND earlier.mode = reply.mode
                            AND (earlier.created_at, earlier.delivery_id) < (reply.created_at, reply.delivery_id)
                    )
                ORDER BY reply.next_check, reply.delivery_id LIMIT 1 FOR UPDATE OF reply SKIP LOCKED
            )
            UPDATE project_demo_replies reply SET attempt = reply.attempt + 1,
                next_check = now() + interval '3 minutes'
            FROM candidate, project_deliveries delivery, project_rfqs rfq
            WHERE reply.delivery_id = candidate.delivery_id AND delivery.id = reply.delivery_id AND rfq.id = reply.rfq_id
            RETURNING reply.*, delivery.account AS buyer_email, delivery.body AS buyer_body,
                rfq.project_id, rfq.closed_at
        """, (account, config.vendor_email, config.mode)).fetchone()


def finish(database_url: str, job: dict, status: str, error: str | None = None, *, delay: int = 0) -> None:
    with connect(database_url) as db:
        updated = db.execute("""
            UPDATE project_demo_replies SET status = %s, error = %s, next_check = now() + make_interval(secs => %s)
            WHERE delivery_id = %s AND attempt = %s AND status IN ('queued', 'sending')
            RETURNING rfq_id
        """, (status, error, delay, job["delivery_id"], job["attempt"])).fetchone()
        if updated and status == "sent":
            db.execute("""
                UPDATE project_rfqs SET next_mail_check = now()
                WHERE id = %s AND gmail_account = %s AND gmail_thread_id = %s AND closed_at IS NULL
            """, (job["rfq_id"], job["buyer_email"], job["buyer_thread_id"]))
    if updated and status in ("failed", "unconfirmed"):
        logger.warning("Demo vendor reply for delivery %s is %s. %s", job["delivery_id"], status, error)


def generate(database_url: str, job: dict, write_reply: Callable[[str, str, str | None], str]) -> str | None:
    with connect(database_url) as db:
        if job["scenario"] == "contract_signature":
            body = signature.simulated_reply(db, job["delivery_id"])
            if not body:
                finish(database_url, job, "cancelled")
                return None
            saved = db.execute("""
                UPDATE project_demo_replies SET body = %s
                WHERE delivery_id = %s AND attempt = %s AND status = 'queued' RETURNING body
            """, (body, job["delivery_id"], job["attempt"])).fetchone()
            return saved["body"] if saved else None
        if db.execute("SELECT id FROM negotiations WHERE rfq_id = %s LIMIT 1", (job["rfq_id"],)).fetchone():
            return generate_negotiated(database_url, db, job)
        previous = db.execute("""
            SELECT body FROM project_demo_replies
            WHERE rfq_id = %s AND vendor_email = %s AND status = 'sent'
                AND (created_at, delivery_id) < (%s, %s)
            ORDER BY created_at DESC, delivery_id DESC LIMIT 1
        """, (job["rfq_id"], job["vendor_email"], job["created_at"], job["delivery_id"])).fetchone()
    body = write_reply(SCENARIOS[job["scenario"]], job["buyer_body"], previous["body"] if previous else None).strip()
    if not body or len(body) > 2_000:
        raise ValueError("The demo vendor model must return a reply between 1 and 2,000 characters.")
    with connect(database_url) as db:
        saved = db.execute("""
            UPDATE project_demo_replies SET body = %s WHERE delivery_id = %s AND attempt = %s AND status = 'queued'
            RETURNING body
        """, (body, job["delivery_id"], job["attempt"])).fetchone()
    return saved["body"] if saved else None


def generate_negotiated(database_url: str, db: Connection, job: dict) -> str | None:
    """A negotiated RFQ gets the scenario simulator: code sets the vendor's position and the model only words it."""
    delivery = db.execute("SELECT draft_id FROM project_deliveries WHERE id = %s", (job["delivery_id"],)).fetchone()
    body = negotiations.simulated_reply(db, job["rfq_id"], job["delivery_id"], delivery["draft_id"])
    if not body:
        db.commit()
        finish(database_url, job, "cancelled")
        return None
    saved = db.execute("""
        UPDATE project_demo_replies SET body = %s, scenario = 'negotiated'
        WHERE delivery_id = %s AND attempt = %s AND status = 'queued' RETURNING body
    """, (body[:8_000], job["delivery_id"], job["attempt"])).fetchone()
    return saved["body"] if saved else None


def prepare_payload(job: dict, body: str) -> tuple[dict, str]:
    thread_id = job["buyer_thread_id"]
    parent = mail.reply_parent(job["buyer_provider_id"])
    if job["mode"] == "mailbox":
        original = mail.find_message(parent["internet_message_id"], vendor_mailbox=True)
        if not original:
            raise HTTPException(status_code=502, detail="Waiting for the buyer email in the demo vendor inbox.")
        thread_id = original["thread_id"]
    else:
        mail.require_send_as(job["vendor_email"])
    payload = mail.send_payload({
        "recipient": job["buyer_email"], "internet_message_id": job["internet_message_id"], "body": body,
    }, [], parent, vendor_sender=job["vendor_email"])
    return {**payload, "threadId": thread_id}, thread_id


def start_send(database_url: str, job: dict, thread_id: str) -> bool:
    with connect(database_url) as db:
        store.project(db, job["project_id"], lock=True)
        rfq = db.execute("SELECT closed_at, gmail_thread_id, gmail_account FROM project_rfqs WHERE id = %s",
                         (job["rfq_id"],)).fetchone()
        can_send = (not rfq["closed_at"] and rfq["gmail_thread_id"] == job["buyer_thread_id"]
                    and rfq["gmail_account"] == job["buyer_email"])
        if can_send and job["scenario"] == "contract_signature":
            can_send = signature.signature_context(db, job["delivery_id"]) is not None
        row = db.execute("""
            UPDATE project_demo_replies SET status = %s, next_check = now() + interval '1 minute',
                send_started_at = CASE WHEN %s THEN clock_timestamp() END, sender_thread_id = %s, error = NULL
            WHERE delivery_id = %s AND attempt = %s AND status = 'queued'
            RETURNING status
        """, ("sending" if can_send else "cancelled", can_send, thread_id, job["delivery_id"], job["attempt"])).fetchone()
    return bool(row and row["status"] == "sending")


def confirm_sent(database_url: str, job: dict, sent: dict, thread_id: str) -> None:
    if sent["thread_id"] == thread_id:
        finish(database_url, job, "sent")
    else:
        finish(database_url, job, "failed", "Gmail sent the vendor reply in a different conversation.")


def check_sent(database_url: str, job: dict) -> None:
    try:
        sent = mail.find_sent(job["internet_message_id"], vendor_mailbox=job["mode"] == "mailbox")
    except HTTPException:
        sent = None
    if sent:
        confirm_sent(database_url, job, sent, job["sender_thread_id"])
    elif datetime.now(UTC) - job["send_started_at"] >= CONFIRMATION_WINDOW:
        finish(database_url, job, "unconfirmed", "Gmail Sent did not confirm the vendor reply.")
    else:
        finish(database_url, job, "sending", delay=30)


def process_one(
    database_url: str, account: str, config: Config, write_reply: Callable[[str, str, str | None], str],
) -> bool:
    job = claim(database_url, account, config)
    if not job:
        return False
    if job["status"] == "sending":
        check_sent(database_url, job)
        return True
    if job["closed_at"]:
        finish(database_url, job, "cancelled")
        return True
    if job["attempt"] > MAX_ATTEMPTS:
        finish(database_url, job, "failed", "The reply worker stopped before preparing the Gmail send.")
        return True
    try:
        body = job["body"] or generate(database_url, job, write_reply)
        if body is None:
            return True
        payload, thread_id = prepare_payload(job, body)
    except (HTTPException, ValueError) as error:
        detail = str(error.detail) if isinstance(error, HTTPException) else str(error)
        retry = job["attempt"] < MAX_ATTEMPTS and (not isinstance(error, HTTPException) or error.status_code == 502)
        finish(database_url, job, "queued" if retry else "failed", detail, delay=10 * job["attempt"])
        return True
    if start_send(database_url, job, thread_id):
        try:
            sent = mail.send_message(payload, vendor_mailbox=job["mode"] == "mailbox")
        except HTTPException as error:
            if error.status_code in (403, 404, 503):
                finish(database_url, job, "failed", str(error.detail))
            else:
                finish(database_url, job, "sending", "Waiting for Gmail to confirm the vendor reply.", delay=30)
        else:
            confirm_sent(database_url, job, sent, thread_id)
    return True
