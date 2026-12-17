import os
import unittest
from base64 import urlsafe_b64decode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from io import BytesIO
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

import psycopg
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from agents.vendor_preferences import DistanceFact, RelationshipFact, load_policy
from agents.vendor_learning import FEATURE_VERSION, QUOTE_FEATURES
from backend import project_demo_replies, project_learning, project_outreach, project_worker, vendor_store
from backend.main import app
from backend.project_evidence import EvidenceFact
from backend.project_sourcing import requirement_changes


def pdf_bytes() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 50 730 Td (Pump P-101 minimum flow 30 cubic metres per hour) Tj ET")
    page.replace_contents(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class ProjectDiffTests(unittest.TestCase):
    def test_sources_and_whitespace_do_not_reopen_an_issued_requirement(self):
        old = {"id": "req", "text": "Minimum flow 30", "mandatory": True, "page": 1}
        self.assertEqual(requirement_changes([old], [{**old, "page": 2, "text": "Minimum  flow 30"}]), [])
        self.assertEqual(len(requirement_changes([old], [{**old, "mandatory": False}])), 1)
        self.assertEqual(requirement_changes([old], [])[0]["after"], None)


@unittest.skipUnless(os.getenv("PROJECT_TEST_DATABASE_URL"), "Set PROJECT_TEST_DATABASE_URL for PostgreSQL checks")
class ProjectWorkflowTests(unittest.TestCase):
    def setUp(self):
        database_url = os.environ["PROJECT_TEST_DATABASE_URL"]
        schema = sql.Identifier(f"project_test_{uuid4().hex}")
        with psycopg.connect(database_url, autocommit=True) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

        def drop_schema():
            with psycopg.connect(database_url, autocommit=True) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

        self.addCleanup(drop_schema)
        self.database_url = make_conninfo(database_url, options=f"-c search_path={schema.as_string()}")
        self.enterContext(patch.dict(os.environ, {"DATABASE_URL": self.database_url, "OPENAI_API_KEY": ""}))
        self.client = self.enterContext(TestClient(app))
        with vendor_store.connect(self.database_url) as db:
            self.vendor_id = db.execute("""
                INSERT INTO vendors (name, company_name, contact_email, email_key, category, extra_fields,
                                     source_file_id, source_url, source_sheet, source_row)
                VALUES ('Avery', 'Example Pumps', 'pumps@example.invalid', 'pumps@example.invalid',
                        'Pump equipment', '[]', 'test', 'https://example.invalid', 'Vendors', 2)
                RETURNING id
            """).fetchone()["id"]
        project = self.post("/api/projects", {"name": "Riverbank plant"})
        self.base = f"/api/projects/{project['id']}"
        self.item_id = self.post(f"{self.base}/items", {"name": "Pump P-101"})["id"]
        pdf = self.client.post(f"{self.base}/documents", data={"title": "Pump specification"},
                               files={"file": ("pump.pdf", pdf_bytes(), "application/pdf")})
        self.assertEqual(pdf.status_code, 201, pdf.text)
        self.document_id = pdf.json()["id"]
        self.revisions = f"{self.base}/items/{self.item_id}/revisions"

    def post(self, path, data=None, status=None, persona=None):
        headers = {"X-Sotant-Persona": persona} if persona else None
        response = self.client.post(path, json=data, headers=headers)
        self.assertEqual(response.status_code, status or (201 if "/approve" not in path else 200), response.text)
        return response.json()

    def get(self, path, persona=None):
        response = self.client.get(path, headers={"X-Sotant-Persona": persona} if persona else None)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def decide(self, selection_id, persona, decision="approved", note="", status=201):
        return self.post(f"{self.base}/selections/{selection_id}/approvals",
                         {"decision": decision, "note": note}, status, persona=persona)

    def approval(self, persona=None):
        return self.get(f"{self.base}/approvals", persona=persona)

    def make_draft(self, flow, *, document_version_ids=None):
        draft = self.post(self.revisions)
        requirements = draft["requirements"] or [{
            "text": "", "mandatory": True, "document_version_id": self.document_id, "page": 1,
        }]
        requirements[0]["text"] = f"Minimum flow {flow} cubic metres per hour"
        response = self.client.put(f"{self.revisions}/{draft['id']}", json={
            "edit_version": draft["edit_version"], "requirements": requirements,
            "document_version_ids": document_version_ids,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def approve(self, draft):
        return self.post(f"{self.revisions}/{draft['id']}/approve", {"edit_version": draft["edit_version"]})

    def create_rfq(self, revision):
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump RFQ", "vendor_id": self.vendor_id})
        path = f"{self.base}/rfqs/{rfq['id']}"
        issue = self.post(f"{path}/issues", {"revision_ids": [revision["id"]]})
        return path, issue

    def add_vendor(self, company, category="Pump equipment"):
        email = f"contact-{uuid4().hex}@example.invalid"
        with vendor_store.connect(self.database_url) as db:
            return db.execute("""
                INSERT INTO vendors (name, company_name, contact_email, email_key, category, extra_fields,
                                     source_file_id, source_url, source_sheet, source_row)
                VALUES ('Contact', %s, %s, %s, %s, '[]', 'test', 'https://example.invalid', 'Vendors', 3)
                RETURNING id
            """, (company, email, email, category)).fetchone()["id"]

    def record_comparison_offer(self, base, item_id, revision, vendor_id, amount, days, assessment="meets"):
        rfq = self.post(f"{base}/rfqs", {"subject": "Pump quote", "vendor_id": vendor_id})
        path = f"{base}/rfqs/{rfq['id']}"
        issue = self.post(f"{path}/issues", {"revision_ids": [revision["id"]]})
        terms = f"GBP {amount} total. Delivery {days} days from order."
        reply = self.post(f"{path}/messages", {
            "direction": "inbound", "body": terms + " Flow confirmed.", "sent_at": datetime.now(UTC).isoformat(),
        })
        assessments = [{"requirement_id": entry["id"], "status": assessment, "excerpt": "Flow confirmed."}
                       for entry in revision["requirements"]] if assessment else []
        return self.post(f"{base}/offers", {
            "issue_id": issue["id"], "item_id": item_id, "message_id": reply["id"], "assessments": assessments,
            "comparison_terms": {
                "price": {"amount": amount, "currency": "GBP", "basis": "item_total", "evidence": terms},
                "delivery": {"kind": "days_from_order", "days": days, "evidence": terms},
            },
        })

    def test_finalization_requires_evidence_and_the_latest_offer_per_company(self):
        revision = self.approve(self.make_draft(30))
        def record(assessment="meets"):
            return self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14, assessment)
        pending = record(assessment=None)
        self.post(f"{self.base}/offers/{pending['id']}/select", {"rationale": "Pending."}, 409)
        deviation = record(assessment="deviation")
        self.post(f"{self.base}/offers/{deviation['id']}/select", {"rationale": "Deviates."}, 409)
        confirmed = record()
        offers = self.get(self.base)["offers"]
        self.assertEqual([offer["comparison"]["status"] for offer in offers], ["eligible", "superseded", "superseded"])
        self.assertEqual(offers[0]["comparison"]["mandatory"], {revision["requirements"][0]["id"]: "met"})
        self.assertIsNone(offers[0]["comparison"]["score"])
        self.post(f"{self.base}/offers/{pending['id']}/select", {"rationale": "Superseded."}, 409)
        selected = self.post(f"{self.base}/offers/{confirmed['id']}/select", {"rationale": "Meets requirements."})
        self.assertIsNone(selected["preference_decision"]["signal"])

    def test_personas_gate_sourcing_and_approve_selections_below_the_threshold(self):
        self.assertEqual(self.client.get(self.base, headers={"X-Sotant-Persona": "intern"}).status_code, 400)
        self.assertEqual(self.get("/api/personas", persona="legal")["current"], "legal")
        for persona in ("legal", "finance", "director"):
            self.post(f"{self.base}/items", {"name": "Valve"}, 403, persona=persona)
            self.get(self.base, persona=persona)
        revision = self.approve(self.make_draft(30))
        offer = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14)
        self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Meets requirements."}, 403, persona="finance")
        selected = self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Meets requirements."})
        self.assertEqual(selected["selected_by"], "Dom (Procurement officer)")

        pending = self.approval("legal")
        entry = pending["items"][0]
        self.assertEqual((entry["status"], entry["required_stages"], entry["open_stages"], entry["can_decide"]),
                         ("pending", ["legal", "finance"], ["legal", "finance"], True))
        self.assertEqual(float(entry["spend"]["amount"]), 450)
        self.assertEqual(self.client.get(f"{self.base}/handoff").status_code, 409)
        self.decide(entry["selection_id"], "procurement", status=403)
        self.decide(entry["selection_id"], "director", status=409)

        budget_path = f"{self.base}/budget"
        self.assertEqual(self.client.put(budget_path, json={"amount": 400}, headers={"X-Sotant-Persona": "legal"})
                         .status_code, 403)
        self.assertEqual(self.client.put(budget_path, json={"amount": 400}, headers={"X-Sotant-Persona": "finance"})
                         .status_code, 200)
        self.assertTrue(self.approval()["budget"]["over_budget"])

        legal = self.decide(entry["selection_id"], "legal", note="Warranty terms acceptable.")
        self.assertEqual(self.decide(entry["selection_id"], "legal", note="Warranty terms acceptable.")["id"], legal["id"])
        self.decide(entry["selection_id"], "legal", "returned", "Changed my mind.", status=409)
        self.decide(entry["selection_id"], "finance")
        self.assertEqual(self.approval()["items"][0]["status"], "approved")
        self.assertIn("approval", [event["kind"] for event in self.get(self.base)["activity"]])
        download = self.client.get(f"{self.base}/handoff")
        self.assertEqual(download.status_code, 200, download.text if download.status_code != 200 else "")
        with ZipFile(BytesIO(download.content)) as archive:
            summary = archive.read("Procurement summary.md").decode()
        self.assertIn("Legal approved by Terry (Legal counsel)", summary)
        self.assertIn("Warranty terms acceptable.", summary)

    def test_director_signs_off_large_spend_and_returns_restart_the_chain(self):
        revision = self.approve(self.make_draft(30))
        offer = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 75000, 14)
        path = f"{self.base}/offers/{offer['id']}/select"
        first = self.post(path, {"rationale": "Only compliant offer."})
        self.assertEqual(self.approval()["items"][0]["required_stages"], ["legal", "finance", "director"])
        self.decide(first["id"], "director", status=409)
        self.decide(first["id"], "legal")
        self.decide(first["id"], "finance", "returned", status=422)
        self.decide(first["id"], "finance", "returned", "Over the plant budget.")
        returned = self.approval("director")["items"][0]
        self.assertEqual((returned["status"], returned["can_decide"]), ("returned", False))
        self.decide(first["id"], "director", status=409)

        second = self.post(path, {"rationale": "Only compliant offer."})
        self.assertNotEqual(second["id"], first["id"])
        restarted = self.approval()["items"][0]
        self.assertEqual((restarted["selection_id"], restarted["decisions"]), (second["id"], []))
        self.decide(second["id"], "legal")
        self.decide(second["id"], "finance")
        self.assertTrue(self.approval("director")["items"][0]["can_decide"])
        self.decide(second["id"], "director")
        self.assertEqual(self.approval()["items"][0]["status"], "approved")

    def test_decision_package_preserves_reply_history_and_rechecks_selection(self):
        revision = self.approve(self.make_draft(30))
        alternate_vendor = self.add_vendor("Alternate Pumps")
        initial = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14)
        alternate = self.record_comparison_offer(self.base, self.item_id, revision, alternate_vendor, 500, 16)
        decision_path = f"{self.base}/items/{self.item_id}/decision-package"
        first = self.get(decision_path)["decision"]
        self.assertEqual(first["recommendation"]["offer_id"], initial["id"])
        initial_offer = next(offer for offer in self.get(self.base)["offers"] if offer["id"] == initial["id"])
        thread = f"{self.base}/rfqs/{initial_offer['rfq_id']}"
        with patch.dict(os.environ, {"OPENAI_API_KEY": "mock"}):
            reply = self.post(f"{thread}/messages", {
                "direction": "inbound", "sent_at": datetime.now(UTC).isoformat(),
                "body": "We agree to the specification. Revised price GBP 550. Delivery now takes 28 days.\n"
                        "> Delivery takes 14 days.",
            })
        pending = self.get(decision_path)["decision"]
        self.assertIsNone(pending["recommendation"])
        self.post(f"{self.base}/offers/{initial['id']}/select", {"decision_token": first["token"]}, 409)

        def fact(topic, status, excerpt, item_id=None):
            return EvidenceFact(item_id=item_id or self.item_id, topic=topic, status=status, information=excerpt,
                                source=0, excerpt=excerpt, requirement_id=None)

        evidence = project_worker.EvidenceReplyAnalysis(summary="The vendor revised its offer.", facts=[], questions=[],
            evidence=[
                fact("specification", "confirmed", "We agree to the specification."),
                fact("price", "changed", "Revised price GBP 550."),
                fact("delivery", "changed", "Delivery now takes 28 days."),
                fact("delivery", "confirmed", "Delivery takes 14 days."),
                fact("price", "confirmed", "Revised price GBP 550.", item_id=self.item_id + 99),
            ])
        with patch("backend.project_worker.model_result", return_value=evidence):
            self.assertTrue(project_worker.run_once(self.database_url))
        reviewed = self.get(decision_path)["decision"]
        vendor = next(entry for entry in reviewed["candidates"] if entry["company_name"] == "Example Pumps")
        self.assertEqual(vendor["comparison"]["status"], "reply_review")
        self.assertEqual([entry["topic"] for entry in vendor["current"]], ["specification", "price", "delivery"])
        self.assertEqual(vendor["history"][0]["message_id"], reply["id"])
        self.assertEqual(vendor["history"][1]["message_id"], initial["message_id"])
        self.post(f"{self.base}/offers/{initial['id']}/select", {"rationale": "Original terms."}, 409)

        self.post(f"{self.base}/offers", {
            "issue_id": initial["issue_id"], "item_id": self.item_id, "message_id": reply["id"],
            "assessments": initial["assessments"], "comparison_terms": {
                "price": {"amount": 550, "currency": "GBP", "basis": "item_total", "evidence": "Revised price GBP 550."},
                "delivery": {"kind": "days_from_order", "days": 28, "evidence": "Delivery now takes 28 days."},
            },
        })
        current = self.get(decision_path)["decision"]
        self.assertEqual(current["recommendation"]["offer_id"], alternate["id"])
        select_path = f"{self.base}/offers/{alternate['id']}/select"
        selection = self.post(select_path, {"decision_token": current["token"]})
        self.assertEqual(self.post(select_path, {"decision_token": current["token"]})["id"], selection["id"])
        saved = selection["preference_decision"]["decision_package"]
        self.assertEqual(saved["recommendation"]["offer_id"], alternate["id"])
        self.assertEqual(saved["revision_id"], revision["id"])

        newer = self.approve(self.make_draft(35))
        updated = self.get(decision_path)["decision"]
        self.assertEqual(updated["revision_id"], newer["id"])
        self.assertIsNone(updated["recommendation"])
        vendor = next(entry for entry in updated["candidates"] if entry["company_name"] == "Example Pumps")
        self.assertEqual(vendor["current"], [])
        self.assertEqual(vendor["history"][0]["facts"][2]["excerpt"], "Delivery now takes 28 days.")

    def test_finalized_choices_learn_across_projects_and_replacements_supersede(self):
        other_vendor = self.add_vendor("Budget Pumps")
        other_project = self.post("/api/projects", {"name": "Second plant"})
        other_base = f"/api/projects/{other_project['id']}"
        prior = RelationshipFact(previous_relationship=True, evidence="Demo supplier register")
        policy = load_policy().model_copy(update={"vendor_facts": {"example pumps": prior, "budget pumps": prior}})
        with patch("backend.project_preferences.preferences.load_policy", return_value=policy):
            baseline = self.get(self.base)["vendor_preferences"]["weights"]
            for index, base in enumerate((self.base, other_base, self.base), start=1):
                item_id = self.post(f"{base}/items", {"name": f"Pump {index}"})["id"]
                path = f"{base}/items/{item_id}/revisions"
                draft = self.post(path)
                revision = self.post(f"{path}/{draft['id']}/approve", {"edit_version": draft["edit_version"]})
                faster = self.record_comparison_offer(base, item_id, revision, self.vendor_id, 1200, 7)
                cheaper = self.record_comparison_offer(base, item_id, revision, other_vendor, 1000, 14)
                payload = {"rationale": "Delivery is more useful for this item."}
                decision = self.post(f"{base}/offers/{faster['id']}/select", payload)
                self.assertEqual(decision["preference_decision"]["signal"], {"preferred": "delivery", "sacrificed": ["price"]})
                self.assertEqual(self.post(f"{base}/offers/{faster['id']}/select", payload)["id"], decision["id"])
                summary = self.get(other_base)["vendor_preferences"]
                self.assertEqual(summary["decision_count"], index)
                if index < 3:
                    self.assertEqual(summary["weights"], baseline)

            with TestClient(app) as restarted:
                persisted = restarted.get(other_base).json()["vendor_preferences"]
            self.assertAlmostEqual(persisted["weights"]["delivery"], baseline["delivery"] + 0.03)
            offers = self.get(f"{base}?item_id={item_id}")["offers"]
            scores = {offer["id"]: offer["comparison"]["score"] for offer in offers}
            self.assertGreater(scores[faster["id"]], scores[cheaper["id"]])
            self.post(f"{base}/offers/{cheaper['id']}/select", {"rationale": "Project budget revised."})
            replaced = self.get(other_base)["vendor_preferences"]
            self.assertEqual(replaced["decision_count"], 2)
            self.assertEqual(replaced["weights"], baseline)

    def test_shortlist_applies_source_facts_within_capability_and_excludes_conflicts(self):
        revision = self.approve(self.make_draft(30))
        nearby = self.add_vendor("Nearby Pumps")
        conflict = self.add_vendor("Limited Pumps", "Pump equipment with maximum flow 20")
        unrelated_tier = self.add_vendor("General Pumps")
        project_id = int(self.base.rsplit("/", 1)[1])
        distances = {name: DistanceFact(km=km, evidence="Demo site distance") for name, km in
                     {"example pumps": 80, "nearby pumps": 20, "general pumps": 1}.items()}
        policy = load_policy().model_copy(update={"project_distances_km": {project_id: distances}})
        matches = project_worker.VendorSelection(vendors=[
            project_worker.SelectedVendor(
                vendor_id=vendor, reason="Supplies pumps", fit=fit,
                evidence=[project_worker.VendorEvidence(label="Source category", excerpt="Pump equipment")],
                requirements=requirements,
            ) for vendor, fit, requirements in (
                (self.vendor_id, "strong", []),
                (nearby, "strong", []),
                (conflict, "strong", [project_worker.VendorRequirementEvidence(
                    label="Source category", excerpt="maximum flow 20", requirement_id=revision["requirements"][0]["id"],
                    status="deviation",
                )]),
                (unrelated_tier, "plausible", []),
            )
        ])
        self.post(f"{self.base}/items/{self.item_id}/match-vendors", status=202)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch(
            "backend.project_worker.model_result", return_value=matches,
        ), patch("backend.project_preferences.preferences.load_policy", return_value=policy):
            self.assertTrue(project_worker.run_once(self.database_url))
        result = next(run["result"] for run in self.get(self.base)["runs"] if run["kind"] == "match_vendors")
        ranked = result["vendors"]
        self.assertEqual([entry["vendor_id"] for entry in ranked], [nearby, self.vendor_id, unrelated_tier])
        self.assertEqual(ranked[0]["preference_criteria"], ["proximity"])
        self.assertEqual(ranked[0]["open_requirements"], ["Minimum flow 30 cubic metres per hour"])
        self.assertTrue(all(entry["rfq_id"] for entry in ranked))
        snapshot = result["selection_snapshot"]
        self.assertEqual(next(row for row in snapshot["assessed"] if row["vendor_id"] == conflict)["exclusion"],
                         "mandatory_conflict")
        self.assertEqual(snapshot["selected"], [entry["supplier_id"] for entry in ranked])

    def test_autopilot_reuses_rfq_when_the_best_contact_for_a_supplier_changes(self):
        path = f"{self.base}/items/{self.item_id}/match-vendors"

        def assess(schema, instructions, inputs):
            self.assertEqual(schema, project_worker.VendorSelection)
            self.assertEqual(len(inputs["vendors"]), 1)
            supplier = inputs["vendors"][0]
            return project_worker.VendorSelection(vendors=[project_worker.SelectedVendor(
                vendor_id=supplier["vendor_id"], fit="strong", reason=f"Pump equipment from contact {supplier['vendor_id']}",
                requirements=[],
                evidence=[project_worker.VendorEvidence(label="Source category", excerpt="Pump equipment")],
            )])

        spec = self.make_draft(30)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch(
            "backend.project_worker.model_result", side_effect=assess,
        ):
            self.approve(spec)
            initial = self.post(path, status=202)
            self.assertEqual(initial, self.post(path, status=202))
            self.assertTrue(project_worker.run_once(self.database_url))
            self.assertTrue(project_worker.run_once(self.database_url))
            better_contact = self.add_vendor(" EXAMPLE   PUMPS ", "Pump equipment, flow in cubic metres per hour")
            self.post(path, status=202)
            self.assertTrue(project_worker.run_once(self.database_url))
            self.assertFalse(project_worker.run_once(self.database_url))
        workspace = self.get(self.base)
        self.assertEqual(len(workspace["rfqs"]), 1)
        latest = next(run["result"] for run in workspace["runs"] if run["kind"] == "match_vendors")
        self.assertEqual(latest["vendors"][0]["vendor_id"], better_contact)
        self.assertEqual(latest["vendors"][0]["rfq_id"], workspace["rfqs"][0]["id"])
        manual_vendor = self.add_vendor("Manual Pumps")
        manual = self.post(f"{self.base}/rfqs", {"subject": "Manual RFQ", "item_id": self.item_id, "vendor_id": manual_vendor})
        scoped_url = f"{self.base}?item_id={self.item_id}&run_cursor={initial['id']}"
        scoped = self.get(scoped_url)
        self.assertFalse(any(run["kind"] == "match_vendors" for run in scoped["runs"]))
        rfqs = {rfq["id"]: rfq for rfq in scoped["rfqs"]}
        evidence = rfqs[workspace["rfqs"][0]["id"]]["selection_evidence"]
        self.assertEqual(evidence["reason"], f"Pump equipment from contact {self.vendor_id}")
        self.assertEqual(evidence["revision_number"], 1)
        self.assertEqual(evidence["evidence"], [{"label": "Source category", "text": "Pump equipment"}])
        self.assertNotIn("selection_evidence", rfqs[manual["id"]])
        with vendor_store.connect(self.database_url) as db:
            self.assertEqual(db.execute("SELECT count(*) AS count FROM suppliers").fetchone()["count"], 2)
            self.assertEqual(db.execute("SELECT count(*) AS count FROM project_drafts").fetchone()["count"], 1)
            self.assertEqual(db.execute("SELECT count(*) AS count FROM project_deliveries").fetchone()["count"], 0)

    def test_training_observes_only_issued_rfq_windows_for_the_original_spec(self):
        revision = self.approve(self.make_draft(30))
        self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 1000, 7)
        silent = self.add_vendor("Silent Pumps")
        silent_rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump quote", "vendor_id": silent})
        self.post(f"{self.base}/rfqs/{silent_rfq['id']}/issues", {"revision_ids": [revision["id"]]})
        draft_vendor = self.add_vendor("Draft Pumps")
        self.post(f"{self.base}/rfqs", {"subject": "Draft RFQ", "vendor_id": draft_vendor})
        now = datetime.now(UTC)
        with vendor_store.connect(self.database_url) as db:
            self.assertEqual(project_learning.observed_outreach(db, now), [])
            completed = project_learning.observed_outreach(db, now + timedelta(days=15))
            self.assertCountEqual([entry["usable"] for entry in completed], [True, False])
        self.approve(self.make_draft(40))
        with vendor_store.connect(self.database_url) as db:
            self.assertEqual(project_learning.observed_outreach(db, now + timedelta(days=15)), [])

    def test_quote_ranker_defaults_to_shadow_and_requires_a_gated_pilot(self):
        revision = self.approve(self.make_draft(30))
        competitor = self.add_vendor("Budget Pumps")
        faster = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 1200, 7)
        slower = self.record_comparison_offer(self.base, self.item_id, revision, competitor, 1000, 14)
        artifact = {"version": "test", "feature_version": FEATURE_VERSION, "intercept": 0,
                    "coefficients": dict.fromkeys(QUOTE_FEATURES, 0) | {"delivery": 3},
                    "evaluation": {"pilot_ready": True}}
        with vendor_store.connect(self.database_url) as db:
            db.execute("INSERT INTO vendor_ranking_models (kind, artifact) VALUES ('quotes', %s)", (Jsonb(artifact),))
        with patch.dict(os.environ, {"VENDOR_QUOTES_PILOT_PROJECTS": ""}):
            offers = self.get(self.base)["offers"]
            self.assertEqual([row["comparison"]["score"] for row in offers], [50, 50])
            selected = self.post(f"{self.base}/offers/{faster['id']}/select", {
                "rationale": "Earlier delivery is worth the premium.", "deciding_criterion": "delivery",
            })
            learning = selected["preference_decision"]["learning"]
            self.assertFalse(learning["shadow"]["active"])
            self.assertEqual(learning["pairs"][0]["alternative_id"], slower["id"])
        with patch.dict(os.environ, {"VENDOR_QUOTES_PILOT_PROJECTS": self.base.rsplit("/", 1)[-1]}):
            offers = {row["id"]: row["comparison"] for row in self.get(self.base)["offers"]}
            self.assertGreater(offers[faster["id"]]["score"], offers[slower["id"]]["score"])
            self.assertTrue(offers[faster["id"]]["ranking_active"])

    def test_revision_and_pdf_metadata_for_the_specification_workspace(self):
        path = f"{self.base}/document-versions/{self.document_id}"
        inline = self.client.get(path)
        download = self.client.get(path + "?download=true")
        self.assertEqual(inline.status_code, 200)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(inline.headers["content-disposition"], "inline; filename*=UTF-8''pump.pdf")
        self.assertEqual(download.headers["content-disposition"], "attachment; filename*=UTF-8''pump.pdf")
        self.assertEqual(download.headers["content-type"], "application/pdf")
        self.assertEqual(inline.content, download.content)

        draft = self.post(self.revisions)
        self.assertEqual(draft["created_at"], draft["updated_at"])
        revision_path = f"{self.revisions}/{draft['id']}"
        saved = self.client.put(revision_path, json={
            "edit_version": draft["edit_version"],
            "requirements": [{"text": "Minimum flow 30", "document_version_id": self.document_id, "page": 1}],
            "document_version_ids": [self.document_id],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertGreater(datetime.fromisoformat(saved.json()["updated_at"]), datetime.fromisoformat(draft["updated_at"]))
        approved = self.approve(saved.json())
        self.assertEqual(approved["updated_at"], approved["approved_at"])

        workspace = self.get(f"{self.base}?item_id={self.item_id}")
        self.assertEqual(workspace["documents"][0]["size_bytes"], len(download.content))
        self.assertEqual(workspace["revisions"][0]["updated_at"], approved["updated_at"])
        other = self.post("/api/projects", {"name": "Other project"})
        self.assertEqual(self.client.get(f"/api/projects/{other['id']}/document-versions/{self.document_id}?download=true").status_code, 404)

    def test_revision_preview_drafts_and_sent_history(self):
        original = self.approve(self.make_draft(30))
        spare_id = self.post(f"{self.base}/items", {"name": "Spare pump P-102"})["id"]
        spare_path = f"{self.base}/items/{spare_id}/revisions"
        spare_draft = self.post(spare_path)
        spare = self.post(f"{spare_path}/{spare_draft['id']}/approve", {"edit_version": 1})
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump RFQ", "vendor_id": self.vendor_id})
        rfq_path = f"{self.base}/rfqs/{rfq['id']}"
        issue = self.post(f"{rfq_path}/issues", {"revision_ids": [original["id"], spare["id"]]})
        closed_path, _ = self.create_rfq(original)
        self.assertEqual(self.client.patch(closed_path, json={"closed": True}).status_code, 200)
        reply = self.post(f"{rfq_path}/messages", {
            "direction": "inbound", "body": "Our offer meets 30 cubic metres per hour.",
            "sent_at": datetime.now(UTC).isoformat(),
        })
        offer = self.post(f"{self.base}/offers", {
            "issue_id": issue["id"], "item_id": self.item_id, "message_id": reply["id"], "price": "450",
            "currency": "GBP", "assessments": [{"requirement_id": original["requirements"][0]["id"],
                "status": "meets", "excerpt": "Our offer meets 30 cubic metres per hour."}],
        })
        self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Selected for the original scope."})
        changed = self.make_draft(40)
        preview = self.get(f"{self.revisions}/{changed['id']}/impact")["items"]
        self.assertEqual([row["rfq_id"] for row in preview], [rfq["id"]])
        self.assertEqual(preview[0]["items"][0]["previous_id"], original["id"])
        self.assertEqual(changed["requirements"][0]["id"], original["requirements"][0]["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.approve, [changed, changed]))
        self.assertEqual(len(self.get(self.base)["runs"]), 1)
        self.assertTrue(project_worker.run_once(self.database_url))
        self.assertFalse(project_worker.run_once(self.database_url))
        draft = self.get(rfq_path)["drafts"][0]
        self.assertIn("40 cubic metres", draft["body"])
        self.assertEqual(draft["result"]["message_ids"], [reply["id"]])
        self.assertEqual(self.client.put(f"{self.revisions}/{original['id']}", json={
            "requirements": [], "edit_version": original["edit_version"],
        }).status_code, 409)

        latest = self.approve(self.make_draft(45))
        self.assertTrue(project_worker.run_once(self.database_url))
        current, stale = self.get(rfq_path)["drafts"]
        self.assertEqual(stale["status"], "superseded")
        self.assertIn("45 cubic metres", current["body"])
        sent = self.post(f"{self.base}/drafts/{current['id']}/sent", {"edit_version": current["edit_version"]})
        again = self.post(f"{self.base}/drafts/{current['id']}/sent", {"edit_version": current["edit_version"]})
        self.assertEqual(sent["id"], again["id"])
        details = self.get(rfq_path)
        self.assertEqual(details["issues"][0]["items"][0]["revision_id"], latest["id"])
        self.assertEqual(details["issues"][1]["items"][0]["revision_id"], original["id"])
        self.assertEqual(self.get(self.base)["offers"][0]["revision_id"], original["id"])
        self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Select the old scope again."}, 409)
        self.assertEqual(self.client.get(f"{self.base}/handoff").status_code, 409)
        selection = self.approval()["items"][0]
        self.assertEqual(selection["required_stages"], ["legal", "finance", "director"])
        for persona in ("legal", "finance", "director"):
            self.decide(selection["selection_id"], persona)
        download = self.client.get(f"{self.base}/handoff")
        self.assertEqual(download.status_code, 200, download.text if download.status_code != 200 else "")
        with ZipFile(BytesIO(download.content)) as archive:
            self.assertIn(f"evidence/document-version-{self.document_id}.pdf", archive.namelist())
            self.assertIn(b"Selected for the original scope", archive.read("Procurement summary.md"))
        with TestClient(app) as restarted:
            history = restarted.get(rfq_path).json()
            self.assertEqual([entry["id"] for entry in history["issues"]], [sent["id"], issue["id"]])

    def test_initial_draft_vendor_match_and_quote_review(self):
        approved = self.approve(self.make_draft(30, document_version_ids=[self.document_id]))
        self.post(f"{self.base}/items/{self.item_id}/match-vendors", status=202)
        self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual(self.get(self.base)["runs"][0]["result"]["vendors"][0]["vendor_id"], self.vendor_id)
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump RFQ", "vendor_id": self.vendor_id, "deadline": "2027-01-20"})
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.post(f"{path}/draft", {"revision_ids": [approved["id"]]}, 202)
        self.assertTrue(project_worker.run_once(self.database_url))
        draft = self.get(path)["drafts"][0]
        self.assertIn("2027-01-20", draft["body"])
        self.assertTrue(draft["body"].startswith("Dear Avery,\n"))
        self.assertIn("Quotation Requirements", draft["body"])
        self.assertNotIn("Minimum flow", draft["body"])
        self.assertIn("Attachment: Technical Specification Sheet – Pump P-101", draft["body"])
        issue = self.post(f"{self.base}/drafts/{draft['id']}/sent", {"edit_version": draft["edit_version"]})
        reply = self.post(f"{path}/messages", {
            "direction": "inbound", "sent_at": datetime.now(UTC).isoformat(),
            "body": "GBP 450, 2 weeks. We meet 30 cubic metres per hour.",
        })
        run = self.post(f"{path}/extract-quote", {"issue_id": issue["id"], "message_id": reply["id"]}, 202)
        result = project_worker.ExtractedQuote(offers=[project_worker.ExtractedOffer(
            item_id=self.item_id, price="450", currency="GBP", lead_time="2 weeks", notes="",
            excerpt="GBP 450, 2 weeks.", assessments=[project_worker.ExtractedAssessment(
                requirement_id=approved["requirements"][0]["id"], status="meets",
                excerpt="We meet 30 cubic metres per hour.",
            )],
        )])
        with patch("backend.project_worker.model_result", return_value=result):
            self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual(self.get(self.base)["offers"], [])
        offer = self.post(f"{self.base}/runs/{run['id']}/accept-offer", {
            "index": 0, "comparison_terms": {
                "delivery": {"kind": "days_from_order", "days": 14, "evidence": "2 weeks."},
            },
        })
        self.assertEqual(offer["message_id"], reply["id"])
        self.assertEqual(offer["assessments"][0]["status"], "meets")
        self.assertEqual(self.get(self.base)["offers"][0]["comparison"]["facts"]["delivery"]["summary"],
                         "14 calendar days from order")

    def test_gmail_refresh_deduplicates_and_extraction_requires_a_source_excerpt(self):
        original = self.approve(self.make_draft(30))
        path, _ = self.create_rfq(original)
        message = {"provider_id": "gmail-message", "direction": "inbound", "sender": "pumps@example.invalid",
                   "subject": "Pump RFQ", "body": "We can quote for the pump.", "sent_at": datetime.now(UTC), "attachments": []}
        with patch("backend.project_mail.gmail_account", return_value="buyer@example.invalid"), patch(
            "backend.project_mail.read_thread", return_value=[message],
        ):
            linked = self.client.put(f"{path}/gmail", json={"thread_id": "gmail-thread"})
            self.assertEqual(linked.status_code, 200, linked.text)
            self.assertEqual(self.post(f"{path}/gmail/refresh", status=200)["imported"], 0)
        self.assertEqual(len(self.get(path)["messages"]), 1)

        run = self.post(f"{self.base}/extract-specs", {"document_version_id": self.document_id, "last_page": 1}, 202)
        self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual(self.get(self.base)["runs"][0]["status"], "failed")
        self.post(f"{self.base}/runs/{run['id']}/retry", status=202)
        result = project_worker.ExtractedSpecs(items=[project_worker.ExtractedItem(
            name="Pump P-101", reference="P-101", quantity="1", attributes=[], requirements=[
                project_worker.ExtractedRequirement(text="Minimum flow 30", mandatory=True, page=1,
                                                     document_version_id=self.document_id,
                                                     excerpt="minimum flow 30 cubic metres per hour"),
                project_worker.ExtractedRequirement(text="Fabricated", mandatory=True, page=1, excerpt="made up",
                                                     document_version_id=self.document_id),
            ],
        )])
        with patch("backend.project_worker.model_result", return_value=result):
            self.assertTrue(project_worker.run_once(self.database_url))
        extracted = self.get(self.base)["runs"][0]
        self.assertEqual(extracted["status"], "succeeded", extracted)
        self.assertEqual(len(extracted["result"]["items"][0]["requirements"]), 1)
        saved = self.post(f"{self.base}/runs/{run['id']}/accept-item", {"index": 0})
        resent = self.post(f"{self.base}/runs/{run['id']}/accept-item", {"index": 0})
        self.assertEqual(saved["id"], resent["id"])
        self.assertIsNone(next(row for row in self.get(self.base)["revisions"] if row["item_id"] == saved["id"])["approved_at"])

    def test_outreach_actions_track_current_drafts_and_delivery(self):
        account = "buyer@example.invalid"
        self.enterContext(patch.dict(os.environ, {"GOOGLE_DEMO_EMAIL": account}))
        spec = self.approve(self.make_draft(30))
        rfq = self.post(f"{self.base}/rfqs", {
            "subject": "Pump RFQ", "vendor_id": self.vendor_id, "item_id": self.item_id, "deadline": "2027-01-20",
        })
        workspace = f"{self.base}?item_id={self.item_id}"
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.post(f"{path}/draft", {"revision_ids": [spec["id"]]}, 202)
        self.assertTrue(project_worker.run_once(self.database_url))
        draft, = self.get(path)["drafts"]
        action = self.get(workspace)["rfqs"][0]["next_action"]
        self.assertEqual((action["kind"], action["draft_id"]), ("review_rfq", draft["id"]))

        draft_path = f"{self.base}/drafts/{draft['id']}"
        edit = {"edit_version": draft["edit_version"]}
        self.post(draft_path + "/send", edit, 202)
        sending, = self.get(workspace)["rfqs"]
        self.assertTrue(sending["sending"])
        self.assertIsNone(sending["next_action"])
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE project_deliveries SET status = 'failed' WHERE draft_id = %s", (draft["id"],))
        failed, = self.get(workspace)["rfqs"]
        self.assertFalse(failed["sending"])
        self.assertEqual(failed["next_action"]["kind"], "retry_send")
        self.post(draft_path + "/send", edit, 202)
        with patch("backend.project_mail.send_message", return_value={"provider_id": "sent", "thread_id": "thread"}):
            self.assertTrue(project_outreach.process_delivery(self.database_url, account))
        issued, = self.get(workspace)["rfqs"]
        self.assertTrue(issued["awaiting_reply"])
        self.assertIsNone(issued["next_action"])

        self.post(f"{path}/messages", {
            "direction": "inbound", "body": "The pump meets the specified flow.",
            "sent_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
        })
        analysis = project_worker.ReplyAnalysis(summary="The vendor confirmed the flow.", facts=[],
                                                questions=["When can you deliver?"])
        with patch("backend.project_worker.model_result", return_value=analysis):
            self.assertTrue(project_worker.run_once(self.database_url))
        follow_up = self.get(workspace)["rfqs"][0]["next_action"]
        self.assertEqual(follow_up["kind"], "review_follow_up")
        latest_reply = self.post(f"{path}/messages", {
            "direction": "inbound", "body": "Delivery takes two weeks.",
            "sent_at": (datetime.now(UTC) + timedelta(seconds=2)).isoformat(),
        })
        answered, = self.get(workspace)["rfqs"]
        self.assertEqual(answered["last_activity_at"], latest_reply["sent_at"])
        self.assertFalse(answered["awaiting_reply"])
        self.assertIsNone(answered["next_action"])
        self.assertEqual(self.get(path)["active_draft_ids"], [])

    def test_shared_rfq_quote_actions_are_scoped_and_can_be_dismissed(self):
        pump = self.approve(self.make_draft(30))
        spare_id = self.post(f"{self.base}/items", {"name": "Spare pump"})["id"]
        self.revisions = f"{self.base}/items/{spare_id}/revisions"
        spare = self.approve(self.make_draft(45))
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Two pumps", "vendor_id": self.vendor_id})
        path = f"{self.base}/rfqs/{rfq['id']}"
        issue = self.post(f"{path}/issues", {"revision_ids": [pump["id"], spare["id"]]})
        reply = self.post(f"{path}/messages", {
            "direction": "inbound", "body": "GBP 450. Two weeks.", "sent_at": datetime.now(UTC).isoformat(),
        })
        run = self.post(f"{path}/extract-quote", {"issue_id": issue["id"], "message_id": reply["id"]}, 202)
        result = project_worker.ExtractedQuote(offers=[
            project_worker.ExtractedOffer(item_id=item_id, price="450", currency="GBP", lead_time="Two weeks",
                                          excerpt="GBP 450. Two weeks.", notes="", assessments=[])
            for item_id in (self.item_id, spare_id)
        ])
        with patch("backend.project_worker.model_result", return_value=result):
            self.assertTrue(project_worker.run_once(self.database_url))
        with vendor_store.connect(self.database_url) as db:
            db.execute("""
                INSERT INTO project_runs (project_id, kind, status, input)
                SELECT %s, 'match_vendors', 'succeeded', jsonb_build_object('item_id', %s::bigint)
                FROM generate_series(1, 51)
            """, (rfq["project_id"], self.item_id))
        pump_workspace = f"{self.base}?item_id={self.item_id}"
        spare_workspace = f"{self.base}?item_id={spare_id}"
        scoped = self.get(pump_workspace)
        self.assertNotIn(run["id"], [entry["id"] for entry in scoped["runs"]])
        action = scoped["rfqs"][0]["next_action"]
        self.assertEqual((action["kind"], action["run_id"], action["index"]), ("review_quote", run["id"], 0))
        self.assertEqual(self.get(spare_workspace)["rfqs"][0]["next_action"]["index"], 1)

        run_path = f"{self.base}/runs/{run['id']}"
        self.post(run_path + "/dismiss-offer", {"index": 0}, 200)
        self.post(run_path + "/dismiss-offer", {"index": 0}, 200)
        self.post(run_path + "/accept-offer", {"index": 0}, 409)
        self.assertEqual(self.get(pump_workspace)["offers"], [])
        self.assertIsNone(self.get(pump_workspace)["rfqs"][0]["next_action"])
        self.assertEqual(self.get(spare_workspace)["rfqs"][0]["next_action"]["index"], 1)
        self.post(run_path + "/accept-offer", {"index": 1})
        self.post(run_path + "/dismiss-offer", {"index": 1}, 409)
        self.assertIsNone(self.get(spare_workspace)["rfqs"][0]["next_action"])
        self.assertEqual(self.get(path)["quote_proposals"], [])

        extract = self.post(f"{path}/extract-quote", {
            "issue_id": issue["id"], "message_id": reply["id"], "item_id": spare_id,
        }, 202)
        with vendor_store.connect(self.database_url) as db:
            inputs = db.execute("SELECT input FROM project_runs WHERE id = %s", (extract["id"],)).fetchone()["input"]
        self.assertEqual([entry["item_id"] for entry in inputs["items"]], [spare_id])

    def test_spec_package_selected_vendor_delivery_reminder_and_reply(self):
        saved_pdf = self.client.post(f"{self.base}/documents", data={"title": "Equipment schedule"},
                                     files={"file": ("schedule.pdf", pdf_bytes(), "application/pdf")})
        self.assertEqual(saved_pdf.status_code, 201, saved_pdf.text)
        version_ids = [self.document_id, saved_pdf.json()["id"]]
        extract = self.post(f"{self.base}/extract-specs", {
            "sources": [{"document_version_id": version_id, "first_page": 1, "last_page": 1}
                        for version_id in version_ids],
        }, 202)
        extracted = project_worker.ExtractedSpecs(items=[project_worker.ExtractedItem(
            name="Feed pump", reference="P-101", quantity="1",
            attributes=[project_worker.ExtractedAttribute(key="minimum_flow", value="30 cubic metres per hour")],
            requirements=[project_worker.ExtractedRequirement(
                document_version_id=version_id, page=1, excerpt="minimum flow 30 cubic metres per hour",
                text=f"Minimum flow per document {version_id}", mandatory=True,
            ) for version_id in version_ids],
        )])
        with patch("backend.project_worker.model_result", return_value=extracted):
            self.assertTrue(project_worker.run_once(self.database_url))
        item = self.post(f"{self.base}/runs/{extract['id']}/accept-item", {"index": 0})
        self.assertEqual(item["attributes"], {"minimum_flow": "30 cubic metres per hour"})
        saved_item = self.client.patch(f"{self.base}/items/{item['id']}", json={
            "name": item["name"], "reference": item["reference"], "quantity": item["quantity"],
            "attributes": {**item["attributes"], "Delivery Location": "Riverbank plant",
                           "required_delivery_date": "2027-02-01"},
        })
        self.assertEqual(saved_item.status_code, 200, saved_item.text)
        draft_spec = next(row for row in self.get(self.base)["revisions"] if row["item_id"] == item["id"])
        self.revisions = f"{self.base}/items/{item['id']}/revisions"
        selection = project_worker.VendorSelection(vendors=[
            project_worker.SelectedVendor(vendor_id=self.vendor_id, reason="Supplies pump equipment", fit="strong", requirements=[],
                                          evidence=[project_worker.VendorEvidence(label="Source category", excerpt="Pump equipment")]),
        ])
        account = "buyer@example.invalid"
        self.enterContext(patch.dict(os.environ, {"GOOGLE_DEMO_EMAIL": account}))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch(
            "backend.project_worker.model_result", return_value=selection,
        ):
            self.assertEqual(self.approve(draft_spec)["document_version_ids"], version_ids)
            self.assertTrue(project_worker.run_once(self.database_url))
            self.assertTrue(project_worker.run_once(self.database_url))
            self.post(f"{self.base}/items/{item['id']}/match-vendors", status=202)
            self.assertTrue(project_worker.run_once(self.database_url))
            self.assertFalse(project_worker.run_once(self.database_url))
        rfqs = self.get(self.base)["rfqs"]
        self.assertEqual(len(rfqs), 1)
        rfq_id = rfqs[0]["id"]
        path = f"{self.base}/rfqs/{rfq_id}"
        draft, = self.get(path)["drafts"]
        supplementary_pdf = self.client.post(
            f"{self.base}/documents", data={"title": "Site access"},
            files={"file": ("site-access.pdf", pdf_bytes(), "application/pdf")},
        )
        self.assertEqual(supplementary_pdf.status_code, 201, supplementary_pdf.text)
        supplementary_id = supplementary_pdf.json()["id"]
        other_project = self.post("/api/projects", {"name": "Another plant"})["id"]
        foreign_pdf = self.client.post(
            f"/api/projects/{other_project}/documents", data={"title": "Another site"},
            files={"file": ("other.pdf", pdf_bytes(), "application/pdf")},
        )
        edit_url = f"{self.base}/drafts/{draft['id']}"
        edit_payload = {"subject": draft["subject"], "body": draft["body"], "edit_version": draft["edit_version"]}
        invalid = self.client.put(edit_url, json={**edit_payload, "supplemental_document_version_ids": [foreign_pdf.json()["id"]]})
        self.assertEqual(invalid.status_code, 404, invalid.text)
        extras = [supplementary_id, supplementary_id, version_ids[0]]
        with patch("backend.project_mail.MAX_ATTACHMENT_BYTES", 2 * len(pdf_bytes())):
            oversized = self.client.put(edit_url, json={**edit_payload, "supplemental_document_version_ids": extras})
        self.assertEqual(oversized.status_code, 413, oversized.text)
        edited = self.client.put(edit_url, json={**edit_payload, "supplemental_document_version_ids": extras})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["supplemental_document_version_ids"], [supplementary_id])
        edit_payload["edit_version"] = edited.json()["edit_version"]
        unchanged_extras = self.client.put(edit_url, json=edit_payload)
        self.assertEqual(unchanged_extras.status_code, 200, unchanged_extras.text)
        self.assertEqual(unchanged_extras.json()["supplemental_document_version_ids"], [supplementary_id])
        send = f"{self.base}/drafts/{draft['id']}/send"
        edit = {"edit_version": unchanged_extras.json()["edit_version"]}
        self.assertEqual(self.post(send, edit, 202), self.post(send, edit, 202))
        locked = self.client.put(edit_url, json={**edit_payload, **edit, "supplemental_document_version_ids": []})
        self.assertEqual(locked.status_code, 409, locked.text)
        with vendor_store.connect(self.database_url) as connection:
            snapshot = connection.execute(
                "SELECT attachment_version_ids FROM project_deliveries WHERE draft_id = %s", (draft["id"],),
            ).fetchone()["attachment_version_ids"]
        self.assertEqual(snapshot, [*version_ids, supplementary_id])
        with patch("backend.project_mail.send_message", return_value={"provider_id": "sent", "thread_id": "thread"}) as send_mail:
            self.assertTrue(project_outreach.process_delivery(self.database_url, account))
            initial = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(send_mail.call_args.args[0]["raw"]))
            self.assertEqual(initial["To"], "pumps@example.invalid")
            self.assertEqual(initial.get_body().get_content().splitlines(), draft["body"].splitlines())
            self.assertIn("Quantity: 1", draft["body"])
            self.assertIn("Delivery location: Riverbank plant", draft["body"])
            self.assertIn("Required delivery date: 2027-02-01", draft["body"])
            self.assertIn("Attachments: Technical Specification Sheets – Feed pump", draft["body"])
            self.assertIn("Please explicitly confirm these mandatory requirements:", draft["body"])
            self.assertIn("Minimum flow per document 1", draft["body"])
            self.assertIn("Minimum flow per document 2", draft["body"])
            self.assertCountEqual(
                [(part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
                 for part in initial.iter_attachments()],
                [(filename, "application/pdf", pdf_bytes()) for filename in ("pump.pdf", "schedule.pdf", "site-access.pdf")],
            )
        history = self.get(path)
        issue, = history["issues"]
        self.assertEqual(history["drafts"][0]["supplemental_document_version_ids"], [supplementary_id])
        self.assertFalse(project_outreach.process_delivery(self.database_url, account))
        reply_body = "Our price is GBP 450. Delivery takes two weeks."
        with vendor_store.connect(self.database_url) as db:
            self.assertIsNotNone(project_outreach.reminder_source(db, rfqs[0]))
            db.execute("UPDATE project_rfq_issues SET sent_at = now() - interval '73 hours' WHERE id = %s", (issue["id"],))
            db.execute("UPDATE project_messages SET sent_at = now() - interval '73 hours' WHERE id = %s", (issue["message_id"],))
        original = {"provider_id": "sent", "direction": "outbound", "sender": account, "subject": str(initial["Subject"]),
                    "body": initial.get_body().get_content(), "sent_at": datetime.now(UTC) - timedelta(hours=73),
                    "attachments": [], "internet_message_id": str(initial["Message-ID"])}
        reply = {"provider_id": "reply", "direction": "inbound", "sender": "pumps@example.invalid",
                 "subject": str(initial["Subject"]), "body": reply_body, "sent_at": datetime.now(UTC),
                 "attachments": [], "internet_message_id": "<reply@example.invalid>"}
        with patch("backend.project_mail.read_thread", return_value=[original]) as read_thread, patch(
            "backend.project_mail.send_message", return_value={"provider_id": "reminder", "thread_id": "thread"},
        ) as send_mail:
            self.assertTrue(project_outreach.poll_thread(self.database_url, account))
            self.assertTrue(project_outreach.process_delivery(self.database_url, account))
            thread_payload = send_mail.call_args.args[0]
            self.assertEqual(thread_payload["threadId"], "thread")
            reminder = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(thread_payload["raw"]))
            self.assertEqual(reminder["In-Reply-To"], initial["Message-ID"])
            self.assertEqual(len(list(reminder.iter_attachments())), 2)
            self.assertFalse(project_outreach.process_delivery(self.database_url, account))
            reply["sent_at"] = datetime.now(UTC)
            read_thread.return_value = [original, reply]
            with vendor_store.connect(self.database_url) as db:
                db.execute("UPDATE project_rfqs SET next_mail_check = now() WHERE id = %s", (rfq_id,))
            self.assertTrue(project_outreach.poll_thread(self.database_url, account))
        analyzed = project_worker.ReplyAnalysis(summary="The vendor supplied pricing and lead time.", facts=[
            project_worker.ReplyFact(information="Price of GBP 450", source=0, excerpt="price is GBP 450"),
            project_worker.ReplyFact(information="Warranty of 12 months", source=0, excerpt="12 months"),
        ], questions=["What warranty comes with the pump?"])
        with patch("backend.project_worker.model_result", return_value=analyzed):
            self.assertTrue(project_worker.run_once(self.database_url))
        updated = self.get(path)
        self.assertEqual(updated["reminder"]["status"], "sent")
        review, = updated["reply_reviews"]
        self.assertEqual(len(review["result"]["facts"]), 1)
        self.assertEqual(updated["drafts"][0]["kind"], "reply_follow_up")
        self.assertIn("What warranty", updated["drafts"][0]["body"])

    def test_spec_upload_queues_all_pages_and_merges_an_item_across_model_batches(self):
        pdf = PdfReader(BytesIO(pdf_bytes()))
        writer = PdfWriter()
        for _ in range(20):
            writer.add_page(pdf.pages[0])
        output = BytesIO()
        writer.write(output)
        uploaded = self.client.post(f"{self.base}/spec-uploads", files=[
            ("files", ("schedule.pdf", pdf_bytes(), "application/pdf")),
            ("files", ("pump.pdf", output.getvalue(), "application/pdf")),
        ])
        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        queued = next(run for run in self.get(self.base)["runs"] if run["id"] == uploaded.json()["id"])
        self.assertEqual([source["last_page"] for source in queued["spec_sources"]], [1, 20])
        schedule_id, pump_id = [source["document_version_id"] for source in queued["spec_sources"]]

        def extract_item(schema, instructions, inputs):
            first_page = inputs["pages"][0]
            last_page = inputs["pages"][-1]
            is_schedule = first_page["document_version_id"] == schedule_id
            evidence = first_page if is_schedule else last_page
            return schema(items=[project_worker.ExtractedItem(
                name="Feed screen pump" if is_schedule else "Pump", reference="P-101", quantity="2" if is_schedule else "",
                attributes=[project_worker.ExtractedAttribute(key="flow", value="30 cubic metres per hour")],
                requirements=[project_worker.ExtractedRequirement(
                    document_version_id=evidence["document_version_id"], page=evidence["page"],
                    text="Flow of at least 30 cubic metres per hour", mandatory=True,
                    excerpt="minimum flow 30 cubic metres per hour",
                )],
            )])

        with patch("backend.project_worker.model_result", side_effect=extract_item) as model:
            self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual([len(call.args[2]["pages"]) for call in model.call_args_list], [20, 1])
        finished = self.get(self.base)["runs"][0]
        inferred, = finished["result"]["items"]
        self.assertEqual((inferred["name"], inferred["reference"], inferred["quantity"]), ("Feed screen pump", "P-101", "2"))
        self.assertEqual([(entry["document_version_id"], entry["page"]) for entry in inferred["requirements"]],
                         [(schedule_id, 1), (pump_id, 20)])
        saved = self.post(f"{self.base}/runs/{finished['id']}/accept-item", {"index": 0})
        revision = next(row for row in self.get(self.base)["revisions"] if row["item_id"] == saved["id"])
        self.assertEqual(saved["attributes"], {"flow": "30 cubic metres per hour"})
        self.assertEqual(revision["document_version_ids"], [schedule_id, pump_id])
        selected = self.post(f"{self.base}/extract-specs", {"sources": [{"document_version_id": pump_id}]}, 202)
        latest = self.get(self.base)["runs"][0]
        self.assertEqual(latest["id"], selected["id"])
        self.assertEqual(latest["spec_sources"], [{"document_version_id": pump_id, "first_page": 1, "last_page": 20}])

    def test_spec_upload_rolls_back_the_whole_package_if_a_file_is_invalid(self):
        uploaded = self.client.post(f"{self.base}/spec-uploads", files=[
            ("files", ("schedule.pdf", pdf_bytes(), "application/pdf")),
            ("files", ("invalid.pdf", b"not a PDF", "application/pdf")),
        ])
        self.assertEqual(uploaded.status_code, 422, uploaded.text)
        self.assertIn("invalid.pdf", uploaded.json()["detail"])
        workspace = self.get(self.base)
        self.assertEqual([document["id"] for document in workspace["documents"]], [self.document_id])
        self.assertEqual(workspace["runs"], [])

    def test_workspace_links_an_rfq_to_its_drafted_and_issued_items(self):
        first = self.approve(self.make_draft(30))
        second_item = self.post(f"{self.base}/items", {"name": "Spare pump"})
        self.revisions = f"{self.base}/items/{second_item['id']}/revisions"
        second = self.approve(self.make_draft(45))
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump RFQ", "vendor_id": self.vendor_id})
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.assertEqual(self.get(self.base)["rfqs"][0]["item_ids"], [])
        self.post(f"{path}/draft", {"revision_ids": [first["id"]]}, 202)
        self.assertEqual(self.get(self.base)["rfqs"][0]["item_ids"], [self.item_id])
        self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual(self.get(self.base)["rfqs"][0]["item_ids"], [self.item_id])
        self.post(f"{path}/draft", {"revision_ids": [second["id"]]}, 202)
        self.assertEqual(self.get(self.base)["rfqs"][0]["item_ids"], [second_item["id"]])
        self.post(f"{path}/issues", {"revision_ids": [first["id"]]})
        self.assertEqual(self.get(self.base)["rfqs"][0]["item_ids"], [self.item_id, second_item["id"]])
        first_workspace = self.get(f"{self.base}?item_id={self.item_id}")
        second_workspace = self.get(f"{self.base}?item_id={second_item['id']}")
        self.assertEqual(first_workspace["rfqs"][0]["id"], rfq["id"])
        self.assertEqual(second_workspace["rfqs"][0]["id"], rfq["id"])
        self.assertIn("issue", {entry["kind"] for entry in first_workspace["activity"]})
        self.assertNotIn("issue", {entry["kind"] for entry in second_workspace["activity"]})

    def test_item_workspace_scopes_rfqs_quotes_and_activity_before_pagination(self):
        pump = self.approve(self.make_draft(30))
        spare_id = self.post(f"{self.base}/items", {"name": "Spare pump"})["id"]
        self.revisions = f"{self.base}/items/{spare_id}/revisions"
        spare = self.approve(self.make_draft(45))
        pump_workspace = f"{self.base}?item_id={self.item_id}"
        spare_workspace = f"{self.base}?item_id={spare_id}"
        rfq = self.post(f"{self.base}/rfqs", {
            "subject": "Pump RFQ", "vendor_id": self.vendor_id, "item_id": self.item_id,
        })
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.assertEqual(self.get(pump_workspace)["rfqs"][0]["item_ids"], [self.item_id])
        self.assertEqual(self.get(spare_workspace)["rfqs"], [])
        self.assertEqual(self.client.get(f"{self.base}?item_id=0").status_code, 422)

        other_project = self.post("/api/projects", {"name": "Other project"})
        other_item = self.post(f"/api/projects/{other_project['id']}/items", {"name": "Other pump"})
        self.assertEqual(self.client.get(f"{self.base}?item_id={other_item['id']}").status_code, 404)
        self.post(f"{self.base}/rfqs", {
            "subject": "Wrong project", "vendor_id": self.vendor_id, "item_id": other_item["id"],
        }, 404)
        for action in ("draft", "issues"):
            self.post(f"{path}/{action}", {"revision_ids": [spare["id"]]}, 422)

        issue = self.post(f"{path}/issues", {"revision_ids": [pump["id"]]})
        offer = self.post(f"{self.base}/offers", {
            "issue_id": issue["id"], "item_id": self.item_id, "price": "1000",
            "document_version_id": self.document_id, "excerpt": "Price 1000",
        })
        self.post(f"{self.base}/items/{self.item_id}/match-vendors", status=202)
        self.post(f"{self.base}/items/{spare_id}/match-vendors", status=202)
        with vendor_store.connect(self.database_url) as db:
            db.execute("""
                INSERT INTO project_runs (project_id, kind, input)
                SELECT %s, 'match_vendors', jsonb_build_object('item_id', %s::bigint)
                FROM generate_series(1, 55)
            """, (rfq["project_id"], spare_id))
        pump_data = self.get(pump_workspace)
        self.assertEqual([run["item_id"] for run in pump_data["runs"]], [self.item_id])
        self.assertEqual([entry["id"] for entry in pump_data["offers"]], [offer["id"]])
        self.assertEqual({entry["kind"] for entry in pump_data["activity"]}, {"spec", "issue", "quote"})
        spare_data = self.get(spare_workspace)
        self.assertEqual(spare_data["offers"], [])
        self.assertEqual(len(spare_data["runs"]), 50)
        older = self.get(f"{spare_workspace}&run_cursor={spare_data['next_run_cursor']}")
        self.assertEqual([run["item_id"] for run in older["runs"]], [spare_id] * 6)
        self.assertEqual({entry["kind"] for entry in spare_data["activity"]}, {"spec"})

    def demo_rfq(self, mode):
        account = "buyer@gmail.com"
        vendor = "buyer+vendor@gmail.com" if mode == "alias" else "vendor@gmail.com"
        self.enterContext(patch.dict(os.environ, {
            "GOOGLE_DEMO_EMAIL": account, "DEMO_VENDOR_MODE": mode, "DEMO_VENDOR_EMAIL": vendor,
        }))
        config = project_demo_replies.load_config(account)
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE vendors SET contact_email = %s, email_key = %s WHERE id = %s",
                       (vendor, vendor, self.vendor_id))
        approved = self.approve(self.make_draft(30))
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump RFQ", "vendor_id": self.vendor_id})
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.post(f"{path}/draft", {"revision_ids": [approved["id"]]}, 202)
        self.assertTrue(project_worker.run_once(self.database_url))
        draft, = self.get(path)["drafts"]
        return account, config, path, draft

    def send_demo_buyer_draft(self, account, config, draft, provider_id, messages):
        self.post(f"{self.base}/drafts/{draft['id']}/send", {"edit_version": draft["edit_version"]}, 202)
        send_result = {"provider_id": provider_id, "thread_id": "buyer-thread"}
        with patch("backend.project_mail.send_message", return_value=send_result), patch(
            "backend.project_mail.read_thread", return_value=messages,
        ):
            self.assertTrue(project_outreach.process_delivery(self.database_url, account, demo_config=config))
        with vendor_store.connect(self.database_url) as db:
            delivery = db.execute("""
                SELECT d.*, r.project_id FROM project_deliveries d JOIN project_rfqs r ON r.id = d.rfq_id
                WHERE d.draft_id = %s
            """, (draft["id"],)).fetchone()
        # A duplicate Gmail confirmation should not enqueue a second demo job or update the draft again.
        project_outreach.confirm_delivery(self.database_url, delivery, send_result, demo_config=config)
        return delivery

    def demo_job(self, delivery_id, *, due=False):
        with vendor_store.connect(self.database_url) as db:
            if due:
                db.execute("UPDATE project_demo_replies SET next_check = now() WHERE delivery_id = %s", (delivery_id,))
            return db.execute("SELECT * FROM project_demo_replies WHERE delivery_id = %s", (delivery_id,)).fetchone()

    def test_demo_alias_replies_to_rfq_clarification_and_spec_revision(self):
        account, config, path, draft = self.demo_rfq("alias")
        conversation = []
        previous_reply = None
        for fixture in (
            ("rfq_draft", "partial_quote", "GBP 450 per unit, with delivery in 14 days."),
            ("reply_follow_up", "complete_quote", "The warranty is 12 months. Price and lead time are unchanged."),
            ("follow_up", "clarification", "Could you confirm the required inlet pressure for the revised pump?"),
        ):
            kind, scenario, body = fixture
            with self.subTest(kind=kind):
                self.assertEqual(draft["kind"], kind)
                with patch("backend.project_demo_replies.choice", return_value=scenario):
                    delivery = self.send_demo_buyer_draft(account, config, draft, kind, conversation)
                job = self.demo_job(delivery["id"])
                self.assertEqual(job["scenario"], scenario)
                write_reply = Mock(return_value=body)
                parent = {"subject": delivery["subject"], "internet_message_id": delivery["internet_message_id"]}
                sent = {"provider_id": f"vendor-{kind}", "thread_id": "buyer-thread"}
                with (
                    patch("backend.project_mail.require_send_as") as check_alias,
                    patch("backend.project_mail.reply_parent", return_value=parent),
                    patch("backend.project_mail.send_message") as send,
                    patch("backend.project_mail.find_sent", return_value=sent) as find,
                ):
                    if kind == "rfq_draft":
                        send.side_effect = HTTPException(502, "Gmail timed out")
                    else:
                        send.return_value = sent
                    self.assertTrue(project_demo_replies.process_one(self.database_url, account, config, write_reply))
                    if kind == "rfq_draft":
                        self.assertEqual(self.demo_job(delivery["id"], due=True)["status"], "sending")
                        self.assertTrue(project_demo_replies.process_one(self.database_url, account, config, write_reply))
                        find.assert_called_once_with(job["internet_message_id"], vendor_mailbox=False)
                    send.assert_called_once()
                    check_alias.assert_called_once_with(config.vendor_email)
                    payload = send.call_args.args[0]
                self.assertEqual(self.demo_job(delivery["id"])["status"], "sent")
                write_reply.assert_called_once_with(project_demo_replies.SCENARIOS[scenario],
                                                    delivery["body"], previous_reply)
                wire = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(payload["raw"]))
                self.assertEqual(payload["threadId"], "buyer-thread")
                self.assertEqual(str(wire["From"]), config.vendor_email)
                self.assertEqual(str(wire["To"]), account)
                self.assertEqual(str(wire["In-Reply-To"]), delivery["internet_message_id"])
                self.assertEqual(str(wire["References"]), delivery["internet_message_id"])
                self.assertEqual(str(wire["Message-ID"]), job["internet_message_id"])
                self.assertEqual(wire.get_content().strip(), body)
                conversation.extend([{
                    "provider_id": kind, "sender": account, "body": delivery["body"], "direction": "outbound",
                    "subject": delivery["subject"], "sent_at": delivery["attempted_at"], "attachments": [],
                    "internet_message_id": delivery["internet_message_id"],
                }, {
                    "provider_id": sent["provider_id"], "sender": f"Demo vendor <{config.vendor_email}>", "body": body,
                    "direction": "outbound", "subject": delivery["subject"], "sent_at": datetime.now(UTC),
                    "attachments": [], "internet_message_id": job["internet_message_id"],
                }])
                duplicate = {**conversation[-1], "provider_id": sent["provider_id"] + "-copy"}
                with patch("backend.project_mail.read_thread", return_value=[*conversation, duplicate]):
                    self.assertTrue(project_outreach.poll_thread(self.database_url, account))
                    refreshed = self.post(f"{path}/gmail/refresh", status=200)
                    self.assertEqual(refreshed["imported"], 0)
                detail = self.get(path)
                replies = [message for message in detail["messages"] if message["direction"] == "inbound"]
                self.assertEqual(sum(message["body"] == body for message in replies), 1)
                questions = ["What warranty is included?"] if kind == "rfq_draft" else []
                analysis = project_worker.ReplyAnalysis(summary=body, facts=[], questions=questions)
                with patch("backend.project_worker.model_result", return_value=analysis):
                    self.assertTrue(project_worker.run_once(self.database_url))
                reviews = self.get(path)["reply_reviews"]
                self.assertTrue(any(review["status"] == "succeeded" and review["result"]["summary"] == body
                                    for review in reviews))
                previous_reply = body
                if kind == "rfq_draft":
                    draft = next(entry for entry in self.get(path)["drafts"] if entry["kind"] == "reply_follow_up")
                elif kind == "reply_follow_up":
                    self.approve(self.make_draft(40))
                    self.assertTrue(project_worker.run_once(self.database_url))
                    draft = next(entry for entry in self.get(path)["drafts"] if entry["kind"] == "follow_up")

    def test_demo_mailbox_waits_for_vendor_copy_and_reuses_generated_body(self):
        account, config, path, draft = self.demo_rfq("mailbox")
        with patch("backend.project_demo_replies.choice", return_value="decline"):
            delivery = self.send_demo_buyer_draft(account, config, draft, "buyer-message", [])
        write_reply = Mock(return_value="We don't have capacity to quote this request.")
        vendor_parent = {"thread_id": "vendor-thread", "provider_id": "vendor-copy"}
        parent = {"subject": delivery["subject"], "internet_message_id": delivery["internet_message_id"],
                  "references": "<earlier@sotant.local>"}
        with (
            patch("backend.project_mail.find_message", side_effect=[None, vendor_parent]) as find,
            patch("backend.project_mail.reply_parent", return_value=parent) as get_parent,
            patch("backend.project_mail.send_message",
                  return_value={"thread_id": "vendor-thread", "provider_id": "vendor-reply"}) as send,
        ):
            self.assertTrue(project_demo_replies.process_one(self.database_url, account, config, write_reply))
            job = self.demo_job(delivery["id"], due=True)
            self.assertEqual(job["status"], "queued")
            self.assertEqual(job["body"], write_reply.return_value)
            send.assert_not_called()
            self.assertTrue(project_demo_replies.process_one(self.database_url, account, config, write_reply))
        self.assertEqual(find.call_count, 2)
        find.assert_called_with(delivery["internet_message_id"], vendor_mailbox=True)
        self.assertEqual(get_parent.call_count, 2)
        get_parent.assert_called_with("buyer-message")
        write_reply.assert_called_once_with(project_demo_replies.SCENARIOS["decline"], delivery["body"], None)
        send.assert_called_once()
        self.assertTrue(send.call_args.kwargs["vendor_mailbox"])
        self.assertEqual(send.call_args.args[0]["threadId"], "vendor-thread")
        wire = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(send.call_args.args[0]["raw"]))
        self.assertEqual(str(wire["From"]), config.vendor_email)
        self.assertEqual(str(wire["References"]), f"<earlier@sotant.local> {delivery['internet_message_id']}")
        self.assertEqual(self.demo_job(delivery["id"])["status"], "sent")
        self.assertEqual(self.get(path)["rfq"]["gmail_thread_id"], "buyer-thread")

    def test_demo_close_cancels_queued_reply_including_after_reopen(self):
        account, config, path, draft = self.demo_rfq("alias")
        delivery = self.send_demo_buyer_draft(account, config, draft, "buyer-message", [])
        self.assertEqual(self.client.patch(path, json={"closed": True}).status_code, 200)
        self.assertEqual(self.client.patch(path, json={"closed": False}).status_code, 200)
        with patch("backend.project_mail.send_message") as send:
            self.assertFalse(project_demo_replies.process_one(self.database_url, account, config, Mock()))
            send.assert_not_called()
        self.assertEqual(self.demo_job(delivery["id"])["status"], "cancelled")

    def test_demo_gmail_timeout_expires_without_resending(self):
        account, config, _, draft = self.demo_rfq("alias")
        delivery = self.send_demo_buyer_draft(account, config, draft, "buyer-message", [])
        parent = {"subject": delivery["subject"], "internet_message_id": delivery["internet_message_id"]}
        write_reply = Mock(return_value="We can quote GBP 450 per unit.")
        with (
            patch("backend.project_mail.require_send_as"),
            patch("backend.project_mail.reply_parent", return_value=parent),
            patch("backend.project_mail.send_message", side_effect=HTTPException(502, "Timed out")) as send,
            patch("backend.project_mail.find_sent", return_value=None) as find,
        ):
            self.assertTrue(project_demo_replies.process_one(self.database_url, account, config, write_reply))
            self.demo_job(delivery["id"], due=True)
            with vendor_store.connect(self.database_url) as db:
                db.execute("UPDATE project_demo_replies SET send_started_at = now() - interval '6 minutes'")
            with self.assertLogs("backend.project_demo_replies", level="WARNING"):
                self.assertTrue(project_demo_replies.process_one(self.database_url, account, config, write_reply))
            self.assertFalse(project_demo_replies.process_one(self.database_url, account, config, write_reply))
        self.assertEqual(self.demo_job(delivery["id"])["status"], "unconfirmed")
        send.assert_called_once()
        find.assert_called_once()
        write_reply.assert_called_once()

    def test_demo_ignores_other_recipients_reminders_and_gmail_only_messages(self):
        account, config, path, draft = self.demo_rfq("alias")
        other_vendor = project_demo_replies.Config("alias", "buyer+other@gmail.com")
        delivery = self.send_demo_buyer_draft(account, other_vendor, draft, "buyer-message", [])
        self.assertIsNone(self.demo_job(delivery["id"]))
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE project_rfq_issues SET sent_at = now() - interval '73 hours'")
            db.execute("UPDATE project_messages SET sent_at = now() - interval '73 hours'")
        original = {
            "provider_id": "buyer-message", "sender": account, "body": delivery["body"], "direction": "outbound",
            "subject": delivery["subject"], "sent_at": datetime.now(UTC) - timedelta(hours=73), "attachments": [],
            "internet_message_id": delivery["internet_message_id"],
        }
        with (
            patch("backend.project_mail.read_thread", return_value=[original]) as read_thread,
            patch("backend.project_mail.send_message",
                  return_value={"provider_id": "reminder", "thread_id": "buyer-thread"}),
        ):
            self.assertTrue(project_outreach.poll_thread(self.database_url, account))
            self.assertTrue(project_outreach.process_delivery(self.database_url, account, demo_config=config))
            read_thread.return_value = [original, {
                **original, "provider_id": "manual", "sent_at": datetime.now(UTC),
                "internet_message_id": "<manual@gmail.com>",
            }]
            self.assertEqual(self.post(f"{path}/gmail/refresh", status=200)["imported"], 1)
        with vendor_store.connect(self.database_url) as db:
            self.assertIsNone(db.execute("SELECT delivery_id FROM project_demo_replies").fetchone())

    def test_gmail_reconciliation_and_reply_cancel_a_queued_reminder(self):
        account = "buyer@example.invalid"
        self.enterContext(patch.dict(os.environ, {"GOOGLE_DEMO_EMAIL": account}))
        approved = self.approve(self.make_draft(30))
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Pump RFQ", "vendor_id": self.vendor_id})
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.post(f"{path}/draft", {"revision_ids": [approved["id"]]}, 202)
        self.assertTrue(project_worker.run_once(self.database_url))
        draft, = self.get(path)["drafts"]
        self.assertNotIn("attached", draft["body"])
        self.post(f"{self.base}/drafts/{draft['id']}/send", {"edit_version": draft["edit_version"]}, 202)
        with vendor_store.connect(self.database_url) as db:
            db.execute("""
                UPDATE project_deliveries SET items = jsonb_set(items, '{0,document_version_ids}', jsonb_build_array(%s::bigint))
                WHERE draft_id = %s
            """, (self.document_id, draft["id"]))
        with patch("backend.project_mail.send_message", side_effect=HTTPException(502, "Gmail timed out")) as send_mail:
            self.assertTrue(project_outreach.process_delivery(self.database_url, account))
            outgoing = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(send_mail.call_args.args[0]["raw"]))
            self.assertEqual(list(outgoing.iter_attachments()), [])
            with vendor_store.connect(self.database_url) as db:
                delivery = db.execute("UPDATE project_deliveries SET next_check = now() RETURNING *").fetchone()
            with patch("backend.project_mail.find_sent", return_value={"provider_id": "sent", "thread_id": "thread"}) as find:
                self.assertTrue(project_outreach.process_delivery(self.database_url, account))
                find.assert_called_once_with(delivery["internet_message_id"])
            self.assertEqual(send_mail.call_count, 1)

        detail = self.get(path)
        issue, = detail["issues"]
        self.assertEqual(detail["drafts"][0]["delivery_status"], "sent")
        original = {"provider_id": "sent", "direction": "outbound", "sender": account, "subject": "Pump RFQ",
                    "body": draft["body"], "sent_at": datetime.fromisoformat(issue["sent_at"]), "attachments": [],
                    "internet_message_id": delivery["internet_message_id"]}
        with patch("backend.project_mail.read_thread", return_value=[original]) as read_thread:
            self.assertTrue(project_outreach.poll_thread(self.database_url, account))
            self.assertIsNone(self.get(path)["reminder"])
            with vendor_store.connect(self.database_url) as db:
                db.execute("UPDATE project_rfq_issues SET sent_at = now() - interval '73 hours' WHERE id = %s", (issue["id"],))
                db.execute("UPDATE project_messages SET sent_at = now() - interval '73 hours' WHERE id = %s",
                           (issue["message_id"],))
                db.execute("UPDATE project_rfqs SET next_mail_check = now() WHERE id = %s", (rfq["id"],))
            self.assertTrue(project_outreach.poll_thread(self.database_url, account))
            self.assertEqual(self.get(path)["reminder"]["status"], "queued")
            read_thread.return_value = [original, {
                **original, "provider_id": "reply", "direction": "inbound", "sender": "pumps@example.invalid",
                "body": "We can quote.", "sent_at": datetime.now(UTC), "internet_message_id": "<reply@example.invalid>",
            }]
            with patch("backend.project_mail.send_message") as send_mail:
                self.assertTrue(project_outreach.process_delivery(self.database_url, account))
                send_mail.assert_not_called()
        self.assertEqual(self.get(path)["reminder"]["status"], "cancelled")
