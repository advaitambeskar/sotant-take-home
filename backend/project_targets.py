"""Commercial targets per item: what the buyer aims for and the limits a negotiation may not cross.

Each value records where it came from in `targets_source`:
- officer: entered by the procurement officer, never overwritten automatically;
- spec: stated in the spec sheet, with the cited excerpt kept in `targets_evidence`;
- project_default: the project's default need-by date or minimum warranty;
- derived: the target price, set below the walk-away price by the project's target discount.
"""
from datetime import date
from decimal import Decimal

from fastapi import HTTPException
from psycopg import Connection
from psycopg.types.json import Jsonb

CENT = Decimal("0.01")
TARGET_FIELDS = ("target_unit_price", "walk_away_unit_price", "need_by", "min_warranty_months")


def spec_values(evidence: list[dict]) -> dict:
    """The latest cited spec value for each field."""
    values: dict = {}
    for entry in evidence:
        field, value = entry.get("field"), entry.get("value")
        if field == "need_by":
            values["need_by"] = date.fromisoformat(value)
        elif field == "unit_budget":
            values["walk_away_unit_price"] = Decimal(value).quantize(CENT)
            values["target_currency"] = entry.get("currency") or "GBP"
        elif field == "min_warranty_months":
            values["min_warranty_months"] = int(value)
    return values


def resolve(project: dict, item: dict) -> tuple[dict, dict]:
    """Fill every field not set by the officer from the spec, then project defaults, then the derived target."""
    sources = {key: value for key, value in item["targets_source"].items() if value == "officer"}
    values = {key: item[key] for key in TARGET_FIELDS}
    values["target_currency"] = item["target_currency"]
    for key, value in spec_values(item["targets_evidence"]).items():
        if key == "target_currency":
            if sources.get("walk_away_unit_price") != "officer":
                values[key] = value
        elif sources.get(key) != "officer":
            values[key], sources[key] = value, "spec"
    defaults = {"need_by": project["default_need_by"], "min_warranty_months": project["default_min_warranty_months"]}
    for key, default in defaults.items():
        if key not in sources:
            values[key] = default
            if default is not None:
                sources[key] = "project_default"
    if "walk_away_unit_price" not in sources:
        values["walk_away_unit_price"] = None
    if "target_unit_price" not in sources:
        walk_away = values["walk_away_unit_price"]
        values["target_unit_price"] = None if walk_away is None else (
            walk_away * (Decimal(100) - project["target_discount_pct"]) / Decimal(100)).quantize(CENT)
        if walk_away is not None:
            sources["target_unit_price"] = "derived"
    if (values["target_unit_price"] is not None and values["walk_away_unit_price"] is not None
            and values["target_unit_price"] > values["walk_away_unit_price"]):
        raise HTTPException(status_code=422, detail="The target price can't be above the walk-away price.")
    return values, sources


def apply(db: Connection, project: dict, item: dict) -> dict:
    from backend.project_negotiations import sync_item_limits  # imported late: negotiations import project modules

    values, sources = resolve(project, item)
    updated = db.execute("""
        UPDATE project_items SET target_unit_price = %s, walk_away_unit_price = %s, target_currency = %s,
            need_by = %s, min_warranty_months = %s, targets_source = %s
        WHERE id = %s RETURNING *
    """, (values["target_unit_price"], values["walk_away_unit_price"], values["target_currency"], values["need_by"],
          values["min_warranty_months"], Jsonb(sources), item["id"])).fetchone()
    sync_item_limits(db, item["id"])
    return updated


def record_spec(db: Connection, project: dict, item: dict, evidence: list[dict]) -> dict:
    item = db.execute("UPDATE project_items SET targets_evidence = %s WHERE id = %s RETURNING *",
                      (Jsonb(evidence), item["id"])).fetchone()
    return apply(db, project, item)


def set_by_officer(db: Connection, project: dict, item: dict, entered: dict) -> dict:
    """Entered values become the officer's. A field left empty falls back to the spec, defaults or derivation."""
    sources = {key: "officer" for key in TARGET_FIELDS if entered.get(key) is not None}
    item = db.execute("""
        UPDATE project_items SET target_unit_price = %s, walk_away_unit_price = %s, target_currency = %s,
            need_by = %s, min_warranty_months = %s, targets_source = %s
        WHERE id = %s RETURNING *
    """, (*(entered.get(key) for key in ("target_unit_price", "walk_away_unit_price")), entered["currency"],
          entered.get("need_by"), entered.get("min_warranty_months"), Jsonb(sources), item["id"])).fetchone()
    return apply(db, project, item)


def refresh_project(db: Connection, project: dict) -> None:
    for item in db.execute("SELECT * FROM project_items WHERE project_id = %s ORDER BY id", (project["id"],)).fetchall():
        apply(db, project, item)
