import json
from tempfile import SpooledTemporaryFile
from typing import Annotated, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints

from agents.vendor_preferences import ComparisonTerms, Criterion, Feature, company_key
from backend import contract_package
from backend import project_contracts as contracts
from backend import project_rankings as rankings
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
    project = store.project(db, project_id, lock=True)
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
    if previous and previous["offer_id"] == offer_id:
        existing = db.execute("""
            SELECT id FROM contracts WHERE selection_id = %s AND status <> 'cancelled'
                AND NOT (status = 'returned' AND return_to = 'procurement')
        """,
                              (previous["id"],)).fetchone()
        if existing:
            prior = previous["preference_decision"] or {}
            if (payload.decision_token == prior.get("accepted_token")
                    and (payload.decision_token or payload.rationale == previous["rationale"])
                    and payload.deciding_criterion == prior.get("deciding_criterion")):
                return {**previous, "contract_id": existing["id"]}
            raise HTTPException(status_code=409, detail="This offer already has a contract request.")

    offers, company, features, package = prepare_decision(db, project_id, target["item_id"])
    if payload.decision_token and (package["token"] != payload.decision_token
                                   or (package["recommendation"] or {}).get("offer_id") != offer_id):
        raise HTTPException(status_code=409, detail="The decision package changed. Review the updated evidence.")
    winner = next(offer for offer in offers if offer["id"] == offer_id)
    if offer_id not in features and payload.rationale and winner["comparison"]["status"] == "unmet":
        # The officer may approve a quote that misses the spec, with a written reason. It is not ranked, so it
        # records no preference-learning signal.
        assessments = {entry["requirement_id"]: entry for entry in winner["assessments"] if entry.get("excerpt", "").strip()}
        features = {**features, offer_id: preferences.quote_features(company, project_id, winner, assessments)}
    if offer_id not in features:
        messages = {
            "stale": "This offer covers an older spec revision. Record an offer for the latest approved revision.",
            "superseded": "This supplier has a newer recorded offer. Review that offer before approving the vendor.",
            "unmet": "This offer deviates from a mandatory requirement. Resolve the deviation before approving the vendor.",
            "awaiting_evidence": "Confirm every mandatory requirement with evidence before approving the vendor.",
            "reply_review": "Review the newer replies and record the current quote before approving the vendor.",
        }
        raise HTTPException(status_code=409, detail=messages[winner["comparison"]["status"]])
    rationale = package["rationale"] if payload.decision_token else payload.rationale
    criterion = None if payload.decision_token else payload.deciding_criterion
    snapshot = preferences.decision_snapshot(company, winner, offers, features, criterion)
    snapshot["accepted_token"] = payload.decision_token
    ranking = rankings.latest(db, project_id, target["item_id"])
    snapshot["ranking"] = jsonable_encoder(ranking["vendors"] if ranking else [])
    snapshot["decision_package"] = jsonable_encoder({
        key: value for key, value in package.items() if key not in ("token", "candidates")
    } | {"candidates": [{key: value for key, value in candidate.items() if key != "history"}
                       for candidate in package["candidates"]]})
    selection = db.execute("""
        INSERT INTO project_selections (offer_id, rationale, selected_by, preference_decision)
        VALUES (%s, %s, %s, %s) RETURNING *
    """, (offer_id, rationale, selected_by, Jsonb(snapshot))).fetchone()
    contract = contracts.request_contract(db, project, selection, winner)
    return {**selection, "contract_id": contract["id"]}


@router.get("/contracts/{contract_id}/package")
def review_package(project_id: Id, contract_id: Id, db: Db) -> dict:
    return contract_package.collect(db, project_id, contract_id)


@router.get("/handoff")
def download_handoff(project_id: Id, db: Db, contract_id: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None) -> StreamingResponse:
    details = store.project(db, project_id)
    if contract_id is None:
        selected = [entry for entry in sourcing.offers(db, project_id) if entry["selected"]]
        signed = {entry["offer_id"]: entry["id"] for entry in contracts.list_contracts(project_id, db)["items"]
                  if entry["status"] == "signed"}
        if not selected or any(entry["id"] not in signed for entry in selected):
            raise HTTPException(status_code=409, detail="Every selected vendor needs a signed contract before download.")
        ids = [signed[entry["id"]] for entry in selected]
    else:
        ids = [contract_id]
    packages = [contract_package.collect(db, project_id, entry) for entry in ids]
    lines = [f"# {details['name']}", "", details["description"]]
    document_ids = set()
    output = SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            for package in packages:
                contract = package["contract"]
                terms = contract["terms"]
                lines.extend(["", f"## {terms['item']} · {terms['vendor']}", "", package["selection"]["rationale"],
                              f"Contract {contract['id']} · {contract['status']} · Version {contract['version']}"])
                lines.extend(f"- Legal flag · {flag}" for flag in contract["flags"])
                if contract["status"] == "signed":
                    lines.append(f"Signed by {contract['signed_by_name']} on {contract['signed_at']}")
                if contract["document_version_id"]:
                    version = store.document_version(db, project_id, contract["document_version_id"], content=True)
                    archive.writestr("contracts/" + version["filename"], version["content"])
                document_ids.update(entry["id"] for entry in package["evidence_pdfs"])
            for version_id in sorted(document_ids):
                document = store.document_version(db, project_id, version_id, content=True)
                archive.writestr(f"evidence/document-version-{version_id}.pdf", document["content"])
            archive.writestr("Procurement summary.md", "\n".join(lines))
            archive.writestr("Project evidence.json", json.dumps(
                jsonable_encoder({
                    "project": details, "contracts": packages,
                    "selections": [{
                        "offer": next(offer for offer in package["offers"] if offer["id"] == package["selection"]["offer_id"]),
                        "decision": package["selection"], "contract": package["contract"],
                    } for package in packages],
                    "conversations": {thread["rfq"]["id"]: thread for package in packages for thread in package["threads"]},
                }), indent=2, ensure_ascii=False,
            ))
        output.seek(0)
    except Exception:
        output.close()
        raise

    def chunks():
        with output:
            while chunk := output.read(128 * 1024):
                yield chunk

    name = f"contract-{contract_id}-review" if contract_id else f"project-{project_id}-procurement"
    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})
