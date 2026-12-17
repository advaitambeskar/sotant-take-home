import os
from datetime import UTC, datetime, timedelta
from email.utils import getaddresses
from uuid import uuid4

from fastapi import HTTPException
from psycopg import Connection
from psycopg.types.json import Jsonb

from backend import contract_signature as signature
from backend import project_demo_replies as demo_replies
from backend import project_mail as mail
from backend import project_negotiations as negotiations
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend import vendor_simulator as simulator
from backend.vendor_store import connect

REMINDER_DELAY = timedelta(hours=72)


def queue_reply(db: Connection, record: dict, message: dict, *, buyer_sent_at: datetime | None = None) -> None:
    if record["closed_at"] or message["direction"] != "inbound":
        return
    if not record["outreach_item_id"] and not os.getenv("OPENAI_API_KEY", "").strip() and not db.execute("""
        SELECT id FROM project_deliveries WHERE rfq_id = %s AND status = 'sent' LIMIT 1
    """, (record["id"],)).fetchone():
        return
    issue = db.execute("""
        SELECT id FROM project_rfq_issues WHERE rfq_id = %s AND sent_at <= %s
        ORDER BY sent_at DESC, id DESC LIMIT 1
    """, (record["id"], buyer_sent_at or message["sent_at"])).fetchone()
    if not issue:
        return
    sourcing.enqueue(db, record["project_id"], "analyze_reply", {"message_id": message["id"], "issue_id": issue["id"]},
                     rfq_id=record["id"], run_key=f"reply:{message['id']}")
    db.execute("""
        UPDATE project_drafts draft SET status = 'superseded', edit_version = edit_version + 1
        FROM project_runs run JOIN project_messages source ON source.id = (run.input->>'message_id')::bigint
        WHERE draft.run_id = run.id AND draft.rfq_id = %s AND draft.kind = 'reply_follow_up'
        AND draft.status = 'ready' AND (source.sent_at, source.id) < (%s, %s)
    """, (record["id"], message["sent_at"], message["id"]))


def ingest(db: Connection, record: dict, account: str, thread_id: str, messages: list[dict]) -> dict:
    imported = 0
    demo = demo_replies.match_incoming(db, record["id"], account, thread_id, messages)
    for row in sorted(messages, key=lambda message: message["sent_at"]):
        demo_reply = demo.get(row.get("internet_message_id"))
        if demo_reply:
            senders = [address.casefold() for _, address in getaddresses([row["sender"]])]
            if senders != [demo_reply["vendor_email"]]:
                demo_reply = None
            elif demo_reply["imported_id"] not in (None, row["provider_id"]):
                continue
        direction = "inbound" if demo_reply else row["direction"]
        message = db.execute("""
            INSERT INTO project_messages (rfq_id, provider_account, provider_id, direction, sender, subject,
                                          body, sent_at, attachments, internet_message_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (rfq_id, provider_account, provider_id) DO UPDATE
            SET attachments = EXCLUDED.attachments, internet_message_id = EXCLUDED.internet_message_id
            WHERE project_messages.attachments IS DISTINCT FROM EXCLUDED.attachments
               OR project_messages.internet_message_id IS DISTINCT FROM EXCLUDED.internet_message_id
            RETURNING *
        """, (record["id"], account, row["provider_id"], direction, row["sender"], row["subject"],
              row["body"], row["sent_at"], Jsonb(row["attachments"]), row.get("internet_message_id"))).fetchone()
        if message:
            imported += 1
            if demo_reply:
                demo_reply["imported_id"] = row["provider_id"]
            if demo_reply and demo_reply["contract_id"]:
                signature.queue_reply(db, record, message, demo_reply["delivery_id"])
            else:
                queue_reply(db, record, message, buyer_sent_at=demo_reply["attempted_at"] if demo_reply else None)
    db.execute("""
        UPDATE project_rfqs SET gmail_account = %s, gmail_thread_id = %s, refreshed_at = now(), mail_error = NULL,
            next_mail_check = now() + interval '1 minute' WHERE id = %s
    """, (account, thread_id, record["id"]))
    return {"imported": imported}


