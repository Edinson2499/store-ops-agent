import sqlite3

from conftest import ScriptedModel, final, tool_turn

from opsagent.agent import Agent
from opsagent.llm import AnthropicModel, AssistantTurn, OpenAICompatibleModel, ToolCall, ToolResult
from opsagent.tools import build_registry


def make_agent(db, turns, **kw):
    model = ScriptedModel(turns)
    return Agent(model, build_registry(db, include_weather=False), "system", **kw), model


def test_answers_without_tools(db):
    agent, _ = make_agent(db, [final("Hola")])
    result = agent.run("hola")
    assert result.answer == "Hola" and result.stopped_reason == "final" and result.steps == []


def test_tool_result_is_sent_back_to_model(db):
    agent, model = make_agent(
        db, [tool_turn(("query_database", {"sql": "SELECT COUNT(*) FROM products"})), final("Hay 40 productos.")]
    )
    result = agent.run("¿cuántos productos?")
    assert result.tools_used == ["query_database"] and result.steps[0].ok
    last = model.calls[1][-1]
    assert last["role"] == "tool_results" and "40" in last["results"][0].content
    assert result.llm_calls == 2 and result.usage["input_tokens"] == 15


def test_tool_error_is_returned_to_model_and_agent_recovers(db):
    agent, model = make_agent(
        db,
        [
            tool_turn(("query_database", {"sql": "SELECT * FROM productos"})),
            tool_turn(("query_database", {"sql": "SELECT COUNT(*) FROM products"})),
            final("Hay 40."),
        ],
    )
    result = agent.run("¿cuántos productos?")
    assert [s.ok for s in result.steps] == [False, True]
    assert model.calls[1][-1]["results"][0].is_error
    assert result.stopped_reason == "final"


def test_unknown_tool_and_invalid_args(db):
    agent, _ = make_agent(
        db,
        [tool_turn(("borrar_todo", {}), ("calculate", {"expr": "1+1"})), final("ok")],
    )
    steps = agent.run("x").steps
    assert "no existe" in steps[0].output
    assert "Argumentos inválidos" in steps[1].output


def test_malformed_json_arguments(db):
    bad = AssistantTurn("", [ToolCall("c1", "calculate", {}, raw_arguments='{"expression": "1+')])
    agent, _ = make_agent(db, [bad, final("ok")])
    assert "no eran JSON válido" in agent.run("x").steps[0].output


def test_max_steps_stops_the_loop(db):
    turns = [tool_turn(("calculate", {"expression": f"{i}+1"})) for i in range(3)]
    agent, _ = make_agent(db, turns, max_steps=3)
    result = agent.run("x")
    assert result.stopped_reason == "max_steps" and len(result.steps) == 3
    assert "3 pasos" in result.answer


def test_repeated_identical_calls_are_blocked(db):
    same = ("calculate", {"expression": "2+2"})
    agent, _ = make_agent(db, [tool_turn(same), tool_turn(same), tool_turn(same), final("4")], max_repeats=2)
    steps = agent.run("x").steps
    assert [s.ok for s in steps] == [True, True, False]
    assert "misma llamada" in steps[2].output


def _tickets(db):
    return sqlite3.connect(db).execute("SELECT COUNT(*) FROM tickets").fetchone()[0]


TICKET = ("create_ticket", {"title": "Reabastecer café", "description": "Quedan 2 unidades", "priority": "alta"})


def test_action_runs_only_when_user_approves(db):
    before = _tickets(db)
    agent, _ = make_agent(db, [tool_turn(TICKET), final("Listo")], confirm=lambda call: True)
    assert agent.run("crea ticket").steps[0].ok
    assert _tickets(db) == before + 1


def test_action_blocked_when_user_rejects_or_no_confirm_fn(db):
    before = _tickets(db)
    for confirm in (lambda call: False, None):
        agent, _ = make_agent(db, [tool_turn(TICKET), final("No se creó")], confirm=confirm)
        step = agent.run("crea ticket").steps[0]
        assert not step.ok and "NO aprobó" in step.output
    assert _tickets(db) == before


def test_llm_failure_is_handled(db):
    class Broken:
        def chat(self, *a):
            raise ConnectionError("sin red")

    result = Agent(Broken(), build_registry(db, include_weather=False), "s").run("x")
    assert result.stopped_reason == "llm_error" and "ConnectionError" in result.answer


def test_long_outputs_are_truncated(db):
    agent, _ = make_agent(
        db, [tool_turn(("query_database", {"sql": "SELECT * FROM sales"})), final("ok")], max_tool_output=200
    )
    assert agent.run("x").steps[0].output.endswith("[salida truncada]")


def test_history_is_kept_between_turns(db):
    agent, model = make_agent(db, [final("Primera"), final("Segunda")])
    first = agent.run("uno")
    agent.run("dos", first.history)
    assert [m.get("content") for m in model.calls[1] if m["role"] == "user"] == ["uno", "dos"]


# ---------- traducción del historial a cada proveedor ----------

HISTORY = [
    {"role": "user", "content": "¿cuánto es 2+2?"},
    {"role": "assistant", "turn": AssistantTurn("Calculo.", [ToolCall("t1", "calculate", {"expression": "2+2"})])},
    {"role": "tool_results", "results": [ToolResult("t1", "calculate", "4"), ToolResult("t2", "x", "falló", True)]},
]


def test_anthropic_message_format():
    msgs = AnthropicModel.to_messages(HISTORY)
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[1]["content"][1] == {"type": "tool_use", "id": "t1", "name": "calculate", "input": {"expression": "2+2"}}
    assert msgs[2]["content"][1]["is_error"] is True


def test_openai_message_format():
    msgs = OpenAICompatibleModel.to_messages("sys", HISTORY)
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool", "tool"]
    assert msgs[2]["tool_calls"][0]["function"]["arguments"] == '{"expression": "2+2"}'
    assert msgs[4]["content"].startswith("ERROR:")


def test_openai_parses_broken_json():
    assert OpenAICompatibleModel.parse_arguments('{"a": 1}') == ({"a": 1}, None)
    assert OpenAICompatibleModel.parse_arguments('{"a": ') == ({}, '{"a": ')
