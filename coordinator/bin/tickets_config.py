import json
import os
from pathlib import Path


def path() -> Path:
    override = os.environ.get("COORDQ_TICKETS_CONFIG")
    if override:
        return Path(override)

    local = Path.home() / ".coordinator" / "tickets.json"
    try:
        local.lstat()
    except FileNotFoundError:
        return Path(__file__).resolve().parents[1] / "config" / "tickets.json"
    return local


def load() -> dict:
    source = path()
    with source.open(encoding="utf-8") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise ValueError(f"{source} must contain a JSON object")
    return config
