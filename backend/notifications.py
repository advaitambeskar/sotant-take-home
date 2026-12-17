"""Persona-scoped handoffs."""
from fastapi import APIRouter
from psycopg import Connection

from backend.personas import CurrentPersona
from backend.project_store import required
from backend.projects import Db, Id

router = APIRouter(prefix="/api/inbox", tags=["Inbox"])


def clear_contract_task(db: Connection, contract_id: int, persona: str) -> None:
    db.execute("""
        UPDATE notifications SET read_at = now()
        WHERE subject_type = 'contract' AND subject_id = %s AND persona = %s AND read_at IS NULL
    """, (contract_id, persona))


def notify(db: Connection, persona: str, kind: str, project_id: int, item_id: int,
           subject_type: str, subject_id: int, title: str) -> None:
    db.execute("""
        INSERT INTO notifications (persona, kind, project_id, item_id, subject_type, subject_id, title)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, (persona, kind, project_id, item_id, subject_type, subject_id, title))


@router.get("")
def inbox(db: Db, persona: CurrentPersona) -> dict:
    rows = db.execute("""
        SELECT n.*, p.name AS project_name, i.name AS item_name
        FROM notifications n JOIN projects p ON p.id = n.project_id JOIN project_items i ON i.id = n.item_id
        WHERE n.persona = %s ORDER BY n.id DESC
    """, (persona.id,)).fetchall()
    return {"items": rows, "unread": sum(row["read_at"] is None for row in rows)}


@router.post("/{notification_id}/read")
def mark_read(notification_id: Id, db: Db, persona: CurrentPersona) -> dict:
    return required(db.execute("""
        UPDATE notifications SET read_at = COALESCE(read_at, now()) WHERE id = %s AND persona = %s
        RETURNING id, read_at
    """, (notification_id, persona.id)).fetchone(), "Notification")
