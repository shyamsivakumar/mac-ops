"""Typed Tier-0 stall state-machine core primitives."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, MutableMapping
from pathlib import Path
from typing import Any, TypeVar

STALL_CAP: int = 3
ALERT_ID: str = "factory-overnight-stall"

_StateT = TypeVar("_StateT", bound=MutableMapping[str, Any])


def new_state() -> dict[str, Any]:
    """Return an empty stall state."""
    return {"items": {}, "board_idle": 0}


def state_path(root: str | Path) -> Path:
    """Return the path of the file that holds the stall state."""
    return Path(root) / "run" / "stall-state.json"


def marker(head: object, receipt: object) -> str:
    """Return the marker of one item: its commit and its receipt."""
    return f"{head or ''}|{receipt or ''}"


def moved(state: Mapping[str, Any], key: str, item_marker: str) -> bool:
    """Return True when the item's marker changed since the last tick."""
    entry = (state.get("items") or {}).get(key)
    if not isinstance(entry, dict):
        return False
    previous = entry.get("marker")
    return previous is not None and bool(previous != item_marker)


def pending(state: Mapping[str, Any], key: str, item_marker: str, cap: int = STALL_CAP) -> bool:
    """Return True when this tick could report the item as stalled."""
    entry = (state.get("items") or {}).get(key)
    if not isinstance(entry, dict):
        return False
    previous = entry.get("marker")
    if previous is None or previous != item_marker:
        return False
    return int(entry.get("idle") or 0) + 1 >= cap


def board_pending(state: Mapping[str, Any], cap: int = STALL_CAP) -> bool:
    """Return True when this tick could stall the board."""
    return int(state.get("board_idle") or 0) + 1 >= cap


def observe(state: MutableMapping[str, Any], key: str, item_marker: str,
            cap: int = STALL_CAP) -> dict[str, Any] | None:
    """Record one tick of one item and return the stall event, or None."""
    items = state.setdefault("items", {})
    raw_entry = items.get(key)
    entry: dict[str, Any] = dict(raw_entry) if isinstance(raw_entry, dict) else {}
    previous = entry.get("marker")
    if previous is None:
        entry = {"marker": item_marker, "idle": 1, "stalled": False}
    elif item_marker != previous:
        entry = {"marker": item_marker, "idle": 0, "stalled": False}
    else:
        entry["idle"] = min(int(entry.get("idle") or 0) + 1, cap)
    items[key] = entry
    if entry["idle"] >= cap and not entry.get("stalled"):
        entry["stalled"] = True
        items[key] = entry
        return {"kind": "item", "item": key, "idle": entry["idle"], "cap": cap}
    return None


def prune(state: _StateT, keys: Collection[str]) -> _StateT:
    """Return the state with the items that left the board dropped."""
    items = state.get("items")
    if not isinstance(items, dict):
        return state
    state["items"] = {key: entry for key, entry in items.items() if key in keys}
    return state


def arrived(state: MutableMapping[str, Any], keys: Iterable[str]) -> set[str]:
    """Record the board's items and return the ones that just arrived."""
    seen = state.get("board")
    if not isinstance(seen, dict):
        seen = {}
    current = tuple(keys)
    fresh = {key for key in current if key not in seen}
    state["board"] = {key: True for key in current}
    return fresh


def board(state: MutableMapping[str, Any], progressed: bool, items: int = 0,
          cap: int = STALL_CAP) -> dict[str, Any] | None:
    """Record one tick of the board and return the board stall event, or None."""
    if not items:
        state["board_idle"] = 0
        state.pop("board_alerted", None)
        return None
    if not state.get("board_seen"):
        state["board_seen"] = True
        progressed = False
    if progressed:
        state["board_idle"] = 0
        state.pop("board_alerted", None)
        return None
    idle = min(int(state.get("board_idle") or 0) + 1, cap)
    state["board_idle"] = idle
    if idle >= cap and not state.get("board_alerted"):
        return {"kind": "board", "idle": idle, "cap": cap}
    return None


def delivered(state: _StateT) -> _StateT:
    """Record that the board alert reached the operator."""
    state["board_alerted"] = True
    return state


def continues(state: object, cap: int = STALL_CAP) -> bool:
    """Return True when the board stall is still on."""
    if not isinstance(state, dict) or not state.get("board_alerted"):
        return False
    return int(state.get("board_idle") or 0) >= cap


def alarm_cause(reason: str, state: object) -> str:
    """Return the cause of the board stall: the reason and the stalled repos."""
    items = state.get("items") if isinstance(state, dict) else None
    stalled: list[str] = sorted(
        key for key, entry in (items or {}).items()
        if isinstance(entry, dict) and entry.get("stalled")
    )
    return reason + " | stalled: " + (", ".join(stalled) if stalled else "none")
