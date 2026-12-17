import os
import unittest
from base64 import urlsafe_b64decode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from backend import project_demo_replies, project_learning, project_outreach, project_worker, seed_demo_vendors, vendor_store
from backend.project_contracts import draft_contract
from backend.projects import EXTRACTION_ACTOR
from backend.main import app
from backend.project_evidence import EvidenceFact
from backend.project_sourcing import requirement_changes


def pdf_bytes(text: str = "Pump P-101 minimum flow 30 cubic metres per hour") -> bytes:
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
    stream.set_data(f"BT /F1 10 Tf 20 730 Td ({text}) Tj ET".encode())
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


class GmailThreadTests(unittest.TestCase):
    def test_thread_without_cc_or_bcc_still_involves_the_vendor(self):
        from backend import project_mail as mail

        def message(provider_id, sender, recipient, labels):
            return {"id": provider_id, "labelIds": labels, "internalDate": "1765000000000", "snippet": "Quote attached",
                    "payload": {"mimeType": "text/plain", "headers": [{"name": "From", "value": sender},
                                                                       {"name": "To", "value": recipient}]}}

        response = Mock()
        response.json.return_value = {"messages": [
            message("out", "buyer@example.com", "Vendor@Example.com", ["SENT"]),
            message("in", "vendor@example.com", "buyer@example.com", ["INBOX"]),
        ]}
        with patch("backend.project_mail.google_request", return_value=response):
            messages = mail.read_thread("thread", "vendor@example.com", "buyer@example.com")
        self.assertEqual([row["direction"] for row in messages], ["outbound", "inbound"])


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
                VALUES ('Avery', 'Example Pumps', 'pumps@example.com', 'pumps@example.com',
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
        email = f"contact-{uuid4().hex}@example.com"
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
        # Missing a mandatory requirement is the officer's call: allowed with a written reason, never recommended.
        overridden = self.post(f"{self.base}/offers/{deviation['id']}/select", {"rationale": "Deviates."})
        self.assertEqual(overridden["preference_decision"]["alternative_offer_ids"], [])
        confirmed = record()
        offers = self.get(self.base)["offers"]
        self.assertEqual([offer["comparison"]["status"] for offer in offers], ["eligible", "superseded", "superseded"])
        self.assertEqual(offers[0]["comparison"]["mandatory"], {revision["requirements"][0]["id"]: "met"})
        self.assertIsNone(offers[0]["comparison"]["score"])
        self.post(f"{self.base}/offers/{pending['id']}/select", {"rationale": "Superseded."}, 409)
        selected = self.post(f"{self.base}/offers/{confirmed['id']}/select", {"rationale": "Meets requirements."})
        self.assertIsNone(selected["preference_decision"]["signal"])

    def test_personas_gate_sourcing_contracts_and_budgets(self):
        self.assertEqual(self.client.get(self.base, headers={"X-Sotant-Persona": "intern"}).status_code, 400)
        self.assertEqual(self.get("/api/personas", persona="legal")["current"], "legal")
        for persona in ("legal", "finance", "director"):
            self.post(f"{self.base}/items", {"name": "Valve"}, 403, persona=persona)
            self.get(self.base, persona=persona)
        revision = self.approve(self.make_draft(30))
        offer = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14)
        for persona in ("legal", "finance", "director"):
            self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Meets requirements."}, 403, persona)
        selected = self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Meets requirements."})
        self.assertEqual(selected["selected_by"], "Dom (Procurement officer)")

        path = f"{self.base}/contracts/{selected['contract_id']}"
        self.assertEqual(self.get(path)["status"], "requested")
        self.assertEqual(float(self.get(f"{self.base}/contracts")["budget"]["committed"]), 450)
        self.assertEqual(self.client.get(f"{self.base}/handoff").status_code, 409)
        self.assertEqual(self.client.get("/api/approvals").status_code, 404)
        self.assertEqual(self.client.get(f"{self.base}/approvals").status_code, 404)
        for persona in ("procurement", "finance", "director"):
            self.post(path + "/draft", {}, 403, persona)
            self.post(path + "/review", {"version": 1}, 403, persona)
            self.assertEqual(self.client.put(path, json={"version": 1, "body_markdown": "Test"},
                                             headers={"X-Sotant-Persona": persona}).status_code, 403)
        inbox = self.get("/api/inbox", "legal")
        self.assertEqual(inbox["unread"], 1)
        entry, = inbox["items"]
        self.assertEqual(entry["subject_id"], selected["contract_id"])
        self.post(f"/api/inbox/{entry['id']}/read", {}, 404, "finance")
        self.post(f"/api/inbox/{entry['id']}/read", {}, 200, "legal")
        self.assertEqual(self.get("/api/inbox", "legal")["unread"], 0)

        budget_path = f"{self.base}/budget"
        self.assertEqual(self.client.put(budget_path, json={"amount": 400}, headers={"X-Sotant-Persona": "legal"})
                         .status_code, 403)
        self.assertEqual(self.client.put(budget_path, json={"amount": 400}, headers={"X-Sotant-Persona": "finance"})
                         .status_code, 200)
        self.assertTrue(self.get(f"{self.base}/contracts")["budget"]["over_budget"])

    def test_contract_draft_versions_and_review_guard(self):
        revision = self.approve(self.make_draft(30))
        offer = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14)
        select = f"{self.base}/offers/{offer['id']}/select"
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(lambda _: self.post(select, {"rationale": "Meets requirements."}), range(2))
        self.assertEqual(first["contract_id"], second["contract_id"])
        self.assertEqual(len(self.get("/api/inbox", "legal")["items"]), 1)
        path = f"{self.base}/contracts/{first['contract_id']}"
        self.post(path + "/draft", {}, 202, "legal")
        self.post(path + "/draft", {}, 409, "legal")
        self.assertEqual(self.get(path)["status"], "drafting")
        self.approve(self.make_draft(42))  # The request keeps revision 1 even if Procurement updates the spec.
        while project_worker.run_once(self.database_url):
            pass
        contract = self.get(path)
        self.assertEqual((contract["status"], contract["version"]), ("draft_ready", 1))
        body = contract["body_markdown"]
        self.assertIn(revision["requirements"][0]["text"], body)
        self.assertIn("Total price: GBP 450.00", body)
        self.assertIn("Delivery: 14 days from order", body)
        self.assertIn(f"message {offer['message_id']}", body)
        self.assertTrue(any("email confirmation" in note for note in contract["flags"]))
        pdf = self.client.get(f"{self.base}/document-versions/{contract['document_version_id']}")
        self.assertIn("GBP 450.00", " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages))
        document = next(d for d in self.get(self.base)["documents"] if d["id"] == contract["document_version_id"])
        uploaded = self.client.post(f"{self.base}/documents", data={"document_id": document["document_id"]},
                                    files={"file": ("replacement.pdf", pdf_bytes(), "application/pdf")})
        self.assertEqual(uploaded.status_code, 403)

        def edit(version, text):
            return self.client.put(path, json={"version": version, "body_markdown": text},
                                   headers={"X-Sotant-Persona": "legal"})

        changed = edit(1, body.replace("450.00", "451.00", 1))
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["version"], 2)
        self.assertEqual(edit(1, body).status_code, 409)
        self.post(path + "/review", {"version": 2}, 409, "legal")
        self.assertEqual(self.get("/api/inbox", "finance")["unread"], 0)
        self.assertEqual(edit(2, body + "\n\nAdditional wording.").status_code, 200)
        self.assertEqual([v["version"] for v in self.get(path)["versions"]], [3, 2, 1])
        self.post(path + "/review", {"version": 2}, 409, "legal")
        submitted = self.post(path + "/review", {"version": 3}, 200, "legal")
        self.assertEqual(submitted["status"], "in_review")
        self.assertEqual(self.get("/api/inbox", "finance")["unread"], 1)
        self.assertEqual(edit(3, body).status_code, 409)
        self.assertIn("contract", [event["kind"] for event in self.get(self.base)["activity"]])

    def start_contract_review(self, amount):
        spec = self.approve(self.make_draft(30))
        vendor = self.add_seeded_vendor("Signature Pumps", 940)
        offer = self.record_comparison_offer(self.base, self.item_id, spec, vendor, amount, 14)
        selected = self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Compliant."})
        path = f"{self.base}/contracts/{selected['contract_id']}"
        self.post(path + "/draft", {}, 202, "legal")
        self.assertTrue(project_worker.run_once(self.database_url))
        self.post(path + "/review", {"version": 1}, 200, "legal")
        return path, selected["contract_id"]

    def test_director_reviews_after_finance_and_return_restarts_on_new_version(self):
        with patch.dict(os.environ, {"DIRECTOR_APPROVAL_THRESHOLD_GBP": "50000"}):
            path, _ = self.start_contract_review(50000)
        decision = {"version": 1, "decision": "approved", "note": "Checked the terms."}
        self.assertEqual(self.get(path)["required_stages"], ["finance", "director"])
        for persona in ("legal", "procurement"):
            self.post(path + "/reviews", decision, 403, persona)
        self.post(path + "/reviews", decision, 409, "director")
        self.post(path + "/send-for-signature", {"version": 1}, 409, "procurement")
        self.post(path + "/reviews", decision, 201, "finance")
        self.assertEqual(self.get(path)["pending_stage"], "director")
        self.assertEqual(self.get("/api/inbox", "director")["unread"], 1)
        returned = {**decision, "decision": "returned", "return_to": "legal", "note": "Clarify inspection."}
        self.post(path + "/reviews", returned, 201, "director")
        contract = self.get(path)
        self.assertEqual((contract["status"], contract["return_to"]), ("returned", "legal"))
        self.post(path + "/review", {"version": 1}, 409, "legal")
        body = contract["body_markdown"].replace("may inspect", "may examine")
        saved = self.client.put(path, json={"version": 1, "body_markdown": body}, headers={"X-Sotant-Persona": "legal"})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.post(path + "/review", {"version": 2}, 200, "legal")
        self.post(path + "/reviews", {**decision, "version": 2}, 409, "director")
        self.post(path + "/reviews", decision, 409, "finance")
        self.post(path + "/reviews", {**decision, "version": 2}, 201, "finance")
        self.post(path + "/reviews", {**decision, "version": 2}, 201, "director")
        self.assertEqual(self.get(path)["status"], "approved")
        self.assertEqual([entry["version"] for entry in self.get(path)["reviews"]], [2, 2, 1, 1])

    def test_finance_approval_to_simulated_signature_and_procurement_pack(self):
        path, contract_id = self.start_contract_review(450)
        draft = self.get(path)
        self.assertEqual(draft["required_stages"], ["finance"])
        original = draft["document_version_id"]
        self.post(path + "/reviews", {"version": 1, "decision": "approved", "note": "Within budget."}, 201, "finance")
        self.assertEqual(self.get(path)["status"], "approved")
        for persona in ("legal", "finance", "director"):
            self.post(path + "/send-for-signature", {"version": 1}, 403, persona)
        pending = self.post(path + "/send-for-signature", {"version": 1}, 202, "procurement")
        self.assertEqual(self.post(path + "/send-for-signature", {"version": 1}, 202, "procurement"), pending)
        with vendor_store.connect(self.database_url) as db:
            delivery = db.execute("SELECT * FROM project_deliveries WHERE id = %s", (pending["id"],)).fetchone()
            self.assertEqual(delivery["attachment_version_ids"], [original])
        self.assertTrue(project_outreach.process_delivery(self.database_url, ""))
        self.assertEqual(self.get(path)["status"], "sent")
        with patch("backend.contract_signature.asks_question", return_value=False):
            while project_worker.run_once(self.database_url):
                pass
        signed = self.get(path)
        self.assertEqual(signed["status"], "signed")
        self.assertEqual(signed["version"], 1)
        self.assertNotEqual(signed["document_version_id"], original)
        self.assertTrue(self.get(self.base)["items"][0]["closed_at"])
        thread = self.get(f"{self.base}/rfqs/{signed['terms']['rfq_id']}")
        acceptance = next(m for m in thread["messages"] if m["id"] == signed["signature_message_id"])
        self.assertIn("unconditionally accept", acceptance["body"])
        pdf = self.client.get(f"{self.base}/document-versions/{signed['document_version_id']}")
        pages = PdfReader(BytesIO(pdf.content)).pages
        self.assertIn(acceptance["provider_id"], pages[-1].extract_text())
        self.assertIn(signed["signed_by_name"], pages[-1].extract_text())
        for persona in ("procurement", "legal", "finance", "director"):
            self.assertEqual(self.get("/api/inbox", persona)["items"][0]["kind"], "contract_signed")
        package = self.get(path + "/package")
        self.assertIn(acceptance, package["threads"][0]["messages"])
        for query in ("", f"?contract_id={contract_id}"):
            result = self.client.get(self.base + "/handoff" + query)
            self.assertEqual(result.status_code, 200)
            with ZipFile(BytesIO(result.content)) as archive:
                self.assertIn(f"contracts/contract-{contract_id}-signed.pdf", archive.namelist())
                self.assertIn("Within budget.", archive.read("Project evidence.json").decode())

    def test_gmail_demo_signature_uses_the_rfq_thread_and_matches_the_reply(self):
        path, _ = self.start_contract_review(450)
        contract = self.get(path)
        account, vendor_email, thread_id = "buyer@gmail.com", "buyer+supplier@gmail.com", "contract-thread"
        config = project_demo_replies.Config("alias", vendor_email)
        rfq_id = contract["terms"]["rfq_id"]
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE vendors SET contact_email = %s WHERE id = %s", (vendor_email, contract["terms"]["vendor_id"]))
            db.execute("UPDATE project_rfqs SET gmail_account = %s, gmail_thread_id = %s WHERE id = %s",
                       (account, thread_id, rfq_id))
        self.post(path + "/reviews", {"version": 1, "decision": "approved", "note": "Reviewed."}, 201, "finance")
        original = {"provider_id": "rfq-original", "direction": "outbound", "sender": account, "attachments": [],
                    "subject": "Pump quote", "body": "Request for quote", "sent_at": datetime.now(UTC),
                    "internet_message_id": "<rfq-original@example.invalid>"}
        with (
            patch.dict(os.environ, {"GOOGLE_DEMO_EMAIL": account}),
            patch("backend.project_mail.read_thread", return_value=[original]),
            patch("backend.project_mail.send_message", return_value={"provider_id": "contract-send", "thread_id": thread_id}) as send,
        ):
            pending = self.post(path + "/send-for-signature", {"version": 1}, 202, "procurement")
            self.assertTrue(project_outreach.process_delivery(self.database_url, account, demo_config=config))
        payload = send.call_args.args[0]
        self.assertEqual(payload["threadId"], thread_id)
        email = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(payload["raw"]))
        self.assertEqual(email["In-Reply-To"], original["internet_message_id"])
        self.assertEqual(len(list(email.iter_attachments())), 1)
        job = project_demo_replies.claim(self.database_url, account, config)
        self.assertEqual(job["delivery_id"], pending["id"])
        with patch("backend.contract_signature.asks_question", return_value=False):
            body = project_demo_replies.generate(self.database_url, job, Mock(side_effect=AssertionError("No model call")))
        self.assertTrue(project_demo_replies.start_send(self.database_url, job, thread_id))
        # Gmail classifies some same-mailbox messages as outbound. The demo reply job supplies their provenance.
        reply = {**original, "provider_id": "vendor-acceptance", "internet_message_id": job["internet_message_id"],
                 "sender": vendor_email, "body": body, "sent_at": datetime.now(UTC)}
        with vendor_store.connect(self.database_url) as db:
            record = project_outreach.sourcing.rfq(db, int(self.base.split("/")[-1]), rfq_id)
            project_outreach.ingest(db, record, account, thread_id, [reply])
            project_outreach.ingest(db, record, account, thread_id, [reply])
        while project_worker.run_once(self.database_url):
            pass
        self.assertEqual(self.get(path)["status"], "signed")

    def test_vendor_contract_question_returns_to_legal(self):
        path, _ = self.start_contract_review(450)
        self.post(path + "/reviews", {"version": 1, "decision": "approved", "note": "Approved."}, 201, "finance")
        self.post(path + "/send-for-signature", {"version": 1}, 202, "procurement")
        self.assertTrue(project_outreach.process_delivery(self.database_url, ""))
        with patch("backend.contract_signature.asks_question", return_value=True):
            while project_worker.run_once(self.database_url):
                pass
        contract = self.get(path)
        self.assertEqual((contract["status"], contract["return_to"]), ("returned", "legal"))
        self.assertTrue(contract["vendor_question_id"])
        self.assertIsNone(contract["signature_message_id"])
        self.assertEqual(self.get("/api/inbox", "legal")["items"][0]["kind"], "contract_question")
        saved = self.client.put(path, json={"version": 1, "body_markdown": contract["body_markdown"]},
                                headers={"X-Sotant-Persona": "legal"})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.post(path + "/review", {"version": 2}, 200, "legal")
        self.post(path + "/reviews", {"version": 2, "decision": "approved", "note": "Rechecked."}, 201, "finance")
        self.post(path + "/send-for-signature", {"version": 2}, 202, "procurement")
        self.assertTrue(project_outreach.process_delivery(self.database_url, ""))
        while project_worker.run_once(self.database_url):
            pass
        self.assertEqual(self.get(path)["status"], "signed")

    def test_only_legal_can_retry_a_failed_contract_run(self):
        revision = self.approve(self.make_draft(30))
        offer = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14)
        selected = self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Compliant."})
        path = f"{self.base}/contracts/{selected['contract_id']}"
        run = self.post(path + "/draft", {}, 202, "legal")
        with patch("backend.contract_drafting.render_pdf", side_effect=ValueError("PDF failed")):
            self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual(self.get(path)["draft_error"], "PDF failed")
        self.post(f"{self.base}/runs/{run['id']}/retry", {}, 403)
        self.post(path + "/draft", {}, 202, "legal")
        self.assertTrue(project_worker.run_once(self.database_url))
        self.assertEqual(self.get(path)["status"], "draft_ready")

    def test_replacement_cancels_pending_draft_and_protects_signed_contract(self):
        revision = self.approve(self.make_draft(30))
        one = self.record_comparison_offer(self.base, self.item_id, revision, self.vendor_id, 450, 14)
        two = self.record_comparison_offer(self.base, self.item_id, revision, self.add_vendor("Other"), 420, 12)
        first = self.post(f"{self.base}/offers/{one['id']}/select", {"rationale": "Meets requirements."})
        path = f"{self.base}/contracts/{first['contract_id']}"
        self.post(path + "/draft", {}, 202, "legal")
        run = project_worker.claim(self.database_url)
        self.assertEqual(run["kind"], "draft_contract")
        result = draft_contract(self.database_url, run)
        second = self.post(f"{self.base}/offers/{two['id']}/select", {"rationale": "Better price."})
        project_worker.finish(self.database_url, run, result)
        self.assertEqual(self.get(path)["status"], "cancelled")
        self.assertEqual(self.get(path)["versions"], [])
        self.assertEqual(self.get("/api/inbox", "legal")["unread"], 1)
        self.assertEqual(float(self.get(f"{self.base}/contracts")["budget"]["committed"]), 420)
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE contracts SET status = 'signed' WHERE id = %s", (second["contract_id"],))
        self.post(f"{self.base}/offers/{one['id']}/select", {"rationale": "Change again."}, 409)
        self.assertEqual(self.get(f"{self.base}/contracts")["items"][0]["id"], second["contract_id"])

    def test_spec_upload_saves_approves_and_matches_items_with_cited_targets(self):
        text = ("Feed pump minimum flow 30 cubic metres per hour. Budget GBP 30000 for 2 units. "
                "Delivery by 2027-03-01. Warranty 24 months.")
        uploaded = self.client.post(f"{self.base}/spec-uploads", files=[("files", ("feed.pdf", pdf_bytes(text), "application/pdf"))])
        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        version_id = next(run for run in self.get(self.base)["runs"] if run["id"] == uploaded.json()["id"])[
            "spec_sources"][0]["document_version_id"]

        def term(field, value, excerpt, currency=""):
            return project_worker.ExtractedCommercialTerm(field=field, value=value, currency=currency, page=1,
                                                          excerpt=excerpt, document_version_id=version_id)
        extracted = project_worker.ExtractedSpecs(items=[project_worker.ExtractedItem(
            name="Feed pump", reference="P-201", quantity="2", attributes=[],
            requirements=[project_worker.ExtractedRequirement(
                text="Minimum flow 30 cubic metres per hour", mandatory=True, page=1, document_version_id=version_id,
                excerpt="minimum flow 30 cubic metres per hour")],
            commercial_terms=[term("total_budget", "30000", "Budget GBP 30000 for 2 units", "GBP"),
                              term("need_by", "2027-03-01", "Delivery by 2027-03-01"),
                              term("min_warranty_months", "24", "Warranty 24 months"),
                              term("unit_budget", "1", "free of charge", "GBP")],
        )])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch(
            "backend.project_worker.model_result", return_value=extracted,
        ):
            self.assertTrue(project_worker.run_once(self.database_url))
        workspace = self.get(self.base)
        item = next(entry for entry in workspace["items"] if entry["name"] == "Feed pump")
        self.assertEqual((float(item["walk_away_unit_price"]), float(item["target_unit_price"]), item["need_by"],
                          item["min_warranty_months"]), (15000, 13500, "2027-03-01", 24))
        self.assertEqual(item["targets_source"], {"walk_away_unit_price": "spec", "target_unit_price": "derived",
                                                  "need_by": "spec", "min_warranty_months": "spec"})
        self.assertEqual(len(item["targets_evidence"]), 3)
        revision = next(row for row in workspace["revisions"] if row["item_id"] == item["id"])
        self.assertEqual(revision["approved_by"], EXTRACTION_ACTOR)
        extraction = next(run for run in workspace["runs"] if run["kind"] == "extract_specs")
        self.assertEqual(extraction["accepted"], {"0": item["id"]})
        self.assertEqual(self.post(f"{self.base}/runs/{extraction['id']}/accept-item", {"index": 0})["id"], item["id"])
        matching = [run for run in workspace["runs"] if run["kind"] == "match_vendors"]
        self.assertEqual([(run["status"], run["item_id"]) for run in matching], [("queued", item["id"])])

        self.revisions = f"{self.base}/items/{item['id']}/revisions"
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            self.approve(self.make_draft(35))
        self.assertEqual(len([run for run in self.get(self.base)["runs"] if run["kind"] == "match_vendors"]), 2)

    def test_project_defaults_and_officer_targets(self):
        defaults = {"default_need_by": "2027-05-01", "default_min_warranty_months": 12, "target_discount_pct": 20,
                    "max_negotiation_rounds": 4}
        self.assertEqual(self.client.put(f"{self.base}/defaults", json=defaults).status_code, 200)
        item = next(entry for entry in self.get(self.base)["items"] if entry["id"] == self.item_id)
        self.assertEqual((item["need_by"], item["min_warranty_months"], item["targets_source"]),
                         ("2027-05-01", 12, {"need_by": "project_default", "min_warranty_months": "project_default"}))
        path = f"{self.base}/items/{self.item_id}/targets"
        self.assertEqual(self.client.put(path, json={"walk_away_unit_price": 1000},
                                         headers={"X-Sotant-Persona": "legal"}).status_code, 403)
        self.assertEqual(self.client.put(path, json={"target_unit_price": 1200, "walk_away_unit_price": 1000}).status_code, 422)
        saved = self.client.put(path, json={"walk_away_unit_price": 1000, "need_by": "2027-04-01"}).json()
        self.assertEqual((float(saved["target_unit_price"]), saved["targets_source"]["target_unit_price"],
                          saved["targets_source"]["need_by"]), (800, "derived", "officer"))
        self.client.put(f"{self.base}/defaults", json={**defaults, "default_need_by": "2027-06-01"})
        item = next(entry for entry in self.get(self.base)["items"] if entry["id"] == self.item_id)
        self.assertEqual(item["need_by"], "2027-04-01")
        added = self.post(f"{self.base}/items", {"name": "Spare seal"})
        self.assertEqual((added["need_by"], added["min_warranty_months"]), ("2027-06-01", 12))

    def test_seeded_vendor_profiles_and_manual_edits(self):
        added, profiles = seed_demo_vendors.seed(self.database_url, "demo-vendor@example.invalid")
        self.assertEqual((added, profiles), (len(seed_demo_vendors.VENDORS) + 1, len(seed_demo_vendors.VENDORS) + 1))
        vendors = {entry["company_name"]: entry for entry in self.get("/api/vendors?limit=100")["items"]}
        severn = vendors["Severn Pump Systems"]["profile"]
        self.assertEqual((float(severn["price_band_low"]), severn["warranty_months"], severn["lead_time_days"],
                          severn["source"]), (14000, 24, 56, "seed"))
        caledonian = vendors["Caledonian Power Systems"]["profile"]
        self.assertEqual((caledonian["price_band_low"], caledonian["warranty_months"]), (None, None))
        self.assertIsNone(vendors["Example Pumps"]["profile"])

        path = f"/api/vendors/{vendors['Fenland Slurry Handling']['id']}/profile"
        edit = {"capabilities": "Slurry pumps", "price_band_low": 9000, "price_band_high": 13000, "lead_time_days": 70}
        self.assertEqual(self.client.put(path, json=edit, headers={"X-Sotant-Persona": "finance"}).status_code, 403)
        self.assertEqual(self.client.put(path, json={**edit, "price_band_low": 14000}).status_code, 422)
        saved = self.client.put(path, json=edit)
        self.assertEqual((saved.status_code, saved.json()["source"]), (200, "manual"))
        self.assertEqual(seed_demo_vendors.seed(self.database_url, "demo-vendor@example.invalid")[0], 0)
        fenland = next(entry for entry in self.get("/api/vendors?limit=100")["items"]
                       if entry["company_name"] == "Fenland Slurry Handling")["profile"]
        self.assertEqual((float(fenland["price_band_low"]), fenland["warranty_months"], fenland["source"]),
                         (9000, None, "manual"))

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

    def test_shortlist_gates_on_spec_ranks_on_targets_and_follows_procurement_changes(self):
        revision = self.approve(self.make_draft(30))
        requirement_id = revision["requirements"][0]["id"]
        with vendor_store.connect(self.database_url) as db:
            today = db.execute("SELECT current_date AS today").fetchone()["today"]
        profiles = {  # price band low, lead time days, warranty months
            "Alpha Pumps": (1500, 20, 24), "Golf Pumps": (1500, 10, 24), "Echo Pumps": (1500, 20, 12),
            "Bravo Pumps": (1900, 25, 24), "Charlie Pumps": (1500, 40, 24), "Example Pumps": (2500, 5, 24),
            "Delta Pumps": None,
        }
        vendors = {"Example Pumps": self.vendor_id, **{name: self.add_vendor(name) for name in profiles
                                                       if name != "Example Pumps"}}
        vendors["Foxtrot Pumps"] = self.add_vendor("Foxtrot Pumps", "Pump equipment with flow up to 20 cubic metres per hour")
        for name, values in profiles.items():
            if values:
                low, lead, warranty = values
                saved = self.client.put(f"/api/vendors/{vendors[name]}/profile", json={
                    "price_band_low": low, "price_band_high": low + 500, "lead_time_days": lead, "warranty_months": warranty})
                self.assertEqual(saved.status_code, 200, saved.text)
        targets = f"{self.base}/items/{self.item_id}/targets"
        self.assertEqual(self.client.put(targets, json={
            "walk_away_unit_price": 2000, "need_by": (today + timedelta(days=30)).isoformat(), "min_warranty_months": 24,
        }).status_code, 200)

        def selection(schema, instructions, inputs):
            return project_worker.VendorSelection(vendors=[project_worker.SelectedVendor(
                vendor_id=vendor_id, reason="Supplies pumps", fit="strong",
                evidence=[project_worker.VendorEvidence(label="Source category", excerpt="Pump equipment")],
                requirements=[project_worker.VendorRequirementEvidence(
                    label="Source category", excerpt="flow up to 20 cubic metres per hour",
                    requirement_id=requirement_id, status="deviation")] if name == "Foxtrot Pumps" else [],
            ) for name, vendor_id in vendors.items()])

        def run_all(**model):
            with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch("backend.project_worker.model_result", **model):
                while project_worker.run_once(self.database_url):
                    pass

        self.post(f"{self.base}/items/{self.item_id}/match-vendors", status=202)
        run_all(side_effect=selection)
        names = {vendor_id: name for name, vendor_id in vendors.items()}

        def ranking():
            current = self.get(f"{self.base}/items/{self.item_id}/rankings")
            return current, {names[row["vendor_id"]]: row for row in current["vendors"]}

        current, rows = ranking()
        self.assertEqual({name for name, row in rows.items() if row["status"] == "shortlisted"},
                         {"Alpha Pumps", "Golf Pumps", "Echo Pumps", "Bravo Pumps", "Charlie Pumps"})
        self.assertEqual([names[row["vendor_id"]] for row in current["vendors"]][2:7],
                         ["Echo Pumps", "Bravo Pumps", "Charlie Pumps", "Example Pumps", "Delta Pumps"])
        self.assertEqual([float(rows[name]["score"]) for name in ("Alpha Pumps", "Bravo Pumps", "Example Pumps", "Delta Pumps")],
                         [100, 80, 60, 50])
        self.assertEqual(rows["Foxtrot Pumps"]["status"], "disqualified")
        self.assertIsNone(rows["Foxtrot Pumps"]["rank"])
        self.assertEqual(rows["Foxtrot Pumps"]["disqualify_reasons"][0]["excerpt"], "flow up to 20 cubic metres per hour")
        self.assertEqual(rows["Alpha Pumps"]["open_mandatory_count"], 1)
        self.assertEqual(self.get(f"{self.base}?item_id={self.item_id}")["rankings"]["run_id"], current["run_id"])

        def ready_drafts():
            with vendor_store.connect(self.database_url) as db:
                return {names[row["vendor_id"]]: row for row in db.execute("""
                    SELECT r.vendor_id, r.deadline, d.body FROM project_drafts d JOIN project_rfqs r ON r.id = d.rfq_id
                    WHERE d.status = 'ready' AND d.kind = 'rfq_draft'
                """).fetchall()}

        drafts = ready_drafts()
        self.assertEqual(set(drafts), {"Alpha Pumps", "Golf Pumps", "Echo Pumps", "Bravo Pumps", "Charlie Pumps"})
        body = drafts["Alpha Pumps"]["body"]
        self.assertIn(f"Required delivery date: {(today + timedelta(days=30)).isoformat()}", body)
        self.assertIn("- Minimum flow 30 cubic metres per hour", body)
        self.assertNotIn("2000", body.replace(",", ""))
        self.assertNotIn("1800", body.replace(",", ""))
        self.assertEqual(drafts["Alpha Pumps"]["deadline"], today + timedelta(days=7))

        rankings = f"{self.base}/rankings"
        self.assertEqual(self.client.post(f"{rankings}/{rows['Charlie Pumps']['id']}/remove",
                                          headers={"X-Sotant-Persona": "legal"}).status_code, 403)
        self.assertEqual(self.client.post(f"{rankings}/{rows['Delta Pumps']['id']}/shortlist").status_code, 409)
        self.post(f"{rankings}/{rows['Charlie Pumps']['id']}/remove", {}, 200)
        self.post(f"{rankings}/{rows['Delta Pumps']['id']}/shortlist", {}, 200)
        self.assertEqual(self.client.post(f"{rankings}/{rows['Foxtrot Pumps']['id']}/shortlist").status_code, 409)
        run_all(side_effect=AssertionError("Drafts use the template."))
        self.assertEqual(set(ready_drafts()), {"Alpha Pumps", "Golf Pumps", "Echo Pumps", "Bravo Pumps", "Delta Pumps"})

        self.assertEqual(self.client.put(targets, json={
            "walk_away_unit_price": 2000, "need_by": (today + timedelta(days=15)).isoformat(), "min_warranty_months": 24,
        }).status_code, 200)
        with vendor_store.connect(self.database_url) as db:
            queued = db.execute("""
                SELECT input->>'rerank_of' AS rerank_of FROM project_runs WHERE kind = 'match_vendors' AND status = 'queued'
            """).fetchall()
        self.assertEqual(queued, [{"rerank_of": str(current["run_id"])}])
        run_all(side_effect=AssertionError("Re-ranking reuses the earlier assessment."))
        reranked, rows = ranking()
        self.assertNotEqual(reranked["run_id"], current["run_id"])
        self.assertEqual({name for name, row in rows.items() if row["status"] == "shortlisted"},
                         {"Golf Pumps", "Alpha Pumps", "Echo Pumps", "Example Pumps", "Delta Pumps"})
        self.assertEqual((rows["Charlie Pumps"]["status"], rows["Charlie Pumps"]["manual"]), ("eligible", True))
        self.assertTrue(rows["Delta Pumps"]["manual"])
        self.assertEqual(rows["Foxtrot Pumps"]["status"], "disqualified")
        self.assertEqual(set(ready_drafts()), {"Alpha Pumps", "Golf Pumps", "Echo Pumps", "Example Pumps", "Delta Pumps"})

        send_all = f"{self.base}/items/{self.item_id}/send-drafts"
        with patch("backend.project_mail.gmail_account", return_value="buyer@example.invalid"):
            self.assertEqual(self.client.post(send_all, headers={"X-Sotant-Persona": "finance"}).status_code, 403)
            sent = self.post(send_all, {}, 202)
        self.assertEqual((len(sent["queued"]), sent["skipped"]), (5, []))
        self.assertEqual(self.client.post(f"{rankings}/{rows['Alpha Pumps']['id']}/remove").status_code, 409)

    def add_seeded_vendor(self, company, low):
        email = f"sales@{company.replace(' ', '').casefold()}.example.invalid"
        with vendor_store.connect(self.database_url) as db:
            vendor_id = db.execute("""
                INSERT INTO vendors (name, company_name, contact_email, email_key, category, extra_fields,
                                     source_file_id, source_url, source_sheet, source_row)
                VALUES ('Sam', %s, %s, %s, 'Pump equipment', '[]', %s, 'https://example.invalid', 'Vendors', 4)
                RETURNING id
            """, (company, email, email, seed_demo_vendors.SOURCE.file_id)).fetchone()["id"]
        saved = self.client.put(f"/api/vendors/{vendor_id}/profile", json={
            "price_band_low": low, "price_band_high": low + 60, "lead_time_days": 50, "warranty_months": 12})
        self.assertEqual(saved.status_code, 200, saved.text)
        return vendor_id

    def test_imported_invalid_vendor_replies_locally_without_gmail_and_recovers_existing_send(self):
        revision = self.approve(self.make_draft(30))
        vendor_id = self.add_seeded_vendor("Imported Demo Supplier", 940)
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE vendors SET source_file_id = 'imported-sheet' WHERE id = %s", (vendor_id,))
        rfq = self.post(f"{self.base}/rfqs", {"subject": "Demo RFQ", "vendor_id": vendor_id, "item_id": self.item_id})
        path = f"{self.base}/rfqs/{rfq['id']}"
        self.post(path + "/draft", {"revision_ids": [revision["id"]]}, 202)
        self.assertTrue(project_worker.run_once(self.database_url))
        draft = self.get(path)["drafts"][0]
        with patch("backend.project_mail.gmail_account", side_effect=AssertionError("Local vendors need no Gmail")):
            pending = self.post(f"{self.base}/drafts/{draft['id']}/send", {"edit_version": draft["edit_version"]}, 202)

        # Re-create the state from before imported .invalid addresses used the local simulator.
        with vendor_store.connect(self.database_url) as db:
            delivery = db.execute("""
                UPDATE project_deliveries SET status = 'sending', account = 'buyer@gmail.com', attempted_at = now()
                WHERE id = %s RETURNING *
            """, (pending["id"],)).fetchone()
        delivery["project_id"] = rfq["project_id"]
        with patch("backend.vendor_simulator.is_local", return_value=False):
            project_outreach.confirm_delivery(self.database_url, delivery,
                                              {"provider_id": "old-gmail-send", "thread_id": "old-gmail-thread"})
        self.assertEqual(project_outreach.recover_local_replies(self.database_url), 1)
        self.assertEqual(project_outreach.recover_local_replies(self.database_url), 0)
        with patch("backend.project_worker.model_result", side_effect=AssertionError("Local reply needs no model")):
            while project_worker.run_once(self.database_url):
                pass
        detail = self.get(path)
        self.assertIsNone(detail["rfq"]["gmail_thread_id"])
        inbound, = [message for message in detail["messages"] if message["direction"] == "inbound"]
        self.assertIn("Unit price:", inbound["body"])
        self.assertEqual(detail["reply_reviews"][0]["status"], "succeeded")

    def test_negotiation_agent_follows_scenarios_within_guardrails(self):
        revision = self.approve(self.make_draft(30))
        requirement = revision["requirements"][0]
        with vendor_store.connect(self.database_url) as db:
            today = db.execute("SELECT current_date AS today").fetchone()["today"]
        self.assertEqual(self.client.put(f"{self.base}/items/{self.item_id}/targets", json={
            "target_unit_price": 900, "walk_away_unit_price": 1000, "min_warranty_months": 18,
            "need_by": (today + timedelta(days=60)).isoformat(),
        }).status_code, 200)
        scenarios = {"Cooperative Pumps": "cooperative", "Gap Pumps": "spec_gap", "Firm Pumps": "firm_on_price",
                     "Leaky Pumps": "cooperative"}
        vendors = {name: self.add_seeded_vendor(name, 940) for name in scenarios}
        account = "buyer@gmail.com"

        def fake_model(schema, instructions, inputs):
            if schema is project_worker.VendorSelection:
                return project_worker.VendorSelection(vendors=[project_worker.SelectedVendor(
                    vendor_id=vendor_id, reason="Supplies pumps", fit="strong", requirements=[],
                    evidence=[project_worker.VendorEvidence(label="Source category", excerpt="Pump equipment")],
                ) for vendor_id in vendors.values()])
            if schema is project_worker.FollowupText:
                return project_worker.FollowupText(body="Thank you for getting in touch with us.")
            if schema is project_worker.EvidenceReplyAnalysis:
                text = inputs["reply"][0]["text"]
                topics = {"Unit price": "price", "Lead time": "delivery", "Warranty": "warranty",
                          "Quote valid for": "validity"}
                facts = []
                for line in (line.removeprefix("- ") for line in text.splitlines()):
                    label, _, rest = line.partition(": ")
                    if label in topics:
                        facts.append(EvidenceFact(item_id=self.item_id, topic=topics[label], requirement_id=None,
                                                  status="confirmed", information=line, source=0, excerpt=line))
                    elif label == requirement["text"]:
                        facts.append(EvidenceFact(
                            item_id=self.item_id, topic="requirement", requirement_id=requirement["id"],
                            status="confirmed" if rest == "Confirmed." else "exception", information=line, source=0,
                            excerpt=line))
                return project_worker.EvidenceReplyAnalysis(summary=text[:200], facts=[], questions=[], evidence=facts)
            if schema is project_worker.NegotiationDraft:
                plan, terms = inputs["plan"], inputs["plan"]["proposed_terms"]
                body = f"Dear {inputs['vendor_contact']},\n\n"
                if plan["action"] == "counter":
                    body += (f"Thank you. We propose {terms['currency']} {terms['unit_price']} per unit, "
                             f"{terms['lead_time_days']} days from order and {terms['warranty_months']} months warranty.")
                    if inputs["vendor"] == "Leaky Pumps":
                        body += " Our target price is GBP 900."
                elif plan["action"] == "accept":
                    body += (f"We accept {terms['currency']} {terms['unit_price']} per unit, subject to contract and "
                             "internal approval.")
                elif plan["action"] == "ask":
                    body += "\n".join(plan["questions"])
                else:
                    body += "Thank you for your time. We will not proceed on this occasion."
                return project_worker.NegotiationDraft(
                    action=plan["action"], proposed_terms=project_worker.ProposedTerms(**terms) if terms else None,
                    questions=plan["questions"], email_body=body + "\n\nGMT procurement team",
                    rationale="; ".join(plan["reasons"]), cited_fact_ids=list(range(len(inputs["facts"]))))
            raise AssertionError(f"Unexpected model call for {schema.__name__}")

        def pump(*, runs=True):
            with (patch.dict(os.environ, {"OPENAI_API_KEY": "test"}),
                  patch("backend.project_worker.model_result", side_effect=fake_model),
                  patch("backend.project_mail.gmail_account", return_value=account),
                  patch("backend.project_mail.send_message", side_effect=AssertionError("Seeded vendors use no Gmail"))):
                for _ in range(300):
                    if not (project_outreach.process_delivery(self.database_url, account)
                            or (runs and project_worker.run_once(self.database_url))):
                        return
            self.fail("The negotiation did not settle.")

        self.post(f"{self.base}/items/{self.item_id}/match-vendors", status=202)
        pump()
        with patch("backend.project_mail.gmail_account", return_value=account):
            self.assertEqual(len(self.post(f"{self.base}/items/{self.item_id}/send-drafts", {}, 202)["queued"]), 4)
        pump(runs=False)  # deliver the RFQs and open negotiations, but hold the vendor replies
        rfqs = {}
        with vendor_store.connect(self.database_url) as db:
            for name, vendor_id in vendors.items():
                rfqs[name] = db.execute("SELECT id FROM project_rfqs WHERE vendor_id = %s",
                                        (vendor_id,)).fetchone()["id"]
        for name, scenario in scenarios.items():
            pinned = self.client.put(f"{self.base}/rfqs/{rfqs[name]}/simulation", json={"scenario": scenario, "seed": 7})
            self.assertEqual(pinned.status_code, 200, pinned.text)
        self.assertEqual(self.client.put(f"{self.base}/rfqs/{rfqs['Gap Pumps']}/simulation", json={"scenario": "x"},
                                         headers={"X-Sotant-Persona": "legal"}).status_code, 403)
        with vendor_store.connect(self.database_url) as db:
            db.execute("""
                UPDATE vendor_sim_profiles SET list_unit_price = 1100, floor_unit_price = 1050, rounds_to_final = 1
                WHERE rfq_id = %s
            """, (rfqs["Firm Pumps"],))
        pump()

        def negotiation(name):
            details = self.get(f"{self.base}/rfqs/{rfqs[name]}")
            return details, details["negotiations"][0]

        details, cooperative = negotiation("Cooperative Pumps")
        self.assertEqual(cooperative["status"], "agreed")
        self.assertLessEqual(cooperative["round"], 4)
        self.assertTrue(all(turn["auto_sent"] for turn in cooperative["turns"]))
        self.assertEqual(cooperative["turns"][-1]["action"], "accept")
        self.assertEqual(cooperative["simulated_scenario"], "cooperative")
        outbound = [message["body"] for message in details["messages"] if message["direction"] == "outbound"]
        self.assertEqual([turn["draft_body"] for turn in cooperative["turns"]], outbound[1:])
        offer = next(entry for entry in self.get(self.base)["offers"] if entry["id"] == cooperative["agreed_offer_id"])
        self.assertLessEqual(Decimal(offer["price"]), Decimal(1000))
        self.assertIn("Unit price:", offer["comparison_terms"]["price"]["evidence"])
        self.assertEqual(offer["assessments"], [{"requirement_id": requirement["id"], "status": "meets",
                                                 "excerpt": f"{requirement['text']}: Confirmed."}])
        self.assertIn("subject to contract", offer["notes"])

        _, gap = negotiation("Gap Pumps")
        self.assertEqual(gap["status"], "awaiting_officer")
        self.assertEqual([turn["action"] for turn in gap["turns"]], ["escalate"])
        self.assertIn("mandatory requirement", gap["escalation_reason"])

        _, firm = negotiation("Firm Pumps")
        self.assertEqual(firm["status"], "awaiting_officer")
        self.assertEqual([turn["action"] for turn in firm["turns"]], ["counter", "escalate"])
        self.assertIsNone(firm["agreed_offer_id"])
        ended = self.post(f"{self.base}/negotiations/{firm['id']}/end", {}, status=200)
        self.assertEqual(ended["status"], "walked_away")

        details, leaky = negotiation("Leaky Pumps")
        self.assertEqual(leaky["status"], "awaiting_officer")
        blocked = leaky["turns"][-1]
        self.assertFalse(blocked["auto_sent"])
        self.assertEqual(blocked["draft_status"], "ready")
        self.assertEqual([check["check"] for check in blocked["guardrail_results"] if not check["passed"]], ["Disclosure"])
        self.assertIn("Disclosure", leaky["escalation_reason"])
        self.assertFalse(any("target price" in message["body"] for message in details["messages"]))

        # Dom fixes the draft and sends it; the agent picks up again from the vendor's answer.
        draft_path = f"{self.base}/drafts/{blocked['draft_id']}"
        edited = self.client.put(draft_path, json={
            "subject": blocked["draft_subject"], "body": blocked["draft_body"].replace(" Our target price is GBP 900.", ""),
            "edit_version": blocked["draft_edit_version"]})
        self.assertEqual(edited.status_code, 200, edited.text)
        with patch("backend.project_mail.gmail_account", return_value=account):
            self.post(f"{draft_path}/send", {"edit_version": edited.json()["edit_version"]}, 202)
        self.assertEqual(negotiation("Leaky Pumps")[1]["status"], "awaiting_vendor")
        self.post(f"{self.base}/negotiations/{leaky['id']}/pause", {}, 200)
        pump()
        _, leaky = negotiation("Leaky Pumps")
        self.assertEqual(leaky["status"], "awaiting_officer")
        self.assertIn("paused", leaky["escalation_reason"])
        self.assertEqual(self.client.put(f"{self.base}/negotiations/{leaky['id']}/limits", json={
            "target_unit_price": 1200, "walk_away_unit_price": 1000}).status_code, 422)
        self.assertEqual(self.client.post(f"{self.base}/negotiations/{cooperative['id']}/pause").status_code, 409)

        self.post(f"{self.base}/negotiations/{leaky['id']}/resume", {}, 200)
        self.assertFalse(negotiation("Leaky Pumps")[1]["paused"])
        self.assertEqual({n["kind"] for n in self.get("/api/inbox")["items"]}, {"agreed", "escalated"})
        decision = self.get(f"{self.base}/items/{self.item_id}/decision-package")["decision"]
        candidate = next(row for row in decision["candidates"] if row["offer_id"] == offer["id"])
        self.assertEqual(candidate["agreed_terms"], cooperative["agreed_terms"])
        self.assertTrue(candidate["term_sources"]["unit_price"]["message_id"])
        selected = self.post(f"{self.base}/offers/{offer['id']}/select", {"rationale": "Agreed within limits."})
        contract_path = f"{self.base}/contracts/{selected['contract_id']}"
        terms = self.get(contract_path)["terms"]
        self.assertEqual(terms["validity_days"], cooperative["agreed_terms"]["validity_days"])
        self.assertEqual(terms["sources"], candidate["term_sources"])
        self.assertEqual(terms["warranty_months"], cooperative["agreed_terms"]["warranty_months"])
        self.assertTrue(negotiation("Leaky Pumps")[1]["paused"])
        self.assertEqual(self.get("/api/inbox", "legal")["unread"], 1)
        self.assertEqual(len([n for n in self.get("/api/inbox")["items"] if n["kind"] == "regret"]), 3)
        regret = next(d for d in negotiation("Leaky Pumps")[0]["drafts"] if d["kind"] == "regret")
        self.assertEqual(regret["status"], "ready")
        self.assertIsNone(regret["delivery_status"])
        self.post(contract_path + "/draft", {}, 202, "legal")
        pump()
        contract = self.get(contract_path)
        self.assertIn(cooperative["agreed_terms"]["unit_price"], contract["body_markdown"])
        self.assertIn("Schedule 2", contract["body_markdown"])
        with patch("backend.project_mail.gmail_account", return_value=account):
            self.post(f"{self.base}/drafts/{regret['id']}/send", {"edit_version": 1}, 202)
        pump()
        self.assertEqual(negotiation("Leaky Pumps")[0]["messages"][-1]["body"], regret["body"])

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
        # Simulate downstream signature to exercise the existing pack exporter.
        with vendor_store.connect(self.database_url) as db:
            db.execute("UPDATE contracts SET status = 'signed', signed_at = now(), signed_by_name = 'Avery'")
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
        message = {"provider_id": "gmail-message", "direction": "inbound", "sender": "pumps@example.com",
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
        result = project_worker.ExtractedSpecs(items=[project_worker.ExtractedItem(commercial_terms=[],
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
        extracted = project_worker.ExtractedSpecs(items=[project_worker.ExtractedItem(commercial_terms=[],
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
            self.assertEqual(initial["To"], "pumps@example.com")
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
        reply = {"provider_id": "reply", "direction": "inbound", "sender": "pumps@example.com",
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
        # An agent-selected RFQ is negotiated rather than answered with a clarification draft.
        self.assertNotIn("reply_follow_up", [draft["kind"] for draft in updated["drafts"]])
        ask = project_worker.NegotiationDraft(
            action="ask", proposed_terms=None, questions=["What warranty comes with the pump?"],
            email_body="Hello,\n\nWhat warranty comes with the pump?\n\nGMT procurement team",
            rationale="The warranty is missing.", cited_fact_ids=[])
        with patch("backend.project_worker.model_result", return_value=ask):
            self.assertTrue(project_worker.run_once(self.database_url))
        updated = self.get(path)
        self.assertEqual(updated["drafts"][0]["kind"], "negotiation")
        self.assertIn("What warranty", updated["drafts"][0]["body"])
        negotiation, = updated["negotiations"]
        self.assertEqual(negotiation["status"], "awaiting_officer")
        self.assertEqual([check["check"] for check in negotiation["turns"][0]["guardrail_results"] if not check["passed"]],
                         ["Recipient"])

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
            return schema(items=[project_worker.ExtractedItem(commercial_terms=[],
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
                **original, "provider_id": "reply", "direction": "inbound", "sender": "pumps@example.com",
                "body": "We can quote.", "sent_at": datetime.now(UTC), "internet_message_id": "<reply@example.invalid>",
            }]
            with patch("backend.project_mail.send_message") as send_mail:
                self.assertTrue(project_outreach.process_delivery(self.database_url, account))
                send_mail.assert_not_called()
        self.assertEqual(self.get(path)["reminder"]["status"], "cancelled")
