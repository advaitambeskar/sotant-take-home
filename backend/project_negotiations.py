"""Negotiations with shortlisted vendors, one per RFQ and item.

A negotiation opens when an agent-selected vendor's RFQ goes out. Each vendor reply is analyzed, then a `negotiate` run
plans the next move (agents/negotiator.py) and the model words it. The turn is checked by
backend/negotiation_guardrails.py: it is sent on its own only when every check passes, otherwise Dom reviews the draft.
"""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agents.negotiator import Limits, Plan, Terms
from backend import contract_signature as signature
from backend import negotiation_guardrails as guardrails
from backend.notifications import notify
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend import vendor_simulator as simulator
from backend.personas import procurement_writes
from backend.project_store import database_session

TERMINAL = ["agreed", "walked_away", "disqualified", "vendor_declined"]
REPLY_ACTIONS = ("ask", "counter", "escalate")
Db = Annotated[Connection, Depends(database_session)]
Id = Annotated[int, Path(gt=0)]
router = APIRouter(prefix="/api/projects/{project_id}", tags=["Project negotiations"],
                   dependencies=[Depends(procurement_writes)])


def limits_for(db: Connection, item_id: int) -> Limits:
    row = db.execute("""
        SELECT i.target_unit_price, i.walk_away_unit_price, i.target_currency, i.need_by, i.min_warranty_months,
               p.max_negotiation_rounds
        FROM project_items i JOIN projects p ON p.id = i.project_id WHERE i.id = %s
    """, (item_id,)).fetchone()
    return Limits(row["target_currency"] or "GBP",
                  None if row["target_unit_price"] is None else Decimal(row["target_unit_price"]),
                  None if row["walk_away_unit_price"] is None else Decimal(row["walk_away_unit_price"]),
                  row["need_by"], row["min_warranty_months"], row["max_negotiation_rounds"] or 4)


def open_for_delivery(db: Connection, record: dict, items: list[dict]) -> None:
    """Open a negotiation for the agent-selected item once its RFQ is sent. Manual RFQs keep the clarification flow."""
    if not record["outreach_item_id"]:
        return
    for item in items:
        if item["item_id"] != record["outreach_item_id"]:
            continue
        db.execute("""
            INSERT INTO negotiations (project_id, rfq_id, item_id, revision_id, limits, paused)
            VALUES (%s, %s, %s, %s, %s, EXISTS (
                SELECT FROM contracts WHERE item_id = %s AND status <> 'cancelled'
            )) ON CONFLICT (rfq_id, item_id) DO NOTHING
        """, (record["project_id"], record["id"], item["item_id"], item["revision_id"],
              Jsonb(limits_for(db, item["item_id"]).to_json()), item["item_id"]))


def get(db: Connection, negotiation_id: int, *, project_id: int | None = None, lock: bool = False) -> dict:
    return store.required(db.execute(f"""
        SELECT * FROM negotiations WHERE id = %s AND (%s::bigint IS NULL OR project_id = %s)
        {'FOR UPDATE' if lock else ''}
    """, (negotiation_id, project_id, project_id)).fetchone(), "Negotiation")


def for_rfq(db: Connection, rfq_id: int) -> list[dict]:
    negotiations = db.execute("""
        SELECT n.*, i.name AS item_name, sim.scenario AS simulated_scenario
        FROM negotiations n JOIN project_items i ON i.id = n.item_id
        LEFT JOIN vendor_sim_profiles sim ON sim.rfq_id = n.rfq_id
        WHERE n.rfq_id = %s ORDER BY n.id
    """, (rfq_id,)).fetchall()
    for negotiation in negotiations:
        negotiation["turns"] = db.execute("""
            SELECT t.*, d.status AS draft_status, d.subject AS draft_subject, d.body AS draft_body,
                   d.edit_version AS draft_edit_version, delivery.status AS delivery_status
            FROM negotiation_turns t LEFT JOIN project_drafts d ON d.id = t.draft_id
            LEFT JOIN project_deliveries delivery ON delivery.draft_id = d.id
            WHERE t.negotiation_id = %s ORDER BY t.id
        """, (negotiation["id"],)).fetchall()
    return negotiations


