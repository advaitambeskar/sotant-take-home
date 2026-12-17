import hashlib
import json
import os
from datetime import date
from decimal import Decimal
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Query, UploadFile
from fastapi.responses import Response
from psycopg import Connection
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator
from psycopg.types.json import Jsonb

from backend import project_preferences as preferences
from backend.personas import CurrentPersona, procurement_writes
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend import project_rankings as rankings
from backend import project_targets as targets
from backend.project_documents import EXTRACTION_PAGES, MAX_PDF_BYTES, SPEC_PACKAGE_BYTES, SPEC_PACKAGE_PAGES, save_pdf

router = APIRouter(prefix="/api/projects", tags=["Projects"], dependencies=[Depends(procurement_writes)])
Db = Annotated[Connection, Depends(store.database_session, scope="function")]
Id = Annotated[int, Path(gt=0, le=2**63 - 1)]
RecordId = Annotated[int, Field(gt=0, le=2**63 - 1)]
OptionalQueryId = Annotated[int | None, Query(gt=0, le=2**63 - 1)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4_000)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectInput(Input):
    name: Title
    description: Description = ""


class ProjectUpdate(Input):
    name: Title | None = None
    description: Description | None = None


class ItemInput(Input):
    name: Title
    reference: ShortText = ""
    quantity: ShortText = ""
    attributes: dict[str, JsonValue] | None = None


class RequirementInput(Input):
    id: Annotated[str, StringConstraints(pattern="^[0-9a-f]{32}$")] | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]
    mandatory: bool = True
    document_version_id: RecordId | None = None
    page: Annotated[int, Field(gt=0, le=10_000)] | None = None
    excerpt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)] = ""


Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]
Months = Annotated[int, Field(ge=0, le=1200)]
EXTRACTION_ACTOR = "Spec extraction agent (auto)"


class DefaultsInput(Input):
    default_need_by: date | None = None
    default_min_warranty_months: Months | None = None
    target_discount_pct: Annotated[Decimal, Field(ge=0, lt=100, max_digits=5, decimal_places=2)] = Decimal(10)
    max_negotiation_rounds: Annotated[int, Field(ge=1, le=10)] = 4


class TargetsInput(Input):
    target_unit_price: Money | None = None
    walk_away_unit_price: Money | None = None
    currency: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")] = "GBP"
    need_by: date | None = None
    min_warranty_months: Months | None = None


class EditVersion(Input):
    edit_version: Annotated[int, Field(ge=1)]


class RevisionInput(EditVersion):
    requirements: Annotated[list[RequirementInput], Field(max_length=200)]
    document_version_ids: Annotated[list[RecordId], Field(max_length=20)] | None = None


class ExtractSource(Input):
    document_version_id: RecordId
    first_page: Annotated[int, Field(ge=1)] = 1
    last_page: Annotated[int, Field(ge=1)] | None = None


class ExtractInput(Input):
    sources: Annotated[list[ExtractSource], Field(min_length=1, max_length=20)]

    @model_validator(mode="before")
    @classmethod
    def support_single_pdf_requests(cls, value: object) -> object:
        if isinstance(value, dict) and "document_version_id" in value and "sources" not in value:
            return {"sources": [value]}
        return value


class AcceptInput(Input):
    index: Annotated[int, Field(ge=0)]


@router.get("")
def list_projects(db: Db) -> dict:
    return {"items": db.execute("SELECT id, name, created_at FROM projects ORDER BY id DESC").fetchall()}


@router.post("", status_code=201)
def create_project(payload: ProjectInput, db: Db) -> dict:
    return db.execute("""
        INSERT INTO projects (name, description) VALUES (%s, %s) RETURNING *
    """, (payload.name, payload.description)).fetchone()


