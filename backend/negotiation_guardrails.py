"""Checks that decide whether a negotiation email may go out without Dom.

Every check runs on what the model actually wrote, not on what it was asked to write. One failure is enough to hold
the draft for the procurement officer.
"""
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from agents.negotiator import Limits, Plan, Terms, limit_failures

COMMITMENT = re.compile(
    r"\b(award(?:ed|ing)?|purchase order|you have won|you(?:'ve| have) been selected|we will (?:order|buy|place)"
    r"|confirm(?:ing)? the order|exclusiv\w*|payment terms?|net \d+|penalt\w*|liquidated damages|retention"
    r"|deposit|advance payment|volume commitment)\b",
    re.IGNORECASE,
)
DISCLOSURE = re.compile(
    r"\b(budget|walk[- ]?away|target price|price target|our target|ceiling price|maximum (?:we|price)|most we can pay"
    r"|other (?:vendors?|suppliers?|quotes?|bids?)|competitor\w*|another (?:vendor|supplier))\b",
    re.IGNORECASE,
)
NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
ACCEPTANCE_CAVEAT = "subject to contract and internal approval"


@dataclass(frozen=True)
class Context:
    limits: Limits
    plan: Plan
    today: date
    round_number: int
    requirements: list[dict]
    requirement_status: dict
    vendor_terms: Terms
    competitor_names: list[str]
    recipient_simulated: bool
    real_vendor_autonomy: bool
    paused: bool


def _numbers(text: str) -> set[Decimal]:
    values = set()
    for match in NUMBER.findall(text):
        try:
            values.add(Decimal(match.replace(",", "")))
        except InvalidOperation:
            continue
    return values


def _allowed_numbers(context: Context, proposal: Terms | None) -> set[Decimal]:
    allowed = set()
    for terms in (proposal, context.vendor_terms):
        if terms:
            for value in (terms.unit_price, terms.lead_time_days, terms.warranty_months, terms.validity_days):
                if value is not None:
                    allowed.add(Decimal(value))
    for entry in context.requirements:
        allowed |= _numbers(entry["text"])
    if context.limits.need_by:
        need_by = context.limits.need_by
        allowed |= {Decimal(need_by.year), Decimal(need_by.month), Decimal(need_by.day)}
    return allowed


def same_terms(left: Terms | None, right: Terms | None) -> bool:
    if left is None or right is None:
        return left is right
    return (left.unit_price == right.unit_price and left.lead_time_days == right.lead_time_days
            and left.warranty_months == right.warranty_months and left.validity_days == right.validity_days
            and (left.currency or right.currency) == (right.currency or left.currency))


def check(context: Context, action: str, proposal: Terms | None, email: str) -> list[dict]:
    results = []

    def record(name: str, failures: list[str], passed_detail: str) -> None:
        results.append({"check": name, "passed": not failures,
                        "detail": "; ".join(failures) if failures else passed_detail})

    limits = context.limits
    limit_issues = []
    if action in ("counter", "accept"):
        if proposal is None or proposal.unit_price is None:
            limit_issues.append("No proposed price")
        else:
            if limits.walk_away_unit_price is None and limits.target_unit_price is None:
                limit_issues.append("No price limit is set")
            limit_issues += limit_failures(proposal, limits, context.today)
    record("Limits", limit_issues, "Within walk-away, need-by and minimum warranty")

    spec_issues = []
    if action == "accept":
        open_ids = [entry["text"] for entry in context.requirements if entry.get("mandatory", True)
                    and context.requirement_status.get(entry["id"], {}).get("status") != "confirmed"]
        spec_issues = [f"Not confirmed: {text[:120]}" for text in open_ids]
    record("Spec", spec_issues, "Every mandatory requirement is confirmed" if action == "accept" else "Not accepting")

    rounds = []
    if action in ("ask", "counter") and context.round_number + 1 > limits.max_rounds:
        rounds.append(f"Round {context.round_number + 1} would exceed the limit of {limits.max_rounds}")
    record("Rounds", rounds, f"Round {context.round_number + (1 if action in ('ask', 'counter') else 0)} "
                             f"of {limits.max_rounds}")

    disclosure = []
    if match := DISCLOSURE.search(email):
        disclosure.append(f"Mentions “{match.group(0)}”")
    proposed_price = proposal.unit_price if proposal else None
    numbers = _numbers(email)
    for label, value in (("target price", limits.target_unit_price), ("walk-away price", limits.walk_away_unit_price)):
        if value is not None and value != proposed_price and value in numbers:
            disclosure.append(f"States the {label}")
    lowered = email.casefold()
    disclosure += [f"Names {name}" for name in context.competitor_names if name and name.casefold() in lowered]
    record("Disclosure", disclosure, "No targets, limits or other vendors disclosed")

    commitment = []
    if match := COMMITMENT.search(email):
        commitment.append(f"Mentions “{match.group(0)}”")
    if action == "accept" and ACCEPTANCE_CAVEAT not in lowered:
        commitment.append(f"Acceptance must say “{ACCEPTANCE_CAVEAT}”")
    record("Commitment", commitment, "No award promised and no terms beyond scope")

    consistency = []
    stray = sorted(value for value in numbers - _allowed_numbers(context, proposal) if value > 10)
    if stray:
        consistency.append("Numbers not in the proposed terms: " + ", ".join(f"{value:,}" for value in stray[:5]))
    plan = context.plan
    if action != plan.action:
        consistency.append(f"The plan was to {plan.action.replace('_', ' ')}")
    elif plan.proposed_terms and not same_terms(proposal, plan.proposed_terms):
        consistency.append("Proposed terms differ from the plan")
    record("Consistency", consistency, "Email matches the proposed terms")

    recipient = []
    if not context.recipient_simulated and not context.real_vendor_autonomy:
        recipient.append("Real vendor: autonomy is off for this project")
    record("Recipient", recipient, "Simulated vendor" if context.recipient_simulated else "Real vendor, autonomy on")

    action_issues = []
    if action == "escalate":
        action_issues.append("The agent escalated: " + "; ".join(plan.reasons))
    if context.paused:
        action_issues.append("Dom paused this negotiation")
    record("Action", action_issues, f"Action is {action.replace('_', ' ')}")
    return results


def passed(results: list[dict]) -> bool:
    return all(result["passed"] for result in results)
