import json
import re
from dataclasses import dataclass

from agents.vendor_import import PRODUCT_HEADINGS, normalize_heading


CAPABILITY_FIELDS = PRODUCT_HEADINGS | {
    "capability", "capabilities", "certification", "certifications", "service area", "service region",
    "coverage", "equipment", "technical specifications", "product range",
}
EQUIPMENT_ALIASES = (
    ("non return valve", "check valve", "one way valve"),
    ("variable frequency drive", "variable speed drive", "frequency inverter", "vfd", "vsd"),
    ("progressive cavity pump", "eccentric screw pump", "single screw pump"),
    ("plate heat exchanger", "plate and frame exchanger"),
    ("anaerobic digester", "biogas digester"),
    ("pressure relief valve", "overpressure valve", "safety relief valve"),
)


def words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]{3,}", normalize_heading(text))) - {
        "and", "the", "for", "with", "must", "shall", "minimum", "maximum", "from", "each", "required",
    }


def equipment_matches(text: str) -> set[int]:
    normalized = f" {normalize_heading(text)} "
    return {index for index, aliases in enumerate(EQUIPMENT_ALIASES)
            if any(f" {alias} " in normalized or f" {alias}s " in normalized for alias in aliases)}


def item_terms(item: dict) -> tuple[set[str], set[int]]:
    text = " ".join([item["item_name"], json.dumps(item.get("attributes", {}), ensure_ascii=False),
                     *(entry["text"] for entry in item["requirements"])])
    return words(text), equipment_matches(text)


@dataclass
class Candidate:
    vendor: dict
    fields: dict[str, str]
    overlap: int
    equipment_overlap: int

    def priority(self) -> tuple[int, int, int]:
        return -self.equipment_overlap, -self.overlap, self.vendor["id"]

    def snapshot(self) -> dict:
        return {"vendor_id": self.vendor["id"], "supplier_id": self.vendor["supplier_id"],
                "keyword_overlap": self.overlap, "equipment_overlap": self.equipment_overlap}


def retrieve_vendors(vendors: list[dict], item: dict) -> list[Candidate]:
    terms, equipment = item_terms(item)
    by_supplier = {}
    for vendor in vendors:
        fields = {label: value[:800] for label, value in (
            ("Source category", vendor["category"]), ("Suggested category", vendor["suggested_category"]),
        ) if value}
        for entry in vendor["extra_fields"]:
            if entry["value"] is not None and normalize_heading(entry["header"]) in CAPABILITY_FIELDS:
                fields.setdefault(entry["header"], str(entry["value"])[:800])
        if vendor.get("profile_source") == "manual":
            # Officer edits to a profile are evidence too; imported profiles repeat the source columns above.
            for label, value in (("Capabilities (profile)", vendor.get("profile_capabilities")),
                                 ("Certifications (profile)", ", ".join(vendor.get("profile_certifications") or []))):
                if value:
                    fields[label] = value[:800]
        if not fields:
            continue
        catalog = " ".join(fields.values())
        candidate = Candidate(vendor, fields, len(terms & words(catalog + " " + vendor["company_name"])),
                              len(equipment & equipment_matches(catalog)))
        supplier_id = vendor["supplier_id"]
        incumbent = by_supplier.get(supplier_id)
        if incumbent is None or candidate.priority() < incumbent.priority():
            by_supplier[supplier_id] = candidate
    return sorted(by_supplier.values(), key=Candidate.priority)[:60]


def keyword_evidence(candidate: Candidate, terms: set[str], equipment: set[int]) -> list[dict]:
    return [{"label": label, "text": value} for label, value in candidate.fields.items()
            if (terms & words(value)) or (equipment & equipment_matches(value))]
