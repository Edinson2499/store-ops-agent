"""Calculadora segura: evalúa expresiones aritméticas con un AST en lista blanca.

Nunca uses eval() con texto que viene de un LLM.
"""

from __future__ import annotations

import ast
import math
import operator

from .base import Tool, ToolError

_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"round": round, "abs": abs, "min": min, "max": max, "sqrt": math.sqrt}


def safe_eval(expression: str) -> float:
    if len(expression) > 200:
        raise ToolError("La expresión es demasiado larga (máximo 200 caracteres).")
    try:
        tree = ast.parse(expression.replace("^", "**"), mode="eval")
    except SyntaxError as e:
        raise ToolError(f"Expresión inválida: {expression!r}") from e

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ToolError("Exponente demasiado grande.")
            return _BINARY[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](ev(node.operand))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCS
            and not node.keywords
        ):
            return _FUNCS[node.func.id](*[ev(a) for a in node.args])
        raise ToolError(f"Elemento no permitido en la expresión: {ast.dump(node)[:60]}")

    try:
        return ev(tree)
    except ZeroDivisionError as e:
        raise ToolError("División por cero.") from e
    except (TypeError, ValueError, OverflowError) as e:
        raise ToolError(f"No se pudo calcular: {e}") from e


def calculate(expression: str) -> str:
    value = safe_eval(expression)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, float):
        value = round(value, 6)
    return str(value)


def make_calculator_tool() -> Tool:
    return Tool(
        name="calculate",
        description=(
            "Evalúa una expresión aritmética y devuelve el resultado exacto. Úsala SIEMPRE para hacer "
            "cuentas (porcentajes, descuentos, totales, promedios) en lugar de calcular mentalmente. "
            "Soporta + - * / // % ** y las funciones round, abs, min, max, sqrt. "
            "Ejemplo: '249900 * (1 - 0.15)'. No uses separadores de miles."
        ),
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string", "minLength": 1}},
            "required": ["expression"],
            "additionalProperties": False,
        },
        fn=calculate,
    )
