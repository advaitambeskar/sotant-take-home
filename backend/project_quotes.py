import json
from tempfile import SpooledTemporaryFile
from typing import Annotated, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints

from agents.vendor_preferences import ComparisonTerms, Criterion, Feature, company_key
from backend import project_approvals as approvals
from backend import project_evidence as evidence
from backend import project_preferences as preferences
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend.projects import (
    AcceptInput, Db, Description, Id, Input, RecordId, ShortText, proposal, record_acceptance,
)
from backend.personas import CurrentPersona, procurement_writes

router = APIRouter(
    prefix="/api/projects/{project_id}", tags=["Project quotes"], dependencies=[Depends(procurement_writes)],
)


class Assessment(Input):
    requirement_id: Annotated[str, StringConstraints(pattern="^[0-9a-f]{32}$")]
    status: Literal["meets", "deviation", "unclear"]
    excerpt: Description = ""


class QuoteSource(Input):
    issue_id: RecordId
    message_id: RecordId
    document_version_id: RecordId | None = None
    item_id: RecordId | None = None


class OfferInput(Input):
    issue_id: RecordId
    item_id: RecordId
    price: ShortText = ""
    currency: ShortText = ""
    lead_time: ShortText = ""
    notes: Description = ""
    message_id: RecordId | None = None
    document_version_id: RecordId | None = None
    document_page: Annotated[int, Field(gt=0)] | None = None
    excerpt: Description = ""
    assessments: Annotated[list[Assessment], Field(max_length=200)] = Field(default_factory=list)
    comparison_terms: ComparisonTerms = Field(default_factory=ComparisonTerms)


class AcceptOfferInput(AcceptInput):
    comparison_terms: ComparisonTerms = Field(default_factory=ComparisonTerms)


class SelectionInput(Input):
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4_000)] | None = None
    deciding_criterion: Criterion | None = None
    decision_token: Annotated[str, StringConstraints(pattern="^[0-9a-f]{64}$")] | None = None


def prepare_decision(
    db: Connection, project_id: int, item_id: int,
) -> tuple[list[dict], preferences.CompanyPreferences, dict[int, dict[Criterion, Feature]], dict]:
    revision = store.latest_revision(db, item_id)
    offers = sourcing.offers(db, project_id, item_id)
    chains = evidence.evidence_chains(db, project_id, item_id, revision, sourcing.rfq_summaries(db, project_id))
    for offer in offers:
        if revision and offer["revision_id"] == revision["id"]:
            offer["review_flags"] = evidence.quote_review_flags(offer, chains[company_key(offer["company_name"])])
    company = preferences.company_preferences(db, project_id)
    features = preferences.compare_quotes(company, project_id, offers)
    package = evidence.decision_package(item_id, revision, chains, offers, company.summary())
    return offers, company, features, package


@router.get("/items/{item_id}/decision-package")
def get_decision_package(project_id: Id, item_id: Id, db: Db) -> dict:
    store.item(db, project_id, item_id)
    offers, _, _, package = prepare_decision(db, project_id, item_id)
    return {"decision": package, "offers": offers}


def issued_items(db: Connection, project_id: int, issue_id: int) -> list[dict]:
    items = db.execute("""
        SELECT i.id AS item_id, i.name AS item_name, s.id AS revision_id, s.number, s.requirements,
               issue.rfq_id FROM project_rfq_issue_items ii
        JOIN project_rfq_issues issue ON issue.id = ii.issue_id
        JOIN project_items i ON i.id = ii.item_id JOIN item_spec_revisions s ON s.id = ii.revision_id
        WHERE ii.issue_id = %s AND i.project_id = %s ORDER BY i.id
    """, (issue_id, project_id)).fetchall()
    if not items:
        raise HTTPException(status_code=404, detail="RFQ issuance not found.")
    return items


def quote_message(db: Connection, rfq_id: int, message_id: int) -> dict:
    return store.required(db.execute("""
        SELECT * FROM project_messages WHERE id = %s AND rfq_id = %s AND direction = 'inbound'
    """, (message_id, rfq_id)).fetchone(), "Vendor message")


