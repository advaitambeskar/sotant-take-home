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
    CHECK (kind IN ('follow_up', 'rfq_draft', 'extract_specs', 'match_vendors', 'extract_quote', 'analyze_reply',
                    'negotiate', 'vendor_reply', 'draft_contract', 'regret'));
ALTER TABLE project_runs ADD COLUMN IF NOT EXISTS dismissed_offers JSONB NOT NULL DEFAULT '{}';
ALTER TABLE project_drafts DROP CONSTRAINT IF EXISTS project_drafts_kind_check;
ALTER TABLE project_drafts ADD CONSTRAINT project_drafts_kind_check
    CHECK (kind IN ('follow_up', 'rfq_draft', 'reply_follow_up', 'negotiation', 'regret'));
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
ALTER TABLE projects ADD COLUMN IF NOT EXISTS default_need_by DATE;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS default_min_warranty_months INTEGER CHECK (default_min_warranty_months >= 0);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS target_discount_pct NUMERIC(5, 2) NOT NULL DEFAULT 10
    CHECK (target_discount_pct >= 0 AND target_discount_pct < 100);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS max_negotiation_rounds INTEGER NOT NULL DEFAULT 4
    CHECK (max_negotiation_rounds BETWEEN 1 AND 10);
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS target_unit_price NUMERIC(18, 2) CHECK (target_unit_price >= 0);
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS walk_away_unit_price NUMERIC(18, 2) CHECK (walk_away_unit_price >= 0);
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS target_currency TEXT NOT NULL DEFAULT 'GBP';
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS need_by DATE;
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS min_warranty_months INTEGER CHECK (min_warranty_months >= 0);
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS targets_source JSONB NOT NULL DEFAULT '{}';
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS targets_evidence JSONB NOT NULL DEFAULT '[]';
CREATE TABLE IF NOT EXISTS match_rankings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES project_runs(id),
    item_id BIGINT NOT NULL REFERENCES project_items(id),
    revision_id BIGINT NOT NULL REFERENCES item_spec_revisions(id),
    vendor_id BIGINT NOT NULL REFERENCES vendors(id),
    supplier_id BIGINT NOT NULL REFERENCES suppliers(id),
    rank INTEGER,
    status TEXT NOT NULL CHECK (status IN ('shortlisted', 'eligible', 'disqualified')),
    manual BOOLEAN NOT NULL DEFAULT false,
    score NUMERIC(6,2),
    score_breakdown JSONB NOT NULL DEFAULT '{}',
    disqualify_reasons JSONB NOT NULL DEFAULT '[]',
    meets_count INTEGER NOT NULL DEFAULT 0,
    open_mandatory_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, supplier_id),
    CHECK ((status = 'disqualified') = (rank IS NULL))
);
CREATE INDEX IF NOT EXISTS match_rankings_item_idx ON match_rankings (item_id, run_id DESC);
CREATE TABLE IF NOT EXISTS negotiations (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    rfq_id BIGINT NOT NULL REFERENCES project_rfqs(id),
    item_id BIGINT NOT NULL REFERENCES project_items(id),
    revision_id BIGINT NOT NULL REFERENCES item_spec_revisions(id),
    status TEXT NOT NULL DEFAULT 'awaiting_vendor' CHECK (status IN (
        'awaiting_vendor', 'awaiting_officer', 'agreed', 'walked_away', 'disqualified', 'vendor_declined')),
    round INTEGER NOT NULL DEFAULT 0,
    limits JSONB NOT NULL,
    vendor_terms JSONB NOT NULL DEFAULT '{}',
    requirement_status JSONB NOT NULL DEFAULT '{}',
    proposed_terms JSONB,
    agreed_terms JSONB,
    agreed_offer_id BIGINT REFERENCES project_offers(id),
    paused BOOLEAN NOT NULL DEFAULT false,
    escalation_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (rfq_id, item_id)
);
CREATE TABLE IF NOT EXISTS negotiation_turns (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    negotiation_id BIGINT NOT NULL REFERENCES negotiations(id),
    run_id BIGINT UNIQUE REFERENCES project_runs(id),
    inbound_message_id BIGINT REFERENCES project_messages(id),
    round INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('ask', 'counter', 'accept', 'escalate', 'walk_away', 'close')),
    outcome TEXT NOT NULL,
    proposed_terms JSONB,
    vendor_terms JSONB NOT NULL DEFAULT '{}',
    questions JSONB NOT NULL DEFAULT '[]',
    rationale TEXT NOT NULL,
    guardrail_results JSONB NOT NULL DEFAULT '[]',
    draft_id BIGINT UNIQUE REFERENCES project_drafts(id),
    cited_fact_ids JSONB NOT NULL DEFAULT '[]',
    auto_sent BOOLEAN NOT NULL DEFAULT false,
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS vendor_sim_profiles (
    rfq_id BIGINT PRIMARY KEY REFERENCES project_rfqs(id),
    scenario TEXT NOT NULL CHECK (scenario IN ('cooperative', 'firm_on_price', 'slow_delivery', 'spec_gap', 'decline')),
    currency TEXT NOT NULL,
    list_unit_price NUMERIC(18,2) NOT NULL,
    floor_unit_price NUMERIC(18,2) NOT NULL,
    lead_time_days INTEGER NOT NULL,
    best_lead_time_days INTEGER NOT NULL,
    warranty_months INTEGER NOT NULL,
    max_warranty_months INTEGER NOT NULL,
    fails_requirement_id TEXT,
    concession_step NUMERIC(4,3) NOT NULL,
    rounds_to_final INTEGER NOT NULL,
    seed BIGINT NOT NULL,
    state JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS negotiate_real_vendors BOOLEAN NOT NULL DEFAULT false;
-- Retain the old decisions as history on upgrades. They never approve a contract.
ALTER TABLE IF EXISTS project_approvals RENAME TO legacy_selection_approvals;
CREATE TABLE IF NOT EXISTS contracts (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    item_id BIGINT NOT NULL REFERENCES project_items(id),
    selection_id BIGINT UNIQUE NOT NULL REFERENCES project_selections(id),
    status TEXT NOT NULL DEFAULT 'requested' CHECK (status IN (
        'requested', 'drafting', 'draft_ready', 'in_review', 'returned', 'approved', 'sent', 'signed', 'cancelled')),
    terms JSONB NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    body_markdown TEXT,
    flags JSONB NOT NULL DEFAULT '[]',
    document_version_id BIGINT REFERENCES project_document_versions(id),
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    drafted_by TEXT,
    draft_run_id BIGINT REFERENCES project_runs(id),
    sent_at TIMESTAMPTZ,
    signed_at TIMESTAMPTZ,
    signed_by_name TEXT,
    signature_message_id BIGINT REFERENCES project_messages(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS active_contract_per_item ON contracts(item_id) WHERE status <> 'cancelled';
CREATE TABLE IF NOT EXISTS contract_versions (
    contract_id BIGINT NOT NULL REFERENCES contracts(id),
    version INTEGER NOT NULL,
    body_markdown TEXT NOT NULL,
    document_version_id BIGINT NOT NULL REFERENCES project_document_versions(id),
    created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (contract_id, version)
);
ALTER TABLE contract_versions ADD COLUMN IF NOT EXISTS director_threshold NUMERIC;
ALTER TABLE contracts ADD COLUMN IF NOT EXISTS return_to TEXT CHECK (return_to IN ('legal', 'procurement'));
ALTER TABLE contracts ADD COLUMN IF NOT EXISTS vendor_question_id BIGINT REFERENCES project_messages(id);
ALTER TABLE project_items ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ;
ALTER TABLE project_deliveries ADD COLUMN IF NOT EXISTS contract_id BIGINT REFERENCES contracts(id);
ALTER TABLE project_deliveries ADD COLUMN IF NOT EXISTS contract_version INTEGER;
ALTER TABLE project_deliveries ADD COLUMN IF NOT EXISTS queued_by TEXT;
ALTER TABLE project_deliveries DROP CONSTRAINT IF EXISTS project_deliveries_check;
ALTER TABLE project_deliveries DROP CONSTRAINT IF EXISTS project_deliveries_source_check;
ALTER TABLE project_deliveries ADD CONSTRAINT project_deliveries_source_check
    CHECK (num_nonnulls(draft_id, reminder_issue_id, contract_id) = 1
           AND (contract_id IS NULL) = (contract_version IS NULL));
CREATE UNIQUE INDEX IF NOT EXISTS contract_delivery_version_idx ON project_deliveries(contract_id, contract_version);
CREATE TABLE IF NOT EXISTS contract_reviews (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contract_id BIGINT NOT NULL,
    version INTEGER NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('finance', 'director')),
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'returned')),
    return_to TEXT CHECK (return_to IN ('legal', 'procurement')),
    note TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (contract_id, version) REFERENCES contract_versions(contract_id, version),
    UNIQUE (contract_id, version, stage),
    CHECK ((decision = 'returned') = (return_to IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS contract_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contract_id BIGINT NOT NULL REFERENCES contracts(id),
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS notifications (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    persona TEXT NOT NULL,
    kind TEXT NOT NULL,
    project_id BIGINT NOT NULL REFERENCES projects(id),
    item_id BIGINT NOT NULL REFERENCES project_items(id),
    subject_type TEXT NOT NULL,
    subject_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    read_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS notifications_persona_idx ON notifications(persona, id DESC);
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


def open_item(db: psycopg.Connection, project_id: int, item_id: int) -> dict:
    record = item(db, project_id, item_id)
    if record["closed_at"]:
        raise HTTPException(status_code=409, detail="This item is closed because its contract was signed.")
    return record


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
            SELECT 'selection', v.company_name || ' selected for ' || i.name || ' · ' || sel.selected_by, sel.selected_at, i.id, r.id
            FROM project_selections sel JOIN project_offers o ON o.id = sel.offer_id
            JOIN project_items i ON i.id = o.item_id JOIN project_rfq_issues issue ON issue.id = o.issue_id
            JOIN project_rfqs r ON r.id = issue.rfq_id JOIN vendors v ON v.id = r.vendor_id
            CROSS JOIN scope
            WHERE i.project_id = %s AND (scope.item_id IS NULL OR i.id = scope.item_id)
            UNION ALL
            SELECT 'contract', (c.terms->>'vendor') || ' · Contract ' || replace(e.status, '_', ' ')
                   || CASE WHEN e.version > 0 THEN ' v' || e.version ELSE '' END || ' · ' || e.actor,
                   e.created_at, c.item_id, NULL
            FROM contract_events e JOIN contracts c ON c.id = e.contract_id CROSS JOIN scope
            WHERE c.project_id = %s AND (scope.item_id IS NULL OR c.item_id = scope.item_id)
            UNION ALL
            SELECT 'review', initcap(cr.stage) || ' ' || cr.decision || ' contract v' || cr.version || ' · ' || cr.decided_by,
                   cr.decided_at, c.item_id, NULL
            FROM contract_reviews cr JOIN contracts c ON c.id = cr.contract_id CROSS JOIN scope
            WHERE c.project_id = %s AND (scope.item_id IS NULL OR c.item_id = scope.item_id)
            UNION ALL
            SELECT 'negotiation', v.company_name || ' · ' || replace(t.action, '_', ' ') || ' · Negotiation agent',
                   t.created_at, n.item_id, n.rfq_id
            FROM negotiation_turns t JOIN negotiations n ON n.id = t.negotiation_id
            JOIN project_rfqs r ON r.id = n.rfq_id JOIN vendors v ON v.id = r.vendor_id CROSS JOIN scope
            WHERE n.project_id = %s AND (scope.item_id IS NULL OR n.item_id = scope.item_id)
        )
        SELECT * FROM events ORDER BY at DESC, label LIMIT 50
    """, (item_id, item_rfq_ids, *([project_id] * 8))).fetchall()
    return {
        "project": details, "items": items, "revisions": specs, "documents": documents,
        "runs": runs[:50], "next_run_cursor": runs[49]["id"] if len(runs) > 50 else None, "activity": activity,
    }
