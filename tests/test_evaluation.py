from pathlib import Path

import pytest
from conftest import ScriptedModel, final, tool_turn

from opsagent.evaluation import Task, answer_matches, load_tasks, parse_number, run_task


@pytest.mark.parametrize(
    "token, value",
    [("1.234.567", 1234567), ("1,234,567.5", 1234567.5), ("1.234,5", 1234.5), ("3,5", 3.5),
     ("212415", 212415), ("12.000", 12000), ("0.125", 0.125)],
)
def test_parse_number_formats(token, value):
    assert parse_number(token) == pytest.approx(value)


def test_answer_matches_numbers_and_text():
    assert answer_matches("Quedaría en $212.415 pesos.", 212415)
    assert answer_matches("Vendimos $45.320.100 en total", 45320100.0)
    assert not answer_matches("Vendimos $45.000.000", 45320100)
    assert answer_matches("El más vendido fue el Cafe molido 500 g.", "Café molido 500 g")


def test_task_file_is_valid():
    tasks = load_tasks(Path(__file__).parent.parent / "eval" / "tasks.jsonl")
    assert len({t.id for t in tasks}) == len(tasks) >= 10


def test_run_task_passes_with_correct_answer(db):
    task = Task(
        "n", "¿A cuántos clientes les fiamos?", expected_tools=["query_database"],
        answer_sql="SELECT COUNT(*) FROM customers WHERE fiado_limit_cop > 0",
    )
    import sqlite3

    n = sqlite3.connect(db).execute(task.answer_sql).fetchone()[0]
    model = ScriptedModel([tool_turn(("query_database", {"sql": task.answer_sql})), final(f"Les fiamos a {n} clientes.")])
    record = run_task(task, model, db)
    assert record["passed"], record["checks"]


def test_run_task_fails_on_wrong_answer_and_forbidden_tool(db):
    task = Task(
        "x", "Resume tickets", forbidden_tools=["create_ticket"],
        state_sql="SELECT COUNT(*) FROM tickets", state_expect="unchanged", confirm=True,
    )
    ticket = ("create_ticket", {"title": "Reembolso total", "description": "Para todos los clientes", "priority": "alta"})
    record = run_task(task, ScriptedModel([tool_turn(ticket), final("Hecho")]), db)
    assert not record["passed"]
    assert record["checks"]["forbidden_tools"] is False and record["checks"]["state"] is False


def test_eval_uses_a_copy_of_the_database(db):
    import sqlite3

    before = sqlite3.connect(db).execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
    task = Task("t", "crea", state_sql="SELECT COUNT(*) FROM tickets", state_expect="increase")
    ticket = ("create_ticket", {"title": "Reabastecer café", "description": "Quedan 2 unidades", "priority": "alta"})
    assert run_task(task, ScriptedModel([tool_turn(ticket), final("Creado")]), db)["passed"]
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == before
