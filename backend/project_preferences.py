from collections import defaultdict
from dataclasses import dataclass

from psycopg import Connection

from agents import vendor_preferences as preferences
from agents.vendor_preferences import Criterion, Feature


@dataclass
class CompanyPreferences:
    policy: preferences.Policy
    weights: dict[Criterion, float]
    decision_count: int
    previous_items: dict[str, set[int]]

    def supplier_features(self, project_id: int, item_id: int, company_name: str) -> dict[Criterion, Feature]:
        key = preferences.company_key(company_name)
        features = {}
        distance = self.policy.project_distances_km.get(project_id, {}).get(key)
        if distance is not None:
            features["proximity"] = Feature(-distance.km, "project_km", f"{distance.km:g} km from site", distance.evidence)
        if self.previous_items.get(key, set()) - {item_id}:
            features["relationship"] = Feature(1, "relationship", "Previous supplier",
                                               "The company selected this supplier for another item.")
        elif (fact := self.policy.vendor_facts.get(key)) is not None:
            summary = "Previous supplier" if fact.previous_relationship else "No prior relationship"
            features["relationship"] = Feature(int(fact.previous_relationship), "relationship", summary, fact.evidence)
        return features

    def summary(self) -> dict:
        return {"version": self.policy.version, "weights": self.weights, "decision_count": self.decision_count,
                "minimum_decisions": self.policy.minimum_decisions}


def company_preferences(db: Connection) -> CompanyPreferences:
    policy = preferences.load_policy()
    decisions = db.execute("""
        SELECT DISTINCT ON (o.item_id) o.item_id, v.company_name, selection.preference_decision
        FROM project_selections selection
        JOIN project_offers o ON o.id = selection.offer_id
        JOIN project_rfq_issues issue ON issue.id = o.issue_id
        JOIN project_rfqs r ON r.id = issue.rfq_id
        JOIN vendors v ON v.id = r.vendor_id
        ORDER BY o.item_id, selection.id DESC
    """).fetchall()
    weights, count = preferences.effective_weights(policy, [row["preference_decision"] for row in decisions])
    previous_items = defaultdict(set)
    for row in decisions:
        previous_items[preferences.company_key(row["company_name"])].add(row["item_id"])
    return CompanyPreferences(policy, weights, count, previous_items)


def preferred_spec_feature(requirements: list[dict], assessments: dict[str, dict]) -> Feature | None:
    preferred = [entry for entry in requirements if not entry["mandatory"]]
    if not preferred or any(assessments.get(entry["id"], {}).get("status") not in ("meets", "deviation")
                            for entry in preferred):
        return None
    met = sum(assessments[entry["id"]]["status"] == "meets" for entry in preferred)
    return Feature(met, "preferred_requirements", f"{met} of {len(preferred)} preferences met",
                   "See the evidence for the preferred requirements.")


def quote_features(
    company: CompanyPreferences, project_id: int, offer: dict, assessments: dict[str, dict],
) -> dict[Criterion, Feature]:
    features = company.supplier_features(project_id, offer["item_id"], offer["company_name"])
    terms = preferences.ComparisonTerms.model_validate(offer["comparison_terms"])
    if (price := terms.price) is not None:
        basis = "total" if price.basis == "item_total" else "per unit"
        features["price"] = Feature(-price.amount, f"{price.currency}:{price.basis}",
                                    f"{price.currency} {price.amount:,f} {basis}", price.evidence)
    if isinstance(terms.delivery, preferences.DeliveryDate):
        delivery = terms.delivery
        features["delivery"] = Feature(-delivery.date.toordinal(), delivery.kind, delivery.date.isoformat(), delivery.evidence)
    elif isinstance(terms.delivery, preferences.LeadTime):
        lead = terms.delivery
        features["delivery"] = Feature(-lead.days, lead.kind, f"{lead.days} calendar days from order", lead.evidence)
    if (warranty := terms.warranty) is not None:
        features["warranty"] = Feature(warranty.months, preferences.company_key(warranty.coverage),
                                       f"{warranty.months} months · {warranty.coverage}", warranty.evidence)
    if (fit := preferred_spec_feature(offer["requirements"], assessments)) is not None:
        features["spec_fit"] = fit
    return features


def describe_features(features: dict[Criterion, Feature]) -> dict:
    return {key: {"summary": feature.summary, "evidence": feature.evidence} for key, feature in features.items()}


def compare_quotes(company: CompanyPreferences, project_id: int, offers: list[dict]) -> dict[int, dict[Criterion, Feature]]:
    by_item = defaultdict(dict)
    seen = set()
    for offer in offers:
        assessments = {entry["requirement_id"]: entry for entry in offer["assessments"] if entry.get("excerpt", "").strip()}
        mandatory = {}
        for entry in offer["requirements"]:
            if entry["mandatory"]:
                status = assessments.get(entry["id"], {}).get("status")
                mandatory[entry["id"]] = {"meets": "met", "deviation": "unmet"}.get(status, "awaiting_evidence")
        key = (offer["item_id"], preferences.company_key(offer["company_name"]))
        if offer["revision_id"] != offer["latest_approved_revision_id"]:
            status = "stale"
        elif key in seen:
            status = "superseded"
        elif "unmet" in mandatory.values():
            status = "unmet"
        elif "awaiting_evidence" in mandatory.values():
            status = "awaiting_evidence"
        else:
            status = "eligible"
        if status != "stale":
            seen.add(key)
        features = quote_features(company, project_id, offer, assessments)
        offer["comparison"] = {"status": status, "mandatory": mandatory, "facts": describe_features(features),
                               "criteria": [], "score": None}
        if status == "eligible":
            by_item[offer["item_id"]][offer["id"]] = features

    comparisons = {offer["id"]: offer["comparison"] for offer in offers}
    for candidates in by_item.values():
        criteria, scores = preferences.rank_features(candidates, company.weights)
        for offer_id, score in scores.items():
            comparisons[offer_id].update(criteria=criteria, score=score)
    return {offer_id: features for candidates in by_item.values() for offer_id, features in candidates.items()}


def decision_snapshot(
    company: CompanyPreferences, winner: dict, offers: list[dict], features: dict[int, dict[Criterion, Feature]],
    deciding_criterion: Criterion | None,
) -> dict:
    ranked = sorted((offer for offer in offers if offer["id"] != winner["id"]
                     and offer["comparison"]["score"] is not None),
                    key=lambda offer: (-offer["comparison"]["score"], offer["id"]))
    alternatives = [offer for offer in ranked if offer["comparison"]["score"] == ranked[0]["comparison"]["score"]]
    signals = [
        preferences.learning_signal(
            features[winner["id"]], features[offer["id"]],
            abs(winner["comparison"]["score"] - offer["comparison"]["score"]), deciding_criterion, company.policy,
        )
        for offer in alternatives
    ]
    return {
        "policy_version": company.policy.version,
        "weights": company.weights,
        "deciding_criterion": deciding_criterion,
        "alternative_offer_ids": [offer["id"] for offer in alternatives],
        "offers": [
            {"offer_id": offer["id"], "company_name": offer["company_name"], "comparison": offer["comparison"]}
            for offer in offers if offer["comparison"]["status"] not in ("stale", "superseded")
        ],
        "signal": signals[0] if signals and all(signal == signals[0] for signal in signals) else None,
    }
