import hashlib
import json
from datetime import UTC, datetime

import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from backend.project_store import required


def rfq(db: psycopg.Connection, project_id: int, rfq_id: int) -> dict:
    return required(db.execute("""
        SELECT r.*, v.company_name, v.name AS contact_name, v.contact_email, v.source_file_id
        FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
        WHERE r.id = %s AND r.project_id = %s
    """, (rfq_id, project_id)).fetchone(), "RFQ")


def rfq_summaries(db: psycopg.Connection, project_id: int) -> list[dict]:
    return db.execute("""
        SELECT r.*, v.company_name, v.name AS contact_name, v.contact_email, latest.sent_at AS issued_at,
               COALESCE(latest.kind = 'follow_up', false) AS followup_issued,
               mail.replied_at,
               (latest.sent_at IS NOT NULL AND (
                   mail.replied_at IS NULL OR mail.replied_at < GREATEST(latest.sent_at, mail.outbound_at)
               )) AS awaiting_reply,
               GREATEST(r.created_at, latest.sent_at, mail.replied_at, mail.outbound_at,
                   (SELECT max(created_at) FROM project_drafts WHERE rfq_id = r.id),
                   (SELECT max(o.created_at) FROM project_offers o
                    JOIN project_rfq_issues issue ON issue.id = o.issue_id WHERE issue.rfq_id = r.id)
               ) AS last_activity_at,
               (SELECT count(*) FROM project_drafts WHERE rfq_id = r.id AND status = 'ready') AS ready_drafts,
               ARRAY(
                   SELECT r.item_id WHERE r.item_id IS NOT NULL
                   UNION
                   SELECT r.outreach_item_id WHERE r.outreach_item_id IS NOT NULL
                   UNION
                   SELECT ii.item_id FROM project_rfq_issue_items ii
                   JOIN project_rfq_issues issue ON issue.id = ii.issue_id WHERE issue.rfq_id = r.id
                   UNION
                   SELECT (entry->>'item_id')::bigint FROM project_runs run
                   CROSS JOIN LATERAL jsonb_array_elements(run.input->'items') entry
                   WHERE run.rfq_id = r.id AND run.kind = 'rfq_draft' AND (
                       run.status IN ('queued', 'running') OR EXISTS (
                           SELECT 1 FROM project_drafts draft WHERE draft.run_id = run.id AND draft.status = 'ready'
                       )
                   )
                   ORDER BY 1
               ) AS item_ids
        FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
        LEFT JOIN LATERAL (
            SELECT issue.sent_at, draft.kind FROM project_rfq_issues issue
            LEFT JOIN project_drafts draft ON draft.id = issue.draft_id
            WHERE issue.rfq_id = r.id ORDER BY issue.sent_at DESC, issue.id DESC LIMIT 1
        ) latest ON true
        LEFT JOIN LATERAL (
            SELECT max(sent_at) FILTER (WHERE direction = 'inbound') AS replied_at,
                   max(sent_at) FILTER (WHERE direction = 'outbound') AS outbound_at
            FROM project_messages WHERE rfq_id = r.id
        ) mail ON true
        WHERE r.project_id = %s ORDER BY r.id DESC
    """, (project_id,)).fetchall()


def messages(db: psycopg.Connection, rfq_id: int) -> list[dict]:
    return db.execute("""
        SELECT * FROM project_messages WHERE rfq_id = %s ORDER BY sent_at, id
    """, (rfq_id,)).fetchall()


def active_drafts(db: psycopg.Connection, rfq_ids: list[int], item_id: int | None = None) -> list[dict]:
    drafts = db.execute("""
        SELECT d.id, d.rfq_id, d.kind, d.created_at, run.input, run.run_key, delivery.status AS delivery_status
        FROM project_drafts d JOIN project_rfqs r ON r.id = d.rfq_id
        JOIN project_runs run ON run.id = d.run_id
        LEFT JOIN project_deliveries delivery ON delivery.draft_id = d.id
        WHERE d.rfq_id = ANY(%s::bigint[]) AND r.closed_at IS NULL AND d.status = 'ready'
          AND (delivery.status IS NULL OR delivery.status IN ('queued', 'sending', 'failed'))
          AND (%s::bigint IS NULL OR run.input->'items' @> jsonb_build_array(jsonb_build_object('item_id', %s::bigint)))
        ORDER BY d.created_at, d.id
    """, (rfq_ids, item_id, item_id)).fetchall()
    return [draft for draft in drafts
            if draft["delivery_status"] in ("queued", "sending") or draft_is_current(db, draft)]


