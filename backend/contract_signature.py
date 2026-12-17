"""Delivery and execution of an approved agreement in the demo vendor mailbox."""
from email.utils import getaddresses
from hashlib import sha256
from io import BytesIO

from psycopg import Connection
from pypdf import PdfWriter

from backend import contract_drafting as drafting
from backend import project_contracts as contracts
from backend import project_sourcing as sourcing
from backend import project_store as store
from backend.notifications import clear_contract_task
from backend.personas import PERSONAS
from backend.project_documents import save_pdf


def delivery_is_current(db: Connection, delivery: dict) -> bool:
    return db.execute("""
        SELECT 1 FROM contracts WHERE id = %s AND version = %s AND status = 'approved'
    """, (delivery["contract_id"], delivery["contract_version"])).fetchone() is not None


def confirm_delivery(db: Connection, record: dict, delivery: dict, message: dict, *, local: bool) -> None:
    contract = contracts.get_contract(db, record["project_id"], delivery["contract_id"])
    db.execute("UPDATE contracts SET status = 'sent', sent_at = %s WHERE id = %s",
               (message["sent_at"], contract["id"]))
    contracts.record_event(db, {**contract, "status": "sent"}, delivery["queued_by"])
    clear_contract_task(db, contract["id"], "legal")
    if local:
        sourcing.enqueue(db, record["project_id"], "vendor_reply",
                         {"delivery_id": delivery["id"], "contract_signature": True},
                         rfq_id=record["id"], run_key=f"signature-reply:{delivery['id']}")


def signature_context(db: Connection, delivery_id: int) -> dict | None:
    return db.execute("""
        SELECT d.id AS delivery_id, d.rfq_id, d.recipient, d.attempted_at, d.account,
               c.id AS contract_id, c.version, c.vendor_question_id, c.terms, c.project_id,
               v.name AS contact_name, p.scenario, p.seed
        FROM project_deliveries d JOIN contracts c ON c.id = d.contract_id
        JOIN project_rfqs r ON r.id = d.rfq_id JOIN vendors v ON v.id = r.vendor_id
        LEFT JOIN vendor_sim_profiles p ON p.rfq_id = r.id
        WHERE d.id = %s AND d.status = 'sent' AND c.status = 'sent' AND c.version = d.contract_version
    """, (delivery_id,)).fetchone()


def asks_question(context: dict) -> bool:
    digest = sha256(f"{context['seed']}:{context['contract_id']}".encode()).digest()
    return not context["vendor_question_id"] and int.from_bytes(digest[:8], "big") % 10 == 0


def reference(context: dict) -> str:
    return f"contract {context['contract_id']} version {context['version']}"


def simulated_reply(db: Connection, delivery_id: int) -> str | None:
    context = signature_context(db, delivery_id)
    if not context or context["scenario"] not in (None, "cooperative", "firm_on_price"):
        return None
    if asks_question(context):
        return (f"Question about {reference(context)}\n"
                "Could you confirm how the Buyer will notify us of an acceptance issue under Supply and acceptance?")
    name = " ".join((context["contact_name"] or "Demo Vendor Representative").split())[:200]
    return (f"We unconditionally accept {reference(context)}.\n"
            f"Signatory: {name}\nTitle: Sales Director")


def queue_reply(db: Connection, record: dict, message: dict, delivery_id: int) -> None:
    """Called with provenance from the local mailbox or the matched Gmail demo reply job."""
    target = db.execute("""
        SELECT c.item_id FROM contracts c JOIN project_deliveries d ON d.contract_id = c.id
        WHERE d.id = %s AND d.rfq_id = %s
    """, (delivery_id, record["id"])).fetchone()
    if target:
        sourcing.enqueue(db, record["project_id"], "analyze_reply",
                         {"message_id": message["id"], "signature_delivery_id": delivery_id, "items": [target]},
                         rfq_id=record["id"], run_key=f"signature-analysis:{message['id']}")


def analyze(db: Connection, run: dict) -> dict:
    inputs = run["input"]
    context = signature_context(db, inputs["signature_delivery_id"])
    if not context or context["rfq_id"] != run["rfq_id"]:
        return {}
    message = db.execute("""
        SELECT * FROM project_messages WHERE id = %s AND rfq_id = %s AND direction = 'inbound'
    """, (inputs["message_id"], run["rfq_id"])).fetchone()
    if (not message or message["sent_at"] < context["attempted_at"]
            or message["provider_account"] != context["account"]
            or [address.casefold() for _, address in getaddresses([message["sender"]])] != [context["recipient"].casefold()]):
        return {}
    lines = message["body"].strip().splitlines()
    if len(lines) == 2 and lines[0] == f"Question about {reference(context)}" and lines[1].endswith("?"):
        return {"question": lines[1], "message_id": message["id"]}
    if (len(lines) == 3 and lines[0] == f"We unconditionally accept {reference(context)}."
            and lines[1].startswith("Signatory: ") and lines[2].startswith("Title: ")):
        name, title = lines[1][11:].strip(), lines[2][7:].strip()
        if name and title:
            return {"name": name[:200], "title": title[:200], "message_id": message["id"]}
    return {}


def append_signature(content: bytes, contract: dict, result: dict, message: dict) -> bytes:
    lines = [
        "# Simulated vendor signature",
        f"Supplier · {contract['terms']['vendor']}",
        f"Signatory · {result['name']}",
        f"Title · {result['title']}",
        f"Accepted · {message['sent_at'].isoformat()}",
        f"Message ID · {message['provider_id']}",
    ]
    if message.get("internet_message_id"):
        lines.append(f"Internet Message-ID · {message['internet_message_id']}")
    signature_pdf = drafting.render_pdf("\n\n".join(lines), contract["id"], contract["version"], executed=True)
    writer = PdfWriter()
    writer.append(BytesIO(content))
    writer.append(BytesIO(signature_pdf))
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def apply_reply(db: Connection, run: dict, result: dict) -> str:
    context = signature_context(db, run["input"]["signature_delivery_id"])
    if not context:
        return "superseded"
    if not result:
        return "succeeded"
    contract = contracts.get_contract(db, context["project_id"], context["contract_id"])
    if result.get("question"):
        db.execute("UPDATE contracts SET vendor_question_id = %s WHERE id = %s",
                   (result["message_id"], contract["id"]))
        contracts.change_status(db, contract, "returned", "Vendor simulator", return_to="legal")
        contracts.contract_task(db, contract, "legal", "contract_question", "Vendor question")
        return "succeeded"
    message = db.execute("SELECT * FROM project_messages WHERE id = %s", (result["message_id"],)).fetchone()
    project_id = context["project_id"]
    original = store.document_version(db, project_id, contract["document_version_id"], content=True)
    document = save_pdf(db, project_id, original["title"], f"contract-{contract['id']}-signed.pdf",
                        append_signature(original["content"], contract, result, message), document_id=original["document_id"])
    db.execute("""
        UPDATE contracts SET status = 'signed', signed_at = %s, signed_by_name = %s,
            signature_message_id = %s, document_version_id = %s WHERE id = %s
    """, (message["sent_at"], result["name"], message["id"], document["id"], contract["id"]))
    db.execute("UPDATE project_items SET closed_at = %s WHERE id = %s", (message["sent_at"], contract["item_id"]))
    contracts.record_event(db, {**contract, "status": "signed"}, "Vendor simulator")
    for persona in PERSONAS:
        contracts.contract_task(db, contract, persona, "contract_signed", "Contract signed")
    return "succeeded"
