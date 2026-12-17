"""Commercial vendor profiles from rolodex columns.

A profile holds a supplier's typical price band, standard warranty, typical lead time, certifications, capabilities
and region. Values are parsed from familiar column headings; anything unreadable stays unknown rather than guessed.
"""
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict, Field

from agents.vendor_import import PRODUCT_HEADINGS, normalize_heading

PRICE_HEADINGS = {
    "price", "price band", "price range", "typical price", "indicative price", "unit price", "unit price range",
    "typical unit price", "price per unit",
}
WARRANTY_HEADINGS = {"warranty", "standard warranty", "warranty months", "warranty period", "typical warranty"}
LEAD_TIME_HEADINGS = {
    "lead time", "typical lead time", "lead time days", "delivery time", "delivery lead time", "typical delivery",
}
CERTIFICATION_HEADINGS = {"certification", "certifications", "accreditations", "standards", "approvals"}
REGION_HEADINGS = {"region", "location", "country", "service area", "service region", "coverage"}
CAPABILITY_HEADINGS = PRODUCT_HEADINGS | {"capability", "technical specifications"}
CURRENCY_SYMBOLS = {"£": "GBP", "€": "EUR", "$": "USD"}
NUMBER = r"(\d[\d,]*(?:\.\d+)?)\s*(k|m)?"
UNIT_DAYS = {"day": 1, "days": 1, "week": 7, "weeks": 7, "wk": 7, "wks": 7, "month": 30, "months": 30, "mo": 30}
UNIT_MONTHS = {"month": 1, "months": 1, "mo": 1, "mos": 1, "year": 12, "years": 12, "yr": 12, "yrs": 12}


class VendorProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capabilities: str = Field(default="", max_length=4_000)
    certifications: list[str] = Field(default_factory=list, max_length=40)
    price_band_low: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    price_band_high: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    currency: str = Field(default="GBP", pattern=r"^[A-Z]{3}$")
    warranty_months: int | None = Field(default=None, ge=0, le=1200)
    lead_time_days: int | None = Field(default=None, ge=0, le=3650)
    region: str = Field(default="", max_length=200)

    def is_empty(self) -> bool:
        return self == VendorProfile()


def _amount(number: str, suffix: str | None) -> Decimal | None:
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None
    return value * {"k": 1_000, "m": 1_000_000}.get((suffix or "").casefold(), 1)


def parse_price(text: str) -> tuple[Decimal | None, Decimal | None, str | None]:
    """'GBP 12,000 - 18,000', '£12k–£18k' or '9500' → (low, high, currency)."""
    currency = next((code for symbol, code in CURRENCY_SYMBOLS.items() if symbol in text), None)
    if code := re.search(r"\b([A-Z]{3})\b", text.upper()):
        if code[1] in {"GBP", "EUR", "USD"}:
            currency = code[1]
    amounts = [_amount(number, suffix) for number, suffix in re.findall(NUMBER, text, flags=re.IGNORECASE)]
    amounts = [value for value in amounts if value is not None][:2]
    if not amounts:
        return None, None, currency
    return min(amounts), max(amounts), currency


def _duration(text: str, units: dict[str, int], default_unit: str | None) -> int | None:
    """'6-8 weeks' reads the upper bound, the conservative promise. A bare number takes the heading's unit."""
    match = re.search(r"(\d+(?:\.\d+)?)(?:\s*(?:-|–|to)\s*(\d+(?:\.\d+)?))?\s*([a-z]*)", text.casefold())
    if not match:
        return None
    unit = match[3] or default_unit
    if unit not in units:
        return None
    return int(Decimal(match[2] or match[1]) * units[unit])


def parse_lead_time_days(text: str, default_unit: str | None = None) -> int | None:
    return _duration(text, UNIT_DAYS, default_unit)


def parse_warranty_months(text: str, default_unit: str | None = None) -> int | None:
    return _duration(text, UNIT_MONTHS, default_unit)


def heading_unit(heading: str, units: dict[str, int]) -> str | None:
    """A bare number is read only when the heading names its unit, as in 'Warranty months'."""
    return next((word for word in heading.split() if word in units), None)


def profile_from_fields(fields: Iterable[tuple[str, object]]) -> VendorProfile:
    values: dict = {}
    capabilities: list[str] = []
    for header, raw in fields:
        if raw is None or not str(raw).strip():
            continue
        heading, text = normalize_heading(header), str(raw).strip()
        if heading in PRICE_HEADINGS and "price_band_low" not in values:
            low, high, currency = parse_price(text)
            if low is not None:
                values.update(price_band_low=low.quantize(Decimal("0.01")), price_band_high=high.quantize(Decimal("0.01")))
                if currency:
                    values["currency"] = currency
        elif heading in WARRANTY_HEADINGS and "warranty_months" not in values:
            if (months := parse_warranty_months(text, heading_unit(heading, UNIT_MONTHS))) is not None:
                values["warranty_months"] = min(months, 1200)
        elif heading in LEAD_TIME_HEADINGS and "lead_time_days" not in values:
            if (days := parse_lead_time_days(text, heading_unit(heading, UNIT_DAYS))) is not None:
                values["lead_time_days"] = min(days, 3650)
        elif heading in CERTIFICATION_HEADINGS and "certifications" not in values:
            values["certifications"] = [entry.strip()[:100] for entry in re.split(r"[,;/|\n]", text) if entry.strip()][:40]
        elif heading in REGION_HEADINGS and "region" not in values:
            values["region"] = text[:200]
        elif heading in CAPABILITY_HEADINGS:
            capabilities.append(text)
    if capabilities:
        values["capabilities"] = "; ".join(capabilities)[:4_000]
    return VendorProfile(**values)


def merge_profiles(profiles: Iterable[VendorProfile]) -> VendorProfile:
    """One profile per supplier: the first known value of each field wins."""
    merged: dict = {}
    for profile in profiles:
        for key, value in profile.model_dump().items():
            if key == "currency":
                continue
            if key not in merged and value not in (None, "", []):
                merged[key] = value
                if key == "price_band_low":
                    merged["currency"] = profile.currency
    return VendorProfile(**merged)
