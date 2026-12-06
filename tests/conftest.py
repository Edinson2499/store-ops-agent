from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from opsagent.llm import AssistantTurn, ToolCall
from opsagent.seed import seed_database


@pytest.fixture(scope="session")
def _template_db(tmp_path_factory):
    return seed_database(tmp_path_factory.mktemp("seed") / "tienda.db")


@pytest.fixture
def db(_template_db, tmp_path):
    """Copia fresca de la base de datos para cada test (generarla toma unos segundos)."""
    return Path(shutil.copy(_template_db, tmp_path / "tienda.db"))


class ScriptedModel:
    """LLM falso que devuelve turnos predefinidos y guarda lo que recibió.

    Permite probar el loop del agente sin API keys, sin costo y de forma determinista.
    """

    def __init__(self, turns: list[AssistantTurn]):
        self.turns = list(turns)
        self.calls: list[list[dict]] = []

    def chat(self, system, history, tools):
        self.calls.append(list(history))
        if not self.turns:
            raise AssertionError("El agente pidió más turnos de los previstos")
        return self.turns.pop(0)


def tool_turn(*calls: tuple[str, dict], text: str = "") -> AssistantTurn:
    return AssistantTurn(
        text, [ToolCall(f"call_{i}", name, args) for i, (name, args) in enumerate(calls)], {"input_tokens": 10}
    )


def final(text: str) -> AssistantTurn:
    return AssistantTurn(text, [], {"input_tokens": 5, "output_tokens": 5})
