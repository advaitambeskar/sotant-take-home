import json
import re
from collections import defaultdict
from hashlib import sha256
from typing import Literal

from fastapi.encoders import jsonable_encoder
from psycopg import Connection
from pydantic import BaseModel, ConfigDict

from agents.vendor_preferences import company_key


class EvidenceFact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    item_id: int
    topic: Literal["specification", "requirement", "price", "delivery", "warranty", "validity", "commercial", "clarification"]
    requirement_id: str | None
    status: Literal["confirmed", "changed", "exception", "conditional", "question", "withdrawn"]
    information: str
    source: int
    excerpt: str


def new_reply_text(body: str) -> str:
    lines = []
    for line in body.splitlines():
        if re.match(r"^\s*-{2,}\s*(original message|forwarded message)\s*-{2,}", line, re.I):
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    text = "\n".join(lines)
    return re.split(r"(?mi)^On [^\n]*(?:\n[^\n]*){0,2} wrote:\s*$"
                    r"|^From: [^\n]+\n(?:Sent|Date): ", text, maxsplit=1)[0]


def validate_facts(facts: list[EvidenceFact], specs: list[dict], sources: list[dict]) -> list[dict]:
    items = {spec["item_id"]: spec for spec in specs}
    verified = []
    for fact in facts[:40]:
        spec = items.get(fact.item_id)
        information, excerpt = fact.information.strip(), fact.excerpt.strip()
        if not spec or not information or not excerpt or not 0 <= fact.source < len(sources):
            continue
        requirement_ids = {entry["id"] for entry in spec["requirements"]}
        if fact.topic == "requirement":
            if fact.requirement_id not in requirement_ids:
                continue
        elif fact.requirement_id is not None:
            continue
        source = sources[fact.source]
        if " ".join(excerpt.split()).casefold() not in " ".join(source["text"].split()).casefold():
            continue
        entry = fact.model_dump(exclude={"source", "information", "excerpt"})
        verified.append({**entry, "information": information[:500], "excerpt": excerpt[:1_000],
                         "attachment": source.get("attachment"), "attachment_id": source.get("attachment_id"),
                         "page": source.get("page")})
    return verified


def correspondence(db: Connection, project_id: int, item_id: int) -> list[dict]:
    # Replies are scoped to their analyzed issue. Other messages use the last issuance at their timestamp.
    return db.execute("""
        WITH events AS (
            SELECT issue.rfq_id, issue.id AS issue_id, ii.revision_id, issue.sent_at AS at,
                   issue.message_id, 'issued' AS kind, '' AS subject, NULL::jsonb AS result,
                   NULL::text AS analysis_status, 0 AS attachment_count
            FROM project_rfq_issue_items ii JOIN project_rfq_issues issue ON issue.id = ii.issue_id
            WHERE ii.item_id = %(item_id)s
            UNION ALL
            SELECT m.rfq_id, scope.issue_id, ii.revision_id, m.sent_at, m.id, m.direction,
                   m.subject, run.result, run.status, jsonb_array_length(m.attachments)
            FROM project_messages m JOIN project_rfqs r ON r.id = m.rfq_id
            LEFT JOIN project_runs run ON run.project_id = r.project_id AND run.run_key = 'reply:' || m.id
            LEFT JOIN LATERAL (
                SELECT issue.id AS issue_id FROM project_rfq_issues issue
                WHERE issue.rfq_id = m.rfq_id AND issue.sent_at <= m.sent_at
                  AND (run.id IS NULL OR issue.id = (run.input->>'issue_id')::bigint)
                ORDER BY issue.sent_at DESC, issue.id DESC LIMIT 1
            ) scope ON true
            LEFT JOIN project_rfq_issue_items ii ON ii.issue_id = scope.issue_id AND ii.item_id = %(item_id)s
            WHERE r.project_id = %(project_id)s
              AND (ii.item_id IS NOT NULL OR (scope.issue_id IS NULL
                   AND COALESCE(r.item_id, r.outreach_item_id) = %(item_id)s))
              AND NOT EXISTS (SELECT 1 FROM project_rfq_issues WHERE message_id = m.id)
        )
        SELECT events.*, v.company_name, spec.number AS revision_number,
               (SELECT count(*) FROM project_rfq_issue_items WHERE issue_id = events.issue_id) AS item_count
        FROM events JOIN project_rfqs r ON r.id = events.rfq_id JOIN vendors v ON v.id = r.vendor_id
        LEFT JOIN item_spec_revisions spec ON spec.id = events.revision_id
        ORDER BY at DESC, message_id DESC NULLS LAST, issue_id DESC
    """, {"project_id": project_id, "item_id": item_id}).fetchall()


