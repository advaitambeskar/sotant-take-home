"""Internal approval of vendor selections.

Every current selection (the latest one per item) needs Legal and Finance approval. The director signs off last when
the selection's spend reaches the threshold, or when the spend can't be established in GBP. A return from any stage
sends the selection back to procurement, which records a new selection to start the chain again.
"""
import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from psycopg import Connection
from pydantic import Field, StringConstraints, model_validator

from agents.vendor_preferences import ComparisonTerms
from backend import project_store as store
from backend.personas import ApprovalStage, CurrentPersona, Persona, director_threshold, require
from backend.projects import Db, Id, Input

router = APIRouter(tags=["Approvals"])
STAGE_ORDER: tuple[ApprovalStage, ...] = ("legal", "finance", "director")
STAGE_PREREQUISITES: dict[ApprovalStage, tuple[ApprovalStage, ...]] = {
    "legal": (), "finance": (), "director": ("legal", "finance"),
}
QUANTITY = re.compile(r"^\s*(\d+(?:\.\d+)?)")


class DecisionInput(Input):
    decision: Literal["approved", "returned"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4_000)] = ""

    @model_validator(mode="after")
    def returns_need_a_reason(self) -> "DecisionInput":
        if self.decision == "returned" and not self.note:
            raise ValueError("Explain why the selection is being returned.")
        return self


class BudgetInput(Input):
    amount: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)] | None
    currency: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")] = "GBP"


def spend(selection: dict) -> dict | None:
    """The committed amount for a selection, from the reviewed price terms, or None when it isn't established."""
    try:
        price = ComparisonTerms.model_validate(selection["comparison_terms"] or {}).price
    except ValueError:
        price = None
    if price is None:
        return None
    if price.basis == "item_total":
        return {"amount": price.amount, "currency": price.currency, "basis": "Quoted item total"}
    quantity = QUANTITY.match(selection["quantity"] or "")
    if not quantity:
        return None
    try:
        units = Decimal(quantity[1])
    except InvalidOperation:
        return None
    return {"amount": price.amount * units, "currency": price.currency,
            "basis": f"Unit price × {quantity[1]} ({selection['quantity'].strip()})"}


def required_stages(cost: dict | None) -> tuple[list[ApprovalStage], str]:
    threshold = director_threshold()
    if cost is None:
        return list(STAGE_ORDER), "The spend isn't established from reviewed price terms, so the director signs off."
    if cost["currency"] != "GBP":
        return list(STAGE_ORDER), f"The spend is in {cost['currency']}, so the director signs off."
    if cost["amount"] >= threshold:
        return list(STAGE_ORDER), f"The spend is at or above the GBP {threshold:,.2f} director threshold."
    return ["legal", "finance"], f"The spend is below the GBP {threshold:,.2f} director threshold."


def current_selections(db: Connection, project_id: int | None = None) -> list[dict]:
    rows = db.execute("""
        SELECT * FROM (
            SELECT DISTINCT ON (o.item_id)
                   sel.id AS selection_id, sel.selected_by, sel.selected_at, sel.rationale,
                   o.id AS offer_id, o.price, o.currency, o.comparison_terms, o.lead_time,
                   i.id AS item_id, i.name AS item_name, i.quantity,
                   p.id AS project_id, p.name AS project_name, r.id AS rfq_id, v.company_name
            FROM project_selections sel JOIN project_offers o ON o.id = sel.offer_id
            JOIN project_items i ON i.id = o.item_id JOIN projects p ON p.id = i.project_id
            JOIN project_rfq_issues issue ON issue.id = o.issue_id JOIN project_rfqs r ON r.id = issue.rfq_id
            JOIN vendors v ON v.id = r.vendor_id
            WHERE (%s::bigint IS NULL OR p.id = %s)
            ORDER BY o.item_id, sel.id DESC
        ) latest ORDER BY selected_at DESC, selection_id DESC
    """, (project_id, project_id)).fetchall()
    decisions: dict[int, list[dict]] = {}
    if rows:
        for decision in db.execute("""
            SELECT * FROM project_approvals WHERE selection_id = ANY(%s) ORDER BY decided_at, id
        """, ([row["selection_id"] for row in rows],)).fetchall():
            decisions.setdefault(decision["selection_id"], []).append(decision)
    return [with_status(row, decisions.get(row["selection_id"], [])) for row in rows]