def open_quote_proposals(db: psycopg.Connection, rfq_ids: list[int], item_id: int | None = None) -> list[dict]:
    return db.execute("""
        SELECT run.rfq_id, run.id AS run_id, (proposal.position - 1)::integer AS index,
               COALESCE(run.finished_at, run.created_at) AS created_at, proposal.offer,
               (run.input->>'message_id')::bigint AS message_id,
               (run.input->>'document_version_id')::bigint AS document_version_id
        FROM project_runs run
        CROSS JOIN LATERAL jsonb_array_elements(run.result->'offers') WITH ORDINALITY proposal(offer, position)
        WHERE run.rfq_id = ANY(%s::bigint[]) AND run.kind = 'extract_quote' AND run.status = 'succeeded'
          AND NOT run.accepted ? (proposal.position - 1)::text
          AND NOT run.dismissed_offers ? (proposal.position - 1)::text
          AND (%s::bigint IS NULL OR (proposal.offer->>'item_id')::bigint = %s)
        ORDER BY created_at, run_id, index
    """, (rfq_ids, item_id, item_id)).fetchall()


def add_outreach_actions(db: psycopg.Connection, rfqs: list[dict], item_id: int) -> None:
    if not rfqs:
        return
    by_id = {record["id"]: record for record in rfqs}
    actions = {rfq_id: [] for rfq_id in by_id}
    for record in rfqs:
        record["sending"] = False
    for draft in active_drafts(db, list(by_id), item_id):
        rfq_id = draft["rfq_id"]
        if draft["delivery_status"] in ("queued", "sending"):
            by_id[rfq_id]["sending"] = True
            continue
        kind = {"rfq_draft": "review_rfq", "regret": "review_regret"}.get(draft["kind"], "review_follow_up")
        if draft["delivery_status"] == "failed":
            kind = "retry_send"
        actions[rfq_id].append({"kind": kind, "created_at": draft["created_at"], "draft_id": draft["id"]})
    for quote in open_quote_proposals(db, list(by_id), item_id):
        actions[quote["rfq_id"]].append({
            "kind": "review_quote", "created_at": quote["created_at"], "run_id": quote["run_id"], "index": quote["index"],
        })
    priority = {"retry_send": 0, "review_regret": 1, "review_follow_up": 1, "review_quote": 2, "review_rfq": 3}
    for rfq_id, record in by_id.items():
        record["next_action"] = min(actions[rfq_id], default=None,
                                    key=lambda action: (priority[action["kind"]], action["created_at"]))


def add_selection_evidence(db: psycopg.Connection, project_id: int, item_id: int, rfqs: list[dict]) -> None:
    if not rfqs:
        return
    by_id = {record["id"]: record for record in rfqs}
    matches = db.execute("""
        SELECT DISTINCT ON ((matched.vendor->>'rfq_id')::bigint) (matched.vendor->>'rfq_id')::bigint AS rfq_id,
               spec.number AS revision_number, matched.vendor
        FROM project_runs run
        CROSS JOIN LATERAL jsonb_array_elements(run.result->'vendors') AS matched(vendor)
        LEFT JOIN item_spec_revisions spec ON spec.item_id = %s
            AND spec.id = (run.result->>'revision_id')::bigint
        WHERE run.project_id = %s AND run.kind = 'match_vendors' AND run.status = 'succeeded'
          AND COALESCE(run.result->>'item_id', run.input->>'item_id') = %s
          AND (matched.vendor->>'rfq_id')::bigint = ANY(%s::bigint[])
          AND matched.vendor->'evidence' <> '[]'::jsonb
        ORDER BY rfq_id, COALESCE(run.finished_at, run.created_at), run.id
    """, (item_id, project_id, str(item_id), list(by_id))).fetchall()
    for match in matches:
        vendor = match["vendor"]
        by_id[match["rfq_id"]]["selection_evidence"] = {"revision_number": match["revision_number"], **{
            key: vendor[key] for key in (
                "reason", "capability_fit", "evidence", "source_url", "source_sheet", "source_row",
                "preference_facts", "preference_criteria", "open_mandatory_requirements", "open_requirements",
            ) if key in vendor
        }}