@router.post("/rfqs/{rfq_id}/extract-quote", status_code=202)
def queue_quote(project_id: Id, rfq_id: Id, payload: QuoteSource, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    items = issued_items(db, project_id, payload.issue_id)
    if items[0]["rfq_id"] != rfq_id:
        raise HTTPException(status_code=422, detail="Choose an issuance from this RFQ.")
    if payload.item_id is not None:
        items = [item for item in items if item["item_id"] == payload.item_id]
        if not items:
            raise HTTPException(status_code=422, detail="Choose an item included in this issuance.")
    quote_message(db, rfq_id, payload.message_id)
    if payload.document_version_id:
        store.document_version(db, project_id, payload.document_version_id)
    return sourcing.enqueue(db, project_id, "extract_quote", {**payload.model_dump(), "items": items}, rfq_id=rfq_id)


def insert_offer(db: Connection, project_id: int, payload: OfferInput) -> dict:
    specs = issued_items(db, project_id, payload.issue_id)
    spec = next((entry for entry in specs if entry["item_id"] == payload.item_id), None)
    if spec is None:
        raise HTTPException(status_code=422, detail="Choose an item included in this issuance.")
    if payload.message_id:
        quote_message(db, spec["rfq_id"], payload.message_id)
    if payload.document_version_id:
        document = store.document_version(db, project_id, payload.document_version_id)
        if payload.document_page and payload.document_page > document["page_count"]:
            raise HTTPException(status_code=422, detail="The quote evidence page is outside the PDF.")
    elif payload.document_page:
        raise HTTPException(status_code=422, detail="Choose a PDF version for the quote evidence page.")
    if not payload.message_id and not payload.document_version_id:
        raise HTTPException(status_code=422, detail="Choose a vendor message or PDF as evidence for this offer.")
    assessment_ids = {entry.requirement_id for entry in payload.assessments}
    if len(assessment_ids) != len(payload.assessments) or not assessment_ids <= {
        entry["id"] for entry in spec["requirements"]
    }:
        raise HTTPException(status_code=422, detail="Assess each issued requirement at most once.")
    if any(entry.status != "unclear" and not entry.excerpt for entry in payload.assessments):
        raise HTTPException(status_code=422, detail="Include supporting evidence for each confirmed result.")
    return db.execute("""
        INSERT INTO project_offers (issue_id, item_id, price, currency, lead_time, notes, message_id,
                                    document_version_id, document_page, excerpt, assessments, comparison_terms)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
    """, (payload.issue_id, payload.item_id, payload.price, payload.currency, payload.lead_time,
          payload.notes, payload.message_id, payload.document_version_id, payload.document_page,
          payload.excerpt, Jsonb([entry.model_dump() for entry in payload.assessments]),
          Jsonb(payload.comparison_terms.model_dump(mode="json", exclude_none=True)))).fetchone()


@router.post("/offers", status_code=201)
def add_offer(project_id: Id, payload: OfferInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    return insert_offer(db, project_id, payload)


@router.post("/runs/{run_id}/accept-offer", status_code=201)
def accept_offer(project_id: Id, run_id: Id, payload: AcceptOfferInput, db: Db) -> dict:
    run, offer = proposal(db, project_id, run_id, "extract_quote", "offers", payload.index)
    accepted_id = run["accepted"].get(str(payload.index))
    if accepted_id:
        return db.execute("SELECT * FROM project_offers WHERE id = %s", (accepted_id,)).fetchone()
    if str(payload.index) in run["dismissed_offers"]:
        raise HTTPException(status_code=409, detail="This quote proposal was dismissed.")
    inputs = run["input"]
    assessments = {entry["requirement_id"]: Assessment(
        requirement_id=entry["requirement_id"], status=entry["status"], excerpt=entry["excerpt"][:4000],
    ) for entry in offer["assessments"]}
    saved = insert_offer(db, project_id, OfferInput(
        issue_id=inputs["issue_id"], item_id=offer["item_id"], message_id=inputs["message_id"],
        document_version_id=inputs.get("document_version_id"), document_page=offer.get("document_page"),
        price=offer["price"][:200], currency=offer["currency"][:200], lead_time=offer["lead_time"][:200],
        notes=offer["notes"][:4000], excerpt=offer["excerpt"][:4000], assessments=list(assessments.values())[:200],
        comparison_terms=payload.comparison_terms,
    ))
    record_acceptance(db, run_id, payload.index, saved["id"])
    return saved


@router.post("/runs/{run_id}/dismiss-offer")
def dismiss_offer(project_id: Id, run_id: Id, payload: AcceptInput, db: Db) -> dict:
    run, _ = proposal(db, project_id, run_id, "extract_quote", "offers", payload.index)
    index = str(payload.index)
    if index in run["accepted"]:
        raise HTTPException(status_code=409, detail="This quote proposal has already been recorded.")
    db.execute("UPDATE project_runs SET dismissed_offers = dismissed_offers || %s WHERE id = %s",
               (Jsonb({index: True}), run_id))
    return {"index": payload.index}


@router.post("/offers/{offer_id}/select", status_code=201)
def select_offer(project_id: Id, offer_id: Id, payload: SelectionInput, db: Db, persona: CurrentPersona) -> dict:
    store.project(db, project_id, lock=True)
    if bool(payload.rationale) == bool(payload.decision_token) or (payload.decision_token and payload.deciding_criterion):
        raise HTTPException(status_code=422, detail="Submit either a manual rationale or a recommendation confirmation.")
    target = store.required(db.execute("""
        SELECT o.item_id FROM project_offers o JOIN project_items i ON i.id = o.item_id
        WHERE o.id = %s AND i.project_id = %s
    """, (offer_id, project_id)).fetchone(), "Offer")
    previous = db.execute("""
        SELECT selection.* FROM project_selections selection
        JOIN project_offers o ON o.id = selection.offer_id
        WHERE o.item_id = %s ORDER BY selection.id DESC LIMIT 1
    """, (target["item_id"],)).fetchone()
    selected_by = persona.actor
    prior_snapshot = (previous or {}).get("preference_decision") or {}
    returned = previous and db.execute(
        "SELECT 1 FROM project_approvals WHERE selection_id = %s AND decision = 'returned'", (previous["id"],),
    ).fetchone()
    if (previous and not returned and previous["offer_id"] == offer_id and previous["selected_by"] == selected_by and (
        (payload.decision_token and payload.decision_token == prior_snapshot.get("accepted_token"))
        or (not payload.decision_token and previous["rationale"] == payload.rationale
            and prior_snapshot.get("deciding_criterion") == payload.deciding_criterion and prior_snapshot)
    )):
        return previous

    offers, company, features, package = prepare_decision(db, project_id, target["item_id"])
    if payload.decision_token and (package["token"] != payload.decision_token
                                   or (package["recommendation"] or {}).get("offer_id") != offer_id):
        raise HTTPException(status_code=409, detail="The decision package changed. Review the updated evidence.")
    winner = next(offer for offer in offers if offer["id"] == offer_id)
    if offer_id not in features:
        messages = {
            "stale": "This offer covers an older spec revision. Record an offer for the latest approved revision.",
            "superseded": "This supplier has a newer recorded offer. Review that offer before finalizing.",
            "unmet": "This offer deviates from a mandatory requirement. Resolve the deviation before finalizing.",
            "awaiting_evidence": "Confirm every mandatory requirement with evidence before finalizing.",
            "reply_review": "Review the newer replies and record the current quote before finalizing.",
        }
        raise HTTPException(status_code=409, detail=messages[winner["comparison"]["status"]])
    rationale = package["rationale"] if payload.decision_token else payload.rationale
    criterion = None if payload.decision_token else payload.deciding_criterion
    snapshot = preferences.decision_snapshot(company, winner, offers, features, criterion)
    snapshot["accepted_token"] = payload.decision_token
    snapshot["decision_package"] = jsonable_encoder({
        key: value for key, value in package.items() if key not in ("token", "candidates")
    } | {"candidates": [{key: value for key, value in candidate.items() if key != "history"}
                       for candidate in package["candidates"]]})
    return db.execute("""
        INSERT INTO project_selections (offer_id, rationale, selected_by, preference_decision)
        VALUES (%s, %s, %s, %s) RETURNING *
    """, (offer_id, rationale, selected_by, Jsonb(snapshot))).fetchone()


@router.get("/handoff")
def download_handoff(project_id: Id, db: Db) -> StreamingResponse:
    details = store.project(db, project_id)
    selected = [entry for entry in sourcing.offers(db, project_id) if entry["selected"]]
    if not selected:
        raise HTTPException(status_code=409, detail="Record a vendor selection before downloading a procurement pack.")
    approved = {entry["offer_id"]: entry for entry in approvals.require_approved(db, project_id)}
    lines = [f"# {details['name']}", "", details["description"], "", "## Vendor selections"]
    handoff = {"project": details, "selections": [], "conversations": {}}
    document_ids = set()
    for offer in selected:
        decision = db.execute("""
            SELECT * FROM project_selections WHERE offer_id = %s ORDER BY id DESC LIMIT 1
        """, (offer["id"],)).fetchone()
        terms = ComparisonTerms.model_validate(offer["comparison_terms"])
        terms_in_pack = []
        if terms.price:
            basis = "total" if terms.price.basis == "item_total" else "per unit"
            terms_in_pack.append(f"Compared price {terms.price.currency} {terms.price.amount:,f} {basis}")
        if terms.delivery:
            delivery = terms.delivery.date.isoformat() if terms.delivery.kind == "date" else (
                f"{terms.delivery.days} calendar days from order"
            )
            terms_in_pack.append(f"Compared delivery {delivery}")
        if terms.warranty:
            terms_in_pack.append(f"Warranty {terms.warranty.months} months · {terms.warranty.coverage}")
        approval = approved[offer["id"]]
        handoff["selections"].append({"offer": offer, "decision": decision, "approval": {
            key: approval[key] for key in ("spend", "required_stages", "requirement_reason", "decisions")}})
        if offer["rfq_id"] not in handoff["conversations"]:
            record = sourcing.rfq(db, project_id, offer["rfq_id"])
            conversation = sourcing.rfq_detail(db, record)
            handoff["conversations"][offer["rfq_id"]] = {
                "rfq": record, "issues": conversation["issues"], "messages": conversation["messages"],
            }
        lines.extend([
            "", f"### {offer['item_name']} · {offer['company_name']}", "",
            f"Spec revision {offer['revision_number']}, RFQ {offer['rfq_id']}, issuance {offer['issue_id']}",
            f"Offered price {offer['currency']} {offer['price']}".rstrip(), f"Lead time {offer['lead_time']}".rstrip(),
            *terms_in_pack,
            f"Selected by {decision['selected_by']} on {decision['selected_at'].isoformat()}", "", decision["rationale"],
            "", "Internal approval: " + approval["requirement_reason"],
            *(f"- {entry['stage'].title()} approved by {entry['decided_by']} on {entry['decided_at'].isoformat()}"
              + (f": {entry['note']}" if entry["note"] else "") for entry in approval["decisions"]),
        ])
        if offer["document_version_id"]:
            document_ids.add(offer["document_version_id"])
        document_ids.update(offer["document_version_ids"])
        document_ids.update(entry["document_version_id"] for entry in offer["requirements"]
                            if entry["document_version_id"])
    output = SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            for version_id in sorted(document_ids):
                document = store.document_version(db, project_id, version_id, content=True)
                archive.writestr(f"evidence/document-version-{version_id}.pdf", document["content"])
            archive.writestr("Procurement summary.md", "\n".join(lines))
            archive.writestr("Project evidence.json", json.dumps(jsonable_encoder(handoff), indent=2, ensure_ascii=False))
        output.seek(0)
    except Exception:
        output.close()
        raise

    def chunks():
        with output:
            while chunk := output.read(128 * 1024):
                yield chunk

    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="project-{project_id}-procurement.zip"'})
