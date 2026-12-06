from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


@dataclass
class Settings:
    db_path: Path
    llm_provider: str
    llm_model: str
    max_steps: int

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            db_path=Path(os.getenv("DB_PATH", "data/tienda.db")),
            llm_provider=os.getenv("LLM_PROVIDER", "anthropic"),
            llm_model=os.getenv("LLM_MODEL", "claude-haiku-5-5"),
            max_steps=int(os.getenv("MAX_STEPS", "8")),
        )