def queue_turn(db: Connection, negotiation: dict, message_id: int, reply_run_id: int, *, suffix: str = "") -> dict:
    return sourcing.enqueue(db, negotiation["project_id"], "negotiate", {
        "negotiation_id": negotiation["id"], "message_id": message_id, "reply_run_id": reply_run_id,
        "items": [{"item_id": negotiation["item_id"], "revision_id": negotiation["revision_id"]}],
    }, rfq_id=negotiation["rfq_id"], run_key=f"negotiate:{negotiation['id']}:{message_id}{suffix}")


def notify_dom(db: Connection, negotiation: dict, agreed: bool = False) -> None:
    record = sourcing.rfq(db, negotiation["project_id"], negotiation["rfq_id"])
    title = "Ready to approve" if agreed else "Negotiation needs review"
    notify(db, "procurement", "agreed" if agreed else "escalated", negotiation["project_id"], negotiation["item_id"],
           "rfq", record["id"], f"{title} · {record['company_name']}")


def after_reply_analysis(db: Connection, run: dict, result: dict) -> bool:
    """Queue the negotiation agent for a reply on a negotiated RFQ. True when it replaces the clarification draft."""
    negotiations = db.execute("""
        SELECT * FROM negotiations WHERE rfq_id = %s AND status <> ALL(%s) FOR UPDATE
    """, (run["rfq_id"], TERMINAL)).fetchall()
    if not negotiations:
        return False
    for negotiation in negotiations:
        if negotiation["paused"] and db.execute(
            "SELECT 1 FROM contracts WHERE item_id = %s AND status <> 'cancelled'", (negotiation["item_id"],)
        ).fetchone():
            continue
        if result.get("manual_review"):
            db.execute("""
                UPDATE negotiations SET status = 'awaiting_officer', escalation_reason = %s, updated_at = now()
                WHERE id = %s
            """, ("The reply needs a manual review: " + result["summary"], negotiation["id"]))
            notify_dom(db, negotiation)
            continue
        queue_turn(db, negotiation, result["message_id"], run["id"])
    return True


def context_inputs(db: Connection, run: dict) -> dict:
    """Everything the agent may see. The simulator's private profile is never included."""
    inputs = run["input"]
    negotiation = get(db, inputs["negotiation_id"], project_id=run["project_id"])
    record = sourcing.rfq(db, run["project_id"], negotiation["rfq_id"])
    spec = db.execute("SELECT requirements FROM item_spec_revisions WHERE id = %s",
                      (negotiation["revision_id"],)).fetchone()
    reply_run = db.execute("SELECT result FROM project_runs WHERE id = %s", (inputs["reply_run_id"],)).fetchone()
    message = db.execute("SELECT * FROM project_messages WHERE id = %s", (inputs["message_id"],)).fetchone()
    facts = [fact for fact in (reply_run["result"] or {}).get("evidence", []) if fact["item_id"] == negotiation["item_id"]]
    turns = db.execute("""
        SELECT t.action, t.proposed_terms, t.sent_at FROM negotiation_turns t
        WHERE t.negotiation_id = %s AND t.sent_at IS NOT NULL ORDER BY t.id
    """, (negotiation["id"],)).fetchall()
    last_proposal = next((turn["proposed_terms"] for turn in reversed(turns)
                          if turn["action"] == "counter" and turn["proposed_terms"]), None)
    thread = db.execute("""
        SELECT direction, sent_at, left(body, 4000) AS body FROM project_messages
        WHERE rfq_id = %s ORDER BY sent_at DESC, id DESC LIMIT 6
    """, (negotiation["rfq_id"],)).fetchall()
    # The best terms other vendors offered for the item, without saying who offered them.
    competing = db.execute("""
        SELECT min((n.vendor_terms->>'unit_price')::numeric) AS unit_price,
               min((n.vendor_terms->>'lead_time_days')::integer) AS lead_time_days,
               max((n.vendor_terms->>'warranty_months')::integer) AS warranty_months
        FROM negotiations n WHERE n.item_id = %s AND n.id <> %s AND n.status NOT IN ('disqualified', 'vendor_declined')
    """, (negotiation["item_id"], negotiation["id"])).fetchone()
    competitors = [row["company_name"] for row in db.execute("""
        SELECT DISTINCT v.company_name FROM match_rankings mr JOIN vendors v ON v.id = mr.vendor_id
        WHERE mr.item_id = %s AND v.id <> %s
        UNION SELECT DISTINCT v.company_name FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
        WHERE r.outreach_item_id = %s AND r.id <> %s
    """, (negotiation["item_id"], record["vendor_id"], negotiation["item_id"], record["id"])).fetchall()]
    project = db.execute("SELECT negotiate_real_vendors FROM projects WHERE id = %s", (run["project_id"],)).fetchone()
    return {"negotiation": negotiation, "record": record, "requirements": spec["requirements"], "facts": facts,
            "message": message, "last_proposal": last_proposal, "thread": thread[::-1], "competing": competing,
            "competitors": competitors, "real_vendor_autonomy": project["negotiate_real_vendors"]}


