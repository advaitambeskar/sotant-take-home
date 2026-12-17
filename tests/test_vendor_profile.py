import unittest
from decimal import Decimal

from agents.vendor_profile import (
    VendorProfile, merge_profiles, parse_lead_time_days, parse_price, parse_warranty_months, profile_from_fields,
)


class VendorProfileParsingTests(unittest.TestCase):
    def test_price_bands_read_ranges_symbols_and_suffixes(self):
        self.assertEqual(parse_price("GBP 12,000 - 18,000"), (Decimal(12000), Decimal(18000), "GBP"))
        self.assertEqual(parse_price("£12k–£18k"), (Decimal(12000), Decimal(18000), "GBP"))
        self.assertEqual(parse_price("EUR 9,500 to 14,000 per unit"), (Decimal(9500), Decimal(14000), "EUR"))
        self.assertEqual(parse_price("9500"), (Decimal(9500), Decimal(9500), None))
        self.assertEqual(parse_price("Price on application"), (None, None, None))

    def test_durations_read_the_upper_bound_and_need_a_unit(self):
        self.assertEqual(parse_lead_time_days("6-8 weeks"), 56)
        self.assertEqual(parse_lead_time_days("45 days"), 45)
        self.assertEqual(parse_lead_time_days("3 months"), 90)
        self.assertIsNone(parse_lead_time_days("6"))
        self.assertEqual(parse_lead_time_days("6", "weeks"), 42)
        self.assertEqual(parse_warranty_months("2 years"), 24)
        self.assertEqual(parse_warranty_months("18 mo"), 18)
        self.assertIsNone(parse_warranty_months("24"))

    def test_profile_reads_familiar_headings_and_leaves_the_rest_unknown(self):
        profile = profile_from_fields([
            ("Price range", "£12k-£18k"), ("Warranty (months)", "24"), ("Lead time", "6-8 weeks"),
            ("Certifications", "ISO 9001; ATEX"), ("Products", "Progressive cavity pumps"), ("Region", "Bristol, UK"),
            ("Notes", "Call before visiting"),
        ])
        self.assertEqual(profile, VendorProfile(
            capabilities="Progressive cavity pumps", certifications=["ISO 9001", "ATEX"],
            price_band_low=Decimal("12000.00"), price_band_high=Decimal("18000.00"), currency="GBP",
            warranty_months=24, lead_time_days=56, region="Bristol, UK",
        ))
        self.assertTrue(profile_from_fields([("Lead time", "ask"), ("Warranty", "standard")]).is_empty())

    def test_merging_keeps_the_first_known_value_per_field(self):
        merged = merge_profiles([
            VendorProfile(warranty_months=12),
            VendorProfile(warranty_months=24, price_band_low=Decimal(1), price_band_high=Decimal(2), currency="EUR"),
        ])
        self.assertEqual((merged.warranty_months, merged.price_band_low, merged.currency), (12, Decimal(1), "EUR"))


if __name__ == "__main__":
    unittest.main()
