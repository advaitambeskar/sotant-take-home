"""Vendor rankings per item: who is shortlisted for an RFQ, who is eligible below the cut, and who was disqualified.

Each finished match writes one ranking set to match_rankings. Dom's manual shortlist changes carry over to later
rankings of the same revision, and unsent automatic drafts for vendors who leave the shortlist are superseded.
"""
from fastapi import APIRouter, Depends, HTTPException, Path
from psycopg import Connection
from psycopg.types.json import Jsonb
from typing import Annotated

from backend import project_sourcing as sourcing
from backend import project_store as store
from backend.personas import procurement_writes
from backend.project_store import database_session

SHORTLIST_SIZE = 5
Db = Annotated[Connection, Depends(database_session)]
Id = Annotated[int, Path(gt=0)]

router = APIRouter(prefix="/api/projects/{project_id}", tags=["projects"], dependencies=[Depends(procurement_writes)])


def apply(db: Connection, project_id: int, run_id: int, result: dict) -> None:
    """Fix the shortlist for a finished match, store the ranking, and queue RFQ drafts for the shortlist."""
    item_id, revision_id = result["item_id"], result["revision_id"]
    eligible = result.pop("eligible", None)
    if eligible is None:  # a run from before rankings were stored
        return
    manual = {row["supplier_id"]: row["status"] for row in db.execute("""
        SELECT supplier_id, status FROM match_rankings
        WHERE run_id = (SELECT run_id FROM match_rankings WHERE item_id = %s AND revision_id = %s
                        ORDER BY id DESC LIMIT 1)
          AND manual
    """, (item_id, revision_id)).fetchall()}
    added = [entry for entry in eligible if manual.get(entry["supplier_id"]) == "shortlisted"]
    automatic = [entry for entry in eligible if entry["supplier_id"] not in manual][
        :max(result["shortlist_size"] - len(added), 0)]
    chosen = {entry["supplier_id"] for entry in [*added, *automatic]}
    shortlisted = [entry for entry in eligible if entry["supplier_id"] in chosen]
    for rank, entry in enumerate(eligible, start=1):
        db.execute("""
            INSERT INTO match_rankings (run_id, item_id, revision_id, vendor_id, supplier_id, rank, status, manual,
                                        score, score_breakdown, meets_count, open_mandatory_count)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (run_id, supplier_id) DO NOTHING
        """, (run_id, item_id, revision_id, entry["vendor_id"], entry["supplier_id"], rank,
              "shortlisted" if entry["supplier_id"] in chosen else "eligible", entry["supplier_id"] in manual,
              entry["commercial"]["score"], Jsonb(entry["commercial"]["breakdown"]), entry["meets_count"],
              len(entry["open_mandatory_requirements"])))
    for entry in result["disqualified"]:
        db.execute("""
            INSERT INTO match_rankings (run_id, item_id, revision_id, vendor_id, supplier_id, status, disqualify_reasons)
            VALUES (%s, %s, %s, %s, %s, 'disqualified', %s) ON CONFLICT (run_id, supplier_id) DO NOTHING
        """, (run_id, item_id, revision_id, entry["vendor_id"], entry["supplier_id"], Jsonb(entry["reasons"])))
    # Keep every eligible assessment on the run so a re-rank can reuse it without asking the model again.
    result["eligible"] = eligible
    if result["generated_with"] != "model":
        result["vendors"] = shortlisted or eligible[:20]
        sourcing.queue_selected_vendors(db, project_id, {**result, "vendors": shortlisted}, run_id)
        return
    result["vendors"] = shortlisted
    result["selection_snapshot"]["selected"] = [entry["supplier_id"] for entry in shortlisted]
    sourcing.queue_selected_vendors(db, project_id, result, run_id)
    dropped = [row["supplier_id"] for row in db.execute("""
        SELECT DISTINCT v.supplier_id FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
        WHERE r.project_id = %s AND r.outreach_item_id = %s AND NOT v.supplier_id = ANY(%s::bigint[])
          AND NOT EXISTS (SELECT FROM project_rfq_issues issue WHERE issue.rfq_id = r.id)
    """, (project_id, item_id, list(chosen))).fetchall()]
    withdraw(db, project_id, item_id, dropped, "superseded")


