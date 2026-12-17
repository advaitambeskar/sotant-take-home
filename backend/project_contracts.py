"""The procurement-to-Legal handoff and versioned contract lifecycle."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints, model_validator

from backend import contract_drafting as drafting
from backend import project_rankings as rankings
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend.notifications import clear_contract_task, notify
from backend.personas import CurrentPersona, director_threshold, require
from backend.project_documents import save_pdf
from backend.projects import Db, Id, Input
from backend.vendor_store import connect

router = APIRouter(prefix="/api/projects/{project_id}", tags=["Contracts"])


class BudgetInput(Input):
    amount: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)] | None
    currency: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")] = "GBP"


def budget_summary(project: dict, selections: list[dict]) -> dict:
    currency = project["budget_currency"]
    known = [entry["spend"] for entry in selections if entry["spend"] and entry["spend"]["currency"] == currency]
    committed = sum((cost["amount"] for cost in known), Decimal(0))
    unpriced = len(selections) - len(known)
    amount = project["budget_amount"]
    return {
        "amount": amount, "currency": currency, "committed": committed, "unpriced_selections": unpriced,
        "remaining": None if amount is None else amount - committed,
        "over_budget": amount is not None and committed > amount,
    }


@router.put("/budget")
def set_budget(project_id: Id, payload: BudgetInput, db: Db, persona: CurrentPersona) -> dict:
    require("set_budget", persona, "set project budgets")
    store.project(db, project_id, lock=True)
    return db.execute("""
        UPDATE projects SET budget_amount = %s, budget_currency = %s WHERE id = %s
        RETURNING id, budget_amount, budget_currency
    """, (payload.amount, payload.currency, project_id)).fetchone()


def record_event(db: Connection, contract: dict, actor: str) -> None:
    db.execute("""
        INSERT INTO contract_events (contract_id, version, status, actor) VALUES (%s, %s, %s, %s)
    """, (contract["id"], contract["version"], contract["status"], actor))


def cancel_previous(db: Connection, item_id: int, actor: str) -> None:
    current = db.execute("SELECT * FROM contracts WHERE item_id = %s AND status <> 'cancelled' FOR UPDATE",
                         (item_id,)).fetchone()
    if not current:
        return
    if current["status"] == "signed" or current["signed_at"]:
        raise HTTPException(status_code=409, detail="A signed contract cannot be replaced.")
    if db.execute("SELECT 1 FROM project_deliveries WHERE contract_id = %s AND status = 'sending'",
                  (current["id"],)).fetchone():
        raise HTTPException(status_code=409, detail="Wait for the signature delivery to be confirmed before replacing it.")
    db.execute("UPDATE project_deliveries SET status = 'cancelled' WHERE contract_id = %s AND status = 'queued'",
               (current["id"],))
    db.execute("UPDATE contracts SET status = 'cancelled' WHERE id = %s", (current["id"],))
    record_event(db, {**current, "status": "cancelled"}, actor)
    db.execute("""
        UPDATE project_runs SET status = 'superseded', finished_at = now(), lease_until = NULL
        WHERE id = %s AND status IN ('queued', 'running', 'failed')
    """, (current["draft_run_id"],))
    db.execute("""
        UPDATE project_drafts d SET status = 'superseded', edit_version = edit_version + 1
        FROM project_runs r WHERE d.run_id = r.id AND d.kind = 'regret' AND d.status = 'ready'
        AND (r.input->>'contract_id')::bigint = %s
    """, (current["id"],))
    db.execute("""
        UPDATE notifications SET read_at = now() WHERE read_at IS NULL AND item_id = %s
        AND (subject_type = 'contract' OR kind = 'regret')
    """, (item_id,))


def draft_regrets(db: Connection, contract: dict, offer: dict) -> None:
    project_id, item_id = contract["project_id"], contract["item_id"]
    ranking = rankings.latest(db, project_id, item_id)
    for vendor in (ranking or {}).get("vendors", []):
        if vendor["status"] != "shortlisted" or vendor["supplier_id"] == offer["supplier_id"] or not vendor["rfq_id"]:
            continue
        record = sourcing.rfq(db, project_id, vendor["rfq_id"])
        if record["closed_at"]:
            continue
        inputs = {"contract_id": contract["id"], "items": [{"item_id": item_id, "revision_id": offer["revision_id"]}]}
        run = db.execute("""
            INSERT INTO project_runs (project_id, rfq_id, kind, input, status, finished_at)
            VALUES (%s, %s, 'regret', %s, 'succeeded', now()) RETURNING id
        """, (project_id, record["id"], Jsonb(inputs))).fetchone()
        body = (f"Thank you for your time on {offer['item_name']}. We have decided to proceed with another supplier "
                "for this item. We appreciate your interest and hope to work together in future.")
        db.execute("""
            INSERT INTO project_drafts (rfq_id, run_id, kind, subject, body) VALUES (%s, %s, 'regret', %s, %s)
        """, (record["id"], run["id"], f"Re: {record['subject']}"[:200], body))
        notify(db, "procurement", "regret", project_id, item_id, "rfq", record["id"],
               f"Review regret email · {vendor['company_name']}")


def request_contract(db: Connection, project: dict, selection: dict, offer: dict) -> dict:
    """Called inside the selection transaction with the project locked."""
    project_id, item_id = project["id"], offer["item_id"]
    cancel_previous(db, item_id, selection["selected_by"])
    terms = drafting.snapshot(project, store.item(db, project_id, item_id), offer, date.today())
    contract = db.execute("""
        INSERT INTO contracts (project_id, item_id, selection_id, terms)
        VALUES (%s, %s, %s, %s) RETURNING *
    """, (project_id, item_id, selection["id"], Jsonb(terms))).fetchone()
    record_event(db, contract, selection["selected_by"])
    db.execute("""
        UPDATE negotiations SET paused = true, updated_at = now()
        WHERE item_id = %s AND status IN ('awaiting_vendor', 'awaiting_officer')
    """, (item_id,))
    db.execute("""
        UPDATE project_runs run SET status = 'superseded', lease_until = NULL, finished_at = now()
        FROM project_rfqs r WHERE run.rfq_id = r.id AND r.outreach_item_id = %s
        AND run.kind IN ('rfq_draft', 'negotiate') AND run.status IN ('queued', 'running', 'failed')
    """, (item_id,))
    # Retire unsent alternatives so a stale escalation or bulk send cannot restart outreach.
    db.execute("""
        UPDATE project_drafts d SET status = 'superseded', edit_version = edit_version + 1
        FROM project_rfqs r WHERE d.rfq_id = r.id AND r.outreach_item_id = %s
        AND d.kind IN ('negotiation', 'rfq_draft') AND d.status = 'ready'
        AND NOT EXISTS (SELECT FROM project_deliveries x WHERE x.draft_id = d.id AND x.status = 'sending')
        AND NOT EXISTS (SELECT FROM negotiation_turns t WHERE t.draft_id = d.id
                        AND t.sent_at IS NOT NULL AND t.action IN ('accept', 'walk_away'))
    """, (item_id,))
    db.execute("""
        UPDATE notifications SET read_at = now() WHERE item_id = %s AND read_at IS NULL AND kind IN ('agreed','escalated')
    """, (item_id,))
    draft_regrets(db, contract, offer)
    notify(db, "legal", "contract_requested", project_id, item_id, "contract", contract["id"],
           f"Draft supply agreement · {terms['vendor']}")
    return contract


def get_contract(db: Connection, project_id: int, contract_id: int) -> dict:
    return store.required(db.execute("""
        SELECT c.*, s.rationale, s.selected_by, r.error AS draft_error
        FROM contracts c JOIN project_selections s ON s.id = c.selection_id
        LEFT JOIN project_runs r ON r.id = c.draft_run_id
        WHERE c.project_id = %s AND c.id = %s
    """, (project_id, contract_id)).fetchone(), "Contract")


@router.get("/contracts")
def list_contracts(project_id: Id, db: Db) -> dict:
    project = store.project(db, project_id)
    rows = db.execute("""
        SELECT c.id, c.project_id, c.item_id, c.selection_id, c.version, c.status, c.requested_at,
               s.offer_id, s.rationale, c.return_to, c.terms->>'vendor' AS vendor, c.terms->>'item' AS item,
               c.terms->>'total' AS total, c.terms->>'currency' AS currency
        FROM contracts c JOIN project_selections s ON s.id = c.selection_id
        WHERE c.project_id = %s AND c.status <> 'cancelled' ORDER BY c.id DESC
    """, (project_id,)).fetchall()
    for row in rows:
        row["spend"] = None if row["total"] is None else {"amount": Decimal(row["total"]), "currency": row["currency"]}
    return {"items": rows, "budget": budget_summary(project, rows)}


@router.get("/contracts/{contract_id}")
def contract_details(project_id: Id, contract_id: Id, db: Db) -> dict:
    contract = get_contract(db, project_id, contract_id)
    contract["versions"] = db.execute("""
        SELECT version, document_version_id, created_by, created_at FROM contract_versions
        WHERE contract_id = %s ORDER BY version DESC
    """, (contract_id,)).fetchall()
    contract["commercial"] = drafting.commercial_fields(contract["terms"])
    contract.update(review_progress(db, contract))
    contract["signature_delivery"] = db.execute("""
        SELECT status, error FROM project_deliveries WHERE contract_id = %s AND contract_version = %s
    """, (contract_id, contract["version"])).fetchone()
    contract["can_reopen"] = contract["status"] == "returned" and contract["return_to"] == "procurement" and bool(
        db.execute("SELECT 1 FROM negotiations WHERE item_id = %s AND rfq_id = %s",
                   (contract["item_id"], contract["terms"]["rfq_id"])).fetchone()
    )
    return contract


@router.post("/contracts/{contract_id}/draft", status_code=202)
def start_draft(project_id: Id, contract_id: Id, db: Db, persona: CurrentPersona) -> dict:
    require("draft_contract", persona, "draft contracts")
    store.project(db, project_id, lock=True)
    contract = get_contract(db, project_id, contract_id)
    if contract["status"] != "requested" and not (contract["status"] == "drafting" and contract["draft_error"]):
        raise HTTPException(status_code=409, detail="This request is no longer awaiting a draft.")
    run = sourcing.enqueue(db, project_id, "draft_contract", {
        "contract_id": contract_id, "items": [{"item_id": contract["item_id"]}],
    })
    updated = db.execute("""
        UPDATE contracts SET status = 'drafting', drafted_by = %s, draft_run_id = %s WHERE id = %s RETURNING *
    """, (persona.actor, run["id"], contract_id)).fetchone()
    record_event(db, updated, persona.actor)
    return run


def draft_contract(database_url: str, run: dict) -> dict:
    with connect(database_url) as db:
        contract = get_contract(db, run["project_id"], run["input"]["contract_id"])
    terms = contract["terms"]
    body = drafting.draft(terms)
    return {"body_markdown": body, "flags": drafting.flags(terms),
            "pdf": drafting.render_pdf(body, contract["id"], 1)}


def save_version(db: Connection, contract: dict, body: str, pdf: bytes, flags: list[str], actor: str) -> dict:
    version = contract["version"] + 1
    project_id = contract["project_id"]
    document_id = None
    if contract["document_version_id"]:
        document_id = store.document_version(db, project_id, contract["document_version_id"])["document_id"]
    document = save_pdf(db, project_id, f"Supply agreement · {contract['terms']['vendor']}",
                        f"contract-{contract['id']}-v{version}.pdf", pdf, document_id=document_id)
    db.execute("""
        INSERT INTO contract_versions (contract_id, version, body_markdown, document_version_id, created_by)
        VALUES (%s, %s, %s, %s, %s)
    """, (contract["id"], version, body, document["id"], actor))
    updated = db.execute("""
        UPDATE contracts SET version = %s, body_markdown = %s, document_version_id = %s,
            flags = %s, status = 'draft_ready', return_to = NULL WHERE id = %s RETURNING *
    """, (version, body, document["id"], Jsonb(flags), contract["id"])).fetchone()
    record_event(db, updated, actor)
    return updated


def draft_failed(db: Connection, run: dict) -> None:
    contract = db.execute("""
        UPDATE contracts SET status = 'requested' WHERE draft_run_id = %s AND status = 'drafting' RETURNING *
    """, (run["id"],)).fetchone()
    if contract:
        record_event(db, contract, "Contract drafting agent")


def finish_draft(db: Connection, run: dict, result: dict) -> str:
    contract = get_contract(db, run["project_id"], run["input"]["contract_id"])
    if contract["status"] != "drafting" or contract["draft_run_id"] != run["id"]:
        result.clear()
        return "superseded"
    updated = save_version(db, contract, result.pop("body_markdown"), result.pop("pdf"), result["flags"],
                           "Contract drafting agent")
    result["document_version_id"] = updated["document_version_id"]
    return "succeeded"


class ContractVersion(Input):
    version: Annotated[int, Field(gt=0)]


class ContractEdit(ContractVersion):
    body_markdown: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1_000_000)]


def ready_draft(db: Connection, project_id: int, contract_id: int, version: int) -> dict:
    store.project(db, project_id, lock=True)
    contract = get_contract(db, project_id, contract_id)
    if contract["status"] != "draft_ready" or contract["version"] != version:
        raise HTTPException(status_code=409, detail="This draft has changed. Reload the contract before continuing.")
    return contract


@router.put("/contracts/{contract_id}")
def edit_contract(project_id: Id, contract_id: Id, payload: ContractEdit, db: Db, persona: CurrentPersona) -> dict:
    require("draft_contract", persona, "edit contracts")
    store.project(db, project_id, lock=True)
    contract = get_contract(db, project_id, contract_id)
    returned_to_legal = contract["status"] == "returned" and contract["return_to"] == "legal"
    if contract["version"] != payload.version or (contract["status"] != "draft_ready" and not returned_to_legal):
        raise HTTPException(status_code=409, detail="This draft has changed. Reload the contract before continuing.")
    if payload.body_markdown == contract["body_markdown"] and not returned_to_legal:
        return contract
    pdf = drafting.render_pdf(payload.body_markdown, contract_id, payload.version + 1)
    return save_version(db, contract, payload.body_markdown, pdf, contract["flags"], persona.actor)


@router.post("/contracts/{contract_id}/review")
def submit_review(project_id: Id, contract_id: Id, payload: ContractVersion, db: Db, persona: CurrentPersona) -> dict:
    require("draft_contract", persona, "send contracts for review")
    contract = ready_draft(db, project_id, contract_id, payload.version)
    if not drafting.matches_snapshot(contract["body_markdown"], contract["terms"]):
        raise HTTPException(status_code=409, detail="Restore the approved schedules and figures before review. "
                            "Check prices, dates, delivery, warranty and validity against the original draft.")
    db.execute("""
        UPDATE contract_versions SET director_threshold = %s WHERE contract_id = %s AND version = %s
    """, (director_threshold(), contract_id, payload.version))
    updated = db.execute("UPDATE contracts SET status = 'in_review' WHERE id = %s RETURNING *",
                         (contract_id,)).fetchone()
    record_event(db, updated, persona.actor)
    clear_contract_task(db, contract_id, "legal")
    notify(db, "finance", "contract_in_review", project_id, contract["item_id"], "contract", contract_id,
           f"Review supply agreement · {contract['terms']['vendor']}")
    return updated

def review_progress(db: Connection, contract: dict) -> dict:
    reviews = db.execute("""
        SELECT * FROM contract_reviews WHERE contract_id = %s ORDER BY version DESC, id
    """, (contract["id"],)).fetchall()
    version = db.execute("""
        SELECT director_threshold FROM contract_versions WHERE contract_id = %s AND version = %s
    """, (contract["id"], contract["version"])).fetchone()
    threshold = (version or {}).get("director_threshold")
    if threshold is None:
        threshold = director_threshold()
    total = contract["terms"]["total"]
    stages = ["finance"]
    if total is None or contract["terms"]["currency"] != "GBP" or Decimal(total) >= threshold:
        stages.append("director")
    approvals = {row["stage"] for row in reviews if row["version"] == contract["version"]
                 and row["decision"] == "approved"}
    pending = next((stage for stage in stages if stage not in approvals), None)
    return {"reviews": reviews, "required_stages": stages,
            "pending_stage": pending if contract["status"] == "in_review" else None}


class ReviewInput(ContractVersion):
    decision: Literal["approved", "returned"]
    return_to: Literal["legal", "procurement"] | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]

    @model_validator(mode="after")
    def validate_destination(self) -> "ReviewInput":
        if (self.decision == "returned") != (self.return_to is not None):
            raise ValueError("Specify a return destination for a returned contract.")
        return self


def change_status(db: Connection, contract: dict, status: str, actor: str, *, return_to: str | None = None) -> dict:
    updated = db.execute("UPDATE contracts SET status = %s, return_to = %s WHERE id = %s RETURNING *",
                         (status, return_to, contract["id"])).fetchone()
    record_event(db, updated, actor)
    return updated


def contract_task(db: Connection, contract: dict, persona: str, kind: str, label: str) -> None:
    notify(db, persona, kind, contract["project_id"], contract["item_id"], "contract", contract["id"],
           f"{label} · {contract['terms']['vendor']}")


@router.post("/contracts/{contract_id}/reviews", status_code=201)
def decide_review(project_id: Id, contract_id: Id, payload: ReviewInput, db: Db, persona: CurrentPersona) -> dict:
    stage = persona.approval_stage
    require(f"approve_{stage}", persona, "review contracts")
    store.project(db, project_id, lock=True)
    contract = get_contract(db, project_id, contract_id)
    progress = review_progress(db, contract)
    if contract["version"] != payload.version or contract["status"] != "in_review" or progress["pending_stage"] != stage:
        raise HTTPException(status_code=409, detail="This contract version is not awaiting your review.")
    # Phase 4 drafts already in review pick up the current threshold when their first decision is recorded.
    db.execute("""
        UPDATE contract_versions SET director_threshold = COALESCE(director_threshold, %s)
        WHERE contract_id = %s AND version = %s
    """, (director_threshold(), contract_id, payload.version))
    review = db.execute("""
        INSERT INTO contract_reviews (contract_id, version, stage, decision, return_to, note, decided_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
    """, (contract_id, payload.version, stage, payload.decision, payload.return_to, payload.note, persona.actor)).fetchone()
    clear_contract_task(db, contract_id, persona.id)
    if payload.return_to:
        change_status(db, contract, "returned", persona.actor, return_to=payload.return_to)
        contract_task(db, contract, payload.return_to, "contract_returned", "Contract returned")
    elif stage == progress["required_stages"][-1]:
        change_status(db, contract, "approved", persona.actor)
        contract_task(db, contract, "procurement", "contract_approved", "Ready to send to vendor")
    else:
        contract_task(db, contract, "director", "contract_in_review", "Review supply agreement")
    return review


@router.post("/contracts/{contract_id}/reopen")
def reopen_negotiation(project_id: Id, contract_id: Id, payload: ContractVersion, db: Db, persona: CurrentPersona) -> dict:
    require("procure", persona, "reopen negotiations")
    store.project(db, project_id, lock=True)
    contract = get_contract(db, project_id, contract_id)
    if (contract["version"] != payload.version or contract["status"] != "returned"
            or contract["return_to"] != "procurement"):
        raise HTTPException(status_code=409, detail="This contract is not awaiting Procurement changes.")
    negotiation = store.required(db.execute("""
        UPDATE negotiations SET status = 'awaiting_officer', paused = true, escalation_reason = 'Contract returned by a reviewer.',
            agreed_offer_id = NULL, agreed_terms = NULL, round = 0, updated_at = now()
        WHERE item_id = %s AND rfq_id = %s RETURNING id
    """, (contract["item_id"], contract["terms"]["rfq_id"])).fetchone(), "Negotiation")
    cancel_previous(db, contract["item_id"], persona.actor)
    return {"negotiation_id": negotiation["id"]}

@router.post("/contracts/{contract_id}/send-for-signature", status_code=202)
def send_for_signature(project_id: Id, contract_id: Id, payload: ContractVersion, db: Db, persona: CurrentPersona) -> dict:
    from backend import project_mail as mail
    from backend import project_outreach as outreach
    from backend import vendor_simulator

    # Once every required reviewer has approved, procurement owns the vendor relationship and sends the agreement.
    require("procure", persona, "send contracts to the vendor")
    store.project(db, project_id, lock=True)
    contract = get_contract(db, project_id, contract_id)
    version = payload.version
    if contract["version"] != version:
        raise HTTPException(status_code=409, detail="Reload the approved version before sending.")
    existing = db.execute("""
        SELECT id, status FROM project_deliveries WHERE contract_id = %s AND contract_version = %s
    """, (contract_id, version)).fetchone()
    if existing and existing["status"] in ("queued", "sending", "sent"):
        return existing
    if contract["status"] != "approved" or not drafting.matches_snapshot(contract["body_markdown"], contract["terms"]):
        raise HTTPException(status_code=409, detail="Approve this version and verify its commercial terms before sending.")
    record = sourcing.rfq(db, project_id, contract["terms"]["rfq_id"])
    if record["closed_at"]:
        raise HTTPException(status_code=409, detail="Reopen the vendor’s RFQ before sending the agreement.")
    local = vendor_simulator.is_local(record)
    account = "" if local else mail.gmail_account()
    if not local and (not record["gmail_thread_id"] or record["gmail_account"] != account):
        raise HTTPException(status_code=409, detail="Link the vendor’s Gmail thread with the configured buyer account.")
    if db.execute("SELECT 1 FROM project_deliveries WHERE rfq_id = %s AND status IN ('queued', 'sending')",
                  (record["id"],)).fetchone():
        raise HTTPException(status_code=409, detail="Wait for the current vendor email to finish sending.")
    # The approved agreement goes with the specification it schedules, never internal review evidence.
    spec = db.execute("SELECT document_version_ids FROM item_spec_revisions WHERE id = %s",
                      (contract["terms"]["revision_id"],)).fetchone()
    _, attachments = outreach.draft_attachments(
        db, project_id, [], [contract["document_version_id"], *((spec or {}).get("document_version_ids") or [])])
    return outreach.queue_delivery(
        db, record, account=account, subject=record["subject"],
        body=(f"Please find attached our supply agreement (contract {contract_id} version {version}) and the "
              "technical specification it refers to. Please review and reply to confirm your acceptance."),
        items=[], attachment_version_ids=attachments, contract_id=contract_id, contract_version=version,
        queued_by=persona.actor,
    )
