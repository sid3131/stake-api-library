from __future__ import annotations

import json
from pathlib import Path

PATH = Path.home() / ".stake-api.json"
KEYS = ("api_key", "user_agent", "cf_clearance")


def load() -> dict[str, str]:
    try:
        return json.loads(PATH.read_text("utf8"))
    except FileNotFoundError:
        return {}


def save(values: dict[str, str]) -> None:
    PATH.touch(mode=0o600)
    PATH.write_text(json.dumps(values, indent=2), "utf8")