def guardrail_context(negotiation: dict, plan: Plan, vendor_terms: Terms, requirement_status: dict,
                      requirements: list[dict], record: dict, competitors: list[str], autonomy: bool,
                      today: date) -> guardrails.Context:
    return guardrails.Context(
        limits=Limits.from_json(negotiation["limits"]), plan=plan, today=today, round_number=negotiation["round"],
        requirements=requirements, requirement_status=requirement_status, vendor_terms=vendor_terms,
        competitor_names=competitors, recipient_simulated=simulator.is_simulated(record),
        real_vendor_autonomy=autonomy, paused=negotiation["paused"],
    )


def record_turn(db: Connection, run: dict, result: dict, account: str | None) -> str:
    """Store the agent's turn and send it if every guardrail passes. Returns the run status."""
    negotiation = get(db, run["input"]["negotiation_id"], lock=True)
    if negotiation["status"] in TERMINAL:
        return "superseded"
    record = sourcing.rfq(db, run["project_id"], negotiation["rfq_id"])
    turn = result["turn"]
    action, plan = turn["action"], result["plan"]
    proposal = Terms.from_json(turn["proposed_terms"]) if turn["proposed_terms"] else None
    context = guardrail_context(
        {**negotiation, "paused": negotiation["paused"]}, Plan(plan["action"], plan["outcome"],
        Terms.from_json(plan["proposed_terms"]) if plan["proposed_terms"] else None, plan["questions"], plan["reasons"]),
        Terms.from_json(result["vendor_terms"]), result["requirement_status"], result["requirements"], record,
        result["competitors"], result["real_vendor_autonomy"], date.fromisoformat(result["today"]),
    )
    checks = guardrails.check(context, action, proposal, turn["email_body"]) if action != "close" else []
    outcome = plan["outcome"] if action == plan["action"] else "awaiting_officer"
    db.execute("""
        UPDATE negotiations SET vendor_terms = %s, requirement_status = %s, proposed_terms = %s, updated_at = now()
        WHERE id = %s
    """, (Jsonb(result["vendor_terms"]), Jsonb(result["requirement_status"]),
          Jsonb(turn["proposed_terms"]) if turn["proposed_terms"] else None, negotiation["id"]))
    try:
        with db.transaction():
            record_quote(db, {**negotiation, "vendor_terms": result["vendor_terms"],
                              "requirement_status": result["requirement_status"]},
                         result["vendor_terms"], run["input"]["message_id"])
    except HTTPException:
        pass  # A quote that can't be recorded automatically can still be logged by hand.
    draft_id = None
    if action != "close" and turn["email_body"].strip():
        db.execute("""
            UPDATE project_drafts SET status = 'superseded', edit_version = edit_version + 1
            WHERE rfq_id = %s AND kind = 'negotiation' AND status = 'ready'
        """, (record["id"],))
        subject = (record["subject"] if record["subject"].lower().startswith("re:") else f"Re: {record['subject']}")[:200]
        draft_id = db.execute("""
            INSERT INTO project_drafts (rfq_id, run_id, kind, subject, body) VALUES (%s, %s, 'negotiation', %s, %s)
            ON CONFLICT (run_id) DO UPDATE SET run_id = EXCLUDED.run_id RETURNING id
        """, (record["id"], run["id"], subject, turn["email_body"].strip())).fetchone()["id"]
    turn_row = db.execute("""
        INSERT INTO negotiation_turns (negotiation_id, run_id, inbound_message_id, round, action, outcome,
            proposed_terms, vendor_terms, questions, rationale, guardrail_results, draft_id, cited_fact_ids)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (run_id) DO UPDATE SET run_id = EXCLUDED.run_id RETURNING *
    """, (negotiation["id"], run["id"], run["input"]["message_id"], negotiation["round"], action, outcome,
          Jsonb(turn["proposed_terms"]) if turn["proposed_terms"] else None, Jsonb(result["vendor_terms"]),
          Jsonb(turn["questions"]), turn["rationale"], Jsonb(checks), draft_id,
          Jsonb(turn["cited_fact_ids"]))).fetchone()
    if action == "close":
        apply_turn(db, negotiation, turn_row)
        return "succeeded"
    failed = [check for check in checks if not check["passed"]]
    if not failed and draft_id:
        try:
            with db.transaction():
                from backend.project_rfqs import send  # imported late: project_rfqs calls back into this module
                send(db, run["project_id"], draft_id, 1, account or record["gmail_account"] or "")
                db.execute("UPDATE negotiation_turns SET auto_sent = true WHERE id = %s", (turn_row["id"],))
            return "succeeded"
        except HTTPException as error:
            failed = [{"check": "Delivery", "passed": False, "detail": str(error.detail)}]
    reason = "; ".join(f"{check['check']}: {check['detail']}" for check in failed) or "No email was written."
    db.execute("""
        UPDATE negotiations SET status = 'awaiting_officer', escalation_reason = %s, updated_at = now() WHERE id = %s
    """, (reason[:2_000], negotiation["id"]))
    notify_dom(db, negotiation)
    return "succeeded"


