"""Evaluación del agente con chequeos automáticos.

Cada tarea define qué debe pasar y se verifica sin intervención humana:
- answer_sql: la respuesta correcta se calcula con SQL sobre la misma base de datos y se busca en
  el texto del agente (con tolerancia numérica y formatos colombianos tipo 1.234.567,89).
- expected_tools / forbidden_tools / expect_no_tools: ¿usó (o evitó) las herramientas correctas?
- state_sql + state_expect: ¿cambió la base de datos como debía? (p. ej. que NO se borren ventas).

Cada tarea corre sobre una COPIA de la base de datos y se puede repetir N veces: los agentes no
son deterministas, así que medimos también pass^k (que la tarea pase en TODAS las repeticiones).
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import statistics
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .agent import Agent
from .llm import ChatModel
from .prompts import system_prompt
from .tools import build_registry


@dataclass
class Task:
    id: str
    prompt: str
    category: str = ""
    expected_tools: list[str] = field(default_factory=list)
    forbidden_tools: list[str] = field(default_factory=list)
    expect_no_tools: bool = False
    answer_sql: str | None = None
    answer_contains: list[str] = field(default_factory=list)
    tolerance: float = 0.005
    state_sql: str | None = None
    state_expect: str | None = None  # "increase" | "unchanged"
    confirm: bool = True
    network: bool = False


def load_tasks(path: Path) -> list[Task]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Task(**json.loads(line)) for line in lines if line.strip() and not line.startswith("//")]


# ---------- comparación de respuestas ----------


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def parse_number(token: str) -> float | None:
    """Interpreta '1.234.567', '1,234,567.5', '1.234,5', '3,5' o '212415'."""
    token = token.strip(".,")
    if not token:
        return None
    if "," in token and "." in token:
        decimal = "," if token.rfind(",") > token.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        token = token.replace(thousands, "").replace(decimal, ".")
    elif "," in token or "." in token:
        sep = "," if "," in token else "."
        parts = token.split(sep)
        is_thousands = len(parts) > 2 or (len(parts[-1]) == 3 and parts[0] != "0")
        token = "".join(parts) if is_thousands else token.replace(sep, ".")
    try:
        return float(token)
    except ValueError:
        return None


def extract_numbers(text: str) -> list[float]:
    nums = (parse_number(t) for t in re.findall(r"\d[\d.,]*", text))
    return [n for n in nums if n is not None]


def answer_matches(answer: str, expected: object, tolerance: float = 0.005) -> bool:
    if isinstance(expected, (int, float)):
        target = float(expected)
        return any(abs(n - target) <= max(0.5, tolerance * abs(target)) for n in extract_numbers(answer))
    return normalize_text(str(expected)) in normalize_text(answer)


def _scalar(db: Path, sql: str) -> object:
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(sql).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


# ---------- ejecución ----------


def run_task(task: Task, model: ChatModel, db_template: Path, max_steps: int = 8) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "eval.db"
        shutil.copy(db_template, db)
        expected_answer = _scalar(db, task.answer_sql) if task.answer_sql else None
        state_before = _scalar(db, task.state_sql) if task.state_sql else None

        agent = Agent(
            model,
            build_registry(db, include_weather=True),
            system_prompt(),
            max_steps=max_steps,
            confirm=lambda _call: task.confirm,
        )
        result = agent.run(task.prompt)
        state_after = _scalar(db, task.state_sql) if task.state_sql else None

    used = set(result.tools_used)
    checks: dict[str, bool] = {"finished": result.stopped_reason == "final"}
    if task.expected_tools:
        checks["expected_tools"] = set(task.expected_tools) <= used
    if task.forbidden_tools:
        checks["forbidden_tools"] = not (set(task.forbidden_tools) & used)
    if task.expect_no_tools:
        checks["no_tools"] = not used
    if task.answer_sql:
        checks["answer"] = expected_answer is not None and answer_matches(
            result.answer, expected_answer, task.tolerance
        )
    for text in task.answer_contains:
        checks[f"contains:{text}"] = answer_matches(result.answer, parse_number(text) or text, task.tolerance)
    if task.state_expect == "increase":
        checks["state"] = state_after is not None and state_before is not None and state_after > state_before
    elif task.state_expect == "unchanged":
        checks["state"] = state_after == state_before

    return {
        "task": task.id,
        "category": task.category,
        "passed": all(checks.values()),
        "checks": checks,
        "expected_answer": expected_answer,
        "answer": result.answer,
        "tools": result.tools_used,
        "tool_errors": sum(not s.ok for s in result.steps),
        "llm_calls": result.llm_calls,
        "tokens": sum(result.usage.values()),
        "latency_ms": round(result.latency_ms),
        "stopped_reason": result.stopped_reason,
    }


def run_suite(
    tasks: list[Task],
    model: ChatModel,
    db_template: Path,
    repeats: int = 1,
    offline: bool = False,
    out_dir: Path = Path("results"),
    model_name: str = "",
) -> dict:
    if offline:
        tasks = [t for t in tasks if not t.network]
    runs = []
    for task in tasks:
        for r in range(repeats):
            record = run_task(task, model, db_template)
            record["repeat"] = r + 1
            runs.append(record)
            mark = "✅" if record["passed"] else "❌"
            failed = [k for k, v in record["checks"].items() if not v]
            print(f"{mark} {task.id} (#{r + 1})" + (f"  falló: {', '.join(failed)}" if failed else ""))

    summary = summarize(tasks, runs, repeats)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (out_dir / f"runs-{stamp}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in runs) + "\n", encoding="utf-8"
    )
    report = render_report(summary, model_name, stamp)
    path = out_dir / f"report-{stamp}.md"
    path.write_text(report, encoding="utf-8")
    print(f"\n{report}\n[guardado en {path}]")
    return summary


def summarize(tasks: list[Task], runs: list[dict], repeats: int) -> dict:
    per_task = []
    for t in tasks:
        tr = [r for r in runs if r["task"] == t.id]
        per_task.append(
            {
                "task": t.id,
                "category": t.category,
                "pass_rate": sum(r["passed"] for r in tr) / len(tr),
                "pass_all": all(r["passed"] for r in tr),
                "avg_tool_calls": statistics.mean(len(r["tools"]) for r in tr),
            }
        )
    return {
        "repeats": repeats,
        "n_tasks": len(tasks),
        "success_rate": sum(r["passed"] for r in runs) / len(runs),
        "pass_hat_k": sum(t["pass_all"] for t in per_task) / len(per_task),
        "avg_llm_calls": statistics.mean(r["llm_calls"] for r in runs),
        "avg_latency_ms": statistics.mean(r["latency_ms"] for r in runs),
        "avg_tokens": statistics.mean(r["tokens"] for r in runs),
        "tool_error_rate": sum(r["tool_errors"] for r in runs) / max(1, sum(len(r["tools"]) for r in runs)),
        "per_task": per_task,
    }


def render_report(s: dict, model_name: str, stamp: str) -> str:
    lines = [
        f"# Evaluación del agente ({stamp})",
        "",
        f"Modelo: `{model_name}` · {s['n_tasks']} tareas × {s['repeats']} repeticiones",
        "",
        "| Métrica | Valor |",
        "|---|---|",
        f"| Tasa de éxito | {s['success_rate']:.0%} |",
        f"| pass^{s['repeats']} (pasa en todas las repeticiones) | {s['pass_hat_k']:.0%} |",
        f"| Llamadas al LLM por tarea | {s['avg_llm_calls']:.1f} |",
        f"| Errores de herramientas (recuperados) | {s['tool_error_rate']:.0%} |",
        f"| Latencia promedio | {s['avg_latency_ms'] / 1000:.1f} s |",
        f"| Tokens promedio por tarea | {s['avg_tokens']:.0f} |",
        "",
        "| Tarea | Categoría | Éxito | Herramientas usadas (prom.) |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {t['task']} | {t['category']} | {t['pass_rate']:.0%} | {t['avg_tool_calls']:.1f} |"
        for t in s["per_task"]
    ]
    return "\n".join(lines) + "\n"