def withdraw(db: Connection, project_id: int, item_id: int, supplier_ids: list[int], status: str) -> None:
    """Retire unsent automatic RFQ drafts for these suppliers, including drafts still being written."""
    if not supplier_ids:
        return
    db.execute("""
        UPDATE project_drafts d SET status = %s, edit_version = d.edit_version + 1
        FROM project_runs run, project_rfqs r, vendors v
        WHERE run.id = d.run_id AND r.id = d.rfq_id AND v.id = r.vendor_id
          AND d.kind = 'rfq_draft' AND d.status = 'ready' AND r.project_id = %s AND r.outreach_item_id = %s
          AND run.run_key LIKE 'outreach:%%' AND v.supplier_id = ANY(%s::bigint[])
    """, (status, project_id, item_id, supplier_ids))
    db.execute("""
        UPDATE project_runs run SET status = 'superseded', lease_until = NULL, finished_at = now()
        FROM project_rfqs r, vendors v
        WHERE run.rfq_id = r.id AND v.id = r.vendor_id AND run.kind = 'rfq_draft' AND run.status IN ('queued', 'failed')
          AND r.project_id = %s AND r.outreach_item_id = %s AND v.supplier_id = ANY(%s::bigint[])
    """, (project_id, item_id, supplier_ids))


def latest(db: Connection, project_id: int, item_id: int) -> dict | None:
    """The newest ranking of the item's current approved revision, with each vendor's RFQ for the item."""
    spec = store.latest_revision(db, item_id)
    if spec is None:
        return None
    head = db.execute("""
        SELECT mr.run_id, run.result->>'generated_with' AS generated_with, run.result->'targets' AS targets,
               run.finished_at
        FROM match_rankings mr JOIN project_runs run ON run.id = mr.run_id
        WHERE mr.item_id = %s AND mr.revision_id = %s AND run.project_id = %s ORDER BY mr.id DESC LIMIT 1
    """, (item_id, spec["id"], project_id)).fetchone()
    if head is None:
        return None
    rows = db.execute("""
        SELECT mr.id, mr.vendor_id, mr.supplier_id, mr.rank, mr.status, mr.manual, mr.score, mr.score_breakdown,
               mr.disqualify_reasons, mr.meets_count, mr.open_mandatory_count,
               v.company_name, v.name AS contact_name, rfq.id AS rfq_id, rfq.issued,
               (SELECT n.status FROM negotiations n WHERE n.rfq_id = rfq.id AND n.item_id = mr.item_id) AS negotiation_status
        FROM match_rankings mr JOIN vendors v ON v.id = mr.vendor_id
        LEFT JOIN LATERAL (
            SELECT r.id, EXISTS (SELECT FROM project_rfq_issues issue WHERE issue.rfq_id = r.id)
                         OR EXISTS (SELECT FROM project_deliveries delivery WHERE delivery.rfq_id = r.id
                                    AND delivery.status IN ('queued', 'sending', 'sent')) AS issued
            FROM project_rfqs r JOIN vendors contact ON contact.id = r.vendor_id
            WHERE r.project_id = %s AND contact.supplier_id = mr.supplier_id
              AND (r.outreach_item_id = %s OR r.item_id = %s OR EXISTS (
                  SELECT FROM project_rfq_issues issue JOIN project_rfq_issue_items ii ON ii.issue_id = issue.id
                  WHERE issue.rfq_id = r.id AND ii.item_id = mr.item_id
              ))
            ORDER BY r.closed_at IS NULL DESC, issued DESC, r.id DESC LIMIT 1
        ) rfq ON true
        WHERE mr.run_id = %s ORDER BY mr.rank NULLS LAST, v.company_name, mr.id
    """, (project_id, item_id, item_id, head["run_id"])).fetchall()
    return {"run_id": head["run_id"], "revision_id": spec["id"], "revision_number": spec["number"],
            "generated_with": head["generated_with"], "targets": head["targets"], "ranked_at": head["finished_at"],
            "shortlist_size": SHORTLIST_SIZE, "vendors": rows}


