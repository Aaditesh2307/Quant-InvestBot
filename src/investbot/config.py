"""Settings loader. Every value used by the model is recorded in the run so results are reproducible."""
from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS = PROJECT_ROOT / "config" / "settings.toml"


def load_settings(path: str | Path | None = None, overrides: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    path = Path(path) if path else DEFAULT_SETTINGS
    with open(path, "rb") as f:
        settings = tomllib.load(f)
    settings = copy.deepcopy(settings)
    for section, values in (overrides or {}).items():
        for k, v in values.items():
            if v is not None:
                settings.setdefault(section, {})[k] = v
    v = settings["valuation"]
    if v["discount_rate"] <= v["terminal_growth"] + 0.02:
        raise ValueError("discount_rate must exceed terminal_growth by at least 2 percentage points")
    return settings


def load_dotenv(path: str | Path | None = None) -> None:
    """Minimal .env loader (no dependency). Existing environment variables win."""
    path = Path(path) if path else PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if v.strip():
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