def rfq_detail(db: psycopg.Connection, record: dict) -> dict:
    rfq_id = record["id"]
    issues = db.execute("""
        SELECT issue.*, jsonb_agg(jsonb_build_object(
            'item_id', i.id, 'item_name', i.name, 'revision_id', s.id, 'number', s.number,
            'requirements', s.requirements, 'document_version_ids', s.document_version_ids
        ) ORDER BY i.id) AS items
        FROM project_rfq_issues issue JOIN project_rfq_issue_items ii ON ii.issue_id = issue.id
        JOIN project_items i ON i.id = ii.item_id JOIN item_spec_revisions s ON s.id = ii.revision_id
        WHERE issue.rfq_id = %s GROUP BY issue.id ORDER BY issue.sent_at DESC, issue.id DESC
    """, (rfq_id,)).fetchall()
    drafts = db.execute("""
        SELECT d.*, run.input, run.result, delivery.status AS delivery_status, delivery.error AS delivery_error
        FROM project_drafts d JOIN project_runs run ON run.id = d.run_id
        LEFT JOIN project_deliveries delivery ON delivery.draft_id = d.id
        WHERE d.rfq_id = %s ORDER BY d.id DESC
    """, (rfq_id,)).fetchall()
    reviews = db.execute("""
        SELECT id, status, error, result, (input->>'message_id')::bigint AS message_id
        FROM project_runs WHERE rfq_id = %s AND kind = 'analyze_reply' ORDER BY id DESC
    """, (rfq_id,)).fetchall()
    reminder = db.execute("""
        SELECT delivery.status, delivery.error FROM project_deliveries delivery
        WHERE rfq_id = %s AND reminder_issue_id IS NOT NULL ORDER BY id DESC LIMIT 1
    """, (rfq_id,)).fetchone()
    return {"rfq": record, "issues": issues, "messages": messages(db, rfq_id), "drafts": drafts,
            "reply_reviews": reviews, "reminder": reminder,
            "active_draft_ids": [draft["id"] for draft in active_drafts(db, [rfq_id])],
            "quote_proposals": open_quote_proposals(db, [rfq_id])}


def approved_specs(
    db: psycopg.Connection, project_id: int, revision_ids: list[int], *, item_id: int | None = None,
) -> list[dict]:
    if not revision_ids:
        raise HTTPException(status_code=422, detail="Choose at least one approved item revision.")
    specs = db.execute("""
        SELECT s.id AS revision_id, s.number, s.requirements, s.document_version_ids,
               i.id AS item_id, i.name AS item_name, i.reference, i.quantity
        FROM item_spec_revisions s JOIN project_items i ON i.id = s.item_id
        WHERE i.project_id = %s AND s.approved_at IS NOT NULL AND s.id = ANY(%s::bigint[])
        ORDER BY i.id
    """, (project_id, revision_ids)).fetchall()
    if len(specs) != len(revision_ids) or len({spec["item_id"] for spec in specs}) != len(specs):
        raise HTTPException(status_code=422, detail="Choose one approved revision per item from this project.")
    if item_id is not None and any(spec["item_id"] != item_id for spec in specs):
        raise HTTPException(status_code=422, detail="Choose an approved revision for this RFQ's item.")
    return specs


REPLY_DAYS = 7


