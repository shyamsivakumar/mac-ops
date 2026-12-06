from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
from typing import Any

if __package__:
    from . import core_store
else:
    import core_store

_QUEUE_FILE = core_store._QUEUE_FILE
Queue = core_store.Queue
Unreadable = core_store.Unreadable


def load(directory: str | Path) -> Queue | Unreadable:
    return core_store.load_queue(directory)


def load_for_dispatch(directory: str | Path, stop_dispatch: Callable[[str], None]) -> dict[str, Any]:
    return core_store.load_queue_for_dispatch(directory, stop_dispatch)


def save(queue: Queue) -> None:
    core_store.save_queue(queue)


__all__ = ["Queue", "Unreadable", "_QUEUE_FILE", "load", "load_for_dispatch", "os", "save"]
