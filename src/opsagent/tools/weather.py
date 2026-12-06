"""Pronóstico del clima con Open-Meteo (gratis, sin API key).

Muestra cómo tratar una API externa poco confiable: timeout, reintentos con
backoff exponencial solo en errores transitorios, y mensajes claros cuando falla.
"""

from __future__ import annotations

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .base import Tool, ToolError

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


def get_json(url: str, params: dict, timeout: float = 8.0, retries: int = 2) -> dict:
    full_url = f"{url}?{urlencode(params)}"
    for attempt in range(retries + 1):
        try:
            with urlopen(Request(full_url, headers={"User-Agent": "store-ops-agent"}), timeout=timeout) as r:
                return json.load(r)
        except HTTPError as e:
            transient = e.code == 429 or 500 <= e.code < 600
            if transient and attempt < retries:
                time.sleep(0.5 * 2**attempt)
                continue
            raise ToolError(f"El servicio de clima respondió con error {e.code}.") from e
        except (URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(0.5 * 2**attempt)
                continue
            raise ToolError("No pude conectarme al servicio de clima. Intenta más tarde.") from e
    raise ToolError("No pude obtener el clima.")  # pragma: no cover


def get_weather(city: str, days: int = 3, country_code: str = "CO") -> str:
    geo = get_json(
        GEOCODING_URL, {"name": city, "count": 1, "language": "es", "format": "json", "countryCode": country_code}
    )
    results = geo.get("results") or []
    if not results:
        raise ToolError(f"No encontré la ciudad '{city}' en {country_code}. Pide al usuario que la confirme.")
    place = results[0]
    forecast = get_json(
        FORECAST_URL,
        {
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum",
            "timezone": "auto",
            "forecast_days": days,
        },
    )
    d = forecast["daily"]
    return json.dumps(
        {
            "lugar": ", ".join(x for x in [place.get("name"), place.get("admin1"), place.get("country")] if x),
            "dias": [
                {
                    "fecha": d["time"][i],
                    "max_c": d["temperature_2m_max"][i],
                    "min_c": d["temperature_2m_min"][i],
                    "prob_lluvia_pct": d["precipitation_probability_max"][i],
                    "lluvia_mm": d["precipitation_sum"][i],
                }
                for i in range(len(d["time"]))
            ],
        },
        ensure_ascii=False,
    )


def make_weather_tool() -> Tool:
    return Tool(
        name="get_weather",
        description=(
            "Pronóstico diario (temperatura máxima/mínima y probabilidad de lluvia) para una ciudad. "
            "Úsala para planear entregas o cuando pregunten por el clima. El primer día es hoy."
        ),
        parameters={
            "type": "object",
            "properties": {
                "city": {"type": "string", "minLength": 2, "description": "Nombre de la ciudad, ej. 'Medellín'"},
                "days": {"type": "integer", "minimum": 1, "maximum": 7, "description": "Días de pronóstico"},
                "country_code": {"type": "string", "description": "Código ISO de 2 letras. Por defecto CO"},
            },
            "required": ["city"],
            "additionalProperties": False,
        },
        fn=get_weather,
    )
