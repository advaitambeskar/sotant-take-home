from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, Field, StringConstraints

from backend import project_mail as mail
from backend import project_negotiations as negotiations
from backend import project_outreach as outreach
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend import vendor_simulator as simulator
from backend.project_documents import MAX_PDF_BYTES, save_pdf
from backend.personas import procurement_writes
from backend.projects import Db, EditVersion, Id, Input, RecordId, ShortText, Title

router = APIRouter(
    prefix="/api/projects/{project_id}", tags=["Project RFQs"], dependencies=[Depends(procurement_writes)],
)
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60_000)]


class RfqInput(Input):
    vendor_id: RecordId
    subject: Title
    deadline: date | None = None
    item_id: RecordId | None = None


class RfqStatus(Input):
    closed: bool


class SpecSelection(Input):
    revision_ids: Annotated[list[RecordId], Field(min_length=1, max_length=200)]


class SentInput(Input):
    message_id: RecordId | None = None
    sent_at: AwareDatetime | None = None


class IssueInput(SpecSelection, SentInput):
    pass


class SentDraftInput(EditVersion, SentInput):
    pass


class DraftEdit(EditVersion):
    subject: Title
    body: Text
    supplemental_document_version_ids: Annotated[list[RecordId], Field(max_length=200)] | None = None


class ManualMessage(Input):
    direction: Literal["inbound", "outbound"]
    subject: ShortText = ""
    sender: ShortText = ""
    body: Text
    sent_at: AwareDatetime


class ThreadInput(Input):
    thread_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