def queue_selected_vendors(db: psycopg.Connection, project_id: int, result: dict, match_run_id: int,
                           *, allow_dismissed: bool = False) -> None:
    """Open an RFQ per shortlisted vendor, due back in REPLY_DAYS, and draft it. A ready draft for the revision is
    kept; a dismissed one is kept too unless procurement shortlisted the vendor again."""
    item_id, revision_id = result["item_id"], result["revision_id"]
    specs = approved_specs(db, project_id, [revision_id])
    subject = f"RFQ: {' '.join(specs[0]['item_name'].split())}"[:200]
    for vendor in result["vendors"]:
        record = db.execute("""
            SELECT r.id, r.closed_at, v.contact_email, EXISTS (
                SELECT FROM project_rfq_issues WHERE rfq_id = r.id
            ) AS issued
            FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
            WHERE r.project_id = %s AND v.supplier_id = (SELECT supplier_id FROM vendors WHERE id = %s)
              AND (r.outreach_item_id = %s OR r.item_id = %s OR EXISTS (
                  SELECT FROM project_rfq_issues issue JOIN project_rfq_issue_items ii ON ii.issue_id = issue.id
                  WHERE issue.rfq_id = r.id AND ii.item_id = %s
              ))
            ORDER BY issued DESC, r.closed_at IS NULL DESC, (r.outreach_item_id IS NOT NULL) DESC, r.id LIMIT 1
        """, (project_id, vendor["vendor_id"], item_id, item_id, item_id)).fetchone()
        if record is None:
            record = db.execute("""
                INSERT INTO project_rfqs (project_id, vendor_id, subject, outreach_item_id, deadline)
                VALUES (%s, %s, %s, %s, current_date + %s) RETURNING id, closed_at
            """, (project_id, vendor["vendor_id"], subject, item_id, REPLY_DAYS)).fetchone()
        vendor["rfq_id"] = record["id"]
        if record.get("contact_email"):
            vendor["rfq_contact_email"] = record["contact_email"]
        if record["closed_at"] or record.get("issued"):
            continue
        existing = db.execute("""
            SELECT run.id FROM project_runs run LEFT JOIN project_drafts draft ON draft.run_id = run.id
            WHERE run.rfq_id = %s AND run.kind = 'rfq_draft'
              AND run.input->'items' @> jsonb_build_array(jsonb_build_object('revision_id', %s::bigint))
              AND (run.status IN ('queued', 'running', 'failed') OR draft.status = 'ready'
                   OR (draft.status = 'dismissed' AND NOT %s))
            LIMIT 1
        """, (record["id"], revision_id, allow_dismissed)).fetchone()
        if existing:
            continue
        enqueue(db, project_id, "rfq_draft", {"items": specs,
                "open_mandatory_requirements": vendor.get("open_mandatory_requirements", [])}, rfq_id=record["id"],
                run_key=f"outreach:{record['id']}:{revision_id}:{match_run_id}")


def requirement_changes(before: list[dict], after: list[dict]) -> list[dict]:
    previous = {entry["id"]: entry for entry in before}
    current = {entry["id"]: entry for entry in after}
    changes = []
    for key in dict.fromkeys((*previous, *current)):
        old, new = previous.get(key), current.get(key)
        if old and new and (
            " ".join(old["text"].split()), old["mandatory"]
        ) == (" ".join(new["text"].split()), new["mandatory"]):
            continue
        changes.append({"id": key, "before": old, "after": new})
    return changes


def affected_rfqs(db: psycopg.Connection, item_id: int) -> list[int]:
    return [row["id"] for row in db.execute("""
        SELECT DISTINCT r.id FROM project_rfqs r
        JOIN project_rfq_issues issue ON issue.rfq_id = r.id
        JOIN project_rfq_issue_items ii ON ii.issue_id = issue.id
        WHERE ii.item_id = %s AND r.closed_at IS NULL ORDER BY r.id
    """, (item_id,)).fetchall()]


