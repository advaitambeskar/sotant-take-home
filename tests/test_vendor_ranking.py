import unittest
from datetime import date
from decimal import Decimal

from agents.vendor_ranking import Targets, commercial_score, delivery_fit, price_fit, warranty_fit

TODAY = date(2027, 1, 1)
TARGETS = Targets(Decimal(1800), Decimal(2000), "GBP", date(2027, 1, 31), 24)
WEIGHTS = {"price": 0.4, "delivery": 0.35, "warranty": 0.25}


def profile(low=None, lead=None, warranty=None, currency="GBP"):
    return {"price_band_low": low, "price_band_high": low, "currency": currency,
            "lead_time_days": lead, "warranty_months": warranty}


class CommercialFitTests(unittest.TestCase):
    def test_price_scores_between_target_and_walk_away(self):
        self.assertEqual(price_fit(profile(1500), TARGETS)["fit"], 1)
        self.assertEqual(price_fit(profile(1900), TARGETS)["fit"], 0.5)
        self.assertEqual(price_fit(profile(2500), TARGETS)["fit"], 0)
        unknown = [price_fit(profile(), TARGETS), price_fit(profile(1500, currency="EUR"), TARGETS),
                   price_fit(profile(1500), Targets(None, None, "GBP", None, None))]
        self.assertEqual([(entry["fit"], entry["known"]) for entry in unknown], [(0.5, False)] * 3)

    def test_delivery_allows_half_again_the_days_available(self):
        self.assertEqual(delivery_fit(profile(lead=30), TARGETS, TODAY)["fit"], 1)
        self.assertAlmostEqual(delivery_fit(profile(lead=40), TARGETS, TODAY)["fit"], 1 / 3, places=3)
        self.assertEqual(delivery_fit(profile(lead=45), TARGETS, TODAY)["fit"], 0)
        self.assertEqual(delivery_fit(profile(lead=1), TARGETS, date(2027, 2, 1))["fit"], 0)
        self.assertFalse(delivery_fit(profile(lead=10), Targets(None, None, "GBP", None, None), TODAY)["known"])

    def test_warranty_scales_below_the_minimum(self):
        self.assertEqual(warranty_fit(profile(warranty=36), TARGETS)["fit"], 1)
        self.assertEqual(warranty_fit(profile(warranty=12), TARGETS)["fit"], 0.5)
        self.assertEqual(warranty_fit(profile(warranty=0), TARGETS)["fit"], 0)

    def test_score_weights_each_fit_and_treats_missing_data_as_neutral(self):
        self.assertEqual(commercial_score(profile(1500, 20, 24), TARGETS, TODAY, WEIGHTS)["score"], 100)
        self.assertEqual(commercial_score(None, TARGETS, TODAY, WEIGHTS)["score"], 50)
        scored = commercial_score(profile(1900, 20, 12), TARGETS, TODAY, WEIGHTS)
        self.assertEqual(scored["score"], 67.5)
        self.assertEqual(scored["breakdown"]["price"]["weight"], 0.4)


if __name__ == "__main__":
    unittest.main()
