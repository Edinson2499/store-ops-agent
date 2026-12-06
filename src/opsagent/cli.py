"""opsagent {seed, chat, ask, eval}"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agent import Agent, Step, save_trace
from .config import Settings
from .llm import ToolCall, build_model
from .prompts import system_prompt
from .tools import build_registry


def _print_step(step: Step) -> None:
    args = json.dumps(step.arguments, ensure_ascii=False)
    if len(args) > 120:
        args = args[:117] + "..."
    status = "ok" if step.ok else "error"
    preview = step.output.replace("\n", " ")[:100]
    print(f"  🔧 {step.tool}({args}) → {status} [{step.latency_ms:.0f} ms] {preview}", file=sys.stderr)


def _ask_confirmation(call: ToolCall) -> bool:
    print("\n⚠️  El agente quiere ejecutar una acción:", file=sys.stderr)
    for k, v in call.arguments.items():
        print(f"     {k}: {v}", file=sys.stderr)
    return input("   ¿Aprobar? [s/N] ").strip().lower() in {"s", "si", "sí", "y", "yes"}


def _build_agent(settings: Settings, verbose: bool = True) -> Agent:
    if not settings.db_path.exists():
        sys.exit(f"No existe {settings.db_path}. Corre primero: opsagent seed")
    return Agent(
        build_model(settings.llm_provider, settings.llm_model),
        build_registry(settings.db_path),
        system_prompt(),
        max_steps=settings.max_steps,
        confirm=_ask_confirmation,
        on_step=_print_step if verbose else None,
    )


def cmd_seed(args: argparse.Namespace, settings: Settings) -> None:
    from .seed import seed_database

    print(f"Base de datos creada en {seed_database(settings.db_path)}")


def cmd_ask(args: argparse.Namespace, settings: Settings) -> None:
    result = _build_agent(settings).run(args.question)
    print(f"\n{result.answer}")
    print(f"\n({result.llm_calls} llamadas al LLM, {result.latency_ms / 1000:.1f} s)", file=sys.stderr)
    save_trace(result, args.question)


def cmd_chat(args: argparse.Namespace, settings: Settings) -> None:
    agent = _build_agent(settings)
    history: list[dict] = []
    print("🦅 Asistente de El Cóndor. Escriba 'salir' para terminar.\n")
    while True:
        try:
            question = input("tú> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in {"salir", "exit", "quit"}:
            break
        if not question:
            continue
        result = agent.run(question, history)
        history = result.history  # memoria de la conversación
        print(f"\nagente> {result.answer}\n")
        save_trace(result, question)


def cmd_eval(args: argparse.Namespace, settings: Settings) -> None:
    from .evaluation import load_tasks, run_suite
    from .seed import seed_database

    template = Path(args.db) if args.db else seed_database(Path("results/eval-template.db"))
    tasks = load_tasks(Path(args.tasks))
    if args.only:
        tasks = [t for t in tasks if t.id in args.only.split(",")]
    model = build_model(settings.llm_provider, settings.llm_model)
    run_suite(tasks, model, template, args.repeats, args.offline, Path(args.out), settings.llm_model)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="opsagent", description="Agente de operaciones con tool use")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("seed", help="Crea la base de datos de ejemplo").set_defaults(func=cmd_seed)
    sub.add_parser("chat", help="Conversación interactiva").set_defaults(func=cmd_chat)

    p = sub.add_parser("ask", help="Una sola pregunta")
    p.add_argument("question")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("eval", help="Corre la suite de evaluación")
    p.add_argument("--tasks", default="eval/tasks.jsonl")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--only", help="ids de tareas separados por coma")
    p.add_argument("--offline", action="store_true", help="Omite tareas que usan internet")
    p.add_argument("--db", help="Base de datos plantilla (por defecto se genera una nueva)")
    p.add_argument("--out", default="results")
    p.set_defaults(func=cmd_eval)

    args = parser.parse_args(argv)
    args.func(args, Settings.from_env())


if __name__ == "__main__":
    main()