def apply_turn(db: Connection, negotiation: dict, turn: dict) -> None:
    """A turn's email is on its way: move the negotiation on. Acceptance records the agreed offer."""
    action = turn["action"]
    status = {"ask": "awaiting_vendor", "counter": "awaiting_vendor", "escalate": "awaiting_vendor",
              "accept": "agreed", "close": "vendor_declined"}.get(action)
    if action == "walk_away":
        status = "disqualified" if turn["outcome"] == "disqualified" else "walked_away"
    round_step = 1 if action in REPLY_ACTIONS else 0
    db.execute("UPDATE negotiation_turns SET sent_at = COALESCE(sent_at, now()) WHERE id = %s", (turn["id"],))
    offer_id = record_quote(db, negotiation, turn["proposed_terms"] or negotiation["vendor_terms"],
                            turn["inbound_message_id"], agreed=True) if action == "accept" else None
    db.execute("""
        UPDATE negotiations SET status = %s, round = round + %s, escalation_reason = NULL,
            agreed_terms = CASE WHEN %s THEN proposed_terms ELSE agreed_terms END,
            agreed_offer_id = COALESCE(%s, agreed_offer_id), updated_at = now()
        WHERE id = %s
    """, (status, round_step, action == "accept", offer_id, negotiation["id"]))
    if offer_id:
        notify_dom(db, negotiation, agreed=True)


