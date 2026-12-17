import unittest
from datetime import date
from io import BytesIO

from pypdf import PdfReader

from backend import contract_drafting as drafting


class SupplyAgreementTests(unittest.TestCase):
    def setUp(self):
        self.terms = drafting.snapshot(
            {"name": "Riverbank"},
            {"id": 2, "name": "Pump P-101", "quantity": "2 units", "need_by": date(2027, 2, 15)},
            {
                "id": 3, "rfq_id": 4, "company_name": "Flow & Co", "vendor_id": 9,
                "revision_id": 5, "revision_number": 2,
                "requirements": [{"id": "a", "mandatory": True, "text": "Flow ≥ 30 m³/h & pressure < 3 bar"}],
                "comparison_terms": {
                    "price": {"amount": "450.25", "currency": "GBP", "basis": "unit_price", "evidence": "GBP 450.25"},
                    "delivery": {"date": "2027-02-01", "evidence": "Delivery on 2027-02-01"},
                    "warranty": {"months": 6, "coverage": "Parts", "evidence": "6 months on parts"},
                },
                "agreed_terms": {"validity_days": 30},
                "term_sources": {"validity_days": {"message_id": 8, "excerpt": "Offer valid for 30 days"}},
                "confirmations": {"a": {"status": "confirmed", "attachment": "spec.pdf", "page": 2}},
                "message_id": 10, "document_version_id": None, "document_page": None, "excerpt": "",
                "price": "450.25", "lead_time": "",
            }, date(2027, 1, 1),
        )

    def test_commercial_calculation_and_flag_boundaries(self):
        body = drafting.draft(self.terms)
        self.assertIn("Total price: GBP 900.50", body)
        self.assertIn("message 8 · “Offer valid for 30 days”", body)
        self.assertEqual(len(drafting.flags(self.terms)), 2)
        self.terms.update(warranty_months=12, delivery_date="2027-01-31")
        self.assertEqual(drafting.flags(self.terms), [])
        self.terms.update(delivery_date=None, lead_time_days=31)
        self.assertIn("assuming an order", drafting.flags(self.terms)[0])

    def test_prose_is_editable_but_figures_and_units_are_checked_in_context(self):
        body = drafting.draft(self.terms)
        self.assertTrue(drafting.matches_snapshot(body.replace("inspect", "examine"), self.terms))
        for old, new in (("450.25", "450.20"), ("GBP", "EUR"), ("2027-02-01", "2027-02-02"),
                         ("6 months", "6 years"), ("6 months", "30 months"), ("30 days", "3 days")):
            with self.subTest(old=old, new=new):
                self.assertFalse(drafting.matches_snapshot(body.replace(old, new, 1), self.terms))
        self.assertFalse(drafting.matches_snapshot(body + "\nExtra charge GBP 450.25", self.terms))

    def test_paginated_pdf_preserves_technical_text_and_sources(self):
        self.terms["requirements"] *= 60
        content = drafting.render_pdf(drafting.draft(self.terms), 1, 3)
        pages = PdfReader(BytesIO(content)).pages
        self.assertGreater(len(pages), 1)
        text = "\n".join(page.extract_text() for page in pages)
        self.assertEqual(text.count(self.terms["requirements"][0]["text"]), 60)
        self.assertIn("Offer valid for 30 days", text)
