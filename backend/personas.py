"""Demo personas.

The app has no sign-in. A request names its persona in the X-Sotant-Persona header, and the server checks what that
persona may do. Requests without the header act as the procurement officer, which keeps the worker, the API docs and
older clients working unchanged. This is a role switcher for demos, not authentication.
"""
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request

PersonaId = Literal["procurement", "legal", "finance", "director"]
ApprovalStage = Literal["legal", "finance", "director"]
PERSONA_HEADER = "X-Sotant-Persona"
DEFAULT_PERSONA: PersonaId = "procurement"
READ_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Persona:
    id: PersonaId
    name: str
    role: str
    description: str
    permissions: frozenset[str]
    approval_stage: ApprovalStage | None = None

    @property
    def actor(self) -> str:
        return f"{self.name} ({self.role})"

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    def summary(self) -> dict:
        return {
            "id": self.id, "name": self.name, "role": self.role, "description": self.description,
            "permissions": sorted(self.permissions), "approval_stage": self.approval_stage,
        }


PERSONAS: dict[str, Persona] = {persona.id: persona for persona in (
    Persona("procurement", "Dom", "Procurement officer",
            "Imports specs and vendors, sends RFQs, records quotes and selects vendors.",
            frozenset({"procure"})),
    Persona("legal", "Terry", "Legal counsel",
            "Reviews the selected vendor's warranty, certification and contract terms.",
            frozenset({"approve_legal"}), "legal"),
    Persona("finance", "Sam", "Finance controller",
            "Sets project budgets and approves committed spend before payment.",
            frozenset({"approve_finance", "set_budget"}), "finance"),
    Persona("director", "Alex", "Operations director",
            "Gives final sign-off on purchases above the spend threshold.",
            frozenset({"approve_director"}), "director"),
)}


def current_persona(
    persona: Annotated[str | None, Header(alias=PERSONA_HEADER, include_in_schema=False)] = None,
) -> Persona:
    key = (persona or DEFAULT_PERSONA).strip().casefold()
    if key not in PERSONAS:
        raise HTTPException(status_code=400, detail=f"Unknown persona. Choose one of {', '.join(PERSONAS)}.")
    return PERSONAS[key]


CurrentPersona = Annotated[Persona, Depends(current_persona)]


def require(permission: str, persona: Persona, action: str) -> None:
    if not persona.can(permission):
        raise HTTPException(status_code=403, detail=f"{persona.actor} can't {action}. Switch persona to continue.")


def procurement_writes(request: Request, persona: CurrentPersona) -> None:
    """Router guard: anyone can read, only the procurement officer can change sourcing records."""
    if request.method not in READ_METHODS:
        require("procure", persona, "change sourcing records")


def director_threshold() -> Decimal:
    try:
        value = Decimal(os.getenv("DIRECTOR_APPROVAL_THRESHOLD_GBP", "").strip() or "50000")
    except InvalidOperation:
        value = Decimal("50000")
    return value if value.is_finite() and value >= 0 else Decimal("50000")


router = APIRouter(prefix="/api/personas", tags=["Personas"])


@router.get("")
def list_personas(persona: CurrentPersona) -> dict:
    return {
        "items": [entry.summary() for entry in PERSONAS.values()],
        "current": persona.id,
        "default": DEFAULT_PERSONA,
        "director_threshold": {"amount": director_threshold(), "currency": "GBP"},
    }