@router.get("/{project_id}")
def get_workspace(
    project_id: Id, db: Db, run_cursor: OptionalQueryId = None, item_id: OptionalQueryId = None,
) -> dict:
    details = store.project(db, project_id)
    if item_id is not None:
        store.item(db, project_id, item_id)
    rfqs = sourcing.rfq_summaries(db, project_id)
    offers = sourcing.offers(db, project_id, item_id)
    if item_id is not None:
        rfqs = [rfq for rfq in rfqs if item_id in rfq["item_ids"]]
        sourcing.add_outreach_actions(db, rfqs, item_id)
        sourcing.add_selection_evidence(db, project_id, item_id, rfqs)
    company = preferences.company_preferences(db, project_id)
    preferences.compare_quotes(company, project_id, offers)
    return {
        **store.workspace(db, details, run_cursor, item_id=item_id, item_rfq_ids=[rfq["id"] for rfq in rfqs]),
        "rfqs": rfqs,
        "offers": offers,
        "vendor_preferences": company.summary(),
        "rankings": rankings.latest(db, project_id, item_id) if item_id is not None else None,
    }


@router.patch("/{project_id}")
def update_project(project_id: Id, payload: ProjectUpdate, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    return db.execute("""
        UPDATE projects SET name = COALESCE(%s, name), description = COALESCE(%s, description)
        WHERE id = %s RETURNING *
    """, (payload.name, payload.description, project_id)).fetchone()


def insert_item(db: Connection, project_id: int, payload: ItemInput) -> dict:
    entry = db.execute("""
        INSERT INTO project_items (project_id, name, reference, quantity, attributes)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
    """, (project_id, payload.name, payload.reference, payload.quantity, Jsonb(payload.attributes or {}))).fetchone()
    return targets.apply(db, store.project(db, project_id), entry)


@router.put("/{project_id}/defaults")
def update_defaults(project_id: Id, payload: DefaultsInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    details = db.execute("""
        UPDATE projects SET default_need_by = %s, default_min_warranty_months = %s, target_discount_pct = %s,
            max_negotiation_rounds = %s
        WHERE id = %s RETURNING *
    """, (payload.default_need_by, payload.default_min_warranty_months, payload.target_discount_pct,
          payload.max_negotiation_rounds, project_id)).fetchone()
    before = item_targets(db, project_id)
    targets.refresh_project(db, details)
    after = item_targets(db, project_id)
    rerank_items(db, project_id, [item_id for item_id, values in after.items() if before.get(item_id) != values])
    return details


@router.put("/{project_id}/items/{item_id}/targets")
def update_targets(project_id: Id, item_id: Id, payload: TargetsInput, db: Db) -> dict:
    details = store.project(db, project_id, lock=True)
    entry = store.item(db, project_id, item_id)
    updated = targets.set_by_officer(db, details, entry, payload.model_dump())
    if target_values(entry) != target_values(updated):
        rerank_items(db, project_id, [item_id])
    return updated


RANKED_TARGETS = ("target_unit_price", "walk_away_unit_price", "target_currency", "need_by", "min_warranty_months")


def target_values(item: dict) -> tuple:
    return tuple(None if item[key] is None else str(item[key]) for key in RANKED_TARGETS)


def item_targets(db: Connection, project_id: int) -> dict[int, tuple]:
    return {row["id"]: target_values(row) for row in db.execute(
        "SELECT * FROM project_items WHERE project_id = %s", (project_id,)).fetchall()}


def rerank_items(db: Connection, project_id: int, item_ids: list[int]) -> None:
    """Re-order each item's latest ranking against its new targets. Earlier spec-fit assessments are reused, so
    this asks no model; a match already queued for the revision reads the new targets when it runs."""
    for item_id in item_ids:
        spec = store.latest_revision(db, item_id)
        head = spec and db.execute("""
            SELECT run_id FROM match_rankings WHERE item_id = %s AND revision_id = %s ORDER BY id DESC LIMIT 1
        """, (item_id, spec["id"])).fetchone()
        if head:
            entry = store.item(db, project_id, item_id)
            digest = hashlib.sha256(json.dumps(target_values(entry)).encode()).hexdigest()[:16]
            queue_item_matching(db, project_id, entry, spec, run_key=f"rerank:{head['run_id']}:{digest}",
                                rerank_of=head["run_id"])


@router.post("/{project_id}/items", status_code=201)
def create_item(project_id: Id, payload: ItemInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    return insert_item(db, project_id, payload)


@router.patch("/{project_id}/items/{item_id}")
def update_item(project_id: Id, item_id: Id, payload: ItemInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    store.item(db, project_id, item_id)
    return db.execute("""
        UPDATE project_items SET name = %s, reference = %s, quantity = %s, attributes = COALESCE(%s, attributes)
        WHERE id = %s RETURNING *
    """, (payload.name, payload.reference, payload.quantity,
          Jsonb(payload.attributes) if payload.attributes is not None else None, item_id)).fetchone()


@router.post("/{project_id}/documents", status_code=201)
def upload_document(
    project_id: Id, db: Db, file: Annotated[UploadFile, File()],
    title: Annotated[str, Form(max_length=200)] = "",
    document_id: Annotated[int | None, Form(gt=0, le=2**63 - 1)] = None,
) -> dict:
    content = file.file.read(MAX_PDF_BYTES + 1)
    filename = file.filename or "specification.pdf"
    store.project(db, project_id, lock=True)
    if document_id and db.execute("""
        SELECT 1 FROM project_document_versions dv JOIN contract_versions cv ON cv.document_version_id = dv.id
        JOIN project_documents d ON d.id = dv.document_id WHERE d.project_id = %s AND d.id = %s
    """, (project_id, document_id)).fetchone():
        raise HTTPException(status_code=403, detail="Only Legal can create contract versions in the contract editor.")
    return save_pdf(db, project_id, title.strip() or filename[:200], filename, content, document_id=document_id)


@router.get("/{project_id}/document-versions/{version_id}")
def get_document(project_id: Id, version_id: Id, db: Db, download: bool = False) -> Response:
    version = store.document_version(db, project_id, version_id, content=True)
    disposition = "attachment" if download else "inline"
    return Response(version["content"], media_type="application/pdf", headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(version['filename'], safe='')}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


@router.post("/{project_id}/spec-uploads", status_code=202)
def upload_specs(
    project_id: Id, db: Db, files: Annotated[list[UploadFile], File(min_length=1, max_length=20)],
) -> dict:
    store.project(db, project_id, lock=True)
    sources = []
    page_count = 0
    total_bytes = 0
    for file in files:
        content = file.file.read(MAX_PDF_BYTES + 1)
        filename = (file.filename or "specification.pdf").replace("\\", "/").rsplit("/", 1)[-1]
        total_bytes += len(content)
        if total_bytes > SPEC_PACKAGE_BYTES:
            raise HTTPException(status_code=413, detail="Upload up to 50 MB of PDFs at a time.")
        try:
            version = save_pdf(db, project_id, filename[:200], filename, content)
        except HTTPException as error:
            raise HTTPException(status_code=error.status_code, detail=f"{filename}: {error.detail}") from error
        page_count += version["page_count"]
        if page_count > SPEC_PACKAGE_PAGES:
            raise HTTPException(status_code=422, detail=f"Upload up to {SPEC_PACKAGE_PAGES} PDF pages at a time.")
        sources.append({"document_version_id": version["id"], "first_page": 1, "last_page": version["page_count"]})
    return sourcing.enqueue(db, project_id, "extract_specs", {"sources": sources, "auto_accept": True})


@router.post("/{project_id}/items/{item_id}/revisions", status_code=201)
def create_revision(project_id: Id, item_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    store.open_item(db, project_id, item_id)
    return store.new_revision(db, item_id)


@router.put("/{project_id}/items/{item_id}/revisions/{revision_id}")
def update_revision(project_id: Id, item_id: Id, revision_id: Id, payload: RevisionInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    store.open_item(db, project_id, item_id)
    spec = store.revision(db, project_id, item_id, revision_id)
    return store.save_requirements(
        db, project_id, spec, [entry.model_dump() for entry in payload.requirements], payload.edit_version,
        payload.document_version_ids,
    )


@router.get("/{project_id}/items/{item_id}/revisions/{revision_id}/impact")
def revision_impact(project_id: Id, item_id: Id, revision_id: Id, db: Db) -> dict:
    spec = store.revision(db, project_id, item_id, revision_id)
    return {"items": sourcing.preview(db, project_id, spec)}


@router.post("/{project_id}/items/{item_id}/revisions/{revision_id}/approve")
def approve_revision(
    project_id: Id, item_id: Id, revision_id: Id, payload: EditVersion, db: Db, persona: CurrentPersona,
) -> dict:
    store.project(db, project_id, lock=True)
    store.open_item(db, project_id, item_id)
    spec = store.revision(db, project_id, item_id, revision_id)
    return approve_and_match(db, project_id, spec, payload.edit_version, persona.actor)


def approve_and_match(db: Connection, project_id: int, spec: dict, edit_version: int, actor: str) -> dict:
    """Approve a revision and match vendors against it. Each approved revision with requirements is matched once,
    so editing the spec re-runs matching; the approval itself supersedes unsent drafts for older revisions."""
    approved = sourcing.approve(db, project_id, spec, edit_version, actor)
    if not spec["approved_at"] and spec["requirements"] and os.getenv("OPENAI_API_KEY", "").strip():
        queue_item_matching(db, project_id, store.item(db, project_id, spec["item_id"]), approved,
                            run_key=f"initial_vendor_selection:{spec['id']}")
    return approved


@router.get("/{project_id}/vendors")
def search_vendors(project_id: Id, db: Db, q: Annotated[str, Query(max_length=200)] = "") -> dict:
    store.project(db, project_id)
    search = f"%{q.strip()}%"
    vendors = db.execute("""
        SELECT id AS vendor_id, company_name, name AS contact_name, contact_email, category
        FROM vendors WHERE company_name ILIKE %s OR name ILIKE %s OR contact_email ILIKE %s OR category ILIKE %s
        ORDER BY company_name, id LIMIT 40
    """, (search, search, search, search)).fetchall()
    return {"items": vendors}


@router.post("/{project_id}/extract-specs", status_code=202)
def queue_specs(project_id: Id, payload: ExtractInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    sources = []
    page_count = 0
    for source in payload.sources:
        version = store.document_version(db, project_id, source.document_version_id)
        last_page = source.last_page if source.last_page is not None else version["page_count"]
        if not source.first_page <= last_page <= version["page_count"]:
            raise HTTPException(status_code=422, detail="Choose a valid page range for each PDF version.")
        page_count += last_page - source.first_page + 1
        sources.append({**source.model_dump(), "last_page": last_page})
    page_limit = SPEC_PACKAGE_PAGES if any(source.last_page is None for source in payload.sources) else EXTRACTION_PAGES
    if page_count > page_limit:
        raise HTTPException(status_code=422, detail=f"Choose up to {page_limit} pages across the PDF versions.")
    return sourcing.enqueue(db, project_id, "extract_specs", {"sources": sources})


@router.post("/{project_id}/items/{item_id}/match-vendors", status_code=202)
def queue_matching(project_id: Id, item_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    entry = store.open_item(db, project_id, item_id)
    spec = store.latest_revision(db, item_id)
    if spec is None:
        raise HTTPException(status_code=409, detail="Approve the item specification before matching vendors.")
    return queue_item_matching(db, project_id, entry, spec)


def queue_item_matching(db: Connection, project_id: int, entry: dict, spec: dict, *, run_key: str | None = None,
                        rerank_of: int | None = None) -> dict:
    active = db.execute("""
        SELECT id, kind, status FROM project_runs WHERE project_id = %s AND kind = 'match_vendors'
          AND input->>'revision_id' = %s AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1
    """, (project_id, str(spec["id"]))).fetchone()
    if active:
        return active
    return sourcing.enqueue(db, project_id, "match_vendors", {
        "item_id": entry["id"], "item_name": entry["name"], "revision_id": spec["id"], "requirements": spec["requirements"],
        "reference": entry["reference"], "quantity": entry["quantity"], "attributes": entry["attributes"],
        **({"rerank_of": rerank_of} if rerank_of else {}),
    }, run_key=run_key)


@router.post("/{project_id}/runs/{run_id}/retry", status_code=202)
def retry_run(project_id: Id, run_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    run = store.required(db.execute(
        "SELECT id, kind, status FROM project_runs WHERE id = %s AND project_id = %s", (run_id, project_id)
    ).fetchone(), "Run")
    if run["kind"] == "draft_contract":
        raise HTTPException(status_code=403, detail="Only Legal can restart drafting from the contract.")
    if run["status"] == "queued" or run["status"] == "running":
        return run
    if run["status"] != "failed":
        raise HTTPException(status_code=409, detail="Retry is available for failed runs.")
    return db.execute("""
        UPDATE project_runs SET status = 'queued', finished_at = NULL, error = NULL
        WHERE id = %s RETURNING id, kind, status
    """, (run_id,)).fetchone()


def proposal(db: Connection, project_id: int, run_id: int, kind: str, key: str, index: int) -> tuple[dict, dict]:
    store.project(db, project_id, lock=True)
    run = store.required(db.execute("""
        SELECT * FROM project_runs WHERE id = %s AND project_id = %s AND kind = %s AND status = 'succeeded'
    """, (run_id, project_id, kind)).fetchone(), "Completed run")
    entries = run["result"].get(key, [])
    if index >= len(entries):
        raise HTTPException(status_code=404, detail="Proposal not found.")
    return run, entries[index]


def record_acceptance(db: Connection, run_id: int, index: int, record_id: int) -> None:
    db.execute("""
        UPDATE project_runs SET accepted = accepted || %s WHERE id = %s
    """, (Jsonb({str(index): record_id}), run_id))


@router.post("/{project_id}/runs/{run_id}/accept-item", status_code=201)
def accept_extracted_item(project_id: Id, run_id: Id, payload: AcceptInput, db: Db) -> dict:
    run, suggested = proposal(db, project_id, run_id, "extract_specs", "items", payload.index)
    accepted_id = run["accepted"].get(str(payload.index))
    if accepted_id:
        return store.item(db, project_id, accepted_id)
    entry, _ = create_extracted_item(db, project_id, suggested)
    record_acceptance(db, run_id, payload.index, entry["id"])
    return entry


def create_extracted_item(db: Connection, project_id: int, suggested: dict) -> tuple[dict, dict]:
    """Save an extracted item with a draft revision of its requirements and its cited commercial targets."""
    entry = insert_item(db, project_id, ItemInput(
        name=suggested["name"][:200], reference=suggested["reference"][:200], quantity=suggested["quantity"][:200],
        attributes=suggested.get("attributes"),
    ))
    spec = store.new_revision(db, entry["id"])
    spec = store.save_requirements(db, project_id, spec, [
        RequirementInput(
            text=requirement["text"][:2000], mandatory=requirement["mandatory"],
            document_version_id=requirement["document_version_id"], page=requirement["page"],
            excerpt=requirement["excerpt"][:2000],
        ).model_dump()
        for requirement in suggested["requirements"][:200]
    ], spec["edit_version"], list(dict.fromkeys(
        requirement["document_version_id"] for requirement in suggested["requirements"][:200]
    )))
    if suggested.get("targets"):
        entry = targets.record_spec(db, store.project(db, project_id), entry, suggested["targets"])
    return entry, spec


def auto_accept_items(db: Connection, project_id: int, run_id: int, items: list[dict]) -> None:
    """Uploading a spec sheet saves, approves and matches every extracted item without a review step."""
    for index, suggested in enumerate(items):
        entry, spec = create_extracted_item(db, project_id, suggested)
        approve_and_match(db, project_id, spec, spec["edit_version"], EXTRACTION_ACTOR)
        record_acceptance(db, run_id, index, entry["id"])
