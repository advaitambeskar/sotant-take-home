import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


Criterion = Literal["delivery", "price", "warranty", "proximity", "relationship", "spec_fit"]
CRITERIA: tuple[Criterion, ...] = ("delivery", "price", "warranty", "proximity", "relationship", "spec_fit")
Evidence = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
TermLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class PreferenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Price(PreferenceInput):
    amount: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4)]
    currency: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")]
    basis: Literal["item_total", "unit_price"]
    evidence: Evidence


class DeliveryDate(PreferenceInput):
    kind: Literal["date"]
    date: date
    evidence: Evidence


class LeadTime(PreferenceInput):
    kind: Literal["days_from_order"]
    days: Annotated[int, Field(ge=0, le=36500)]
    evidence: Evidence


class Warranty(PreferenceInput):
    months: Annotated[int, Field(ge=0, le=1200)]
    coverage: TermLabel
    evidence: Evidence


class ComparisonTerms(PreferenceInput):
    price: Price | None = None
    delivery: Annotated[DeliveryDate | LeadTime, Field(discriminator="kind")] | None = None
    warranty: Warranty | None = None


class RelationshipFact(PreferenceInput):
    previous_relationship: bool
    evidence: Evidence


class DistanceFact(PreferenceInput):
    km: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    evidence: Evidence


class Policy(PreferenceInput):
    version: Annotated[int, Field(gt=0)]
    baseline_weights: dict[Criterion, Annotated[float, Field(gt=0, allow_inf_nan=False)]]
    # Order eligible vendors before RFQs by typical terms against item targets (agents/vendor_ranking.py).
    commercial_weights: dict[Literal["price", "delivery", "warranty"], Annotated[float, Field(gt=0, allow_inf_nan=False)]]
    minimum_decisions: Annotated[int, Field(ge=1)]
    maximum_score_gap: Annotated[float, Field(ge=0, le=100)]
    step_percentage_points: Annotated[float, Field(gt=0, le=100)]
    maximum_shift_percentage_points: Annotated[float, Field(gt=0, le=100)]
    vendor_facts: dict[str, RelationshipFact]
    project_distances_km: dict[int, dict[str, DistanceFact]]


def company_key(value: str) -> str:
    return " ".join(value.casefold().split())


@lru_cache(maxsize=1)
def load_policy() -> Policy:
    policy = Policy.model_validate_json(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
    if set(policy.baseline_weights) != set(CRITERIA):
        raise ValueError("Set a baseline weight for every vendor preference.")
    if set(policy.commercial_weights) != {"price", "delivery", "warranty"}:
        raise ValueError("Set a commercial weight for price, delivery, and warranty.")
    policy.vendor_facts = {company_key(name): fact for name, fact in policy.vendor_facts.items()}
    policy.project_distances_km = {
        project_id: {company_key(name): fact for name, fact in distances.items()}
        for project_id, distances in policy.project_distances_km.items()
    }
    return policy


@dataclass(frozen=True)
class Feature:
    # Larger values always indicate a stronger offer. Basis identifies values that can be compared.
    value: int | float | Decimal
    basis: str
    summary: str
    evidence: str


def effective_weights(policy: Policy, decisions: list[dict]) -> tuple[dict[Criterion, float], int]:
    total = math.fsum(policy.baseline_weights.values())
    baseline = {key: policy.baseline_weights[key] / total for key in CRITERIA}
    signals = [entry["signal"] for entry in decisions if entry and entry["policy_version"] == policy.version
               and entry.get("signal")]
    if len(signals) < policy.minimum_decisions:
        return baseline, len(signals)

    balance = Counter()
    for signal in signals:
        balance[signal["preferred"]] += 1
        for criterion in signal["sacrificed"]:
            balance[criterion] -= 1 / len(signal["sacrificed"])
    step = policy.step_percentage_points / 100
    largest = max(abs(balance[key]) for key in CRITERIA)
    if largest:
        step = min(step, policy.maximum_shift_percentage_points / 100 / largest)
    # Scale every adjustment together to preserve both the total and nonnegative weights.
    step = min([step, *(baseline[key] / -balance[key] for key in CRITERIA if balance[key] < 0)])
    return {key: baseline[key] + balance[key] * step for key in CRITERIA}, len(signals)


def rank_features(
    candidates: dict[int, dict[Criterion, Feature]], weights: dict[Criterion, float],
) -> tuple[list[Criterion], dict[int, float]]:
    if len(candidates) < 2:
        return [], {}
    scores = dict.fromkeys(candidates, 0.0)
    used = []
    for criterion in CRITERIA:
        features = [candidate.get(criterion) for candidate in candidates.values()]
        if any(feature is None for feature in features) or len({feature.basis for feature in features}) != 1:
            continue
        groups = defaultdict(list)
        for candidate_id, feature in zip(candidates, features):
            groups[feature.value].append(candidate_id)
        if len(groups) == 1:
            continue
        used.append(criterion)
        start = 0
        for value in sorted(groups):
            tied = groups[value]
            percentile = (start + (len(tied) - 1) / 2) / (len(candidates) - 1)
            for candidate_id in tied:
                scores[candidate_id] += percentile * weights[criterion]
            start += len(tied)
    total = math.fsum(weights[key] for key in used)
    if not total:
        return [], {}
    return used, {candidate_id: round(100 * score / total, 4) for candidate_id, score in scores.items()}


def learning_signal(
    selected: dict[Criterion, Feature], alternative: dict[Criterion, Feature], score_gap: float,
    deciding_criterion: Criterion | None, policy: Policy,
) -> dict | None:
    if score_gap > policy.maximum_score_gap:
        return None
    comparable = [key for key in CRITERIA if key in selected and key in alternative
                  and selected[key].basis == alternative[key].basis]
    gains = [key for key in comparable if selected[key].value > alternative[key].value]
    losses = [key for key in comparable if selected[key].value < alternative[key].value]
    if not losses:
        return None
    if deciding_criterion is not None:
        if deciding_criterion in gains:
            return {"preferred": deciding_criterion, "sacrificed": losses}
        return None
    if len(comparable) == len(selected.keys() | alternative.keys()) and len(gains) == len(losses) == 1:
        return {"preferred": gains[0], "sacrificed": losses}
    return None