def queue_delivery(
    db: Connection, record: dict, *, account: str, subject: str, body: str, items: list[dict],
    draft_id: int | None = None, reminder_issue_id: int | None = None,
    attachment_version_ids: list[int] | None = None,
    contract_id: int | None = None, contract_version: int | None = None, queued_by: str | None = None,
) -> dict:
    conflict = "(contract_id, contract_version)" if contract_id else "(draft_id)"
    return db.execute(f"""
        INSERT INTO project_deliveries
            (rfq_id, draft_id, reminder_issue_id, account, recipient, internet_message_id, subject, body, items,
             attachment_version_ids, contract_id, contract_version, queued_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT {conflict} DO UPDATE SET status = 'queued', next_check = now(), error = NULL,
            subject = EXCLUDED.subject, body = EXCLUDED.body, items = EXCLUDED.items,
            attachment_version_ids = EXCLUDED.attachment_version_ids, queued_by = EXCLUDED.queued_by,
            account = EXCLUDED.account, recipient = EXCLUDED.recipient, attempted_at = NULL
        WHERE project_deliveries.status IN ('failed', 'cancelled')
        RETURNING id, status
    """, (record["id"], draft_id, reminder_issue_id, account, record["contact_email"],
          f"<{uuid4().hex}@sotant.local>", subject, body, Jsonb(items),
          Jsonb(attachment_version_ids) if attachment_version_ids is not None else None,
          contract_id, contract_version, queued_by)).fetchone()


def draft_attachments(db: Connection, project_id: int, specs: list[dict], supplemental_ids: list[int]) -> tuple[list[int], list[int]]:
    pinned = dict.fromkeys(version_id for spec in specs for version_id in spec["document_version_ids"])
    supplements = [version_id for version_id in dict.fromkeys(supplemental_ids) if version_id not in pinned]
    ids = [*pinned, *supplements]
    files = db.execute("""
        SELECT octet_length(v.content) AS size_bytes FROM project_document_versions v
        JOIN project_documents d ON d.id = v.document_id
        WHERE d.project_id = %s AND v.id = ANY(%s::bigint[])
    """, (project_id, ids)).fetchall()
    if len(files) != len(ids):
        raise HTTPException(status_code=404, detail="An attached PDF version was not found in this project.")
    if sum(file["size_bytes"] for file in files) > mail.MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=413, detail="Gmail attachments must total 25 MB or less.")
    return supplements, ids


def reminder_source(db: Connection, record: dict) -> dict | None:
    # A reminder belongs to the initial app-sent RFQ and stops as soon as correspondence moves on.
    return db.execute("""
        SELECT issue.id, issue.sent_at, delivery.subject, delivery.body, delivery.items
        FROM project_rfq_issues issue
        JOIN project_drafts draft ON draft.id = issue.draft_id AND draft.kind = 'rfq_draft'
        JOIN project_deliveries delivery ON delivery.draft_id = draft.id AND delivery.status = 'sent'
        WHERE issue.rfq_id = %s AND NOT EXISTS (
            SELECT FROM project_rfq_issue_items ii JOIN contracts c ON c.item_id = ii.item_id
            WHERE ii.issue_id = issue.id AND c.status <> 'cancelled'
        ) AND NOT EXISTS (
            SELECT 1 FROM project_rfq_issues other WHERE other.rfq_id = issue.rfq_id AND other.id <> issue.id
        ) AND NOT EXISTS (
            SELECT 1 FROM project_messages m WHERE m.rfq_id = issue.rfq_id
            AND (m.sent_at > issue.sent_at OR (m.sent_at = issue.sent_at AND m.direction = 'inbound'))
            AND m.id IS DISTINCT FROM issue.message_id
        )
    """, (record["id"],)).fetchone()


def queue_reminder(db: Connection, record: dict) -> None:
    source = reminder_source(db, record)
    if (not source or source["sent_at"] + REMINDER_DELAY > datetime.now(UTC)
            or not sourcing.draft_is_current(db, {"kind": "rfq_draft", "rfq_id": record["id"],
                                                 "input": {"items": source["items"]}})
            or db.execute("SELECT id FROM project_deliveries WHERE reminder_issue_id = %s",
                          (source["id"],)).fetchone()):
        return
    queue_delivery(db, record, account=record["gmail_account"], subject=source["subject"], items=source["items"],
                   body="I’m following up on the request for quotation below. Please let us know if you can quote.\n\n"
                        + source["body"], reminder_issue_id=source["id"])


