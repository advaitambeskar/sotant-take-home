import logging
import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from backend.vendor_store import connect

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS project_items (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    name TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    quantity TEXT NOT NULL DEFAULT '',
    attributes JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS project_documents (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    title TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_document_versions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES project_documents(id),
    version INTEGER NOT NULL,
    filename TEXT NOT NULL,
    content BYTEA NOT NULL,
    page_count INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, version)
);
CREATE TABLE IF NOT EXISTS item_spec_revisions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id BIGINT NOT NULL REFERENCES project_items(id),
    number INTEGER NOT NULL,
    based_on BIGINT REFERENCES item_spec_revisions(id),
    requirements JSONB NOT NULL DEFAULT '[]',
    document_version_ids JSONB NOT NULL DEFAULT '[]',
    edit_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now(),
    approved_at TIMESTAMPTZ,
    approved_by TEXT,
    UNIQUE (item_id, number)
);
CREATE TABLE IF NOT EXISTS project_rfqs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    vendor_id BIGINT NOT NULL REFERENCES vendors(id),
    subject TEXT NOT NULL,
    deadline DATE,
    gmail_account TEXT,
    gmail_thread_id TEXT,
    refreshed_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, gmail_account, gmail_thread_id)
);
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}';
ALTER TABLE item_spec_revisions ADD COLUMN IF NOT EXISTS document_version_ids JSONB NOT NULL DEFAULT '[]';
ALTER TABLE item_spec_revisions ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;
ALTER TABLE item_spec_revisions ALTER COLUMN updated_at SET DEFAULT now();
ALTER TABLE project_rfqs ADD COLUMN IF NOT EXISTS outreach_item_id BIGINT REFERENCES project_items(id);
ALTER TABLE project_rfqs ADD COLUMN IF NOT EXISTS item_id BIGINT REFERENCES project_items(id);
ALTER TABLE project_rfqs ADD COLUMN IF NOT EXISTS next_mail_check TIMESTAMPTZ;
ALTER TABLE project_rfqs ADD COLUMN IF NOT EXISTS mail_error TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS project_rfq_outreach_item_vendor_idx
    ON project_rfqs(outreach_item_id, vendor_id);
CREATE TABLE IF NOT EXISTS project_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rfq_id BIGINT NOT NULL REFERENCES project_rfqs(id),
    provider_account TEXT,
    provider_id TEXT,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    sender TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL,
    attachments JSONB NOT NULL DEFAULT '[]',
    UNIQUE (rfq_id, provider_account, provider_id)
);
ALTER TABLE project_documents ADD COLUMN IF NOT EXISTS source_message_id BIGINT REFERENCES project_messages(id);
ALTER TABLE project_documents ADD COLUMN IF NOT EXISTS source_attachment_id TEXT;
ALTER TABLE project_messages ADD COLUMN IF NOT EXISTS internet_message_id TEXT;
CREATE TABLE IF NOT EXISTS project_runs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    rfq_id BIGINT REFERENCES project_rfqs(id),
    kind TEXT NOT NULL,
    run_key TEXT,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'superseded')),
    input JSONB NOT NULL,
    result JSONB,
    accepted JSONB NOT NULL DEFAULT '{}',
    error TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    lease_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    UNIQUE (project_id, run_key)
);
CREATE TABLE IF NOT EXISTS project_drafts (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rfq_id BIGINT NOT NULL REFERENCES project_rfqs(id),
    run_id BIGINT NOT NULL UNIQUE REFERENCES project_runs(id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('ready', 'dismissed', 'superseded', 'sent')),
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    supplemental_document_version_ids JSONB NOT NULL DEFAULT '[]',
    edit_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS project_rfq_issues (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rfq_id BIGINT NOT NULL REFERENCES project_rfqs(id),
    draft_id BIGINT UNIQUE REFERENCES project_drafts(id),
    message_id BIGINT UNIQUE REFERENCES project_messages(id),
    recipient TEXT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL,
    response_due_at TIMESTAMPTZ
);
ALTER TABLE project_rfq_issues ADD COLUMN IF NOT EXISTS response_due_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS project_rfq_issue_items (
    issue_id BIGINT NOT NULL REFERENCES project_rfq_issues(id),
    item_id BIGINT NOT NULL REFERENCES project_items(id),
    revision_id BIGINT NOT NULL REFERENCES item_spec_revisions(id),
    PRIMARY KEY (issue_id, item_id)
);
ALTER TABLE project_runs DROP CONSTRAINT IF EXISTS project_runs_kind_check;
ALTER TABLE project_runs ADD CONSTRAINT project_runs_kind_check
    CHECK (kind IN ('follow_up', 'rfq_draft', 'extract_specs', 'match_vendors', 'extract_quote', 'analyze_reply'));
ALTER TABLE project_runs ADD COLUMN IF NOT EXISTS dismissed_offers JSONB NOT NULL DEFAULT '{}';
ALTER TABLE project_drafts DROP CONSTRAINT IF EXISTS project_drafts_kind_check;
ALTER TABLE project_drafts ADD CONSTRAINT project_drafts_kind_check
    CHECK (kind IN ('follow_up', 'rfq_draft', 'reply_follow_up'));
ALTER TABLE project_drafts ADD COLUMN IF NOT EXISTS supplemental_document_version_ids JSONB NOT NULL DEFAULT '[]';
CREATE TABLE IF NOT EXISTS project_deliveries (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rfq_id BIGINT NOT NULL REFERENCES project_rfqs(id),
    draft_id BIGINT UNIQUE REFERENCES project_drafts(id),
    reminder_issue_id BIGINT UNIQUE REFERENCES project_rfq_issues(id),
    account TEXT NOT NULL,
    recipient TEXT NOT NULL,
    internet_message_id TEXT NOT NULL UNIQUE,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    items JSONB NOT NULL,
    attachment_version_ids JSONB,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'sent', 'failed', 'cancelled')),
    next_check TIMESTAMPTZ NOT NULL DEFAULT now(),
    error TEXT,
    CHECK (num_nonnulls(draft_id, reminder_issue_id) = 1)
);
ALTER TABLE project_deliveries ADD COLUMN IF NOT EXISTS attachment_version_ids JSONB;
CREATE INDEX IF NOT EXISTS project_deliveries_check_idx ON project_deliveries(next_check)
    WHERE status IN ('queued', 'sending');
