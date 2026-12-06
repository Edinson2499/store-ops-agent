"""Creación de tickets: la única herramienta que escribe datos, por eso exige confirmación humana."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from .base import Tool

PRIORITIES = ["baja", "media", "alta"]


def make_ticket_tool(db_path: Path) -> Tool:
    def create_ticket(title: str, description: str, priority: str = "media") -> str:
        conn = sqlite3.connect(db_path)
        try:
            cur = conn.execute(
                "INSERT INTO tickets (title, description, priority, status, created_at) "
                "VALUES (?, ?, ?, 'abierto', ?)",
                (title.strip(), description.strip(), priority, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
            return f"Ticket #{cur.lastrowid} creado con prioridad {priority}."
        finally:
            conn.close()

    return Tool(
        name="create_ticket",
        description=(
            "Anota un pendiente para la tienda (pedido al proveedor, arreglo, recordatorio). "
            "Requiere aprobación del usuario: el sistema se la pedirá automáticamente. "
            "Escribe un título corto y una descripción con los datos concretos (producto, cantidades, motivo)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 5, "maxLength": 120},
                "description": {"type": "string", "minLength": 10, "maxLength": 2000},
                "priority": {"type": "string", "enum": PRIORITIES},
            },
            "required": ["title", "description"],
            "additionalProperties": False,
        },
        fn=create_ticket,
        requires_confirmation=True,
    )