def poll_thread(database_url: str, account: str) -> bool:
    with connect(database_url) as db:
        target = db.execute("""
            WITH candidate AS (
                SELECT r.id FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
                WHERE r.closed_at IS NULL AND r.gmail_account = %s AND r.gmail_thread_id IS NOT NULL
                AND right(lower(trim(v.contact_email)), 8) <> '.invalid'
                AND (next_mail_check IS NULL OR next_mail_check <= now())
                ORDER BY next_mail_check NULLS FIRST, r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
            ) UPDATE project_rfqs r SET next_mail_check = now() + interval '1 minute'
            FROM candidate WHERE r.id = candidate.id RETURNING r.id, r.project_id
        """, (account,)).fetchone()
        if target:
            target = sourcing.rfq(db, target["project_id"], target["id"])
    if not target:
        return False
    try:
        messages = mail.read_thread(target["gmail_thread_id"], target["contact_email"], account)
    except HTTPException as error:
        with connect(database_url) as db:
            db.execute("UPDATE project_rfqs SET mail_error = %s WHERE id = %s", (error.detail, target["id"]))
        return True
    with connect(database_url) as db:
        store.project(db, target["project_id"], lock=True)
        record = sourcing.rfq(db, target["project_id"], target["id"])
        if not record["closed_at"]:
            ingest(db, record, account, target["gmail_thread_id"], messages)
            queue_reminder(db, record)
    return True


def delivery_payload(db: Connection, record: dict, delivery: dict) -> dict | None:
    thread_id = record["gmail_thread_id"]
    parent = None
    if thread_id:
        messages = mail.read_thread(thread_id, delivery["recipient"], delivery["account"])
        ingest(db, record, delivery["account"], thread_id, messages)
        parent = next((message for message in reversed(sorted(messages, key=lambda row: row["sent_at"]))
                       if message["internet_message_id"]), None)
        if not parent:
            raise HTTPException(status_code=422, detail="Gmail could not find the original message for this reply.")
    draft = sourcing.draft(db, record["project_id"], delivery["draft_id"]) if delivery["draft_id"] else None
    if draft:
        if draft["status"] != "ready" or not sourcing.draft_is_current(db, draft):
            return None
    elif delivery["contract_id"]:
        if not parent or not signature.delivery_is_current(db, delivery):
            return None
    else:
        source = reminder_source(db, record)
        if (not source or source["id"] != delivery["reminder_issue_id"] or not parent
                or not sourcing.draft_is_current(db, {"kind": "rfq_draft", "rfq_id": record["id"],
                                                     "input": {"items": delivery["items"]}})):
            return None
    ids = delivery["attachment_version_ids"]
    if ids is None and (not draft or draft["kind"] != "reply_follow_up"):
        # Older delivery snapshots can contain PDFs inferred from requirement citations.
        specs = sourcing.approved_specs(db, record["project_id"], [item["revision_id"] for item in delivery["items"]])
        ids = list(dict.fromkeys(version_id for spec in specs for version_id in spec["document_version_ids"]))
    documents = [store.document_version(db, record["project_id"], version_id, content=True) for version_id in ids or []]
    payload = mail.send_payload(delivery, documents, parent)
    if thread_id:
        delivery["subject"] = parent["subject"]
        payload["threadId"] = thread_id
    return payload


