from io import BytesIO

from fastapi import HTTPException
from psycopg import Connection
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from backend.project_store import required

MAX_PDF_BYTES = 25 * 1024 * 1024
EXTRACTION_PAGES = 20
SPEC_PACKAGE_PAGES = 100
SPEC_PACKAGE_BYTES = 50 * 1024 * 1024


def pdf_reader(content: bytes) -> PdfReader:
    if len(content) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="Upload a PDF of 25 MB or less.")
    if not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="Choose a PDF file.")
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or not len(reader.pages):
            raise HTTPException(status_code=422, detail="Choose a readable PDF with at least one page.")
        return reader
    except (PdfReadError, ValueError, RecursionError) as error:
        raise HTTPException(status_code=422, detail="This PDF could not be read.") from error


def save_pdf(
    db: Connection, project_id: int, title: str, filename: str, content: bytes,
    *, document_id: int | None = None, source_message_id: int | None = None, attachment_id: str | None = None,
) -> dict:
    page_count = len(pdf_reader(content).pages)
    if document_id is None:
        existing = None
        if source_message_id and attachment_id:
            existing = db.execute("""
                SELECT v.id, v.document_id, v.version, v.filename, v.page_count, v.created_at,
                       octet_length(v.content) AS size_bytes
                FROM project_documents d JOIN project_document_versions v ON v.document_id = d.id
                WHERE d.project_id = %s AND d.source_message_id = %s AND d.source_attachment_id = %s
                ORDER BY v.version DESC LIMIT 1
            """, (project_id, source_message_id, attachment_id)).fetchone()
        if existing:
            return existing
        document_id = db.execute("""
            INSERT INTO project_documents (project_id, title, source_message_id, source_attachment_id)
            VALUES (%s, %s, %s, %s) RETURNING id
        """, (project_id, title, source_message_id, attachment_id)).fetchone()["id"]
    else:
        required(db.execute("SELECT id FROM project_documents WHERE id = %s AND project_id = %s",
                            (document_id, project_id)).fetchone(), "Document")
    # The database ID is used for downloads. Retain the original display name without path segments.
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1][:255] or "specification.pdf"
    return db.execute("""
        INSERT INTO project_document_versions (document_id, version, filename, content, page_count)
        SELECT %s, COALESCE(MAX(version), 0) + 1, %s, %s, %s
        FROM project_document_versions WHERE document_id = %s
        RETURNING id, document_id, version, filename, page_count, created_at, octet_length(content) AS size_bytes
    """, (document_id, filename, content, page_count, document_id)).fetchone()


def page_text(
    content: bytes, first: int, last: int, *, allow_empty: bool = False, max_pages: int = EXTRACTION_PAGES,
) -> list[dict]:
    reader = pdf_reader(content)
    if not (1 <= first <= last <= len(reader.pages)) or last - first >= max_pages:
        raise ValueError(f"Choose a valid range of up to {max_pages} PDF pages.")
    pages = []
    for number in range(first, last + 1):
        page = reader.pages[number - 1]
        stream = page.get_contents()
        if stream and len(stream.get_data()) > 5 * 1024 * 1024:
            raise ValueError(f"Page {number} is too large to read. Upload a smaller copy of the PDF.")
        text = (page.extract_text() or "").strip()
        if text:
            pages.append({"page": number, "text": text[:12_000]})
    if not pages and not allow_empty:
        raise ValueError("These pages have no searchable text. Add their requirements manually.")
    return pages
