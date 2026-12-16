import unittest

from agents.vendor_preferences import Feature, effective_weights, learning_signal, load_policy, rank_features


def feature(value, basis):
    return Feature(value, basis, "Reviewed term", "Recorded evidence")


class VendorPreferenceTests(unittest.TestCase):
    def test_ranking_requires_comparable_values_and_shares_ties(self):
        weights, _ = effective_weights(load_policy(), [])
        candidates = {
            1: {"delivery": feature(-7, "calendar_days"), "price": feature(-100, "GBP:total"),
                "warranty": feature(24, "parts and labour")},
            2: {"delivery": feature(-7, "calendar_days"), "price": feature(-100, "EUR:total"),
                "warranty": feature(12, "parts only")},
            3: {"delivery": feature(-14, "calendar_days"), "price": feature(-200, "GBP:unit")},
        }
        self.assertEqual(rank_features(candidates, weights), (["delivery"], {1: 75, 2: 75, 3: 0}))
        self.assertEqual(rank_features({1: candidates[1]}, weights), ([], {}))

    def test_learning_ignores_dominance_gaps_and_unknowns_and_respects_explicit_feedback(self):
        policy = load_policy()
        winner = {"delivery": feature(-7, "days"), "price": feature(-100, "GBP"), "warranty": feature(24, "parts")}
        alternative = {"delivery": feature(-14, "days"), "price": feature(-80, "GBP"), "warranty": feature(12, "parts")}
        self.assertIsNone(learning_signal(winner, alternative, 0, None, policy))
        self.assertIsNone(learning_signal(winner, alternative, 16, "delivery", policy))
        self.assertIsNone(learning_signal(winner, alternative, 0, "price", policy))
        self.assertIsNone(learning_signal(winner, {**alternative, "price": feature(-200, "GBP")}, 0, "delivery", policy))
        alternative.pop("warranty")
        self.assertIsNone(learning_signal(winner, alternative, 0, None, policy))
        self.assertEqual(learning_signal(winner, alternative, 0, "delivery", policy),
                         {"preferred": "delivery", "sacrificed": ["price"]})
        winner.pop("warranty")
        self.assertEqual(learning_signal(winner, alternative, 0, None, policy),
                         {"preferred": "delivery", "sacrificed": ["price"]})

    def test_adjustments_wait_for_independent_decisions_and_remain_bounded(self):
        policy = load_policy()
        signal = {"policy_version": policy.version, "signal": {"preferred": "delivery", "sacrificed": ["price", "warranty"]}}
        baseline, _ = effective_weights(policy, [])
        self.assertEqual(effective_weights(policy, [signal, signal, None]), (baseline, 2))
        weights, count = effective_weights(policy, [signal] * 12)
        self.assertEqual(count, 12)
        self.assertAlmostEqual(weights["delivery"] - baseline["delivery"], 0.05)
        self.assertAlmostEqual(weights["price"] - baseline["price"], -0.025)
        self.assertAlmostEqual(sum(weights.values()), 1)
