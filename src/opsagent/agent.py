"""El loop del agente, escrito a mano para que se vea cada decisión.

    usuario -> LLM -> ¿pidió herramientas? -- no --> respuesta final
                 ^            | sí
                 |            v
                 +--- resultados (o errores) de las herramientas

Salvaguardas:
- Límite de pasos (max_steps): un agente sin límite puede quedar en un bucle costoso.
- Detección de llamadas repetidas: misma herramienta + mismos argumentos más de 2 veces se bloquea.
- Validación de argumentos antes de ejecutar.
- Errores de herramientas devueltos al modelo (is_error) para que se corrija, en vez de romper el programa.
- Confirmación humana para herramientas con efectos (requires_confirmation).
- Salidas largas truncadas para no llenar el contexto.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .llm import AssistantTurn, ChatModel, ToolCall, ToolResult
from .tools import ToolError, ToolRegistry, validate_arguments

log = logging.getLogger(__name__)

ConfirmFn = Callable[[ToolCall], bool]


@dataclass
class Step:
    index: int
    tool: str
    arguments: dict
    ok: bool
    output: str
    latency_ms: float


@dataclass
class AgentResult:
    answer: str
    stopped_reason: str  # "final" | "max_steps" | "llm_error"
    steps: list[Step] = field(default_factory=list)
    llm_calls: int = 0
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    latency_ms: float = 0.0
    history: list[dict] = field(default_factory=list)

    @property
    def tools_used(self) -> list[str]:
        return [s.tool for s in self.steps]

    def to_trace(self, question: str) -> dict:
        return {
            "question": question,
            "answer": self.answer,
            "stopped_reason": self.stopped_reason,
            "llm_calls": self.llm_calls,
            "usage": self.usage,
            "latency_ms": round(self.latency_ms, 1),
            "steps": [asdict(s) for s in self.steps],
        }


class Agent:
    def __init__(
        self,
        model: ChatModel,
        registry: ToolRegistry,
        system: str,
        max_steps: int = 8,
        max_repeats: int = 2,
        max_tool_output: int = 4000,
        confirm: ConfirmFn | None = None,
        on_step: Callable[[Step], None] | None = None,
    ) -> None:
        self.model, self.registry, self.system = model, registry, system
        self.max_steps, self.max_repeats, self.max_tool_output = max_steps, max_repeats, max_tool_output
        self.confirm = confirm  # None = nunca aprobar acciones con efectos (opción segura por defecto)
        self.on_step = on_step

    def run(self, user_message: str, history: list[dict] | None = None) -> AgentResult:
        history = list(history or []) + [{"role": "user", "content": user_message}]
        result = AgentResult(answer="", stopped_reason="max_steps", history=history)
        seen: Counter[str] = Counter()
        t0 = time.perf_counter()

        for _ in range(self.max_steps):
            try:
                turn: AssistantTurn = self.model.chat(self.system, history, self.registry.specs())
            except Exception as e:  # red, rate limit agotado, credenciales...
                log.exception("Fallo del LLM")
                result.answer = f"No pude comunicarme con el modelo ({type(e).__name__}). Intenta de nuevo."
                result.stopped_reason = "llm_error"
                break
            result.llm_calls += 1
            for k, v in turn.usage.items():
                result.usage[k] = result.usage.get(k, 0) + v
            history.append({"role": "assistant", "turn": turn})

            if not turn.tool_calls:
                result.answer, result.stopped_reason = turn.text, "final"
                break

            results = []
            for call in turn.tool_calls:
                signature = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)}"
                seen[signature] += 1
                step = self._execute(call, len(result.steps) + 1, repeated=seen[signature] > self.max_repeats)
                result.steps.append(step)
                if self.on_step:
                    self.on_step(step)
                results.append(ToolResult(call.id, call.name, step.output, is_error=not step.ok))
            history.append({"role": "tool_results", "results": results})
        else:
            result.answer = (
                f"No logré completar la tarea en {self.max_steps} pasos. "
                "Intenta dividir la pregunta en partes más pequeñas."
            )

        result.latency_ms = (time.perf_counter() - t0) * 1000
        return result

    def _execute(self, call: ToolCall, index: int, repeated: bool) -> Step:
        t0 = time.perf_counter()

        def done(ok: bool, output: str) -> Step:
            if len(output) > self.max_tool_output:
                output = output[: self.max_tool_output] + "\n...[salida truncada]"
            return Step(index, call.name, call.arguments, ok, output, (time.perf_counter() - t0) * 1000)

        tool = self.registry.get(call.name)
        if tool is None:
            return done(False, f"La herramienta '{call.name}' no existe. Disponibles: {', '.join(self.registry.names)}")
        if call.raw_arguments is not None:
            return done(False, "Los argumentos no eran JSON válido. Vuelve a llamar la herramienta con JSON correcto.")
        if repeated:
            return done(False, "Ya hiciste esta misma llamada varias veces. Usa el resultado anterior o responde.")
        errors = validate_arguments(call.arguments, tool.parameters)
        if errors:
            return done(False, "Argumentos inválidos: " + "; ".join(errors))
        if tool.requires_confirmation and not (self.confirm and self.confirm(call)):
            return done(False, "El usuario NO aprobó esta acción y no se ejecutó. No la repitas sin que él lo pida.")
        try:
            return done(True, tool.fn(**call.arguments))
        except ToolError as e:
            return done(False, str(e))
        except Exception as e:  # bug en la herramienta: no exponemos detalles internos al modelo
            log.exception("Error inesperado en %s", call.name)
            return done(False, f"Error interno en la herramienta ({type(e).__name__}).")


def save_trace(result: AgentResult, question: str, traces_dir: Path = Path("traces")) -> Path:
    traces_dir.mkdir(parents=True, exist_ok=True)
    path = traces_dir / f"{time.strftime('%Y%m%d')}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result.to_trace(question), ensure_ascii=False, default=str) + "\n")
    return path
