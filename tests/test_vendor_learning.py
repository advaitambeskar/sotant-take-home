import unittest
from datetime import UTC, datetime, timedelta

from agents.vendor_learning import Example, LogisticRanker, compare_ranked_quotes, fit, quote_difference
from backend.train_vendor_rankings import Observation, split_projects, train
from backend.vendor_matching import retrieve_vendors


class VendorLearningTests(unittest.TestCase):
    def test_supplier_retrieval_preserves_slots_and_matches_equipment_aliases(self):
        def vendor(contact_id, supplier_id, category):
            return {"id": contact_id, "supplier_id": supplier_id, "category": category,
                    "company_name": "Industrial equipment", "suggested_category": None, "extra_fields": []}

        vendors = [vendor(index, 1, "Industrial equipment") for index in range(1, 80)]
        vendors += [vendor(80, 2, "Non-return valves and check valve"), vendor(81, 1, "Check valve repair")]
        rows = retrieve_vendors(vendors, {"item_name": "One-way valve", "requirements": []})
        self.assertEqual([row.vendor["id"] for row in rows], [80, 81])
        self.assertTrue(all(row.equipment_overlap == 1 for row in rows))

    def test_quote_tradeoffs_use_aligned_bases_and_the_size_of_differences(self):
        slower = {"price": {"value": "-1000", "basis": "GBP:item_total"},
                  "delivery": {"value": "-21", "basis": "days_from_order"}}
        faster = {"price": {"value": "-1100", "basis": "GBP:item_total"},
                  "delivery": {"value": "-7", "basis": "days_from_order"}}
        differences = quote_difference(faster, slower)
        larger_premium = quote_difference(faster | {"price": {"value": "-1900", "basis": "GBP:item_total"}}, slower)
        self.assertLess(larger_premium["price"], differences["price"])
        self.assertNotIn("price", quote_difference(faster | {"price": {"value": "-1100", "basis": "EUR:item_total"}}, slower))
        model = LogisticRanker({"price": 1, "delivery": 3})
        _, scores = compare_ranked_quotes(model, {1: faster, 2: slower})
        self.assertGreater(scores[1], scores[2])
        self.assertEqual(compare_ranked_quotes(model, {1: faster, 2: slower, 3: {}}), ([], {}))

    def test_regularized_features_learn_from_observed_outcomes(self):
        model = fit([Example({"service": 1}, 1, 1), Example({"service": 0}, 0, 1)], ["service"], fit_intercept=True)
        self.assertGreater(model.predict({"service": 1}), model.predict({"service": 0}))

    def test_project_holdout_excludes_training_outcomes_known_after_cutoff(self):
        early = datetime(2026, 1, 1, tzinfo=UTC)
        late = early + timedelta(days=14)
        rows = [Observation(1, 1, early, early, {}, 1, 0.5), Observation(1, 2, early, late, {}, 1, 0.5),
                Observation(2, 3, late, late, {}, 1, 0.5)]
        self.assertEqual(split_projects(rows), ([rows[0]], [rows[2]]))
        self.assertIsNone(train(rows, "quotes")[0])

    def test_quote_training_uses_only_independent_decisions_to_qualify_for_a_pilot(self):
        early = datetime(2026, 1, 1, tzinfo=UTC)
        late = early + timedelta(days=30)
        rows = [Observation(1, item, early, early, {"delivery": 1}, 1, 0.5) for item in range(20)]
        rows.extend(Observation(2, item, late, late, {"delivery": 1}, 1, 0.5) for item in range(20, 25))
        artifact, report = train(rows, "quotes")
        self.assertTrue(report["pilot_ready"])
        self.assertEqual(artifact["intercept"], 0)
        self.assertEqual(train(rows, "quotes")[0]["version"], artifact["version"])
        rows[24] = Observation(2, 24, late, late, {"delivery": 1}, 1, 0.5, independent=False)
        self.assertFalse(train(rows, "quotes")[1]["pilot_ready"])
