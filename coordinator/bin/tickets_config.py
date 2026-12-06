from __future__ import annotations

from pathlib import Path
from typing import Any

if __package__:
    from . import core_store
else:
    import core_store


def path() -> Path:
    return core_store.tickets_config_path(__file__)


def load() -> dict[str, Any]:
    return core_store.load_tickets_config(__file__)