def confirm_delivery(
    database_url: str, delivery: dict, sent: dict, *, demo_config: demo_replies.Config | None = None,
) -> None:
    with connect(database_url) as db:
        project_id, rfq_id = delivery["project_id"], delivery["rfq_id"]
        store.project(db, project_id, lock=True)
        confirmed = db.execute("""
            UPDATE project_deliveries SET status = 'sent', error = NULL
            WHERE id = %s AND status = 'sending' RETURNING id
        """, (delivery["id"],)).fetchone()
        if not confirmed:
            return
        record = sourcing.rfq(db, project_id, rfq_id)
        message = db.execute("""
            INSERT INTO project_messages (rfq_id, provider_account, provider_id, direction, sender, subject, body,
                                          sent_at, internet_message_id)
            VALUES (%s, %s, %s, 'outbound', %s, %s, %s, %s, %s)
            ON CONFLICT (rfq_id, provider_account, provider_id)
            DO UPDATE SET internet_message_id = EXCLUDED.internet_message_id RETURNING *
        """, (rfq_id, delivery["account"], sent["provider_id"], delivery["account"], delivery["subject"],
              delivery["body"], delivery["attempted_at"], delivery["internet_message_id"])).fetchone()
        draft = None
        if delivery["draft_id"]:
            draft = sourcing.draft(db, project_id, delivery["draft_id"])
            if draft["kind"] in ("rfq_draft", "follow_up") and draft["status"] != "sent":
                # A confirmed send belongs in history even if an RFQ was closed while Gmail was processing it.
                sourcing.record_issue(db, {**record, "closed_at": None}, [item["revision_id"] for item in delivery["items"]],
                                      sent_at=None, message_id=message["id"], draft_id=draft["id"])
            db.execute("UPDATE project_drafts SET status = 'sent', edit_version = edit_version + 1 WHERE id = %s",
                       (draft["id"],))
            if draft["kind"] == "rfq_draft":
                negotiations.open_for_delivery(db, record, delivery["items"])
            if demo_config and draft["kind"] != "regret" and (draft["kind"] != "negotiation" or negotiations.expects_reply(db, draft)):
                demo_replies.enqueue(db, demo_config, record, delivery, sent, draft["kind"])
        if delivery["contract_id"]:
            local = simulator.is_local(record)
            signature.confirm_delivery(db, record, delivery, message, local=local)
            if demo_config and not local:
                demo_replies.enqueue(db, demo_config, record, delivery, sent, "contract_signature")
        else:
            negotiations.queue_simulated_reply(db, record, delivery, draft)
        db.execute("""
            UPDATE project_rfqs SET gmail_account = %s, gmail_thread_id = %s, next_mail_check = now()
            WHERE id = %s
        """, (delivery["account"], sent["thread_id"], rfq_id))
        if not record["closed_at"]:
            sourcing.queue_followup(db, project_id, rfq_id)


def recover_local_replies(database_url: str) -> int:
    """Move undeliverable RFQs previously sent through Gmail to the local simulator."""
    recovered = 0
    with connect(database_url) as db:
        candidates = db.execute("""
            SELECT r.id, r.project_id FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
            WHERE r.closed_at IS NULL AND r.gmail_thread_id IS NOT NULL
              AND right(lower(trim(v.contact_email)), 8) = '.invalid'
              AND NOT EXISTS (SELECT 1 FROM project_messages WHERE rfq_id = r.id AND direction = 'inbound')
              AND NOT EXISTS (SELECT 1 FROM project_runs WHERE rfq_id = r.id AND kind = 'vendor_reply')
            ORDER BY r.project_id, r.id
        """).fetchall()
        for target in candidates:
            store.project(db, target["project_id"], lock=True)
            record = sourcing.rfq(db, target["project_id"], target["id"])
            if record["closed_at"] or not simulator.is_local(record) or not record["gmail_thread_id"]:
                continue
            delivery = db.execute("""
                SELECT d.* FROM project_deliveries d JOIN project_drafts draft ON draft.id = d.draft_id
                WHERE d.rfq_id = %s AND d.status = 'sent' AND draft.kind = 'rfq_draft'
                  AND lower(d.recipient) = lower(%s)
                  AND NOT EXISTS (SELECT 1 FROM project_messages WHERE rfq_id = d.rfq_id AND direction = 'inbound')
                ORDER BY d.id DESC LIMIT 1
            """, (record["id"], record["contact_email"])).fetchone()
            if not delivery:
                continue
            negotiations.open_for_delivery(db, record, delivery["items"])
            draft = sourcing.draft(db, record["project_id"], delivery["draft_id"])
            negotiations.queue_simulated_reply(db, record, delivery, draft)
            db.execute("""
                UPDATE project_rfqs SET gmail_thread_id = NULL, next_mail_check = NULL, mail_error = NULL
                WHERE id = %s
            """, (record["id"],))
            recovered += 1
    return recovered