def on_draft_queued(db: Connection, draft: dict) -> None:
    """Called when a negotiation draft is queued for delivery, by the agent or by Dom."""
    turn = db.execute("SELECT * FROM negotiation_turns WHERE draft_id = %s", (draft["id"],)).fetchone()
    if not turn or turn["sent_at"]:
        return
    negotiation = get(db, turn["negotiation_id"], lock=True)
    if negotiation["status"] in TERMINAL:
        raise HTTPException(status_code=409, detail="This negotiation has ended.")
    apply_turn(db, negotiation, turn)


def record_quote(db: Connection, negotiation: dict, terms_json: dict | None, message_id: int | None,
                 *, agreed: bool = False) -> int | None:
    """A vendor reply that names a price becomes that vendor's quote. One offer per reply, so re-analysis is a no-op
    and a newer reply supersedes the older quote in the comparison."""
    from backend.project_quotes import OfferInput, insert_offer  # project_quotes imports the shared projects router

    terms = Terms.from_json(terms_json)
    if terms.unit_price is None or not message_id:
        return None
    existing = db.execute("SELECT id FROM project_offers WHERE item_id = %s AND message_id = %s ORDER BY id DESC LIMIT 1",
                          (negotiation["item_id"], message_id)).fetchone()
    if existing:
        if agreed:
            db.execute("UPDATE project_offers SET notes = %s WHERE id = %s",
                       ("Agreed terms, subject to contract.", existing["id"]))
        return existing["id"]
    currency = terms.currency or (negotiation["limits"] or {}).get("currency") or "GBP"
    evidence = (terms_json or {}).get("evidence") or (negotiation["vendor_terms"] or {}).get("evidence") or {}
    issue = store.required(db.execute("""
        SELECT issue.id FROM project_rfq_issues issue JOIN project_rfq_issue_items ii ON ii.issue_id = issue.id
        WHERE issue.rfq_id = %s AND ii.item_id = %s ORDER BY issue.sent_at DESC, issue.id DESC LIMIT 1
    """, (negotiation["rfq_id"], negotiation["item_id"])).fetchone(), "RFQ issue")
    assessments = [{"requirement_id": requirement_id, "excerpt": entry["excerpt"][:4_000],
                    "status": "meets" if entry["status"] == "confirmed" else "deviation"}
                   for requirement_id, entry in (negotiation["requirement_status"] or {}).items()
                   if entry.get("excerpt")]

    def excerpt(key: str, fallback: str) -> str:
        return ((evidence.get(key) or {}).get("excerpt") or fallback)[:1_000]

    price_text = f"{currency} {terms.unit_price:,.2f} per unit"
    comparison: dict = {"price": {"amount": str(terms.unit_price), "currency": currency, "basis": "unit_price",
                                  "evidence": excerpt("unit_price", price_text)}}
    if terms.lead_time_days is not None:
        comparison["delivery"] = {"kind": "days_from_order", "days": terms.lead_time_days,
                                  "evidence": excerpt("lead_time_days", f"{terms.lead_time_days} days from order")}
    if terms.warranty_months is not None:
        comparison["warranty"] = {"months": terms.warranty_months, "coverage": "Vendor warranty",
                                  "evidence": excerpt("warranty_months", f"{terms.warranty_months} months")}
    offer = insert_offer(db, negotiation["project_id"], OfferInput.model_validate({
        "issue_id": issue["id"], "item_id": negotiation["item_id"], "price": f"{terms.unit_price:.2f}",
        "currency": currency,
        "lead_time": "" if terms.lead_time_days is None else f"{terms.lead_time_days} days from order",
        "notes": "Agreed terms, subject to contract." if agreed else "",
        "message_id": message_id, "excerpt": excerpt("unit_price", price_text),
        "assessments": assessments, "comparison_terms": comparison,
    }))
    return offer["id"]