def changes_for_rfq(db: psycopg.Connection, rfq_id: int, *, proposed: dict | None = None) -> list[dict]:
    rows = db.execute("""
        SELECT DISTINCT ON (i.id) i.id AS item_id, i.name AS item_name,
               previous.id AS previous_id, previous.number AS previous_number,
               previous.requirements AS previous_requirements, previous.document_version_ids AS previous_documents,
               next.id AS revision_id, next.number, next.requirements, next.document_version_ids
        FROM project_rfq_issue_items ii JOIN project_rfq_issues issue ON issue.id = ii.issue_id
        JOIN project_items i ON i.id = ii.item_id
        JOIN item_spec_revisions previous ON previous.id = ii.revision_id
        JOIN LATERAL (
            SELECT s.* FROM item_spec_revisions s WHERE s.item_id = i.id AND s.approved_at IS NOT NULL
            ORDER BY s.number DESC LIMIT 1
        ) next ON true
        JOIN project_rfqs r ON r.id = issue.rfq_id
        WHERE r.id = %s AND r.closed_at IS NULL AND i.closed_at IS NULL
        ORDER BY i.id, issue.sent_at DESC, issue.id DESC
    """, (rfq_id,)).fetchall()
    items = []
    for row in rows:
        if proposed:
            if row["item_id"] != proposed["item_id"]:
                continue
            row.update(revision_id=proposed["id"], number=proposed["number"], requirements=proposed["requirements"],
                       document_version_ids=proposed["document_version_ids"])
        documents_changed = set(row.pop("previous_documents")) != set(row["document_version_ids"])
        changes = requirement_changes(row.pop("previous_requirements"), row.pop("requirements"))
        if changes or documents_changed:
            items.append({**row, "changes": changes, "documents_changed": documents_changed})
    return items


def preview(db: psycopg.Connection, project_id: int, spec: dict) -> list[dict]:
    impacts = []
    for rfq_id in affected_rfqs(db, spec["item_id"]):
        changes = changes_for_rfq(db, rfq_id, proposed=spec)
        if changes:
            record = rfq(db, project_id, rfq_id)
            impacts.append({
                "rfq_id": rfq_id, "company_name": record["company_name"],
                "subject": record["subject"], "items": changes,
            })
    return impacts


def enqueue(
    db: psycopg.Connection, project_id: int, kind: str, inputs: dict,
    *, rfq_id: int | None = None, run_key: str | None = None,
) -> dict:
    run = db.execute("""
        INSERT INTO project_runs (project_id, rfq_id, kind, input, run_key)
        VALUES (%s, %s, %s, %s, %s) ON CONFLICT (project_id, run_key) DO NOTHING
        RETURNING id, kind, status
    """, (project_id, rfq_id, kind, Jsonb(inputs), run_key)).fetchone()
    if run is None:
        run = db.execute("""
            SELECT id, kind, status FROM project_runs WHERE project_id = %s AND run_key = %s
        """, (project_id, run_key)).fetchone()
    return run


def followup_key(rfq_id: int, changes: list[dict]) -> str | None:
    if not changes:
        return None
    revisions = [(row["item_id"], row["previous_id"], row["revision_id"]) for row in changes]
    digest = hashlib.sha256(json.dumps(revisions).encode()).hexdigest()
    return f"follow_up:{rfq_id}:{digest}"


def queue_followup(db: psycopg.Connection, project_id: int, rfq_id: int) -> dict | None:
    changes = changes_for_rfq(db, rfq_id)
    key = followup_key(rfq_id, changes)
    db.execute("""
        UPDATE project_drafts d SET status = 'superseded', edit_version = edit_version + 1
        FROM project_runs run
        WHERE run.id = d.run_id AND d.rfq_id = %s AND d.kind = 'follow_up'
        AND d.status = 'ready' AND run.run_key IS DISTINCT FROM %s
    """, (rfq_id, key))
    db.execute("""
        UPDATE project_runs SET status = 'superseded', lease_until = NULL, finished_at = now()
        WHERE rfq_id = %s AND kind = 'follow_up' AND status IN ('queued', 'running', 'failed')
        AND run_key IS DISTINCT FROM %s
    """, (rfq_id, key))
    if not changes:
        return None
    run = enqueue(db, project_id, "follow_up", {"items": changes}, rfq_id=rfq_id, run_key=key)
    if run["status"] == "superseded":
        restored = db.execute("""
            UPDATE project_drafts SET status = 'ready', edit_version = edit_version + 1
            WHERE run_id = %s AND status = 'superseded' RETURNING id
        """, (run["id"],)).fetchone()
        run = db.execute("""
            UPDATE project_runs SET status = %s, finished_at = CASE WHEN %s THEN now() ELSE NULL END, error = NULL
            WHERE id = %s RETURNING id, kind, status
        """, ("succeeded" if restored else "queued", bool(restored), run["id"])).fetchone()
    return run


