import logging
import math
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg import Connection

from agents.vendor_learning import FEATURE_VERSION, OUTREACH_FEATURES, QUOTE_FEATURES, LogisticRanker


logger = logging.getLogger(__name__)
RankingKind = Literal["outreach", "quotes"]


@dataclass(frozen=True)
class Ranking:
    version: str
    model: LogisticRanker
    active: bool


def ranking(db: Connection, kind: RankingKind, project_id: int) -> Ranking | None:
    row = db.execute("SELECT artifact FROM vendor_ranking_models WHERE kind = %s", (kind,)).fetchone()
    if not row:
        return None
    artifact = row["artifact"]
    names = OUTREACH_FEATURES if kind == "outreach" else QUOTE_FEATURES
    try:
        if artifact["feature_version"] != FEATURE_VERSION or set(artifact["coefficients"]) != set(names):
            raise ValueError("Unsupported ranking features")
        coefficients = {key: float(value) for key, value in artifact["coefficients"].items()}
        intercept = float(artifact["intercept"])
        if (not all(math.isfinite(value) and abs(value) < 100 for value in [*coefficients.values(), intercept])
                or (kind == "quotes" and intercept != 0)):
            raise ValueError("Invalid ranking coefficients")
        active = artifact.get("evaluation", {}).get("pilot_ready") is True and str(project_id) in {
            value.strip() for value in os.getenv(f"VENDOR_{kind.upper()}_PILOT_PROJECTS", "").split(",")
        }
        return Ranking(artifact["version"], LogisticRanker(coefficients, intercept), active)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        logger.warning("Ignoring an incompatible %s ranking artifact", kind)
        return None


OUTCOME_QUERY = """
    WITH first_issue AS (
        SELECT DISTINCT ON (ii.item_id, ii.revision_id, v.supplier_id)
               ii.item_id, ii.revision_id, v.supplier_id, r.project_id, r.id AS rfq_id, r.outreach_item_id,
               issue.sent_at, issue.response_due_at, spec.requirements
        FROM project_rfq_issue_items ii JOIN project_rfq_issues issue ON issue.id = ii.issue_id
        JOIN project_rfqs r ON r.id = issue.rfq_id JOIN vendors v ON v.id = r.vendor_id
        JOIN item_spec_revisions spec ON spec.id = ii.revision_id
        WHERE issue.sent_at <= %(at)s AND (%(suppliers)s::bigint[] IS NULL OR v.supplier_id = ANY(%(suppliers)s))
        ORDER BY ii.item_id, ii.revision_id, v.supplier_id, issue.sent_at, issue.id
    )
    SELECT first_issue.*, latest.id IS NOT NULL AND NOT EXISTS (
        SELECT FROM jsonb_array_elements(first_issue.requirements) requirement
        WHERE (requirement->>'mandatory')::boolean AND NOT EXISTS (
            SELECT FROM jsonb_array_elements(latest.assessments) assessment
            WHERE assessment->>'requirement_id' = requirement->>'id'
              AND assessment->>'status' = 'meets' AND btrim(assessment->>'excerpt') <> ''
        )
    ) AS usable
    FROM first_issue
    LEFT JOIN LATERAL (
        SELECT offer.id, offer.assessments FROM project_offers offer
        JOIN project_rfq_issue_items ii ON ii.issue_id = offer.issue_id AND ii.item_id = offer.item_id
        JOIN project_rfq_issues issue ON issue.id = ii.issue_id
        JOIN project_rfqs r ON r.id = issue.rfq_id JOIN vendors v ON v.id = r.vendor_id
        WHERE offer.item_id = first_issue.item_id AND ii.revision_id = first_issue.revision_id
          AND v.supplier_id = first_issue.supplier_id AND issue.sent_at <= first_issue.response_due_at
          AND offer.created_at <= first_issue.response_due_at
        ORDER BY offer.created_at DESC, offer.id DESC LIMIT 1
    ) latest ON true
    WHERE first_issue.response_due_at <= %(at)s AND NOT EXISTS (
        SELECT FROM item_spec_revisions revised
        WHERE revised.based_on = first_issue.revision_id AND revised.approved_at <= first_issue.response_due_at
    )
"""


def observed_outreach(db: Connection, at: datetime, supplier_ids: list[int] | None = None) -> list[dict]:
    return db.execute(OUTCOME_QUERY, {"at": at, "suppliers": supplier_ids}).fetchall()


def response_history(db: Connection, at: datetime, supplier_ids: list[int], current_item_id: int) -> dict[int, float]:
    totals: dict[int, tuple[int, int]] = {}
    for row in observed_outreach(db, at, supplier_ids):
        if row["item_id"] != current_item_id:
            hits, count = totals.get(row["supplier_id"], (0, 0))
            totals[row["supplier_id"]] = hits + int(row["usable"]), count + 1
    return {key: (hits + 1) / (count + 2) for key, (hits, count) in totals.items()}