@router.post("/rfqs", status_code=201)
def create_rfq(project_id: Id, payload: RfqInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    if payload.item_id is not None:
        store.item(db, project_id, payload.item_id)
    store.required(db.execute("SELECT id FROM vendors WHERE id = %s", (payload.vendor_id,)).fetchone(), "Vendor")
    return db.execute("""
        INSERT INTO project_rfqs (project_id, vendor_id, subject, deadline, item_id) VALUES (%s, %s, %s, %s, %s)
        RETURNING *
    """, (project_id, payload.vendor_id, payload.subject, payload.deadline, payload.item_id)).fetchone()


@router.get("/rfqs/{rfq_id}")
def get_rfq(project_id: Id, rfq_id: Id, db: Db) -> dict:
    return {**sourcing.rfq_detail(db, sourcing.rfq(db, project_id, rfq_id)),
            "negotiations": negotiations.for_rfq(db, rfq_id)}


@router.patch("/rfqs/{rfq_id}")
def update_rfq(project_id: Id, rfq_id: Id, payload: RfqStatus, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    sourcing.rfq(db, project_id, rfq_id)
    record = db.execute("""
        UPDATE project_rfqs SET closed_at = CASE WHEN %s THEN COALESCE(closed_at, now()) ELSE NULL END
        WHERE id = %s RETURNING *
    """, (payload.closed, rfq_id)).fetchone()
    if payload.closed:
        db.execute("""
            UPDATE project_demo_replies SET status = 'cancelled' WHERE rfq_id = %s AND status = 'queued'
        """, (rfq_id,))
        db.execute("""
            UPDATE project_drafts SET status = 'superseded', edit_version = edit_version + 1
            WHERE rfq_id = %s AND status = 'ready'
        """, (rfq_id,))
        db.execute("""
            UPDATE project_runs SET status = 'superseded', lease_until = NULL, finished_at = now()
            WHERE rfq_id = %s AND kind IN ('follow_up', 'rfq_draft', 'negotiate', 'vendor_reply')
              AND status IN ('queued', 'running', 'failed')
        """, (rfq_id,))
    else:
        sourcing.queue_followup(db, project_id, rfq_id)
    return record


@router.post("/rfqs/{rfq_id}/issues", status_code=201)
def issue_rfq(project_id: Id, rfq_id: Id, payload: IssueInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    record = sourcing.rfq(db, project_id, rfq_id)
    issue = sourcing.record_issue(db, record, payload.revision_ids, sent_at=payload.sent_at, message_id=payload.message_id)
    sourcing.queue_followup(db, project_id, rfq_id)
    return issue


@router.post("/rfqs/{rfq_id}/draft", status_code=202)
def queue_rfq_draft(project_id: Id, rfq_id: Id, payload: SpecSelection, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    record = sourcing.rfq(db, project_id, rfq_id)
    if record["closed_at"]:
        raise HTTPException(status_code=409, detail="Reopen the RFQ before creating a draft.")
    specs = sourcing.approved_specs(db, project_id, payload.revision_ids, item_id=record["item_id"])
    if not sourcing.draft_is_current(db, {"rfq_id": rfq_id, "kind": "rfq_draft", "input": {"items": specs}}):
        raise HTTPException(status_code=409, detail="Choose the latest approved spec for each item.")
    db.execute("""
        UPDATE project_drafts SET status = 'superseded', edit_version = edit_version + 1
        WHERE rfq_id = %s AND status = 'ready' AND kind = 'rfq_draft'
    """, (rfq_id,))
    db.execute("""
        UPDATE project_runs SET status = 'superseded', lease_until = NULL, finished_at = now()
        WHERE rfq_id = %s AND kind = 'rfq_draft' AND status IN ('queued', 'running', 'failed')
    """, (rfq_id,))
    return sourcing.enqueue(db, project_id, "rfq_draft", {"items": specs}, rfq_id=rfq_id)


def editable_draft(db: Connection, project_id: int, draft_id: int, edit_version: int) -> dict:
    draft = sourcing.draft(db, project_id, draft_id)
    if draft["status"] != "ready" or draft["edit_version"] != edit_version:
        raise HTTPException(status_code=409, detail="This draft has changed. Reload the RFQ before continuing.")
    if db.execute("""
        SELECT id FROM project_deliveries WHERE draft_id = %s AND status IN ('queued', 'sending')
    """, (draft_id,)).fetchone():
        raise HTTPException(status_code=409, detail="Gmail delivery is in progress.")
    return draft


@router.put("/drafts/{draft_id}")
def edit_draft(project_id: Id, draft_id: Id, payload: DraftEdit, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    draft = editable_draft(db, project_id, draft_id, payload.edit_version)
    if not sourcing.draft_is_current(db, draft):
        raise HTTPException(status_code=409, detail="An item specification changed. Review the latest draft.")
    supplemental_ids = draft["supplemental_document_version_ids"]
    if payload.supplemental_document_version_ids is not None:
        specs = [] if draft["kind"] in ("reply_follow_up", "negotiation", "regret") else sourcing.approved_specs(
            db, project_id, [item["revision_id"] for item in draft["input"]["items"]],
        )
        supplemental_ids, _ = outreach.draft_attachments(db, project_id, specs, payload.supplemental_document_version_ids)
    return db.execute("""
        UPDATE project_drafts SET subject = %s, body = %s, supplemental_document_version_ids = %s,
            edit_version = edit_version + 1
        WHERE id = %s RETURNING *
    """, (payload.subject, payload.body, Jsonb(supplemental_ids), draft_id)).fetchone()


@router.post("/drafts/{draft_id}/dismiss")
def dismiss_draft(project_id: Id, draft_id: Id, payload: EditVersion, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    editable_draft(db, project_id, draft_id, payload.edit_version)
    return db.execute("""
        UPDATE project_drafts SET status = 'dismissed', edit_version = edit_version + 1
        WHERE id = %s RETURNING *
    """, (draft_id,)).fetchone()


@router.post("/drafts/{draft_id}/sent", status_code=201)
def draft_sent(project_id: Id, draft_id: Id, payload: SentDraftInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    draft = sourcing.draft(db, project_id, draft_id)
    if draft["status"] == "sent":
        return db.execute("SELECT * FROM project_rfq_issues WHERE draft_id = %s", (draft_id,)).fetchone()
    editable_draft(db, project_id, draft_id, payload.edit_version)
    if not sourcing.draft_is_current(db, draft):
        raise HTTPException(status_code=409, detail="An item specification changed. Record the revisions you actually sent in RFQ history.")
    if draft["kind"] in ("reply_follow_up", "negotiation", "regret"):
        raise HTTPException(status_code=409, detail="Send this clarification via Gmail or log the correspondence.")
    record = sourcing.rfq(db, project_id, draft["rfq_id"])
    issue = sourcing.record_issue(
        db, record, [item["revision_id"] for item in draft["input"]["items"]],
        sent_at=payload.sent_at, message_id=payload.message_id, draft_id=draft_id,
    )
    db.execute("UPDATE project_drafts SET status = 'sent', edit_version = edit_version + 1 WHERE id = %s", (draft_id,))
    sourcing.queue_followup(db, project_id, record["id"])
    return issue


@router.post("/drafts/{draft_id}/send", status_code=202)
def send_draft(project_id: Id, draft_id: Id, payload: EditVersion, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    return send(db, project_id, draft_id, payload.edit_version)


@router.post("/items/{item_id}/send-drafts", status_code=202)
def send_item_drafts(project_id: Id, item_id: Id, db: Db) -> dict:
    """Approve and send every ready RFQ draft for the item. A draft that can't be sent is reported, not fatal."""
    store.project(db, project_id, lock=True)
    store.item(db, project_id, item_id)
    drafts = db.execute("""
        SELECT d.id, d.edit_version, r.id AS rfq_id, v.company_name FROM project_drafts d
        JOIN project_rfqs r ON r.id = d.rfq_id JOIN vendors v ON v.id = r.vendor_id
        WHERE r.project_id = %s AND (r.outreach_item_id = %s OR r.item_id = %s)
          AND d.kind = 'rfq_draft' AND d.status = 'ready' AND r.closed_at IS NULL
        ORDER BY d.id
    """, (project_id, item_id, item_id)).fetchall()
    queued, skipped = [], []
    for draft in drafts:
        try:
            with db.transaction():
                queued.append({**send(db, project_id, draft["id"], draft["edit_version"]),
                               "draft_id": draft["id"], "rfq_id": draft["rfq_id"]})
        except HTTPException as failure:
            skipped.append({"draft_id": draft["id"], "rfq_id": draft["rfq_id"], "company_name": draft["company_name"],
                            "reason": str(failure.detail)})
    return {"queued": queued, "skipped": skipped}


def send(db: Connection, project_id: int, draft_id: int, edit_version: int, account: str | None = None) -> dict:
    draft = sourcing.draft(db, project_id, draft_id)
    delivery = db.execute("SELECT id, status FROM project_deliveries WHERE draft_id = %s", (draft_id,)).fetchone()
    if delivery and delivery["status"] in ("queued", "sending", "sent"):
        return delivery
    editable_draft(db, project_id, draft_id, edit_version)
    record = sourcing.rfq(db, project_id, draft["rfq_id"])
    if record["closed_at"] or not sourcing.draft_is_current(db, draft):
        raise HTTPException(status_code=409, detail="Reload the RFQ and review its current draft before sending.")
    local = simulator.is_local(record)
    if local:
        account = ""
    elif account is None:
        account = mail.gmail_account()
    if not local and record["gmail_account"] and record["gmail_account"] != account:
        raise HTTPException(status_code=409, detail="Connect the Gmail account linked to this RFQ.")
    if db.execute("""
        SELECT id FROM project_deliveries WHERE rfq_id = %s AND status IN ('queued', 'sending')
    """, (record["id"],)).fetchone():
        raise HTTPException(status_code=409, detail="Wait for the current Gmail delivery on this RFQ.")
    if delivery and delivery["status"] == "cancelled":
        raise HTTPException(status_code=409, detail="This delivery was cancelled. Generate a current draft.")
    items = draft["input"]["items"]
    specs = []
    if draft["kind"] not in ("reply_follow_up", "negotiation", "regret"):
        specs = sourcing.approved_specs(db, project_id, [item["revision_id"] for item in items])
        items = specs
    _, attachment_ids = outreach.draft_attachments(db, project_id, specs, draft["supplemental_document_version_ids"])
    queued = outreach.queue_delivery(db, record, account=account, subject=draft["subject"], body=draft["body"],
                                     items=items, draft_id=draft_id, attachment_version_ids=attachment_ids)
    if draft["kind"] == "negotiation":
        negotiations.on_draft_queued(db, draft)
    return queued


@router.post("/rfqs/{rfq_id}/messages", status_code=201)
def add_message(project_id: Id, rfq_id: Id, payload: ManualMessage, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    record = sourcing.rfq(db, project_id, rfq_id)
    message = db.execute("""
        INSERT INTO project_messages (rfq_id, direction, sender, subject, body, sent_at)
        VALUES (%s, %s, %s, %s, %s, %s) RETURNING *
    """, (rfq_id, payload.direction, payload.sender, payload.subject, payload.body, payload.sent_at)).fetchone()
    outreach.queue_reply(db, record, message)
    return message


@router.get("/rfqs/{rfq_id}/gmail/threads")
def search_threads(project_id: Id, rfq_id: Id, db: Db, page: Annotated[str | None, Query(max_length=500)] = None) -> dict:
    record = sourcing.rfq(db, project_id, rfq_id)
    return mail.find_threads(record["contact_email"], page)


def import_thread(db: Connection, project_id: int, record: dict, thread_id: str) -> dict:
    account = mail.gmail_account()
    if record["gmail_thread_id"] and (record["gmail_thread_id"], record["gmail_account"]) != (thread_id, account):
        raise HTTPException(status_code=409, detail="Use the Gmail account and conversation already linked to this RFQ.")
    messages = mail.read_thread(thread_id, record["contact_email"], account)
    store.project(db, project_id, lock=True)
    current = sourcing.rfq(db, project_id, record["id"])
    if current["gmail_thread_id"] and (current["gmail_thread_id"], current["gmail_account"]) != (thread_id, account):
        raise HTTPException(status_code=409, detail="This RFQ already has a Gmail conversation.")
    if db.execute("""
        SELECT id FROM project_rfqs
        WHERE project_id = %s AND gmail_account = %s AND gmail_thread_id = %s AND id <> %s
    """, (project_id, account, thread_id, record["id"])).fetchone():
        raise HTTPException(status_code=409, detail="This conversation is already linked to another RFQ in the project.")
    return outreach.ingest(db, current, account, thread_id, messages)


@router.put("/rfqs/{rfq_id}/gmail")
def link_thread(project_id: Id, rfq_id: Id, payload: ThreadInput, db: Db) -> dict:
    return import_thread(db, project_id, sourcing.rfq(db, project_id, rfq_id), payload.thread_id)


@router.post("/rfqs/{rfq_id}/gmail/refresh")
def refresh_thread(project_id: Id, rfq_id: Id, db: Db) -> dict:
    record = sourcing.rfq(db, project_id, rfq_id)
    if not record["gmail_thread_id"]:
        raise HTTPException(status_code=409, detail="Link a Gmail conversation first.")
    return import_thread(db, project_id, record, record["gmail_thread_id"])


@router.post("/rfqs/{rfq_id}/messages/{message_id}/attachments/{attachment_id}", status_code=201)
def import_attachment(
    project_id: Id, rfq_id: Id, message_id: Id,
    attachment_id: Annotated[str, Path(min_length=1, max_length=2048)], db: Db,
) -> dict:
    sourcing.rfq(db, project_id, rfq_id)
    message = store.required(db.execute("SELECT * FROM project_messages WHERE id = %s AND rfq_id = %s",
                                       (message_id, rfq_id)).fetchone(), "Message")
    attachment = store.required(next((entry for entry in message["attachments"] if entry["id"] == attachment_id), None),
                                "Attachment")
    if not message["provider_id"] or message["provider_account"] != mail.gmail_account():
        raise HTTPException(status_code=409, detail="Use the Gmail account linked to this message.")
    if attachment["size"] > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="Choose a PDF attachment of 25 MB or less.")
    content = mail.download_attachment(message["provider_id"], attachment_id)
    store.project(db, project_id, lock=True)
    return save_pdf(db, project_id, attachment["name"][:200], attachment["name"], content,
                    source_message_id=message_id, attachment_id=attachment_id)
