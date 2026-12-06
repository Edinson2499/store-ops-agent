"""Definición de herramientas, registro y validación de argumentos.

El LLM puede devolver argumentos inválidos (tipos equivocados, parámetros inventados,
JSON roto). Validamos ANTES de ejecutar y devolvemos un error legible al modelo
para que se corrija solo.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


class ToolError(Exception):
    """Error esperado de una herramienta. Su mensaje se le muestra al modelo."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema del input
    fn: Callable[..., str]
    requires_confirmation: bool = False  # acciones con efectos: piden aprobación humana

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Herramienta duplicada: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def specs(self) -> list[dict]:
        return [t.spec() for t in self._tools.values()]


_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
}


def validate_arguments(args: object, schema: dict) -> list[str]:
    """Validador mínimo de JSON Schema (lo que usan nuestras herramientas). Devuelve errores."""
    if not isinstance(args, dict):
        return ["los argumentos deben ser un objeto JSON"]
    errors: list[str] = []
    props: dict = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in args:
            errors.append(f"falta el parámetro obligatorio '{name}'")
    if schema.get("additionalProperties") is False:
        errors += [f"parámetro desconocido '{k}'" for k in args if k not in props]

    for key, value in args.items():
        spec = props.get(key)
        if not spec:
            continue
        expected = spec.get("type")
        if expected:
            is_bool = isinstance(value, bool)
            if (expected in ("integer", "number") and is_bool) or not isinstance(value, _TYPES[expected]):
                errors.append(f"'{key}' debe ser de tipo {expected}, llegó {type(value).__name__}")
                continue
        if "enum" in spec and value not in spec["enum"]:
            errors.append(f"'{key}' debe ser uno de {spec['enum']}, llegó {value!r}")
        if isinstance(value, str):
            if len(value) < spec.get("minLength", 0):
                errors.append(f"'{key}' es demasiado corto (mínimo {spec['minLength']} caracteres)")
            if "maxLength" in spec and len(value) > spec["maxLength"]:
                errors.append(f"'{key}' es demasiado largo (máximo {spec['maxLength']} caracteres)")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                errors.append(f"'{key}' debe ser >= {spec['minimum']}")
            if "maximum" in spec and value > spec["maximum"]:
                errors.append(f"'{key}' debe ser <= {spec['maximum']}")
    return errors