def approve(db: psycopg.Connection, project_id: int, spec: dict, edit_version: int, actor: str) -> dict:
    if spec["approved_at"]:
        return spec
    if spec["edit_version"] != edit_version:
        raise HTTPException(status_code=409, detail="This draft has changed. Reload it before approving.")
    current = db.execute("""
        SELECT id FROM item_spec_revisions WHERE item_id = %s AND approved_at IS NOT NULL
        ORDER BY number DESC LIMIT 1
    """, (spec["item_id"],)).fetchone()
    if (current["id"] if current else None) != spec["based_on"]:
        raise HTTPException(status_code=409, detail="A newer revision is approved. Start a draft from that revision.")
    approved = db.execute("""
        UPDATE item_spec_revisions SET approved_at = now(), approved_by = %s, updated_at = now() WHERE id = %s RETURNING *
    """, (actor, spec["id"])).fetchone()
    db.execute("""
        UPDATE project_drafts draft SET status = 'superseded', edit_version = edit_version + 1
        FROM project_runs run WHERE run.id = draft.run_id AND run.project_id = %s
        AND draft.kind = 'rfq_draft' AND draft.status = 'ready' AND EXISTS (
            SELECT 1 FROM jsonb_array_elements(run.input->'items') entry
            WHERE (entry->>'item_id')::bigint = %s AND (entry->>'revision_id')::bigint <> %s
        )
    """, (project_id, spec["item_id"], spec["id"]))
    for rfq_id in affected_rfqs(db, spec["item_id"]):
        queue_followup(db, project_id, rfq_id)
    return approved


