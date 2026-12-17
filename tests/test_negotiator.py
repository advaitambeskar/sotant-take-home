import unittest
from datetime import date
from decimal import Decimal

from agents.negotiator import Limits, Plan, Terms, counter_price, plan, requirement_status, terms_from_facts
from backend import negotiation_guardrails as guardrails
from backend.vendor_simulator import Position, position

TODAY = date(2027, 1, 1)
LIMITS = Limits("GBP", Decimal(900), Decimal(1000), date(2027, 3, 2), 18, 4)  # 60 days available
REQUIREMENTS = [{"id": "a" * 32, "text": "Flow of 30 m3/h", "mandatory": True},
                {"id": "b" * 32, "text": "Painted blue", "mandatory": False}]
CONFIRMED = {"a" * 32: {"status": "confirmed", "excerpt": "Flow of 30 m3/h: Confirmed."}}


def offer(price="980", lead=45, warranty=24, validity=30):
    return Terms(Decimal(price), "GBP", lead, warranty, validity)


def decide(vendor, *, round_number=0, last=None, status=CONFIRMED, final=False, declined=False, limits=LIMITS):
    return plan(limits, vendor, today=TODAY, round_number=round_number, last_proposal=last,
                requirements=REQUIREMENTS, requirement_status=status, vendor_final=final, declined=declined)


class StrategyTests(unittest.TestCase):
    def test_completeness_comes_first(self):
        asked = decide(Terms(Decimal(950), "GBP", None, 24, 30), status={})
        self.assertEqual(asked.action, "ask")
        self.assertEqual(len(asked.questions), 2)  # lead time and the one mandatory requirement
        self.assertEqual(decide(Terms(), status={}, round_number=4).action, "escalate")

    def test_deviation_goes_to_the_officer_without_a_counter(self):
        deviation = {"a" * 32: {"status": "deviation", "excerpt": "We cannot meet this requirement."}}
        result = decide(offer("1200"), status=deviation)
        self.assertEqual((result.action, result.outcome, result.proposed_terms), ("escalate", "awaiting_officer", None))
        self.assertIn("The vendor can't meet a mandatory requirement.", result.reasons)

    def test_counter_opens_at_target_and_concedes_a_third(self):
        first = decide(offer("980"))
        self.assertEqual((first.action, first.proposed_terms.unit_price), ("counter", Decimal(900)))
        second = decide(offer("960"), round_number=1, last=first.proposed_terms)
        self.assertEqual(second.proposed_terms.unit_price, Decimal("920.00"))
        self.assertEqual(counter_price(Decimal(2000), Decimal(990), LIMITS), Decimal(1000))  # never past walk-away

    def test_limit_breaches_are_countered_together(self):
        result = decide(offer("1100", lead=75, warranty=12))
        terms = result.proposed_terms
        self.assertEqual(result.action, "counter")
        self.assertEqual((terms.lead_time_days, terms.warranty_months), (60, 18))
        self.assertEqual(terms.unit_price, Decimal(900))

    def test_accept_and_walk_away(self):
        self.assertEqual(decide(offer("880")).action, "accept")
        self.assertEqual(decide(offer("950"), final=True).outcome, "agreed")
        self.assertEqual(decide(offer("950"), round_number=4).action, "accept")
        # A final offer over budget is the officer's call, never an automatic walk-away.
        over = decide(offer("1050"), final=True)
        self.assertEqual((over.action, over.outcome), ("escalate", "awaiting_officer"))
        self.assertIn("Price is above the walk-away price", over.reasons)
        self.assertEqual(decide(offer("1050"), round_number=4).action, "escalate")
        self.assertEqual(decide(Terms(), declined=True).outcome, "vendor_declined")
        no_limits = Limits("GBP", None, None, None, None, 4)
        self.assertEqual(decide(offer(), limits=no_limits).action, "escalate")

    def test_terms_and_confirmations_come_from_verified_facts(self):
        facts = [
            {"topic": "price", "status": "confirmed", "information": "Unit price", "excerpt": "Unit price: GBP 980.00 per unit"},
            {"topic": "delivery", "status": "confirmed", "information": "Lead", "excerpt": "Lead time: 45 days from order"},
            {"topic": "warranty", "status": "confirmed", "information": "Warranty", "excerpt": "Warranty: 2 years"},
            {"topic": "validity", "status": "confirmed", "information": "Validity", "excerpt": "Quote valid for: 30 days"},
            {"topic": "requirement", "requirement_id": "a" * 32, "status": "exception", "information": "No",
             "excerpt": "We cannot meet this requirement."},
        ]
        terms, cited = terms_from_facts(facts, Terms())
        self.assertEqual(terms, offer("980.00"))
        self.assertEqual(set(cited), {"unit_price", "lead_time_days", "warranty_months", "validity_days"})
        self.assertEqual(requirement_status(facts, CONFIRMED)["a" * 32]["status"], "deviation")