def evidence_chains(
    db: Connection, project_id: int, item_id: int, revision: dict | None, rfqs: list[dict],
) -> dict[str, dict]:
    chains = {}
    for rfq in rfqs:
        if item_id in rfq["item_ids"]:
            chain = chains.setdefault(company_key(rfq["company_name"]), {
                "company_name": rfq["company_name"], "rfq_id": rfq["id"], "history": [],
                "current": [], "last_reply": None, "questions": [], "open": False, "awaiting_reply": False,
            })
            chain["open"] |= rfq["closed_at"] is None
            chain["awaiting_reply"] |= rfq["closed_at"] is None and rfq["awaiting_reply"]
    current_keys = defaultdict(set)
    for event in correspondence(db, project_id, item_id):
        key = company_key(event.pop("company_name"))
        chain = chains[key]
        result = event.pop("result") or {}
        single_item = event.pop("item_count") == 1
        facts = [fact for fact in result.get("evidence", []) if fact["item_id"] == item_id]
        legacy = single_item and "evidence" not in result
        if legacy:
            facts = [{**fact, "topic": "other", "status": "reported", "requirement_id": None, "attachment_id": None}
                     for fact in result.get("facts", [])]
        event["facts"] = facts
        event["questions"] = result.get("questions", []) if single_item else [
            fact["information"] for fact in facts if fact["status"] == "question"
        ]
        event["unread_attachments"] = result.get("unread_attachments", [])
        event["manual_review"] = bool(result.get("manual_review") or (result.get("facts") and "evidence" not in result))
        chain["history"].append(event)
        if not revision or event["revision_id"] != revision["id"] or event["kind"] != "inbound":
            continue
        source = {name: event[name] for name in ("message_id", "rfq_id", "at")}
        if chain["last_reply"] is None:
            chain["last_reply"] = {**source, "analysis_status": event["analysis_status"],
                                   "unread_attachments": event["unread_attachments"],
                                   "manual_review": event["manual_review"]}
            chain["questions"] = event["questions"]
        for fact in facts:
            if fact["topic"] == "other":
                continue
            slot = (fact["topic"], fact["requirement_id"])
            if slot not in current_keys[key]:
                chain["current"].append({**fact, **source})
        current_keys[key].update((fact["topic"], fact["requirement_id"])
                                 for fact in facts if fact["topic"] != "other")
    return chains


def quote_review_flags(offer: dict, chain: dict) -> list[dict]:
    anchor = (offer["source_sent_at"], offer["message_id"]) if offer["message_id"] else (offer["created_at"], 0)
    flags = []
    for event in chain["history"]:
        if (event["kind"] != "inbound" or event["revision_id"] != offer["revision_id"]
                or (event["at"], event["message_id"]) <= anchor):
            continue
        status = event["analysis_status"]
        changed = any(
            fact["status"] in ("changed", "exception", "conditional", "question", "withdrawn")
            or (fact["status"] == "confirmed" and fact["topic"] in ("price", "delivery", "warranty", "validity", "commercial"))
            for fact in event["facts"] if fact["topic"] not in ("other", "clarification")
        )
        if status is None or event["manual_review"]:
            reason = "A later reply needs manual review."
        elif status in ("queued", "running", "failed"):
            reason = "A later reply needs analysis."
        elif changed:
            reason = "A later reply adds or changes decision terms."
        elif event["unread_attachments"]:
            reason = "A later reply has attachments that need review."
        else:
            continue
        flags.append({"rfq_id": event["rfq_id"], "message_id": event["message_id"], "at": event["at"], "reason": reason})
    return flags


def decision_package(
    item_id: int, revision: dict | None, chains: dict[str, dict], offers: list[dict], policy: dict,
) -> dict:
    current_offers = {company_key(offer["company_name"]): offer for offer in offers
                      if offer["comparison"]["status"] not in ("stale", "superseded")}
    candidates = []
    for key, chain in chains.items():
        offer = current_offers.get(key)
        candidate = {**chain, "offer_id": offer["id"] if offer else None,
                     "agreed_terms": offer["agreed_terms"] if offer else None,
                     "term_sources": offer["term_sources"] if offer else None,
                     "quote_source": {key: offer[key] for key in (
                         "rfq_id", "message_id", "document_version_id", "document_page", "excerpt",
                     )} if offer else None,
                     "comparison": offer["comparison"] if offer else None,
                     "review_flags": offer.get("review_flags", []) if offer else []}
        candidates.append(candidate)
    candidates.sort(key=lambda entry: entry["company_name"].casefold())
    eligible = sorted((offer for offer in current_offers.values() if offer["comparison"]["status"] == "eligible"),
                      key=lambda offer: -(offer["comparison"]["score"] or 0))
    unresolved = [entry["company_name"] for entry in candidates
                  if (entry["open"] or entry["comparison"]) and
                  (entry["comparison"] or {}).get("status") not in ("eligible", "unmet")]
    recommendation = None
    reason = "Record a current quote with evidence for all mandatory requirements."
    if any(offer["comparison"]["status"] == "reply_review" for offer in current_offers.values()):
        reason = "Review later correspondence before using a recommendation."
    elif eligible:
        first, *others = eligible
        score = first["comparison"]["score"]
        if others and score is not None and score > others[0]["comparison"]["score"]:
            reason = f"{first['company_name']} leads on the comparable terms across {len(eligible)} eligible quotes."
            recommendation = {"offer_id": first["id"], "company_name": first["company_name"], "basis": "ranked",
                              "criteria": first["comparison"]["criteria"]}
        elif not others and not unresolved:
            reason = f"{first['company_name']} is the only supplier with an eligible quote."
            recommendation = {"offer_id": first["id"], "company_name": first["company_name"], "basis": "only_eligible",
                              "criteria": []}
        elif not others:
            reason = "One quote is eligible and other suppliers still need review."
        else:
            reason = "Eligible quotes are tied or lack comparable terms."
    rationale = reason
    if unresolved and recommendation:
        rationale += " Suppliers awaiting evidence or a current quote were excluded from ranking."
    snapshot = {
        "item_id": item_id, "revision_id": revision["id"] if revision else None, "policy": policy,
        "recommendation": recommendation, "reason": reason, "unresolved": unresolved,
        "candidates": [{key: value for key, value in candidate.items() if key != "history"} | {
            "latest_exchange": {key: candidate["history"][0][key] for key in ("at", "message_id", "issue_id")}
            if candidate["history"] else None,
        } for candidate in candidates],
    }
    token = sha256(json.dumps(jsonable_encoder(snapshot), sort_keys=True).encode()).hexdigest()
    return {**snapshot, "candidates": candidates, "revision_number": revision["number"] if revision else None,
            "token": token, "rationale": rationale}
