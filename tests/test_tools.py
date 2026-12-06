import json
import sqlite3
from unittest.mock import patch
from urllib.error import URLError

import pytest

from opsagent.seed import PRODUCTS
from opsagent.tools import ToolError, build_registry, validate_arguments
from opsagent.tools.calculator import calculate
from opsagent.tools.sql import make_sql_tool
from opsagent.tools.weather import get_weather

# ---------- SQL ----------


def test_sql_select_returns_json(db):
    out = json.loads(make_sql_tool(db).fn("SELECT COUNT(*) AS n FROM products"))
    assert out["columns"] == ["n"] and out["rows"] == [[len(PRODUCTS)]]


def test_no_loose_cigarettes(db):
    # Ley 1335 de 2009: prohibida la venta de cigarrillos al menudeo
    rows = sqlite3.connect(db).execute("SELECT name FROM products WHERE category = 'Cigarrillos'").fetchall()
    assert rows and all("Cajetilla" in r[0] for r in rows)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sales",
        "DROP TABLE products",
        "SELECT 1; DELETE FROM sales",
        "UPDATE products SET stock = 0",
        "WITH x AS (SELECT 1) DELETE FROM sales",
    ],
)
def test_sql_rejects_writes(db, sql):
    with pytest.raises(ToolError):
        make_sql_tool(db).fn(sql)
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM sales").fetchone()[0] > 0


def test_sql_connection_is_readonly_even_if_filter_is_bypassed(db):
    from opsagent.tools.sql import _connect_readonly

    with pytest.raises(sqlite3.OperationalError):
        _connect_readonly(db).execute("DELETE FROM sales")


def test_sql_error_message_is_helpful(db):
    with pytest.raises(ToolError, match="Error de SQL"):
        make_sql_tool(db).fn("SELECT precio FROM productos")


def test_sql_truncates_rows(db):
    out = json.loads(make_sql_tool(db, max_rows=5).fn("SELECT * FROM sales"))
    assert len(out["rows"]) == 5 and out["truncated"] is True


def test_sql_timeout(db):
    slow = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c"
    with pytest.raises(ToolError, match="superó"):
        make_sql_tool(db, timeout_ms=50).fn(slow)


def test_sql_description_includes_schema(db):
    assert "CREATE TABLE products" in make_sql_tool(db).description


# ---------- calculadora ----------


@pytest.mark.parametrize(
    "expr, expected",
    [("249900 * (1 - 0.15)", "212415"), ("2^10", "1024"), ("round(10 / 3, 2)", "3.33"), ("-5 + abs(-2)", "-3")],
)
def test_calculator(expr, expected):
    assert calculate(expr) == expected


@pytest.mark.parametrize("expr", ["__import__('os').system('ls')", "open('x')", "1/0", "9**9999", "x + 1"])
def test_calculator_rejects_unsafe_or_invalid(expr):
    with pytest.raises(ToolError):
        calculate(expr)


# ---------- clima (sin red: se simula urlopen) ----------


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def read(self, *a):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


GEO = {"results": [{"name": "Medellín", "admin1": "Antioquia", "country": "Colombia", "latitude": 6.2, "longitude": -75.5}]}
FORECAST = {
    "daily": {
        "time": ["2026-12-06"],
        "temperature_2m_max": [27.1],
        "temperature_2m_min": [17.0],
        "precipitation_probability_max": [80],
        "precipitation_sum": [12.4],
    }
}


def test_weather_ok():
    with patch("opsagent.tools.weather.urlopen", side_effect=[FakeResponse(GEO), FakeResponse(FORECAST)]):
        out = json.loads(get_weather("Medellín", days=1))
    assert out["lugar"].startswith("Medellín") and out["dias"][0]["prob_lluvia_pct"] == 80


def test_weather_unknown_city():
    with patch("opsagent.tools.weather.urlopen", return_value=FakeResponse({})):
        with pytest.raises(ToolError, match="No encontré"):
            get_weather("Ciudadinventada")


def test_weather_retries_then_fails(monkeypatch):
    monkeypatch.setattr("opsagent.tools.weather.time.sleep", lambda s: None)
    with patch("opsagent.tools.weather.urlopen", side_effect=URLError("sin red")) as mocked:
        with pytest.raises(ToolError, match="No pude conectarme"):
            get_weather("Cali")
    assert mocked.call_count == 3  # 1 intento + 2 reintentos


# ---------- tickets y validación ----------


def test_ticket_tool_writes_and_requires_confirmation(db):
    tool = build_registry(db).get("create_ticket")
    assert tool.requires_confirmation
    assert "creado" in tool.fn("Reabastecer café", "Quedan 3 unidades de café", "alta")


@pytest.mark.parametrize(
    "args, error",
    [
        ({}, "falta el parámetro obligatorio 'title'"),
        ({"title": "Hola mundo", "description": "descripción larga", "priority": "urgente"}, "debe ser uno de"),
        ({"title": "Hola mundo", "description": "descripción larga", "extra": 1}, "parámetro desconocido"),
        ({"title": 123, "description": "descripción larga"}, "debe ser de tipo string"),
        ({"title": "Hola", "description": "descripción larga"}, "demasiado corto"),
    ],
)
def test_validation_errors(db, args, error):
    schema = build_registry(db).get("create_ticket").parameters
    assert any(error in e for e in validate_arguments(args, schema))


def test_validation_rejects_bool_as_integer(db):
    schema = build_registry(db).get("get_weather").parameters
    assert validate_arguments({"city": "Cali", "days": True}, schema)
