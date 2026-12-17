import os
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
    }


@router.patch("/{project_id}")
def update_project(project_id: Id, payload: ProjectUpdate, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    return db.execute("""
        UPDATE projects SET name = COALESCE(%s, name), description = COALESCE(%s, description)
        WHERE id = %s RETURNING *
    """, (payload.name, payload.description, project_id)).fetchone()


def insert_item(db: Connection, project_id: int, payload: ItemInput) -> dict:
    return db.execute("""
        INSERT INTO project_items (project_id, name, reference, quantity, attributes)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
    """, (project_id, payload.name, payload.reference, payload.quantity, Jsonb(payload.attributes or {}))).fetchone()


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
    return sourcing.enqueue(db, project_id, "extract_specs", {"sources": sources})


@router.post("/{project_id}/items/{item_id}/revisions", status_code=201)
def create_revision(project_id: Id, item_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    store.item(db, project_id, item_id)
    return store.new_revision(db, item_id)


@router.put("/{project_id}/items/{item_id}/revisions/{revision_id}")
def update_revision(project_id: Id, item_id: Id, revision_id: Id, payload: RevisionInput, db: Db) -> dict:
    store.project(db, project_id, lock=True)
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
    spec = store.revision(db, project_id, item_id, revision_id)
    approved = sourcing.approve(db, project_id, spec, payload.edit_version, persona.actor)
    if (not spec["approved_at"] and spec["based_on"] is None and spec["requirements"]
            and os.getenv("OPENAI_API_KEY", "").strip()):
        queue_item_matching(db, project_id, store.item(db, project_id, item_id), approved,
                            run_key=f"initial_vendor_selection:{revision_id}")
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
    entry = store.item(db, project_id, item_id)
    spec = store.latest_revision(db, item_id)
    if spec is None:
        raise HTTPException(status_code=409, detail="Approve the item specification before matching vendors.")
    return queue_item_matching(db, project_id, entry, spec)


def queue_item_matching(db: Connection, project_id: int, entry: dict, spec: dict, *, run_key: str | None = None) -> dict:
    active = db.execute("""
        SELECT id, kind, status FROM project_runs WHERE project_id = %s AND kind = 'match_vendors'
          AND input->>'revision_id' = %s AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1
    """, (project_id, str(spec["id"]))).fetchone()
    if active:
        return active
    return sourcing.enqueue(db, project_id, "match_vendors", {
        "item_id": entry["id"], "item_name": entry["name"], "revision_id": spec["id"], "requirements": spec["requirements"],
        "reference": entry["reference"], "quantity": entry["quantity"], "attributes": entry["attributes"],
    }, run_key=run_key)


@router.post("/{project_id}/runs/{run_id}/retry", status_code=202)
def retry_run(project_id: Id, run_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    run = store.required(db.execute(
        "SELECT id, kind, status FROM project_runs WHERE id = %s AND project_id = %s", (run_id, project_id)
    ).fetchone(), "Run")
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
    entry = insert_item(db, project_id, ItemInput(
        name=suggested["name"][:200], reference=suggested["reference"][:200], quantity=suggested["quantity"][:200],
        attributes=suggested.get("attributes"),
    ))
    spec = store.new_revision(db, entry["id"])
    store.save_requirements(db, project_id, spec, [
        RequirementInput(
            text=requirement["text"][:2000], mandatory=requirement["mandatory"],
            document_version_id=requirement["document_version_id"], page=requirement["page"],
            excerpt=requirement["excerpt"][:2000],
        ).model_dump()
        for requirement in suggested["requirements"][:200]
    ], spec["edit_version"], list(dict.fromkeys(
        requirement["document_version_id"] for requirement in suggested["requirements"][:200]
    )))
    record_acceptance(db, run_id, payload.index, entry["id"])
    return entry
