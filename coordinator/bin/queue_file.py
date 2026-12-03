from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_QUEUE_FILE = "queue.json"


class Unreadable(ValueError):
    pass


@dataclass(frozen=True)
class Queue:
    directory: Path
    data: dict

    @property
    def items(self) -> list[dict]:
        return self.data["items"]

    @property
    def gated_heads(self) -> dict:
        return self.data.get("gatedHeads") or {}

    def gated_head(self, request_id: str) -> int | None:
        entry = self.gated_heads.get(request_id)
        return entry.get("id") if isinstance(entry, dict) else entry

    def item_for(self, request_id: str) -> dict | None:
        return next((item for item in self.items if item.get("args", {}).get("clientRequestId") == request_id), None)

    def queued_ids(self) -> set[int]:
        return {item["id"] for item in self.items}


def load(directory: str | Path) -> Queue | Unreadable:
    directory = Path(directory)
    try:
        with (directory / _QUEUE_FILE).open(encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return Queue(directory, {"items": []})
    except (OSError, ValueError) as exc:
        return Unreadable(f"cannot read queue.json ({type(exc).__name__})")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return Unreadable("queue.json has no valid items list")
    if any(not isinstance(item, dict) or type(item.get("id")) is not int
           or not isinstance(item.get("args", {}), dict) for item in data["items"]):
        return Unreadable("queue.json has an invalid item")
    heads = data.get("gatedHeads")
    if heads is not None and (not isinstance(heads, dict) or any(
            type(record.get("id") if isinstance(record, dict) else record) not in (int, type(None))
            for record in heads.values())):
        return Unreadable("queue.json has an invalid gatedHeads map")
    return Queue(directory, data)


def load_for_dispatch(directory: str | Path, stop_dispatch: Callable[[str], None]) -> dict:
    primary = Path(directory) / _QUEUE_FILE
    if not os.path.exists(primary):
        return {"next": 1, "items": []}
    with primary.open() as stream:
        try:
            return json.load(stream)
        except json.JSONDecodeError:
            previous = primary.with_suffix(".json.prev")
            if os.path.exists(previous):
                stop_dispatch("queue.json is not valid JSON, read queue.json.prev")
                with previous.open() as snapshot:
                    return json.load(snapshot)
            stop_dispatch("queue.json invalid and no queue.json.prev")
            return {"next": 1, "items": []}


def save(queue: Queue) -> None:
    primary = queue.directory / _QUEUE_FILE
    temporary = primary.with_suffix(".json.tmp")
    with temporary.open("w") as stream:
        json.dump(queue.data, stream, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    if os.path.exists(primary) and not os.path.exists(queue.directory / "dispatch.stopped"):
        shutil.copyfile(primary, primary.with_suffix(".json.prev"))
    os.replace(temporary, primary)
