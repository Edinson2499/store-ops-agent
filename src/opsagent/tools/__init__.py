from __future__ import annotations

from pathlib import Path

from .base import Tool, ToolError, ToolRegistry, validate_arguments
from .calculator import make_calculator_tool
from .sql import make_sql_tool
from .tickets import make_ticket_tool
from .weather import make_weather_tool

__all__ = ["Tool", "ToolError", "ToolRegistry", "validate_arguments", "build_registry"]


def build_registry(db_path: Path, include_weather: bool = True) -> ToolRegistry:
    tools = [make_sql_tool(db_path), make_calculator_tool(), make_ticket_tool(db_path)]
    if include_weather:
        tools.append(make_weather_tool())
    return ToolRegistry(tools)
