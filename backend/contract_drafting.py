"""Deterministic supply agreement drafting. Only the approved snapshot supplies variable content."""
import re
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import reportlab
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate

TEMPLATE = Path(__file__).with_name("contract_templates") / "supply_agreement.md"
STANDARD_WARRANTY_MONTHS = 12
UNKNOWN = "Not stated"
FIELDS = {
    "quantity": "Quantity", "unit_price": "Unit price", "total": "Total price",
    "delivery": "Delivery", "warranty": "Warranty", "validity": "Quote validity",
}


def snapshot(project: dict, item: dict, offer: dict, today: date) -> dict:
    comparison = offer["comparison_terms"]
    price = comparison.get("price") or {}
    delivery = comparison.get("delivery") or {}
    warranty = comparison.get("warranty") or {}
    agreed = offer["agreed_terms"] or {}
    quantity = item["quantity"]
    match = re.fullmatch(r"(\d{1,12}(?:\.\d{1,6})?)\s*(?:[a-zA-Z]+)?", quantity.strip())
    units = Decimal(match[1]) if match else None
    amount = Decimal(str(price["amount"])) if price else None
    unit_price = amount if price.get("basis") == "unit_price" else None
    total = amount if price.get("basis") == "item_total" else None
    if units and unit_price is not None:
        total = unit_price * units
    elif units and total is not None:
        # Don't round a quoted total into an inconsistent price per unit.
        derived = total / units
        if derived.as_tuple().exponent >= -4 and derived * units == total:
            unit_price = derived

    quote = {"message_id": offer["message_id"], "document_version_id": offer["document_version_id"],
             "page": offer["document_page"], "excerpt": offer["excerpt"]}
    sources = dict(offer["term_sources"] or {})
    for key, term in (("unit_price", price), ("lead_time_days", delivery), ("warranty_months", warranty)):
        if term:
            sources.setdefault(key, {**quote, "excerpt": term["evidence"]})
    confirmations = offer["confirmations"] or {
        entry["requirement_id"]: {**quote, "excerpt": entry["excerpt"], "status": "confirmed"}
        for entry in offer["assessments"] if entry["status"] == "meets"
    }
    return {
        "buyer": "GMT", "project": project["name"], "vendor": offer["company_name"],
        "vendor_id": offer["vendor_id"], "item": item["name"], "item_id": item["id"],
        "offer_id": offer["id"], "rfq_id": offer["rfq_id"], "revision_id": offer["revision_id"],
        "revision_number": offer["revision_number"], "requirements": offer["requirements"],
        "quantity": quantity, "currency": price.get("currency") or offer["currency"],
        "price_basis": price.get("basis"),
        "unit_price": None if unit_price is None else str(unit_price),
        "total": None if total is None else str(total), "quoted_price": offer["price"],
        "delivery_date": delivery.get("date"), "lead_time_days": delivery.get("days"),
        "quoted_delivery": offer["lead_time"], "warranty_months": warranty.get("months"),
        "coverage": warranty.get("coverage"), "validity_days": agreed.get("validity_days"),
        "need_by": item["need_by"].isoformat() if item["need_by"] else None,
        "request_date": today.isoformat(), "governing_law": "England and Wales",
        "sources": sources, "quote": quote, "confirmations": confirmations,
    }


def flags(terms: dict) -> list[str]:
    notes = []
    months = terms["warranty_months"]
    if months is not None and months < STANDARD_WARRANTY_MONTHS:
        notes.append(f"Warranty is {months} months, below the {STANDARD_WARRANTY_MONTHS}-month template standard.")
    for index, requirement in enumerate(terms["requirements"], 1):
        source = terms["confirmations"].get(requirement["id"], {})
        if source.get("status") == "confirmed" and not (
            source.get("attachment") or source.get("attachment_id") or source.get("document_version_id")
        ):
            notes.append(f"Schedule 1, requirement {index} has email confirmation only. Check the datasheet.")
    due = date.fromisoformat(terms["delivery_date"]) if terms["delivery_date"] else None
    if due is None and terms["lead_time_days"] is not None:
        due = date.fromisoformat(terms["request_date"]) + timedelta(days=terms["lead_time_days"])
    if due and terms["need_by"] and (date.fromisoformat(terms["need_by"]) - due).days <= 14:
        basis = "" if terms["delivery_date"] else " assuming an order on the request date"
        notes.append(f"Delivery on {due}{basis} leaves at most 14 days before need-by ({terms['need_by']}).")
    return notes


def citation(source: dict) -> str:
    parts = []
    if source.get("message_id"):
        parts.append(f"message {source['message_id']}")
    if source.get("document_version_id"):
        parts.append(f"PDF version ID {source['document_version_id']}")
    if source.get("attachment"):
        parts.append(source["attachment"])
    if source.get("page"):
        parts.append(f"page {source['page']}")
    if source.get("excerpt"):
        parts.append(f"“{source['excerpt']}”")
    return " · ".join(parts)