class SimulatorTests(unittest.TestCase):
    PROFILE = {"scenario": "cooperative", "list_unit_price": Decimal(980), "floor_unit_price": Decimal(930),
               "lead_time_days": 50, "best_lead_time_days": 40, "warranty_months": 12, "max_warranty_months": 24,
               "concession_step": Decimal("0.4"), "rounds_to_final": 3, "currency": "GBP"}

    def test_vendor_accepts_counters_above_its_floor_and_concedes_otherwise(self):
        opening = position(self.PROFILE, 0, None, None)
        self.assertEqual(opening.terms.unit_price, Decimal(980))
        agreed = position(self.PROFILE, 1, opening, Terms(Decimal(940), "GBP", 45, 18, 30))
        self.assertTrue(agreed.accepted_counter)
        self.assertEqual((agreed.terms.unit_price, agreed.terms.lead_time_days, agreed.terms.warranty_months),
                         (Decimal(940), 45, 18))
        moved = position(self.PROFILE, 1, opening, Terms(Decimal(900), "GBP", 50, 12, 30))
        self.assertEqual((moved.terms.unit_price, moved.final), (Decimal("960.00"), False))
        final = position(self.PROFILE, 3, moved, Terms(Decimal(900), "GBP", 50, 12, 30))
        self.assertEqual((final.terms.unit_price, final.final), (Decimal(930), True))
        self.assertTrue(position({**self.PROFILE, "scenario": "decline"}, 0, None, None).declined)

    def test_cooperative_vendor_and_agent_agree_within_four_rounds(self):
        vendor = position(self.PROFILE, 0, None, None)
        last = None
        for round_number in range(5):
            move = decide(vendor.terms, round_number=round_number, last=last, final=vendor.final)
            if move.action != "counter":
                break
            last = move.proposed_terms
            vendor = position(self.PROFILE, round_number + 1, vendor, last)
        self.assertEqual(move.action, "accept")
        self.assertLessEqual(round_number, 4)
        self.assertLessEqual(move.proposed_terms.unit_price, LIMITS.walk_away_unit_price)


class GuardrailTests(unittest.TestCase):
    def context(self, move: Plan, **overrides):
        values = dict(limits=LIMITS, plan=move, today=TODAY, round_number=0, requirements=REQUIREMENTS,
                      requirement_status=CONFIRMED, vendor_terms=offer("980"), competitor_names=["Rival Pumps"],
                      recipient_simulated=True, real_vendor_autonomy=False, paused=False)
        return guardrails.Context(**{**values, **overrides})

    def failed(self, results):
        return [result["check"] for result in results if not result["passed"]]

    def test_a_clean_counter_passes(self):
        move = decide(offer("980"))
        email = "Thank you. We would like to propose GBP 900.00 per unit, 45 days from order and 24 months warranty."
        self.assertEqual(self.failed(guardrails.check(self.context(move), "counter", move.proposed_terms, email)), [])

    def test_leaks_commitments_and_stray_numbers_are_blocked(self):
        move = decide(offer("980"))
        terms = move.proposed_terms
        leak = "We can offer GBP 900 per unit, though our walk-away is GBP 1,000. Rival Pumps quoted less."
        self.assertEqual(self.failed(guardrails.check(self.context(move), "counter", terms, leak)),
                         ["Disclosure", "Consistency"])
        award = "Offer GBP 900. We will award you the purchase order on net 60 payment terms."
        self.assertEqual(self.failed(guardrails.check(self.context(move), "counter", terms, award)),
                         ["Commitment", "Consistency"])

    def test_spec_rounds_recipient_and_pause(self):
        accept = decide(offer("880"))
        email = "We accept GBP 880.00, 45 days and 24 months, subject to contract and internal approval."
        self.assertEqual(self.failed(guardrails.check(self.context(accept, requirement_status={}), "accept",
                                                      accept.proposed_terms, email)), ["Spec"])
        counter = decide(offer("980"))
        results = guardrails.check(self.context(counter, round_number=4, recipient_simulated=False, paused=True),
                                   "counter", counter.proposed_terms, "We propose GBP 900.00.")
        self.assertEqual(self.failed(results), ["Rounds", "Recipient", "Action"])


if __name__ == "__main__":
    unittest.main()