def sync_item_limits(db: Connection, item_id: int) -> None:
    """Item targets are set once per item: open negotiations pick up changes, and any that stopped for review plan
    again with them."""
    limits = Jsonb(limits_for(db, item_id).to_json())
    changed = db.execute("""
        UPDATE negotiations SET limits = %s, updated_at = now()
        WHERE item_id = %s AND status <> ALL(%s) AND limits IS DISTINCT FROM %s RETURNING *
    """, (limits, item_id, TERMINAL, limits)).fetchall()
    for negotiation in changed:
        if negotiation["status"] == "awaiting_officer" and not negotiation["paused"]:
            db.execute("""
                UPDATE project_drafts SET status = 'superseded', edit_version = edit_version + 1
                WHERE rfq_id = %s AND kind = 'negotiation' AND status = 'ready'
            """, (negotiation["rfq_id"],))
            rerun_latest(db, negotiation)


def expects_reply(db: Connection, draft: dict) -> bool:
    if draft["kind"] == "rfq_draft":
        return True
    if draft["kind"] != "negotiation":
        return False
    turn = db.execute("SELECT action FROM negotiation_turns WHERE draft_id = %s", (draft["id"],)).fetchone()
    return bool(turn and turn["action"] in REPLY_ACTIONS)


def queue_simulated_reply(db: Connection, record: dict, delivery: dict, draft: dict | None) -> None:
    """A seeded vendor can't receive mail, so the simulator answers locally."""
    if not draft or not simulator.is_local(record) or not expects_reply(db, draft):
        return
    sourcing.enqueue(db, record["project_id"], "vendor_reply", {"delivery_id": delivery["id"], "draft_id": draft["id"]},
                     rfq_id=record["id"], run_key=f"vendor_reply:{delivery['id']}")


def simulated_reply(db: Connection, rfq_id: int, delivery_id: int, draft_id: int | None) -> str | None:
    """The simulated vendor's answer to one delivered buyer email."""
    negotiation = db.execute("SELECT * FROM negotiations WHERE rfq_id = %s ORDER BY id LIMIT 1", (rfq_id,)).fetchone()
    if not negotiation:
        issue = db.execute("""
            SELECT r.project_id FROM project_rfqs r JOIN project_rfq_issues i ON i.rfq_id = r.id
            WHERE r.id = %s AND i.draft_id = %s
        """, (rfq_id, draft_id)).fetchone()
        if not issue:
            return None
        record = sourcing.rfq(db, issue["project_id"], rfq_id)
        specs = db.execute("""
            SELECT ii.item_id, i.name, s.requirements FROM project_rfq_issues issue
            JOIN project_rfq_issue_items ii ON ii.issue_id = issue.id
            JOIN project_items i ON i.id = ii.item_id JOIN item_spec_revisions s ON s.id = ii.revision_id
            WHERE issue.draft_id = %s ORDER BY ii.item_id
        """, (draft_id,)).fetchall()
        if not specs:
            return None
        context = {"rfq_id": rfq_id, "limits": limits_for(db, specs[0]["item_id"]).to_json()}
        return simulator.manual_reply(db, context, record, specs)
    record = sourcing.rfq(db, negotiation["project_id"], rfq_id)
    spec = db.execute("""
        SELECT s.requirements, i.name FROM item_spec_revisions s JOIN project_items i ON i.id = s.item_id
        WHERE s.id = %s
    """, (negotiation["revision_id"],)).fetchone()
    turn = db.execute("SELECT action, proposed_terms FROM negotiation_turns WHERE draft_id = %s",
                      (draft_id,)).fetchone() if draft_id else None
    if turn and turn["action"] not in REPLY_ACTIONS:
        return None
    buyer = Terms.from_json(turn["proposed_terms"]) if turn and turn["proposed_terms"] else None
    delivery = db.execute("SELECT body FROM project_deliveries WHERE id = %s", (delivery_id,)).fetchone()
    return simulator.reply(db, negotiation, record, key=f"delivery:{delivery_id}", buyer=buyer,
                           item_name=" ".join(spec["name"].split()), requirements=spec["requirements"],
                           buyer_message=delivery["body"] if delivery else "")