def commercial_fields(terms: dict) -> dict:
    def money(key: str) -> str:
        if terms[key] is None:
            return UNKNOWN
        value = Decimal(terms[key])
        amount = f"{value:.2f}" if value == round(value, 2) else f"{value:f}"
        return f"{terms['currency']} {amount}"

    days = terms["lead_time_days"]
    months = terms["warranty_months"]
    validity = terms["validity_days"]
    return {
        "quantity": terms["quantity"] or UNKNOWN, "unit_price": money("unit_price"), "total": money("total"),
        "delivery": terms["delivery_date"] or (f"{days} days from order" if days is not None else
                                               terms["quoted_delivery"] or UNKNOWN),
        "warranty": f"{months} months · {terms['coverage']}" if months is not None else UNKNOWN,
        "validity": f"{validity} days" if validity is not None else UNKNOWN,
    }


def draft(terms: dict) -> str:
    fields = commercial_fields(terms)
    requirements = "\n\n".join(
        f"- {'Mandatory' if entry['mandatory'] else 'Preference'} · {entry['text']}"
        for entry in terms["requirements"]
    )
    sources = terms["sources"]
    price = citation(sources.get("unit_price", terms["quote"]))
    references = {
        "quantity": f"Project item {terms['item_id']}",
        "unit_price": ("Total ÷ quantity · " if terms["price_basis"] == "item_total" else "") + price,
        "total": ("Unit price × quantity · " if terms["price_basis"] == "unit_price" else "") + price,
        "delivery": citation(sources.get("lead_time_days", terms["quote"])),
        "warranty": citation(sources.get("warranty_months", terms["quote"])),
        "validity": citation(sources.get("validity_days", terms["quote"])),
    }
    rows = [f"- {label}: {fields[key]}" + (f"\nSource · {references[key]}" if fields[key] != UNKNOWN else "")
            for key, label in FIELDS.items()]
    if terms["quoted_price"] and fields["unit_price"] == fields["total"] == UNKNOWN:
        rows.append(f"- Quoted price (basis unconfirmed): {terms['currency']} {terms['quoted_price']}\nSource · {price}")
    return TEMPLATE.read_text(encoding="utf-8").format_map({
        **terms, **fields, "requirements": requirements, "commercial": "\n\n".join(rows),
    }).strip()


def matches_snapshot(body: str, terms: dict) -> bool:
    # Allow prose changes. Keep every commercial field in its original role, including units,
    # and reject new, missing or altered figures elsewhere (even if the value appears in a citation).
    expected = draft(terms)
    figures = re.compile(r"[+\-−]?\d+(?:[.,/:-]\d+)*")
    if figures.findall(body) != figures.findall(expected):
        return False
    labels = tuple(label + ":" for label in FIELDS.values())

    def protected_lines(text: str) -> list[str]:
        return [line.strip() for line in text.splitlines() if line.lstrip("- ").startswith(labels)
                or line.startswith(("- Mandatory ·", "- Preference ·", "- Quoted price"))]

    return protected_lines(body) == protected_lines(expected)


FONT_DIR = Path(reportlab.__file__).parent / "fonts"
pdfmetrics.registerFont(TTFont("Vera", str(FONT_DIR / "Vera.ttf")))
pdfmetrics.registerFont(TTFont("VeraBold", str(FONT_DIR / "VeraBd.ttf")))


def render_pdf(body: str, contract_id: int, version: int, *, executed: bool = False) -> bytes:
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, leftMargin=52, rightMargin=52, topMargin=64, bottomMargin=60,
                            title=f"Supply agreement {contract_id} · v{version}", author="Sotant")
    normal = ParagraphStyle("body", fontName="Vera", fontSize=10, leading=14, spaceAfter=5,
                            textColor=HexColor("#203239"))
    heading = ParagraphStyle("heading", parent=normal, fontName="VeraBold", fontSize=13, leading=18,
                             textColor=HexColor("#126455"), spaceBefore=11, keepWithNext=True)
    title = ParagraphStyle("title", parent=heading, fontSize=23, leading=29)
    source = ParagraphStyle("source", parent=normal, fontSize=8.5, leading=12, leftIndent=12,
                            textColor=HexColor("#486166"), spaceAfter=7)

    def frame(canvas, document):
        canvas.setFillColor(HexColor("#126455"))
        canvas.setFont("VeraBold", 9)
        canvas.drawString(58, A4[1] - 42, "SOTANT   /   SUPPLY AGREEMENT")
        canvas.setFont("Vera", 9)
        canvas.drawRightString(A4[0] - 58, A4[1] - 42, f"Contract {contract_id}   /   Version {version}")
        footer = "Executed in the vendor simulation" if executed else "Subject to internal approval and signature"
        canvas.drawString(58, 35, footer)
        canvas.drawRightString(A4[0] - 58, 35, "Signature page" if executed else f"Page {document.page}")

    story = []
    schedule_start = None
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        style = normal
        if line.startswith("# "):
            line, style = line[2:], title
        elif line.startswith("## "):
            if line.startswith("## Schedule 2"):
                schedule_start = len(story)
            line, style = line[3:], heading
        elif line.startswith("Source ·"):
            style = source
        elif line.startswith("- "):
            line = "•  " + line[2:]
        paragraph = Paragraph(escape(line), style)
        if line.startswith("•  ") and any(line.startswith(f"•  {label}:") for label in FIELDS.values()):
            paragraph.keepWithNext = True
        story.append(paragraph)
    if schedule_start is not None:
        story[schedule_start:] = [KeepTogether(story[schedule_start:])]
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return output.getvalue()
