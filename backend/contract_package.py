"""The evidence behind a contract, shared by the review page and ZIP export."""
from psycopg import Connection

from backend import project_contracts as contracts
from backend import project_negotiations as negotiations
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend import project_evidence as evidence


def collect(db: Connection, project_id: int, contract_id: int) -> dict:
    contract = contracts.contract_details(project_id, contract_id, db)
    item_id, terms = contract["item_id"], contract["terms"]
    selection = db.execute("SELECT * FROM project_selections WHERE id = %s", (contract["selection_id"],)).fetchone()
    snapshot = selection["preference_decision"] or {}
    offers = sourcing.offers(db, project_id, item_id)
    spec = db.execute("SELECT * FROM item_spec_revisions WHERE id = %s", (terms["revision_id"],)).fetchone()
    rfqs = [record for record in sourcing.rfq_summaries(db, project_id) if item_id in record["item_ids"]]
    chains = evidence.evidence_chains(db, project_id, item_id, spec, rfqs)
    ranking = snapshot.get("ranking")
    if ranking is None:
        ranking = db.execute("""
            SELECT mr.rank, mr.status, mr.score, mr.score_breakdown, mr.disqualify_reasons, v.company_name
            FROM match_rankings mr JOIN vendors v ON v.id = mr.vendor_id
            WHERE mr.run_id = (SELECT run_id FROM match_rankings WHERE item_id = %s AND revision_id = %s
                               ORDER BY id DESC LIMIT 1)
            ORDER BY mr.rank NULLS LAST, v.company_name
        """, (item_id, spec["id"])).fetchall()
    threads = []
    documents = set(spec["document_version_ids"])
    documents.update(req["document_version_id"] for req in spec["requirements"] if req["document_version_id"])
    documents.update(o["document_version_id"] for o in offers if o["document_version_id"])
    message_ids = []
    for record in rfqs:
        detail = sourcing.rfq_detail(db, record)
        threads.append({
            "rfq": record, "issues": detail["issues"], "messages": detail["messages"],
            "negotiations": [n for n in negotiations.for_rfq(db, record["id"]) if n["item_id"] == item_id],
        })
        message_ids.extend(message["id"] for message in detail["messages"])
        for issue in detail["issues"]:
            for item in issue["items"]:
                if item["item_id"] == item_id:
                    documents.update(item["document_version_ids"])
                    documents.update(r["document_version_id"] for r in item["requirements"] if r["document_version_id"])
    attachments = db.execute("""
        SELECT DISTINCT ON (d.id) d.source_message_id, d.source_attachment_id, v.id
        FROM project_documents d JOIN project_document_versions v ON v.document_id = d.id
        WHERE d.project_id = %s AND d.source_message_id = ANY(%s::bigint[])
        ORDER BY d.id, v.version DESC
    """, (project_id, message_ids)).fetchall()
    documents.update(doc["id"] for doc in attachments)
    pdfs = [store.document_version(db, project_id, version_id) for version_id in sorted(documents)]
    return {
        "contract": contract, "selection": selection, "comparison": snapshot.get("decision_package"),
        "ranking": ranking, "offers": offers, "threads": threads, "evidence_chains": list(chains.values()),
        "evidence_pdfs": pdfs, "attachments": attachments, "budget": contracts.list_contracts(project_id, db)["budget"],
    }
