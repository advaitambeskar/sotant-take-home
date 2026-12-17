import math
from collections.abc import Sequence
from dataclasses import dataclass

from agents.vendor_preferences import CRITERIA, Criterion, Feature


FEATURE_VERSION = 1
OUTREACH_FEATURES = (
    "keyword_overlap", "equipment_overlap", "strong", "mandatory_confirmed", "preferred_fit", "preferred_known",
    "proximity", "proximity_known", "relationship", "relationship_known", "prior_response", "prior_response_known",
)
QUOTE_FEATURES = CRITERIA
MINIMUM_TRAINING_ITEMS = 20


def feature_snapshot(features: dict[Criterion, Feature]) -> dict:
    return {key: {"value": str(feature.value), "basis": feature.basis} for key, feature in features.items()}


def outreach_features(candidate: dict, assessment: dict, prior_response: float | None) -> dict[str, float]:
    facts = assessment["features"]
    distance, relationship = facts.get("proximity"), facts.get("relationship")
    preferred = facts.get("spec_fit")
    return {
        "keyword_overlap": min(candidate["keyword_overlap"] / 10, 1),
        "equipment_overlap": float(bool(candidate["equipment_overlap"])),
        "strong": float(assessment["fit"] == "strong"),
        "mandatory_confirmed": assessment["mandatory_confirmed"] / max(1, assessment["mandatory_count"]),
        "preferred_fit": float(preferred["value"]) / max(1, assessment["preferred_count"]) if preferred else 0,
        "preferred_known": float(preferred is not None),
        "proximity": 1 / (1 + abs(float(distance["value"])) / 100) if distance else 0,
        "proximity_known": float(distance is not None),
        "relationship": float(relationship["value"]) if relationship else 0,
        "relationship_known": float(relationship is not None),
        "prior_response": prior_response if prior_response is not None else 0,
        "prior_response_known": float(prior_response is not None),
    }


def quote_difference(left: dict, right: dict) -> dict[str, float]:
    scales = {"delivery": 14, "warranty": 12, "proximity": 100, "relationship": 1, "spec_fit": 1}
    comparable = {}
    for criterion in QUOTE_FEATURES:
        first, second = left.get(criterion), right.get(criterion)
        if first is None or second is None or first["basis"] != second["basis"]:
            continue
        a, b = float(first["value"]), float(second["value"])
        scale = max(abs(a), abs(b), 1) / 5 if criterion == "price" else scales[criterion]
        comparable[criterion] = math.tanh((a - b) / scale)
    return comparable


def probability(score: float) -> float:
    return 1 / (1 + math.exp(-max(-40, min(40, score))))


@dataclass(frozen=True)
class LogisticRanker:
    coefficients: dict[str, float]
    intercept: float = 0

    def predict(self, features: dict[str, float]) -> float:
        return probability(self.intercept + sum(coefficient * features.get(name, 0)
                                                for name, coefficient in self.coefficients.items()))


@dataclass(frozen=True)
class Example:
    features: dict[str, float]
    outcome: float
    weight: float


def fit(examples: Sequence[Example], names: Sequence[str], *, fit_intercept: bool) -> LogisticRanker:
    total = sum(example.weight for example in examples)
    if not total:
        raise ValueError("Training requires weighted observations.")
    rows = [(tuple(example.features.get(name, 0) for name in names), example.outcome, example.weight / total)
            for example in examples]
    weights = [0.0] * len(names)
    intercept = 0.0
    for _ in range(300):
        gradient = [0.05 * weight for weight in weights]
        intercept_gradient = 0.0
        for features, outcome, weight in rows:
            error = (probability(intercept + sum(x * beta for x, beta in zip(features, weights))) - outcome) * weight
            intercept_gradient += error
            for index, feature in enumerate(features):
                gradient[index] += error * feature
        weights = [weight - 0.3 * delta for weight, delta in zip(weights, gradient)]
        if fit_intercept:
            intercept -= 0.3 * intercept_gradient
    return LogisticRanker(dict(zip(names, weights)), intercept)


def compare_ranked_quotes(ranker: LogisticRanker, candidates: dict[int, dict]) -> tuple[list[Criterion], dict[int, float]]:
    totals = dict.fromkeys(candidates, 0.0)
    used = set()
    ids = list(candidates)
    for index, first in enumerate(ids):
        for second in ids[index + 1:]:
            differences = quote_difference(candidates[first], candidates[second])
            if not differences:
                return [], {}
            used.update(name for name, value in differences.items() if value)
            probability_first = ranker.predict(differences)
            totals[first] += probability_first
            totals[second] += 1 - probability_first
    if not used:
        return [], {}
    return ([name for name in QUOTE_FEATURES if name in used],
            {key: round(100 * value / (len(ids) - 1), 4) for key, value in totals.items()})
