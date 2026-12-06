"""Adaptadores de LLM con tool use.

El agente trabaja con un historial NEUTRAL (independiente del proveedor) y cada adaptador
lo traduce al formato de su API. Así cambiar de Anthropic a OpenAI u Ollama no toca el agente.

Historial neutral: lista de dicts
  {"role": "user", "content": str}
  {"role": "assistant", "turn": AssistantTurn}
  {"role": "tool_results", "results": [ToolResult, ...]}
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw_arguments: str | None = None  # si el modelo mandó JSON inválido, lo guardamos aquí


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


class ChatModel(Protocol):
    def chat(self, system: str, history: list[dict], tools: list[dict]) -> AssistantTurn: ...


class AnthropicModel:
    def __init__(self, model: str, max_tokens: int = 1024) -> None:
        import anthropic

        self.model, self.max_tokens = model, max_tokens
        self._client = anthropic.Anthropic()

    @staticmethod
    def to_messages(history: list[dict]) -> list[dict]:
        messages = []
        for item in history:
            if item["role"] == "user":
                messages.append({"role": "user", "content": item["content"]})
            elif item["role"] == "assistant":
                turn: AssistantTurn = item["turn"]
                blocks: list[dict] = [{"type": "text", "text": turn.text}] if turn.text else []
                blocks += [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in turn.tool_calls
                ]
                messages.append({"role": "assistant", "content": blocks})
            else:
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error}
                            for r in item["results"]
                        ],
                    }
                )
        return messages

    def chat(self, system: str, history: list[dict], tools: list[dict]) -> AssistantTurn:
        resp = self._client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=self.to_messages(history),
            tools=[{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools],
        )
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
        return AssistantTurn(text, calls, usage)


class OpenAICompatibleModel:
    """OpenAI, Groq, o modelos locales con Ollama (OPENAI_BASE_URL=http://localhost:11434/v1)."""

    def __init__(self, model: str, max_tokens: int = 1024) -> None:
        import openai

        self.model, self.max_tokens = model, max_tokens
        self._client = openai.OpenAI()

    @staticmethod
    def to_messages(system: str, history: list[dict]) -> list[dict]:
        messages: list[dict] = [{"role": "system", "content": system}]
        for item in history:
            if item["role"] == "user":
                messages.append({"role": "user", "content": item["content"]})
            elif item["role"] == "assistant":
                turn: AssistantTurn = item["turn"]
                msg: dict = {"role": "assistant", "content": turn.text or None}
                if turn.tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {
                                "name": c.name,
                                "arguments": c.raw_arguments or json.dumps(c.arguments, ensure_ascii=False),
                            },
                        }
                        for c in turn.tool_calls
                    ]
                messages.append(msg)
            else:
                for r in item["results"]:
                    content = f"ERROR: {r.content}" if r.is_error else r.content
                    messages.append({"role": "tool", "tool_call_id": r.call_id, "content": content})
        return messages

    @staticmethod
    def parse_arguments(raw: str | None) -> tuple[dict, str | None]:
        """Los modelos pequeños a veces devuelven JSON roto: no reventamos, lo marcamos."""
        try:
            parsed = json.loads(raw or "{}")
            return (parsed, None) if isinstance(parsed, dict) else ({}, raw)
        except json.JSONDecodeError:
            return {}, raw

    def chat(self, system: str, history: list[dict], tools: list[dict]) -> AssistantTurn:
        resp = self._client.chat.completions.create(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=self.to_messages(system, history),
            tools=[{"type": "function", "function": t} for t in tools],
        )
        msg = resp.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            args, bad_raw = self.parse_arguments(tc.function.arguments)
            calls.append(ToolCall(tc.id, tc.function.name, args, bad_raw))
        usage = {}
        if resp.usage:
            usage = {"input_tokens": resp.usage.prompt_tokens, "output_tokens": resp.usage.completion_tokens}
        return AssistantTurn((msg.content or "").strip(), calls, usage)


def build_model(provider: str, model: str) -> ChatModel:
    if provider == "anthropic":
        return AnthropicModel(model)
    if provider == "openai":
        return OpenAICompatibleModel(model)
    raise ValueError(f"Proveedor no soportado: {provider}")