def process_delivery(database_url: str, account: str, *, demo_config: demo_replies.Config | None = None) -> bool:
    with connect(database_url) as db:
        candidate = db.execute("""
            SELECT d.id, d.rfq_id, r.project_id FROM project_deliveries d
            JOIN project_rfqs r ON r.id = d.rfq_id JOIN vendors v ON v.id = r.vendor_id
            WHERE ((d.account = %s AND d.account <> '') OR d.account = '' OR right(lower(trim(v.contact_email)), 8) = '.invalid')
              AND d.status IN ('queued', 'sending') AND d.next_check <= now()
            ORDER BY d.next_check, d.id LIMIT 1
        """, (account,)).fetchone()
        if not candidate:
            return False
        store.project(db, candidate["project_id"], lock=True)
        delivery = db.execute("""
            SELECT * FROM project_deliveries WHERE id = %s AND status IN ('queued', 'sending') AND next_check <= now()
        """, (candidate["id"],)).fetchone()
        if not delivery:
            return False
        delivery["project_id"] = candidate["project_id"]
        payload = None
        record = sourcing.rfq(db, candidate["project_id"], candidate["rfq_id"])
        local = simulator.is_local(record)
        # Never redirect a queued real email after someone edits the vendor contact.
        if simulator.is_local({"contact_email": delivery["recipient"]}) != local:
            db.execute("""
                UPDATE project_deliveries SET status = 'failed', error = 'Vendor email changed. Review and retry this draft.'
                WHERE id = %s AND status = 'queued'
            """, (delivery["id"],))
            if delivery["status"] == "queued":
                return True
            local = simulator.is_local({"contact_email": delivery["recipient"]})
        if local and delivery["status"] == "queued":
            draft = sourcing.draft(db, record["project_id"], delivery["draft_id"]) if delivery["draft_id"] else None
            if (record["closed_at"] or (draft and (draft["status"] != "ready" or not sourcing.draft_is_current(db, draft)))
                    or (delivery["contract_id"] and not signature.delivery_is_current(db, delivery))):
                db.execute("UPDATE project_deliveries SET status = 'cancelled' WHERE id = %s", (delivery["id"],))
                return True
        elif delivery["status"] == "queued":
            try:
                if not record["closed_at"]:
                    payload = delivery_payload(db, record, delivery)
            except HTTPException as error:
                status = "queued" if error.status_code >= 500 and delivery["reminder_issue_id"] else "failed"
                db.execute("""
                    UPDATE project_deliveries SET status = %s, error = %s, next_check = now() + interval '1 minute'
                    WHERE id = %s
                """, (status, error.detail, delivery["id"]))
                return True
            if payload is None:
                db.execute("UPDATE project_deliveries SET status = 'cancelled' WHERE id = %s", (delivery["id"],))
                return True
            db.execute("UPDATE project_deliveries SET subject = %s WHERE id = %s",
                       (delivery["subject"], delivery["id"]))
        delivery["attempted_at"] = db.execute("""
            UPDATE project_deliveries SET status = 'sending', next_check = now() + interval '2 minutes',
                attempted_at = COALESCE(attempted_at, clock_timestamp()) WHERE id = %s RETURNING attempted_at
        """, (delivery["id"],)).fetchone()["attempted_at"]
    if local:
        # Local demo vendors live on .invalid addresses: the simulated vendor reads a local mailbox instead of Gmail.
        confirm_delivery(database_url, delivery, {"provider_id": f"local:{delivery['id']}", "thread_id": None},
                         demo_config=demo_config)
        return True
    # Commit the intent before contacting Gmail. An ambiguous send is reconciled against Sent.
    try:
        sent = mail.send_message(payload) if payload else mail.find_sent(delivery["internet_message_id"])
    except HTTPException as error:
        status = "failed" if payload and error.status_code in (403, 404, 503) else "sending"
        with connect(database_url) as db:
            db.execute("UPDATE project_deliveries SET status = %s, error = %s WHERE id = %s",
                       (status, error.detail, delivery["id"]))
    else:
        if sent:
            confirm_delivery(database_url, delivery, sent, demo_config=demo_config)
        elif not payload:
            with connect(database_url) as db:
                db.execute("""
                    UPDATE project_deliveries SET error = 'Waiting for Gmail to confirm delivery.' WHERE id = %s
                """, (delivery["id"],))
    return True
