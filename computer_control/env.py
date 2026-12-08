"""Read settings such as API keys from the environment or a ``.env`` file. Values are never logged."""

from __future__ import annotations

import os
from pathlib import Path


def _parse(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def find_dotenv(start: str | Path | None = None) -> Path | None:
    """The nearest ``.env`` in ``start`` (default: current directory) or a parent directory."""
    here = Path(start or os.getcwd()).resolve()
    for folder in (here, *here.parents):
        candidate = folder / ".env"
        if candidate.is_file():
            return candidate
    return None


def get_setting(name: str, default: str | None = None, *, dotenv: str | Path | None = None) -> str | None:
    """Environment variable first, then the nearest ``.env`` file."""
    if os.environ.get(name):
        return os.environ[name]
    path = Path(dotenv) if dotenv else find_dotenv()
    if path is not None and path.is_file():
        values = _parse(path)
        value = values.get(name)
        if not value:  # accept any letter case, e.g. deepseek_api_key
            value = next((v for k, v in values.items() if k.upper() == name.upper() and v), None)
        if value:
            return value
    return default
