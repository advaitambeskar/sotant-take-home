"""The negotiation strategy, decided in code so it is repeatable and testable.

The model words the email from the plan made here; backend/negotiation_guardrails.py checks what it wrote before
anything is sent. Requirements are never negotiated: a stated deviation from a mandatory requirement ends the
negotiation.
"""
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from agents.vendor_profile import parse_lead_time_days, parse_price, parse_warranty_months

Action = Literal["ask", "counter", "accept", "escalate", "walk_away", "close"]
Outcome = Literal["awaiting_vendor", "awaiting_officer", "agreed", "walked_away", "disqualified", "vendor_declined"]
CONCESSION = Decimal(1) / Decimal(3)  # concede at most a third of the remaining gap per round
CENT = Decimal("0.01")
FINAL_PATTERN = re.compile(
    r"\b(best and final|final offer|final price|our final|last offer|cannot go (?:any )?lower|can't go (?:any )?lower)\b",
    re.IGNORECASE,
)
DECLINE_PATTERN = re.compile(
    r"\b(unable to (?:quote|offer|supply|bid)|(?:must|have to|will) decline|not in a position to (?:quote|offer)"
    r"|regret(?:fully)? (?:we|that)|cannot quote|can't quote|no bid)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Limits:
    currency: str
    target_unit_price: Decimal | None
    walk_away_unit_price: Decimal | None
    need_by: date | None
    min_warranty_months: int | None
    max_rounds: int

    @classmethod
    def from_json(cls, value: dict) -> "Limits":
        def money(key):
            return None if value.get(key) in (None, "") else Decimal(str(value[key]))
        need_by = value.get("need_by")
        return cls(value.get("currency") or "GBP", money("target_unit_price"), money("walk_away_unit_price"),
                   date.fromisoformat(need_by) if need_by else None, value.get("min_warranty_months"),
                   int(value.get("max_rounds") or 4))

    def to_json(self) -> dict:
        return {"currency": self.currency,
                "target_unit_price": None if self.target_unit_price is None else str(self.target_unit_price),
                "walk_away_unit_price": None if self.walk_away_unit_price is None else str(self.walk_away_unit_price),
                "need_by": self.need_by.isoformat() if self.need_by else None,
                "min_warranty_months": self.min_warranty_months, "max_rounds": self.max_rounds}

    def days_available(self, today: date) -> int | None:
        return None if self.need_by is None else (self.need_by - today).days


@dataclass(frozen=True)
class Terms:
    unit_price: Decimal | None = None
    currency: str | None = None
    lead_time_days: int | None = None
    warranty_months: int | None = None
    validity_days: int | None = None

    @classmethod
    def from_json(cls, value: dict | None) -> "Terms":
        value = value or {}
        price = value.get("unit_price")
        return cls(None if price in (None, "") else Decimal(str(price)), value.get("currency"),
                   value.get("lead_time_days"), value.get("warranty_months"), value.get("validity_days"))

    def to_json(self) -> dict:
        data = asdict(self)
        data["unit_price"] = None if self.unit_price is None else str(self.unit_price)
        return data

    def missing(self) -> list[str]:
        labels = {"unit_price": "unit price", "lead_time_days": "lead time", "warranty_months": "warranty",
                  "validity_days": "quote validity"}
        return [label for key, label in labels.items() if getattr(self, key) is None]


@dataclass
class Plan:
    action: Action
    outcome: Outcome
    proposed_terms: Terms | None = None
    questions: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {"action": self.action, "outcome": self.outcome, "questions": self.questions, "reasons": self.reasons,
                "proposed_terms": self.proposed_terms.to_json() if self.proposed_terms else None}


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def terms_from_facts(facts: list[dict], previous: Terms) -> tuple[Terms, dict]:
    """Update the vendor's standing terms from verified reply facts. Returns the terms and the excerpt behind each."""
    values = previous.to_json()
    cited = {}
    for fact in facts:
        if fact.get("status") in ("question", "withdrawn"):
            continue
        text = f"{fact.get('excerpt', '')} {fact.get('information', '')}"
        topic = fact.get("topic")
        if topic == "price":
            low, _, currency = parse_price(fact.get("excerpt", "")) if fact.get("excerpt") else (None, None, None)
            if low is None:
                low, _, currency = parse_price(fact.get("information", ""))
            if low is not None:
                values["unit_price"], cited["unit_price"] = str(money(low)), fact
                values["currency"] = currency or values.get("currency")
        elif topic == "delivery":
            days = parse_lead_time_days(text, None)
            if days is not None:
                values["lead_time_days"], cited["lead_time_days"] = days, fact
        elif topic == "warranty":
            months = parse_warranty_months(text, None)
            if months is not None:
                values["warranty_months"], cited["warranty_months"] = months, fact
        elif topic == "validity":
            days = parse_lead_time_days(text, "days")
            if days is not None:
                values["validity_days"], cited["validity_days"] = days, fact
    return Terms.from_json(values), cited


def requirement_status(facts: list[dict], previous: dict) -> dict:
    """{requirement id: {status: confirmed|deviation, excerpt}}. A later statement replaces an earlier one."""
    status = dict(previous)
    for fact in facts:
        if fact.get("topic") != "requirement" or not fact.get("requirement_id"):
            continue
        if fact["status"] == "confirmed":
            status[fact["requirement_id"]] = {"status": "confirmed", "excerpt": fact["excerpt"]}
        elif fact["status"] in ("exception", "withdrawn"):
            status[fact["requirement_id"]] = {"status": "deviation", "excerpt": fact["excerpt"]}
    return status


def vendor_called_final(text: str) -> bool:
    return bool(FINAL_PATTERN.search(text))


def vendor_declined(text: str, terms: Terms) -> bool:
    return terms.unit_price is None and bool(DECLINE_PATTERN.search(text))


def limit_failures(terms: Terms, limits: Limits, today: date) -> list[str]:
    """Why terms cross a limit Dom set. Unknown limits can't be crossed, but a missing price limit blocks accepting."""
    failures = []
    if terms.unit_price is not None:
        if terms.currency and terms.currency != limits.currency:
            failures.append(f"Price is in {terms.currency}; limits are in {limits.currency}")
        elif limits.walk_away_unit_price is not None and terms.unit_price > limits.walk_away_unit_price:
            failures.append("Price is above the walk-away price")
    available = limits.days_available(today)
    if terms.lead_time_days is not None and available is not None and terms.lead_time_days > available:
        failures.append(f"Delivery in {terms.lead_time_days} days misses the need-by date")
    if (terms.warranty_months is not None and limits.min_warranty_months is not None
            and terms.warranty_months < limits.min_warranty_months):
        failures.append(f"Warranty of {terms.warranty_months} months is below the minimum")
    return failures


def price_goal(limits: Limits) -> Decimal | None:
    return limits.target_unit_price if limits.target_unit_price is not None else limits.walk_away_unit_price


def _gaps(terms: Terms, limits: Limits, today: date) -> dict[str, float]:
    """How far each term is from its target, as a fraction. Positive means worse than target."""
    gaps = {}
    goal = price_goal(limits)
    if terms.unit_price is not None and goal:
        gaps["unit_price"] = float((terms.unit_price - goal) / goal)
    available = limits.days_available(today)
    if terms.lead_time_days is not None and available and available > 0:
        gaps["lead_time_days"] = (terms.lead_time_days - available) / available
    if terms.warranty_months is not None and limits.min_warranty_months:
        gaps["warranty_months"] = (limits.min_warranty_months - terms.warranty_months) / limits.min_warranty_months
    return gaps


def counter_price(vendor_price: Decimal, previous: Decimal | None, limits: Limits) -> Decimal:
    """Open at target, then move at most a third of the way toward the vendor's price, never past walk-away."""
    goal = price_goal(limits)
    price = goal if previous is None else previous + (vendor_price - previous) * CONCESSION
    if limits.walk_away_unit_price is not None:
        price = min(price, limits.walk_away_unit_price)
    return money(min(price, vendor_price))


def plan(
    limits: Limits, vendor: Terms, *, today: date, round_number: int, last_proposal: Terms | None,
    requirements: list[dict], requirement_status: dict, vendor_final: bool, declined: bool,
) -> Plan:
    mandatory = [entry for entry in requirements if entry.get("mandatory", True)]
    deviations = [entry for entry in mandatory if requirement_status.get(entry["id"], {}).get("status") == "deviation"]
    if declined:
        return Plan("close", "vendor_declined", reasons=["The vendor declined to quote."])
    if deviations:
        # Even a mandatory requirement is the officer's call: stop and ask rather than rule the vendor out.
        return Plan("escalate", "awaiting_officer", reasons=["The vendor can't meet a mandatory requirement.", *[
            f"The vendor stated a deviation from a mandatory requirement: {entry['text']}" for entry in deviations
        ]])
    rounds_left = round_number < limits.max_rounds
    unconfirmed = [entry for entry in mandatory if requirement_status.get(entry["id"], {}).get("status") != "confirmed"]
    missing = vendor.missing()
    if missing or unconfirmed:
        questions = [f"Please confirm your {label}." for label in missing]
        questions += [f"Please confirm that your offer meets this requirement: {entry['text']}" for entry in unconfirmed]
        reasons = [f"Missing {', '.join(missing)}" if missing else "",
                   f"{len(unconfirmed)} mandatory requirement(s) not yet confirmed" if unconfirmed else ""]
        reasons = [reason for reason in reasons if reason]
        if not rounds_left:
            return Plan("escalate", "awaiting_officer", questions=questions,
                        reasons=[*reasons, "The round limit is used up."])
        return Plan("ask", "awaiting_vendor", questions=questions, reasons=reasons)
    if vendor.currency and vendor.currency != limits.currency:
        return Plan("escalate", "awaiting_officer", reasons=[f"The vendor quoted in {vendor.currency}."])
    if limits.walk_away_unit_price is None and limits.target_unit_price is None:
        return Plan("escalate", "awaiting_officer", reasons=["Set a target or walk-away price before the agent negotiates."])
    failures = limit_failures(vendor, limits, today)
    goal = price_goal(limits)
    at_target = not failures and vendor.unit_price <= goal
    if not failures and (at_target or vendor_final or not rounds_left):
        why = ("The terms meet every target." if at_target else
               "The vendor's final offer is within every limit." if vendor_final else
               "The round limit is used up and the terms are within every limit.")
        return Plan("accept", "agreed", proposed_terms=vendor, reasons=[why])
    if failures and vendor_final:
        # Budget, timeline and warranty are trade-offs, not disqualifiers: the officer decides.
        return Plan("escalate", "awaiting_officer", reasons=["The vendor's final offer misses a target.", *failures])
    if not rounds_left:
        return Plan("escalate", "awaiting_officer", reasons=["The round limit is used up.", *failures])
    # Counter every term outside a limit, then the worst remaining term, up to two terms where possible.
    gaps = _gaps(vendor, limits, today)
    must = {"unit_price": "Price" in " ".join(failures), "lead_time_days": "Delivery" in " ".join(failures),
            "warranty_months": "Warranty" in " ".join(failures)}
    chosen = [key for key, needed in must.items() if needed]
    for key, gap in sorted(gaps.items(), key=lambda pair: -pair[1]):
        if len(chosen) >= 2:
            break
        if gap > 0 and key not in chosen:
            chosen.append(key)
    proposal = vendor.to_json()
    previous = last_proposal or Terms()
    if "unit_price" in chosen:
        proposal["unit_price"] = str(counter_price(vendor.unit_price, previous.unit_price, limits))
    if "lead_time_days" in chosen:
        proposal["lead_time_days"] = limits.days_available(today)
    if "warranty_months" in chosen:
        proposal["warranty_months"] = limits.min_warranty_months
    proposal["currency"] = limits.currency
    labels = {"unit_price": "price", "lead_time_days": "lead time", "warranty_months": "warranty"}
    return Plan("counter", "awaiting_vendor", proposed_terms=Terms.from_json(proposal),
                reasons=[f"Countering on {' and '.join(labels[key] for key in chosen)}.", *failures])


def delivery_date(today: date, lead_time_days: int) -> date:
    return today + timedelta(days=lead_time_days)
