"""Consulta SQL de solo lectura.

Tres capas de defensa, porque el SQL lo escribe un LLM:
1. La conexión se abre en modo read-only (mode=ro): SQLite rechaza cualquier escritura.
2. Solo se acepta una sentencia que empiece por SELECT o WITH.
3. Timeout y límite de filas, para que una consulta pesada no bloquee al agente
   ni llene su contexto.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from .base import Tool, ToolError

WRITE_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|reindex)\b", re.I
)


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)


def schema_text(db_path: Path) -> str:
    conn = _connect_readonly(db_path)
    try:
        rows = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    finally:
        conn.close()
    return "\n".join(r[0] for r in rows if r[0])


def make_sql_tool(db_path: Path, max_rows: int = 50, timeout_ms: int = 2000) -> Tool:
    def query_database(sql: str) -> str:
        statement = sql.strip().rstrip(";").strip()
        if ";" in statement:
            raise ToolError("Solo se permite una sentencia SQL por llamada.")
        if not re.match(r"^(select|with)\b", statement, re.I) or WRITE_KEYWORDS.search(statement):
            raise ToolError("Solo se permiten consultas de lectura (SELECT). No puedo modificar datos.")

        conn = _connect_readonly(db_path)
        deadline = time.monotonic() + timeout_ms / 1000
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        try:
            cur = conn.execute(statement)
            rows = cur.fetchmany(max_rows + 1)
            columns = [d[0] for d in cur.description or []]
        except sqlite3.OperationalError as e:
            if "interrupted" in str(e):
                raise ToolError(f"La consulta superó {timeout_ms} ms. Simplifícala o agrega filtros.") from e
            raise ToolError(f"Error de SQL: {e}. Revisa tablas y columnas en el esquema.") from e
        except sqlite3.DatabaseError as e:
            raise ToolError(f"Error de base de datos: {e}") from e
        finally:
            conn.close()

        truncated = len(rows) > max_rows
        payload = {"columns": columns, "rows": [list(r) for r in rows[:max_rows]], "truncated": truncated}
        if truncated:
            payload["note"] = f"Solo se muestran {max_rows} filas. Usa agregaciones (COUNT, SUM) o LIMIT."
        return json.dumps(payload, ensure_ascii=False, default=str)

    description = (
        "Ejecuta UNA consulta SQL de solo lectura (SQLite) sobre la base de datos de la tienda y "
        "devuelve columnas y filas en JSON. Úsala para cualquier pregunta sobre inventario, ventas, fiados, "
        "clientes, recargas, chance o pendientes. Prefiere agregaciones (SUM, COUNT, AVG) en lugar de traer "
        "muchas filas. Las fechas están como texto 'YYYY-MM-DD HH:MM': filtra un mes con "
        "sold_at LIKE '2026-11%', un día con date(sold_at) = '2026-11-28' y el día de la semana con "
        "strftime('%w', sold_at) (0 = domingo, 6 = sábado). Busca nombres con LIKE porque pueden variar.\n\n"
        f"Esquema:\n{schema_text(db_path)}"
    )
    return Tool(
        name="query_database",
        description=description,
        parameters={
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "Consulta SELECT de SQLite", "minLength": 6}},
            "required": ["sql"],
            "additionalProperties": False,
        },
        fn=query_database,
    )