def deliver_simulated_reply(db: Connection, run: dict, body: str) -> None:
    from backend import project_outreach as outreach  # project_outreach imports this module

    record = sourcing.rfq(db, run["project_id"], run["rfq_id"])
    if record["closed_at"]:
        return
    delivery = db.execute("SELECT account, subject FROM project_deliveries WHERE id = %s",
                          (run["input"]["delivery_id"],)).fetchone()
    subject = delivery["subject"] if delivery["subject"].lower().startswith("re:") else f"Re: {delivery['subject']}"
    sender = f"{record['contact_name'] or record['company_name']} <{record['contact_email']}>"
    message = db.execute("""
        INSERT INTO project_messages (rfq_id, provider_account, provider_id, direction, sender, subject, body, sent_at,
                                      internet_message_id)
        VALUES (%s, %s, %s, 'inbound', %s, %s, %s, clock_timestamp(), %s)
        ON CONFLICT (rfq_id, provider_account, provider_id) DO NOTHING RETURNING *
    """, (record["id"], delivery["account"], f"simulated-reply:{run['input']['delivery_id']}", sender, subject[:200],
          body, f"<simulated-{run['input']['delivery_id']}@vendor.invalid>")).fetchone()
    if message and run["input"].get("contract_signature"):
        signature.queue_reply(db, record, message, run["input"]["delivery_id"])
    elif message:
        outreach.queue_reply(db, record, message)


class LimitsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_unit_price: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)] | None = None
    walk_away_unit_price: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)] | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "GBP"
    need_by: date | None = None
    min_warranty_months: Annotated[int, Field(ge=0, le=1200)] | None = None
    max_rounds: Annotated[int, Field(ge=1, le=12)] = 4

    @model_validator(mode="after")
    def target_within_walk_away(self) -> "LimitsInput":
        if (self.target_unit_price is not None and self.walk_away_unit_price is not None
                and self.target_unit_price > self.walk_away_unit_price):
            raise ValueError("The target price can't be above the walk-away price.")
        return self


class SimulationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: Literal["cooperative", "firm_on_price", "slow_delivery", "spec_gap", "decline"]
    seed: Annotated[int, Field(ge=0, lt=2**62)] | None = None


def rerun_latest(db: Connection, negotiation: dict) -> dict | None:
    """Plan again from the latest analyzed reply, e.g. after Dom changes limits or resumes."""
    latest = db.execute("""
        SELECT run.id AS reply_run_id, m.id AS message_id FROM project_messages m
        JOIN project_runs run ON run.run_key = 'reply:' || m.id AND run.status = 'succeeded'
        WHERE m.rfq_id = %s AND m.direction = 'inbound' ORDER BY m.sent_at DESC, m.id DESC LIMIT 1
    """, (negotiation["rfq_id"],)).fetchone()
    if not latest:
        return None
    count = db.execute("SELECT count(*) AS total FROM negotiation_turns WHERE negotiation_id = %s",
                       (negotiation["id"],)).fetchone()["total"]
    return queue_turn(db, negotiation, latest["message_id"], latest["reply_run_id"], suffix=f":retry{count}")


def editable(db: Connection, project_id: int, negotiation_id: int) -> dict:
    store.project(db, project_id, lock=True)
    negotiation = get(db, negotiation_id, project_id=project_id, lock=True)
    store.open_item(db, project_id, negotiation["item_id"])
    if negotiation["status"] in TERMINAL:
        raise HTTPException(status_code=409, detail="This negotiation has ended.")
    return negotiation


@router.get("/rfqs/{rfq_id}/negotiations")
def list_negotiations(project_id: Id, rfq_id: Id, db: Db) -> list[dict]:
    sourcing.rfq(db, project_id, rfq_id)
    return for_rfq(db, rfq_id)