def record_issue(
    db: psycopg.Connection, record: dict, revision_ids: list[int],
    *, sent_at: datetime | None, message_id: int | None, draft_id: int | None = None,
) -> dict:
    if record["closed_at"]:
        raise HTTPException(status_code=409, detail="Reopen the RFQ before recording another issuance.")
    specs = approved_specs(db, record["project_id"], revision_ids, item_id=record["item_id"])
    if message_id:
        message = required(db.execute("""
            SELECT * FROM project_messages WHERE id = %s AND rfq_id = %s AND direction = 'outbound'
        """, (message_id, record["id"])).fetchone(), "Outbound message")
        if db.execute("SELECT id FROM project_rfq_issues WHERE message_id = %s", (message_id,)).fetchone():
            raise HTTPException(status_code=409, detail="This outbound message already has an issuance record.")
        sent_at = message["sent_at"]
    if sent_at is None:
        sent_at = datetime.now(UTC)
    issue = db.execute("""
        INSERT INTO project_rfq_issues (rfq_id, draft_id, message_id, recipient, sent_at, response_due_at)
        SELECT rfq_id, draft_id, message_id, recipient, sent_at,
               CASE WHEN (deadline + 1)::timestamp AT TIME ZONE 'UTC' > sent_at
                    THEN (deadline + 1)::timestamp AT TIME ZONE 'UTC' ELSE sent_at + interval '336 hours' END
        FROM (VALUES (%s::bigint, %s::bigint, %s::bigint, %s::text, %s::timestamptz, %s::date))
             AS issuance(rfq_id, draft_id, message_id, recipient, sent_at, deadline)
        RETURNING *
    """, (record["id"], draft_id, message_id, record["contact_email"], sent_at, record["deadline"])).fetchone()
    with db.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO project_rfq_issue_items (issue_id, item_id, revision_id) VALUES (%s, %s, %s)
        """, [(issue["id"], spec["item_id"], spec["revision_id"]) for spec in specs])
    return issue


def draft(db: psycopg.Connection, project_id: int, draft_id: int) -> dict:
    return required(db.execute("""
        SELECT d.*, run.input, run.run_key FROM project_drafts d
        JOIN project_runs run ON run.id = d.run_id
        WHERE d.id = %s AND run.project_id = %s
    """, (draft_id, project_id)).fetchone(), "Draft")


def draft_is_current(db: psycopg.Connection, record: dict) -> bool:
    rfq_id = record["rfq_id"]
    if record["kind"] == "follow_up":
        return followup_key(rfq_id, changes_for_rfq(db, rfq_id)) == record["run_key"]
    if record["kind"] in ("rfq_draft", "negotiation", "reply_follow_up") and db.execute("""
        SELECT 1 FROM project_items WHERE id = ANY(%s::bigint[]) AND closed_at IS NOT NULL
    """, ([item["item_id"] for item in record["input"].get("items", [])],)).fetchone():
        return False
    if record["kind"] == "negotiation":
        # A negotiation email answers the vendor's latest reply; a newer reply needs a new turn.
        return not db.execute("""
            SELECT newer.id FROM project_messages source JOIN project_messages newer ON newer.rfq_id = source.rfq_id
            WHERE source.id = %s AND newer.direction = 'inbound' AND (newer.sent_at, newer.id) > (source.sent_at, source.id)
            LIMIT 1
        """, (record["input"]["message_id"],)).fetchone()
    if record["kind"] == "reply_follow_up":
        source_id = record["input"]["message_id"]
        return not db.execute("""
            SELECT newer.id FROM project_messages source JOIN project_messages newer ON newer.rfq_id = source.rfq_id
            WHERE source.id = %s AND (newer.sent_at, newer.id) > (source.sent_at, source.id)
            LIMIT 1
        """, (source_id,)).fetchone()
    revisions = [entry["revision_id"] for entry in record["input"]["items"]]
    count = db.execute("""
        SELECT count(*) AS total FROM item_spec_revisions s
        WHERE s.id = ANY(%s::bigint[]) AND s.approved_at IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM item_spec_revisions newer
            WHERE newer.item_id = s.item_id AND newer.approved_at IS NOT NULL AND newer.number > s.number
        )
    """, (revisions,)).fetchone()["total"]
    return count == len(revisions)


def offers(db: psycopg.Connection, project_id: int, item_id: int | None = None) -> list[dict]:
    return db.execute("""
        SELECT o.*, r.id AS rfq_id, v.company_name, v.supplier_id, r.vendor_id,
               n.agreed_terms, n.vendor_terms->'evidence' AS term_sources, n.requirement_status AS confirmations,
               i.name AS item_name, s.number AS revision_number,
               s.id AS revision_id, s.requirements, s.document_version_ids,
               current_spec.id AS latest_approved_revision_id, source.sent_at AS source_sent_at,
               COALESCE(decision.offer_id = o.id, false) AS selected,
               CASE WHEN decision.offer_id = o.id THEN decision.rationale END AS selection_rationale
        FROM project_offers o JOIN project_items i ON i.id = o.item_id
        JOIN project_rfq_issues issue ON issue.id = o.issue_id JOIN project_rfqs r ON r.id = issue.rfq_id
        JOIN vendors v ON v.id = r.vendor_id
        JOIN project_rfq_issue_items ii ON ii.issue_id = o.issue_id AND ii.item_id = i.id
        JOIN item_spec_revisions s ON s.id = ii.revision_id
        LEFT JOIN negotiations n ON n.agreed_offer_id = o.id AND n.status = 'agreed'
        LEFT JOIN project_messages source ON source.id = o.message_id
        LEFT JOIN LATERAL (
            SELECT id FROM item_spec_revisions WHERE item_id = i.id AND approved_at IS NOT NULL
            ORDER BY number DESC LIMIT 1
        ) current_spec ON true
        LEFT JOIN LATERAL (
            SELECT sel.offer_id, sel.rationale FROM project_selections sel
            JOIN project_offers chosen ON chosen.id = sel.offer_id
            WHERE chosen.item_id = i.id ORDER BY sel.id DESC LIMIT 1
        ) decision ON true
        WHERE i.project_id = %s AND (%s::bigint IS NULL OR i.id = %s)
        ORDER BY o.created_at DESC, o.id DESC
    """, (project_id, item_id, item_id)).fetchall()