ALTER TABLE project_deliveries ADD COLUMN IF NOT EXISTS attempted_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS project_demo_replies (
    delivery_id BIGINT PRIMARY KEY REFERENCES project_deliveries(id),
    rfq_id BIGINT NOT NULL REFERENCES project_rfqs(id),
    buyer_thread_id TEXT NOT NULL,
    buyer_provider_id TEXT NOT NULL,
    vendor_email TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('alias', 'mailbox')),
    scenario TEXT NOT NULL,
    internet_message_id TEXT NOT NULL UNIQUE,
    body TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'sending', 'sent', 'failed', 'cancelled', 'unconfirmed')),
    attempt INTEGER NOT NULL DEFAULT 0,
    next_check TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    send_started_at TIMESTAMPTZ,
    sender_thread_id TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS project_demo_replies_check_idx ON project_demo_replies(next_check)
    WHERE status IN ('queued', 'sending');
CREATE INDEX IF NOT EXISTS project_demo_replies_rfq_idx ON project_demo_replies(rfq_id, created_at, delivery_id);
CREATE TABLE IF NOT EXISTS project_offers (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    issue_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    price TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    lead_time TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    message_id BIGINT REFERENCES project_messages(id),
    document_version_id BIGINT REFERENCES project_document_versions(id),
    document_page INTEGER,
    excerpt TEXT NOT NULL DEFAULT '',
    assessments JSONB NOT NULL DEFAULT '[]',
    comparison_terms JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (issue_id, item_id) REFERENCES project_rfq_issue_items(issue_id, item_id)
);
CREATE TABLE IF NOT EXISTS project_selections (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    offer_id BIGINT NOT NULL REFERENCES project_offers(id),
    rationale TEXT NOT NULL,
    selected_by TEXT NOT NULL,
    preference_decision JSONB,
    selected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE project_offers ADD COLUMN IF NOT EXISTS comparison_terms JSONB NOT NULL DEFAULT '{}';
ALTER TABLE project_selections ADD COLUMN IF NOT EXISTS preference_decision JSONB;
CREATE TABLE IF NOT EXISTS vendor_ranking_models (
    kind TEXT PRIMARY KEY CHECK (kind IN ('outreach', 'quotes')),
    artifact JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS project_items_project_idx ON project_items(project_id);
CREATE INDEX IF NOT EXISTS project_documents_project_idx ON project_documents(project_id);
CREATE INDEX IF NOT EXISTS project_rfq_project_idx ON project_rfqs(project_id);
CREATE INDEX IF NOT EXISTS project_messages_rfq_idx ON project_messages(rfq_id, sent_at);
CREATE INDEX IF NOT EXISTS project_rfq_issue_idx ON project_rfq_issues(rfq_id, sent_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS project_rfq_item_idx ON project_rfq_issue_items(item_id, issue_id);
CREATE INDEX IF NOT EXISTS project_drafts_rfq_idx ON project_drafts(rfq_id);
CREATE INDEX IF NOT EXISTS project_runs_queue_idx ON project_runs(id) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS project_runs_project_idx ON project_runs(project_id, id DESC);
CREATE INDEX IF NOT EXISTS project_runs_quotes_rfq_idx ON project_runs(rfq_id)
    WHERE kind = 'extract_quote' AND status = 'succeeded';
CREATE INDEX IF NOT EXISTS project_offers_item_idx ON project_offers(item_id);
CREATE INDEX IF NOT EXISTS project_selections_offer_idx ON project_selections(offer_id);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS budget_amount NUMERIC(18, 2) CHECK (budget_amount >= 0);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS budget_currency TEXT NOT NULL DEFAULT 'GBP';
CREATE TABLE IF NOT EXISTS project_approvals (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    selection_id BIGINT NOT NULL REFERENCES project_selections(id),
    stage TEXT NOT NULL CHECK (stage IN ('legal', 'finance', 'director')),
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'returned')),
    note TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (selection_id, stage)
);
"""


def initialize(database_url: str) -> None:
    with connect(database_url) as db:
        db.execute("SELECT pg_advisory_xact_lock(432809012771550901)")
        db.execute(SCHEMA)


def database_session() -> Iterator[psycopg.Connection]:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise HTTPException(status_code=503, detail="Set DATABASE_URL or start the app with Docker Compose.")
    try:
        with connect(database_url) as db:
            yield db
    except psycopg.Error as error:
        logger.warning("Project database operation failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="The project database is unavailable.") from error


def required(row: dict | None, label: str) -> dict:
    if row is None:
        raise HTTPException(status_code=404, detail=f"{label} not found.")
    return row


def project(db: psycopg.Connection, project_id: int, *, lock: bool = False) -> dict:
    query = "SELECT * FROM projects WHERE id = %s"
    if lock:
        query += " FOR UPDATE"
    return required(db.execute(query, (project_id,)).fetchone(), "Project")


def item(db: psycopg.Connection, project_id: int, item_id: int) -> dict:
    return required(db.execute(
        "SELECT * FROM project_items WHERE id = %s AND project_id = %s", (item_id, project_id)
    ).fetchone(), "Item")


def document_version(db: psycopg.Connection, project_id: int, version_id: int, *, content: bool = False) -> dict:
    if content:
        query = """
            SELECT v.*, d.title FROM project_document_versions v
            JOIN project_documents d ON d.id = v.document_id WHERE v.id = %s AND d.project_id = %s
        """
    else:
        query = """
            SELECT v.id, v.document_id, v.version, v.filename, v.page_count, v.created_at, d.title,
                   octet_length(v.content) AS size_bytes
            FROM project_document_versions v JOIN project_documents d ON d.id = v.document_id
            WHERE v.id = %s AND d.project_id = %s
        """
    return required(db.execute(query, (version_id, project_id)).fetchone(), "Document version")


def revision(db: psycopg.Connection, project_id: int, item_id: int, revision_id: int) -> dict:
    return required(db.execute("""
        SELECT s.* FROM item_spec_revisions s JOIN project_items i ON i.id = s.item_id
        WHERE s.id = %s AND i.id = %s AND i.project_id = %s
    """, (revision_id, item_id, project_id)).fetchone(), "Spec revision")


def latest_revision(db: psycopg.Connection, item_id: int) -> dict | None:
    return db.execute("""
        SELECT * FROM item_spec_revisions
        WHERE item_id = %s AND approved_at IS NOT NULL ORDER BY number DESC LIMIT 1
    """, (item_id,)).fetchone()


def new_revision(db: psycopg.Connection, item_id: int) -> dict:
    base = latest_revision(db, item_id)
    return db.execute("""
        INSERT INTO item_spec_revisions (item_id, number, based_on, requirements, document_version_ids)
        SELECT %s, COALESCE(MAX(number), 0) + 1, %s, %s, %s
        FROM item_spec_revisions WHERE item_id = %s
        RETURNING *
    """, (item_id, base["id"] if base else None, Jsonb(base["requirements"] if base else []),
          Jsonb(base["document_version_ids"] if base else []), item_id)).fetchone()


def save_requirements(
    db: psycopg.Connection, project_id: int, spec: dict, requirements: list[dict], edit_version: int,
    document_version_ids: list[int] | None = None,
) -> dict:
    if spec["approved_at"]:
        raise HTTPException(status_code=409, detail="Create a draft revision to update an approved spec.")
    if spec["edit_version"] != edit_version:
        raise HTTPException(status_code=409, detail="This draft has changed. Reload it before saving.")
    existing = {entry["id"] for entry in spec["requirements"]}
    used: set[str] = set()
    document_pages: dict[int, int] = {}
    versions = spec["document_version_ids"] if document_version_ids is None else list(dict.fromkeys(document_version_ids))
    for version_id in versions:
        document_pages[version_id] = document_version(db, project_id, version_id)["page_count"]
    for entry in requirements:
        key = entry["id"] or uuid4().hex
        if key in used or (entry["id"] and key not in existing):
            raise HTTPException(status_code=422, detail="A requirement ID must come from this draft and appear once.")
        used.add(key)
        entry["id"] = key
        document_id = entry["document_version_id"]
        if document_id:
            if document_id not in document_pages:
                document_pages[document_id] = document_version(db, project_id, document_id)["page_count"]
            if entry["page"] and entry["page"] > document_pages[document_id]:
                raise HTTPException(status_code=422, detail="The evidence page is outside its PDF version.")
        elif entry["page"]:
            raise HTTPException(status_code=422, detail="Choose a document version for the evidence page.")
    return db.execute("""
        UPDATE item_spec_revisions SET requirements = %s, document_version_ids = %s, edit_version = edit_version + 1,
               updated_at = now()
        WHERE id = %s RETURNING *
    """, (Jsonb(requirements), Jsonb(versions), spec["id"])).fetchone()


def workspace(
    db: psycopg.Connection, details: dict, after_run: int | None = None,
    *, item_id: int | None = None, item_rfq_ids: list[int] | None = None,
) -> dict[str, Any]:
    project_id = details["id"]
    items = db.execute("SELECT * FROM project_items WHERE project_id = %s ORDER BY id", (project_id,)).fetchall()
    specs = db.execute("""
        SELECT s.* FROM item_spec_revisions s JOIN project_items i ON i.id = s.item_id
        WHERE i.project_id = %s ORDER BY s.number DESC
    """, (project_id,)).fetchall()
    documents = db.execute("""
        SELECT v.id, v.document_id, v.version, v.filename, v.page_count, v.created_at, d.title,
               octet_length(v.content) AS size_bytes
        FROM project_document_versions v JOIN project_documents d ON d.id = v.document_id
        WHERE d.project_id = %s ORDER BY d.id DESC, v.version DESC
    """, (project_id,)).fetchall()
    runs = db.execute("""
        WITH scope AS (SELECT %s::bigint AS item_id, %s::bigint[] AS rfq_ids)
        SELECT id, kind, rfq_id, status, result, accepted, dismissed_offers, error, attempt, created_at, finished_at,
               CASE WHEN kind = 'match_vendors' THEN (input->>'item_id')::bigint END AS item_id,
               CASE WHEN kind = 'extract_specs' THEN COALESCE(input->'sources', jsonb_build_array(input)) END AS spec_sources
        FROM project_runs CROSS JOIN scope
        WHERE project_id = %s AND (%s::bigint IS NULL OR id < %s)
          AND (scope.item_id IS NULL OR CASE
              WHEN kind = 'extract_specs' THEN false
              WHEN kind = 'match_vendors' THEN (input->>'item_id')::bigint = scope.item_id
              WHEN input ? 'items' THEN input->'items' @> jsonb_build_array(jsonb_build_object('item_id', scope.item_id))
              WHEN input ? 'issue_id' THEN EXISTS (
                  SELECT 1 FROM project_rfq_issue_items ii
                  WHERE ii.issue_id = (input->>'issue_id')::bigint AND ii.item_id = scope.item_id
              )
              ELSE rfq_id = ANY(scope.rfq_ids)
          END)
        ORDER BY id DESC LIMIT 51
    """, (item_id, item_rfq_ids, project_id, after_run, after_run)).fetchall()
    activity = db.execute("""
        WITH scope AS (SELECT %s::bigint AS item_id, %s::bigint[] AS rfq_ids), events AS (
            SELECT 'spec' AS kind, i.name || ' revision ' || s.number || ' approved' AS label,
                   s.approved_at AS at, i.id AS item_id, NULL::bigint AS rfq_id
            FROM item_spec_revisions s JOIN project_items i ON i.id = s.item_id
            CROSS JOIN scope
            WHERE i.project_id = %s AND s.approved_at IS NOT NULL AND (scope.item_id IS NULL OR i.id = scope.item_id)
            UNION ALL
            SELECT 'issue', r.subject || ' issued', issue.sent_at, scope.item_id, r.id
            FROM project_rfq_issues issue JOIN project_rfqs r ON r.id = issue.rfq_id
            CROSS JOIN scope
            WHERE r.project_id = %s AND (scope.item_id IS NULL OR EXISTS (
                SELECT 1 FROM project_rfq_issue_items ii WHERE ii.issue_id = issue.id AND ii.item_id = scope.item_id
            ))
            UNION ALL
            SELECT 'message', CASE WHEN m.direction = 'inbound' THEN 'Vendor reply' ELSE 'Outbound message' END
                || ' · ' || r.subject, m.sent_at, scope.item_id, r.id
            FROM project_messages m JOIN project_rfqs r ON r.id = m.rfq_id CROSS JOIN scope
            WHERE r.project_id = %s AND (scope.item_id IS NULL OR r.id = ANY(scope.rfq_ids))
            UNION ALL
            SELECT 'quote', v.company_name || ' quote recorded for ' || i.name, o.created_at, i.id, r.id
            FROM project_offers o JOIN project_items i ON i.id = o.item_id
            JOIN project_rfq_issues issue ON issue.id = o.issue_id
            JOIN project_rfqs r ON r.id = issue.rfq_id JOIN vendors v ON v.id = r.vendor_id
            CROSS JOIN scope
            WHERE i.project_id = %s AND (scope.item_id IS NULL OR i.id = scope.item_id)
            UNION ALL
            SELECT 'selection', v.company_name || ' selected for ' || i.name, sel.selected_at, i.id, r.id
            FROM project_selections sel JOIN project_offers o ON o.id = sel.offer_id
            JOIN project_items i ON i.id = o.item_id JOIN project_rfq_issues issue ON issue.id = o.issue_id
            JOIN project_rfqs r ON r.id = issue.rfq_id JOIN vendors v ON v.id = r.vendor_id
            CROSS JOIN scope
            WHERE i.project_id = %s AND (scope.item_id IS NULL OR i.id = scope.item_id)
            UNION ALL
            SELECT 'approval', initcap(a.stage) || CASE WHEN a.decision = 'approved' THEN ' approved ' ELSE ' returned ' END
                || v.company_name || ' for ' || i.name || ' · ' || a.decided_by, a.decided_at, i.id, r.id
            FROM project_approvals a JOIN project_selections sel ON sel.id = a.selection_id
            JOIN project_offers o ON o.id = sel.offer_id
            JOIN project_items i ON i.id = o.item_id JOIN project_rfq_issues issue ON issue.id = o.issue_id
            JOIN project_rfqs r ON r.id = issue.rfq_id JOIN vendors v ON v.id = r.vendor_id
            CROSS JOIN scope
            WHERE i.project_id = %s AND (scope.item_id IS NULL OR i.id = scope.item_id)
        )
        SELECT * FROM events ORDER BY at DESC, label LIMIT 50
    """, (item_id, item_rfq_ids, project_id, project_id, project_id, project_id, project_id, project_id)).fetchall()
    return {
        "project": details, "items": items, "revisions": specs, "documents": documents,
        "runs": runs[:50], "next_run_cursor": runs[49]["id"] if len(runs) > 50 else None, "activity": activity,
    }