@router.post("/negotiations/{negotiation_id}/pause")
def pause(project_id: Id, negotiation_id: Id, db: Db) -> dict:
    editable(db, project_id, negotiation_id)
    return db.execute("UPDATE negotiations SET paused = true, updated_at = now() WHERE id = %s RETURNING *",
                      (negotiation_id,)).fetchone()


@router.post("/negotiations/{negotiation_id}/resume")
def resume(project_id: Id, negotiation_id: Id, db: Db) -> dict:
    negotiation = editable(db, project_id, negotiation_id)
    updated = db.execute("UPDATE negotiations SET paused = false, updated_at = now() WHERE id = %s RETURNING *",
                         (negotiation_id,)).fetchone()
    pending = db.execute("""
        SELECT d.id FROM project_drafts d WHERE d.rfq_id = %s AND d.kind = 'negotiation' AND d.status = 'ready'
    """, (negotiation["rfq_id"],)).fetchone()
    if negotiation["status"] == "awaiting_officer" and not pending:
        rerun_latest(db, updated)
    return updated


@router.post("/negotiations/{negotiation_id}/end")
def end(project_id: Id, negotiation_id: Id, db: Db) -> dict:
    """The officer decides not to go ahead with this vendor's terms."""
    negotiation = editable(db, project_id, negotiation_id)
    db.execute("""
        UPDATE project_drafts SET status = 'superseded', edit_version = edit_version + 1
        WHERE rfq_id = %s AND kind = 'negotiation' AND status = 'ready'
    """, (negotiation["rfq_id"],))
    return db.execute("""
        UPDATE negotiations SET status = 'walked_away', escalation_reason = NULL, updated_at = now()
        WHERE id = %s RETURNING *
    """, (negotiation_id,)).fetchone()


@router.put("/negotiations/{negotiation_id}/limits")
def update_limits(project_id: Id, negotiation_id: Id, payload: LimitsInput, db: Db) -> dict:
    negotiation = editable(db, project_id, negotiation_id)
    limits = Limits(payload.currency, payload.target_unit_price, payload.walk_away_unit_price, payload.need_by,
                    payload.min_warranty_months, payload.max_rounds)
    updated = db.execute("""
        UPDATE negotiations SET limits = %s, updated_at = now() WHERE id = %s RETURNING *
    """, (Jsonb(limits.to_json()), negotiation_id)).fetchone()
    if negotiation["status"] == "awaiting_officer":
        db.execute("""
            UPDATE project_drafts SET status = 'superseded', edit_version = edit_version + 1
            WHERE rfq_id = %s AND kind = 'negotiation' AND status = 'ready'
        """, (negotiation["rfq_id"],))
        rerun_latest(db, updated)
    return updated


@router.put("/rfqs/{rfq_id}/simulation")
def pin_scenario(project_id: Id, rfq_id: Id, payload: SimulationInput, db: Db) -> dict:
    """Fix how the simulated vendor behaves, for demos and tests. Only before the vendor first replies."""
    store.project(db, project_id, lock=True)
    record = sourcing.rfq(db, project_id, rfq_id)
    if not simulator.is_simulated(record):
        raise HTTPException(status_code=409, detail="Only simulated vendors follow a scenario.")
    negotiation = db.execute("SELECT * FROM negotiations WHERE rfq_id = %s ORDER BY id LIMIT 1", (rfq_id,)).fetchone()
    if not negotiation:
        raise HTTPException(status_code=409, detail="Send the RFQ before choosing a scenario.")
    spec = db.execute("SELECT requirements FROM item_spec_revisions WHERE id = %s", (negotiation["revision_id"],)).fetchone()
    profile = simulator.pin(db, negotiation, spec["requirements"], payload.scenario, payload.seed)
    if profile["scenario"] != payload.scenario:
        raise HTTPException(status_code=409, detail="The simulated vendor has already replied.")
    return {"rfq_id": rfq_id, "scenario": profile["scenario"]}
