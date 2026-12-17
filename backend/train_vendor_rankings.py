import argparse
import hashlib
import json
import os
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from dotenv import load_dotenv
from psycopg import Connection
from psycopg.types.json import Jsonb

from agents.vendor_learning import (
    FEATURE_VERSION, MINIMUM_TRAINING_ITEMS, OUTREACH_FEATURES, QUOTE_FEATURES, Example, LogisticRanker,
    fit, quote_difference,
)
from backend.project_learning import RankingKind, observed_outreach
from backend.vendor_store import connect


@dataclass(frozen=True)
class Observation:
    project_id: int
    item_id: int
    seen_at: datetime
    known_at: datetime
    features: dict[str, float]
    outcome: float
    baseline_choice: float
    weight: float = 1
    match_run_id: int | None = None
    independent: bool = True


def match_history(db: Connection, at: datetime) -> dict[tuple[int, int], list[dict]]:
    by_revision = defaultdict(list)
    for row in db.execute("""
        SELECT project_id, id, run_key, finished_at, result FROM project_runs
        WHERE kind = 'match_vendors' AND status = 'succeeded' AND finished_at <= %s
          AND result->>'generated_with' = 'model' AND result->'selection_snapshot'->>'version' = %s
          AND result->>'rerank_of' IS NULL  -- re-ranks reuse an earlier assessment
        ORDER BY finished_at, id
    """, (at, str(FEATURE_VERSION))).fetchall():
        result = row["result"]
        by_revision[result["item_id"], result["revision_id"]].append(row)
    return by_revision


def outreach_observations(history: dict, outcomes: list[dict]) -> tuple[list[Observation], dict[str, int]]:
    observations = []
    funnel = dict(outside_retrieval=0, outside_assessment=0, excluded=0, below_draft_cutoff=0, outside_matching=0)
    for outcome in outcomes:
        supplier_id, rfq_id, sent_at = outcome["supplier_id"], outcome["rfq_id"], outcome["sent_at"]
        prior = [run for run in history.get((outcome["item_id"], outcome["revision_id"]), [])
                 if run["finished_at"] <= sent_at]
        if not prior:
            funnel["outside_matching"] += 1
            continue
        linked = [run for run in prior if any(entry.get("rfq_id") == rfq_id for entry in run["result"]["vendors"])]
        run = linked[0] if linked else prior[-1]
        snapshot = run["result"]["selection_snapshot"]
        assessment = next((row for row in snapshot["assessed"] if row["supplier_id"] == supplier_id), None)
        if outcome["outreach_item_id"] is None and not linked and supplier_id not in snapshot["selected"]:
            if all(entry["supplier_id"] != supplier_id for entry in snapshot["retrieved"]):
                funnel["outside_retrieval"] += 1
            elif not assessment:
                funnel["outside_assessment"] += 1
            elif assessment.get("exclusion"):
                funnel["excluded"] += 1
            else:
                funnel["below_draft_cutoff"] += 1
        order = snapshot["baseline_order"]
        if assessment and supplier_id in order:
            observations.append(Observation(outcome["project_id"], outcome["item_id"],
                                            datetime.fromisoformat(snapshot["evaluated_at"]), outcome["response_due_at"],
                                            assessment["outreach_features"], float(outcome["usable"]),
                                            1 - order.index(supplier_id) / max(1, len(order)), match_run_id=run["id"]))
    return observations, funnel


def quote_observations(db: Connection, at: datetime) -> list[Observation]:
    decisions = db.execute("""
        SELECT DISTINCT ON (offer.item_id) item.project_id, offer.item_id, sel.selected_at, sel.preference_decision
        FROM project_selections sel JOIN project_offers offer ON offer.id = sel.offer_id
        JOIN project_items item ON item.id = offer.item_id WHERE sel.selected_at <= %s
        ORDER BY offer.item_id, sel.id DESC
    """, (at,)).fetchall()
    observations = []
    for decision in decisions:
        snapshot = decision["preference_decision"] or {}
        captured = snapshot.get("learning", {})
        if captured.get("version") != FEATURE_VERSION:
            continue
        pairs = [(pair, quote_difference(pair["selected"], pair["alternative"])) for pair in captured["pairs"]]
        pairs = [(pair, difference) for pair, difference in pairs if any(difference.values())]
        for pair, difference in pairs:
            explicit_gain = difference.get(snapshot.get("deciding_criterion"), 0) > 0
            weight = (2 if explicit_gain else 0.5 if snapshot.get("accepted_token") else 1) / len(pairs)
            observations.append(Observation(decision["project_id"], decision["item_id"], decision["selected_at"],
                                            decision["selected_at"], difference, 1, pair["baseline_choice"], weight,
                                            independent=not bool(snapshot.get("accepted_token"))))
    return observations


