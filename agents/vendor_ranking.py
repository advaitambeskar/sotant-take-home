"""Commercial fit of a vendor's typical terms against an item's targets.

Each criterion scores from 0 to 1, and an unknown value scores 0.5 so missing data neither wins nor disqualifies.
Spec fit is decided before this, and only eligible vendors are scored.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

CommercialCriterion = Literal["price", "delivery", "warranty"]
COMMERCIAL_CRITERIA: tuple[CommercialCriterion, ...] = ("price", "delivery", "warranty")
UNKNOWN = 0.5
LATE_FACTOR = 1.5  # a lead time this many times the days available scores 0


@dataclass(frozen=True)
class Targets:
    target_unit_price: Decimal | None
    walk_away_unit_price: Decimal | None
    currency: str
    need_by: date | None
    min_warranty_months: int | None

    @classmethod
    def from_item(cls, item: dict) -> "Targets":
        def money(value):
            return None if value is None else Decimal(str(value))
        need_by = item.get("need_by")
        return cls(money(item.get("target_unit_price")), money(item.get("walk_away_unit_price")),
                   item.get("target_currency") or "GBP",
                   date.fromisoformat(need_by) if isinstance(need_by, str) else need_by,
                   item.get("min_warranty_months"))


def _money(currency: str, value: Decimal) -> str:
    return f"{currency} {value:,.0f}"


def _fit(value: float, known: bool, summary: str) -> dict:
    return {"fit": round(max(0.0, min(1.0, value)), 4), "known": known, "summary": summary}


def price_fit(profile: dict | None, targets: Targets) -> dict:
    low = None if not profile or profile.get("price_band_low") is None else Decimal(str(profile["price_band_low"]))
    if low is None:
        return _fit(UNKNOWN, False, "No typical price on record")
    currency = profile.get("currency") or "GBP"
    quoted = f"Typical price from {_money(currency, low)}"
    target, walk_away = targets.target_unit_price, targets.walk_away_unit_price
    if target is None and walk_away is None:
        return _fit(UNKNOWN, False, quoted + "; no price target set")
    if currency != targets.currency:
        return _fit(UNKNOWN, False, f"{quoted}; targets are in {targets.currency}")
    if target is None:
        target = walk_away
    if low <= target:
        return _fit(1, True, f"{quoted}, within the {_money(currency, target)} target")
    if walk_away is None or walk_away <= target or low > walk_away:
        limit = walk_away if walk_away is not None else target
        return _fit(0, True, f"{quoted}, above the {_money(currency, limit)} limit")
    return _fit(float(1 - (low - target) / (walk_away - target)), True,
                f"{quoted}, between the {_money(currency, target)} target and {_money(currency, walk_away)} walk-away")


def delivery_fit(profile: dict | None, targets: Targets, today: date) -> dict:
    lead = None if not profile else profile.get("lead_time_days")
    if lead is None:
        return _fit(UNKNOWN, False, "No typical lead time on record")
    if targets.need_by is None:
        return _fit(UNKNOWN, False, f"Typical lead time {lead} days; no need-by date set")
    available = (targets.need_by - today).days
    summary = f"Typical lead time {lead} days, {max(available, 0)} days until {targets.need_by.isoformat()}"
    if lead <= available:
        return _fit(1, True, summary)
    if available <= 0 or lead >= LATE_FACTOR * available:
        return _fit(0, True, summary)
    return _fit(1 - (lead - available) / ((LATE_FACTOR - 1) * available), True, summary)


def warranty_fit(profile: dict | None, targets: Targets) -> dict:
    months = None if not profile else profile.get("warranty_months")
    if months is None:
        return _fit(UNKNOWN, False, "No standard warranty on record")
    minimum = targets.min_warranty_months
    if minimum is None:
        return _fit(UNKNOWN, False, f"Standard warranty {months} months; no minimum set")
    summary = f"Standard warranty {months} months against a {minimum}-month minimum"
    if months >= minimum:
        return _fit(1, True, summary)
    return _fit(months / minimum, True, summary)


def commercial_score(profile: dict | None, targets: Targets, today: date,
                     weights: dict[CommercialCriterion, float]) -> dict:
    """Score 0-100 with a per-criterion breakdown: fit, weight, whether it rests on known values, and why."""
    fits = {"price": price_fit(profile, targets), "delivery": delivery_fit(profile, targets, today),
            "warranty": warranty_fit(profile, targets)}
    total = sum(weights[key] for key in COMMERCIAL_CRITERIA)
    score = 100 * sum(weights[key] * fits[key]["fit"] for key in COMMERCIAL_CRITERIA) / total
    return {"score": round(score, 2),
            "breakdown": {key: {**fits[key], "weight": round(weights[key] / total, 4)} for key in COMMERCIAL_CRITERIA}}