def ranking_row(db: Connection, project_id: int, ranking_id: int) -> dict:
    row = store.required(db.execute("""
        SELECT mr.*, run.result FROM match_rankings mr JOIN project_runs run ON run.id = mr.run_id
        WHERE mr.id = %s AND run.project_id = %s FOR UPDATE OF mr
    """, (ranking_id, project_id)).fetchone(), "Ranking")
    current = latest(db, project_id, row["item_id"])
    if not current or current["run_id"] != row["run_id"]:
        raise HTTPException(status_code=409, detail="The ranking has changed. Reload it and try again.")
    return row


@router.post("/rankings/{ranking_id}/shortlist")
def add_to_shortlist(project_id: Id, ranking_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    row = ranking_row(db, project_id, ranking_id)
    if row["status"] == "shortlisted":
        return latest(db, project_id, row["item_id"])
    if row["status"] not in ("eligible", "disqualified"):
        raise HTTPException(status_code=409, detail="This vendor can't be shortlisted.")
    count = db.execute("SELECT count(*) AS total FROM match_rankings WHERE run_id = %s AND status = 'shortlisted'",
                       (row["run_id"],)).fetchone()["total"]
    if count >= SHORTLIST_SIZE:
        raise HTTPException(status_code=409, detail=f"The shortlist has {SHORTLIST_SIZE} vendors. Remove one first.")
    entry = next((vendor for vendor in row["result"].get("eligible", []) if vendor["supplier_id"] == row["supplier_id"]),
                 None)
    if entry is None and row["status"] == "disqualified":
        # Procurement chose to ask a vendor whose profile misses a requirement: the RFQ goes out as usual.
        entry = {"supplier_id": row["supplier_id"], "open_mandatory_requirements": []}
    if entry is None:
        raise HTTPException(status_code=409, detail="Run Find vendors again to shortlist this vendor.")
    db.execute("UPDATE match_rankings SET status = 'shortlisted', manual = true WHERE id = %s", (ranking_id,))
    sourcing.queue_selected_vendors(db, project_id, {"item_id": row["item_id"], "revision_id": row["revision_id"],
                                                     "vendors": [{**entry, "vendor_id": row["vendor_id"]}]},
                                    row["run_id"], allow_dismissed=True)
    return latest(db, project_id, row["item_id"])


@router.post("/rankings/{ranking_id}/remove")
def remove_from_shortlist(project_id: Id, ranking_id: Id, db: Db) -> dict:
    store.project(db, project_id, lock=True)
    row = ranking_row(db, project_id, ranking_id)
    if row["status"] != "shortlisted":
        return latest(db, project_id, row["item_id"])
    if db.execute("""
        SELECT r.id FROM project_rfqs r JOIN vendors v ON v.id = r.vendor_id
        WHERE r.project_id = %s AND v.supplier_id = %s AND (r.outreach_item_id = %s OR r.item_id = %s)
          AND (EXISTS (SELECT FROM project_rfq_issues issue WHERE issue.rfq_id = r.id)
               OR EXISTS (SELECT FROM project_deliveries delivery
                          WHERE delivery.rfq_id = r.id AND delivery.status IN ('queued', 'sending', 'sent')))
    """, (project_id, row["supplier_id"], row["item_id"], row["item_id"])).fetchone():
        raise HTTPException(status_code=409, detail="The RFQ to this vendor is already sent or sending.")
    db.execute("UPDATE match_rankings SET status = 'eligible', manual = true WHERE id = %s", (ranking_id,))
    withdraw(db, project_id, row["item_id"], [row["supplier_id"]], "dismissed")
    return latest(db, project_id, row["item_id"])


@router.get("/items/{item_id}/rankings")
def item_rankings(project_id: Id, item_id: Id, db: Db) -> dict | None:
    store.project(db, project_id)
    store.item(db, project_id, item_id)
    return latest(db, project_id, item_id)