def split_projects(observations: list[Observation]) -> tuple[list[Observation], list[Observation]]:
    first_seen = {}
    for row in sorted(observations, key=lambda entry: entry.seen_at):
        first_seen.setdefault(row.project_id, row.seen_at)
    projects = list(first_seen)
    if len(projects) < 2:
        return [], observations
    held_out = set(projects[-max(1, len(projects) // 5):])
    cutoff = min(first_seen[key] for key in held_out)
    return ([row for row in observations if row.project_id not in held_out and row.known_at < cutoff],
            [row for row in observations if row.project_id in held_out])


def compare(model: LogisticRanker, rows: list[Observation], kind: RankingKind) -> dict:
    def win(value: float) -> float:
        return 0.5 if abs(value) < 1e-10 else float(value > 0)

    by_item = defaultdict(list)
    for row in rows:
        by_item[row.item_id].append(row)
    comparisons = []
    for item_rows in by_item.values():
        if kind == "quotes":
            pairs = [(win(model.predict(row.features) - 0.5), row.baseline_choice) for row in item_rows if row.independent]
        else:
            hits = [row for row in item_rows if row.outcome]
            misses = [row for row in item_rows if not row.outcome]
            pairs = [(win(model.predict(hit.features) - model.predict(miss.features)),
                      win(hit.baseline_choice - miss.baseline_choice)) for hit in hits for miss in misses
                     if hit.match_run_id == miss.match_run_id and hit.features["strong"] == miss.features["strong"]]
        if pairs:
            comparisons.append(tuple(sum(values) / len(pairs) for values in zip(*pairs)))
    count = len(comparisons)
    if not count:
        return {"items": 0, "learned_agreement": None, "baseline_agreement": None, "pilot_ready": False}
    learned, baseline = (sum(values) / count for values in zip(*comparisons))
    return {"items": count, "learned_agreement": learned, "baseline_agreement": baseline,
            "pilot_ready": count >= 5 and learned > baseline}


def train(observations: list[Observation], kind: RankingKind) -> tuple[dict | None, dict]:
    training, holdout = split_projects(observations)
    counts = {"training_items": len({row.item_id for row in training}),
              "held_out_items": len({row.item_id for row in holdout})}
    if counts["training_items"] < MINIMUM_TRAINING_ITEMS or (
        kind == "outreach" and len({row.outcome for row in training}) < 2
    ):
        return None, counts | {"status": "insufficient_training_data"}
    examples = [Example(row.features, row.outcome, row.weight) for row in training]
    for_quotes = kind == "quotes"
    if for_quotes:
        examples += [Example({key: -value for key, value in row.features.items()}, 0, row.weight) for row in training]
    model = fit(examples, QUOTE_FEATURES if for_quotes else OUTREACH_FEATURES, fit_intercept=not for_quotes)
    report = counts | compare(model, holdout, kind)
    payload = asdict(model) | {"feature_version": FEATURE_VERSION, "evaluation": report}
    version = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]
    return payload | {"version": version}, report


def pilot_results(history: dict, outcomes: list[dict], at: datetime) -> list[dict]:
    by_revision = defaultdict(list)
    for outcome in outcomes:
        by_revision[outcome["item_id"], outcome["revision_id"]].append(outcome)
    cohorts = defaultdict(lambda: {"items": 0, "usable_quotes": 0, "manual_rfqs_issued": 0, "known_conflicts": 0})
    for key, runs in history.items():
        initial = next((run for run in runs if (run["run_key"] or "").startswith("initial_vendor_selection:")), None)
        if not initial:
            continue
        snapshot = initial["result"]["selection_snapshot"]
        version = snapshot.get("ranker_version")
        window_end = initial["finished_at"] + timedelta(days=30)
        if not version or window_end > at:
            continue
        totals = cohorts[version, snapshot["ranker_active"]]
        totals["items"] += 1
        first_window = [row for row in by_revision[key]
                        if row["sent_at"] >= initial["finished_at"] and row["response_due_at"] <= window_end]
        totals["usable_quotes"] += sum(row["usable"] for row in first_window)
        totals["manual_rfqs_issued"] += sum(row["outreach_item_id"] is None and
                                            row["supplier_id"] not in snapshot["selected"] for row in first_window)
        totals["known_conflicts"] += sum(row.get("exclusion") == "mandatory_conflict" and
                                          row["supplier_id"] in snapshot["selected"] for row in snapshot["assessed"])
    return [{"ranker_version": version, "pilot": active, **counts,
             "usable_quotes_per_item": counts["usable_quotes"] / counts["items"],
             "manual_rfqs_per_item": counts["manual_rfqs_issued"] / counts["items"]}
            for (version, active), counts in cohorts.items()]


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Train and evaluate vendor ranking models from procurement history.")
    parser.add_argument("--publish", action="store_true", help="Register trained models for shadow evaluation.")
    args = parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        parser.error("Set DATABASE_URL before training.")
    with connect(database_url) as db:
        at = db.execute("SELECT now() AS at").fetchone()["at"].astimezone(UTC)
        history = match_history(db, at)
        issued = observed_outreach(db, at)
        outreach, funnel = outreach_observations(history, issued)
        report = {"manual_supplier_funnel": funnel, "outreach_pilot": pilot_results(history, issued, at)}
        for kind, observations in (("outreach", outreach), ("quotes", quote_observations(db, at))):
            artifact, evaluation = train(observations, kind)
            report[kind] = evaluation | {"version": artifact["version"] if artifact else None}
            if args.publish and artifact:
                db.execute("""
                    INSERT INTO vendor_ranking_models (kind, artifact) VALUES (%s, %s)
                    ON CONFLICT (kind) DO UPDATE SET artifact = EXCLUDED.artifact
                """, (kind, Jsonb(artifact)))
        print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