def with_status(selection: dict, decisions: list[dict]) -> dict:
    cost = spend(selection)
    stages, reason = required_stages(cost)
    by_stage = {decision["stage"]: decision for decision in decisions}
    returned = next((decision for decision in decisions if decision["decision"] == "returned"), None)
    approved = [stage for stage in stages if by_stage.get(stage, {}).get("decision") == "approved"]
    if returned:
        status, open_stages = "returned", []
    elif len(approved) == len(stages):
        status, open_stages = "approved", []
    else:
        status = "pending"
        open_stages = [stage for stage in stages if stage not in by_stage
                       and all(by_stage.get(prior, {}).get("decision") == "approved"
                               for prior in STAGE_PREREQUISITES[stage] if prior in stages)]
    return {
        **{key: value for key, value in selection.items() if key != "comparison_terms"},
        "spend": cost,
        "required_stages": stages,
        "requirement_reason": reason,
        "decisions": decisions,
        "status": status,
        "open_stages": open_stages,
    }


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


def for_persona(selection: dict, persona: Persona) -> dict:
    stage = persona.approval_stage
    return {**selection, "can_decide": stage is not None and stage in selection["open_stages"]}


@router.get("/api/approvals")
def list_approvals(db: Db, persona: CurrentPersona) -> dict:
    selections = [for_persona(entry, persona) for entry in current_selections(db)]
    projects = {row["id"]: row for row in db.execute(
        "SELECT id, name, budget_amount, budget_currency FROM projects WHERE id = ANY(%s)",
        (list({entry["project_id"] for entry in selections}),),
    ).fetchall()} if selections else {}
    budgets = {project_id: budget_summary(project, [entry for entry in selections if entry["project_id"] == project_id])
               for project_id, project in projects.items()}
    return {"items": selections, "budgets": {str(key): value for key, value in budgets.items()}}


@router.get("/api/projects/{project_id}/approvals")
def project_approvals(project_id: Id, db: Db, persona: CurrentPersona) -> dict:
    details = store.project(db, project_id)
    selections = [for_persona(entry, persona) for entry in current_selections(db, project_id)]
    return {"items": selections, "budget": budget_summary(details, selections)}


@router.put("/api/projects/{project_id}/budget")
def set_budget(project_id: Id, payload: BudgetInput, db: Db, persona: CurrentPersona) -> dict:
    require("set_budget", persona, "set project budgets")
    store.project(db, project_id, lock=True)
    return db.execute("""
        UPDATE projects SET budget_amount = %s, budget_currency = %s WHERE id = %s
        RETURNING id, budget_amount, budget_currency
    """, (payload.amount, payload.currency, project_id)).fetchone()


@router.post("/api/projects/{project_id}/selections/{selection_id}/approvals", status_code=201)
def decide(project_id: Id, selection_id: Id, payload: DecisionInput, db: Db, persona: CurrentPersona) -> dict:
    stage = persona.approval_stage
    if stage is None:
        raise HTTPException(status_code=403, detail=f"{persona.actor} doesn't approve vendor selections.")
    require(f"approve_{stage}", persona, f"record the {stage} approval")
    store.project(db, project_id, lock=True)
    selection = next((entry for entry in current_selections(db, project_id) if entry["selection_id"] == selection_id), None)
    if selection is None:
        raise HTTPException(status_code=404, detail="This isn't the current selection for an item in this project.")
    existing = next((entry for entry in selection["decisions"] if entry["stage"] == stage), None)
    if existing:
        if existing["decision"] == payload.decision and existing["note"] == payload.note:
            return existing
        raise HTTPException(status_code=409, detail=f"The {stage} decision is already recorded for this selection.")
    if stage not in selection["required_stages"]:
        raise HTTPException(status_code=409, detail=f"This selection doesn't need {stage} approval. "
                            + selection["requirement_reason"])
    if selection["status"] == "returned":
        raise HTTPException(status_code=409, detail="This selection was returned to procurement.")
    if stage not in selection["open_stages"]:
        raise HTTPException(status_code=409, detail="Legal and Finance approve before the director signs off.")
    return db.execute("""
        INSERT INTO project_approvals (selection_id, stage, decision, note, decided_by)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
    """, (selection_id, stage, payload.decision, payload.note, persona.actor)).fetchone()


def require_approved(db: Connection, project_id: int) -> list[dict]:
    selections = current_selections(db, project_id)
    waiting = [entry["item_name"] for entry in selections if entry["status"] != "approved"]
    if waiting:
        raise HTTPException(status_code=409, detail="Finish internal approval before downloading the procurement pack. "
                            f"Waiting on: {', '.join(waiting)}.")
    return selections
