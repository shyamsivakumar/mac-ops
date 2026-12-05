from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any, cast

_QUEUE_FILE = "queue.json"


class Unreadable(ValueError, RuntimeError):
    """Raised or returned when queue state cannot be read or fails validation."""


@dataclass(frozen=True)
class Queue:
    directory: Path
    data: dict[str, Any]

    @property
    def items(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.data["items"])

    @property
    def gated_heads(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.data.get("gatedHeads") or {})

    def gated_head(self, request_id: str) -> int | None:
        entry = self.gated_heads.get(request_id)
        return cast("int | None", entry.get("id") if isinstance(entry, dict) else entry)

    def item_for(self, request_id: str) -> dict[str, Any] | None:
        return next((item for item in self.items if item.get("args", {}).get("clientRequestId") == request_id), None)

    def queued_ids(self) -> set[int]:
        return {int(item["id"]) for item in self.items}


@contextmanager
def file_lock(path: str | Path, *, exclusive: bool = True, blocking: bool = True) -> Iterator[None]:
    lock_path = Path(path)
    if exclusive:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = (os.O_CREAT | os.O_RDWR) if exclusive else (os.O_RDONLY if lock_path.is_dir() else os.O_CREAT | os.O_RDONLY)
    fd, locked = os.open(lock_path, flags, 0o644), False
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB))
        locked = True
        yield
    finally:
        try:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def atomic_write_text(path: str | Path, text: str, *, mode: int | None = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    resolved_mode = mode
    if resolved_mode is None:
        with suppress(FileNotFoundError):
            resolved_mode = stat.S_IMODE(target.stat().st_mode)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp, closed = Path(raw_tmp), False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            closed = True
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if resolved_mode is not None:
            os.chmod(tmp, resolved_mode)
        os.replace(tmp, target)
    except BaseException:
        if not closed:
            os.close(fd)
        with suppress(OSError):
            tmp.unlink()
        raise


def atomic_write_json(path: str | Path, payload: Any, *, indent: int | None = 1, mode: int | None = None) -> None:
    atomic_write_text(path, json.dumps(payload, indent=indent), mode=mode)


def load_queue(directory: str | Path) -> Queue | Unreadable:
    root = Path(directory)
    try:
        with (root / _QUEUE_FILE).open(encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return Queue(root, {"items": []})
    except (OSError, ValueError) as exc:
        return Unreadable(f"cannot read {_QUEUE_FILE} ({type(exc).__name__})")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return Unreadable(f"{_QUEUE_FILE} has no valid items list")
    if any(not isinstance(item, dict) or type(item.get("id")) is not int
           or not isinstance(item.get("args", {}), dict) for item in data["items"]):
        return Unreadable(f"{_QUEUE_FILE} has an invalid item")
    heads = data.get("gatedHeads")
    if heads is not None and (not isinstance(heads, dict) or any(
            type(record.get("id") if isinstance(record, dict) else record) not in (int, type(None))
            for record in heads.values())):
        return Unreadable(f"{_QUEUE_FILE} has an invalid gatedHeads map")
    return Queue(root, data)


def load_queue_for_dispatch(directory: str | Path, stop_dispatch: Callable[[str], None]) -> dict[str, Any]:
    primary = Path(directory) / _QUEUE_FILE
    if not primary.exists():
        return {"next": 1, "items": []}
    with primary.open(encoding="utf-8") as stream:
        try:
            return cast(dict[str, Any], json.load(stream))
        except json.JSONDecodeError:
            previous = primary.with_suffix(".json.prev")
            if previous.exists():
                stop_dispatch(f"{_QUEUE_FILE} is not valid JSON, read {_QUEUE_FILE}.prev")
                with previous.open(encoding="utf-8") as snapshot:
                    return cast(dict[str, Any], json.load(snapshot))
            stop_dispatch(f"{_QUEUE_FILE} invalid and no {_QUEUE_FILE}.prev")
            return {"next": 1, "items": []}


def save_queue(queue: Queue) -> None:
    primary = queue.directory / _QUEUE_FILE
    payload = json.dumps(queue.data, indent=1)
    if primary.exists() and not (queue.directory / "dispatch.stopped").exists():
        shutil.copyfile(primary, primary.with_suffix(".json.prev"))
    atomic_write_text(primary, payload)


def tickets_config_path(module_file: str | Path = __file__) -> Path:
    if override := os.environ.get("COORDQ_TICKETS_CONFIG"):
        return Path(override)
    local = Path.home() / ".coordinator" / "tickets.json"
    try:
        local.lstat()
    except FileNotFoundError:
        return Path(module_file).resolve().parents[1] / "config" / "tickets.json"
    return local


def load_tickets_config(module_file: str | Path = __file__) -> dict[str, Any]:
    source = tickets_config_path(module_file)
    with source.open(encoding="utf-8") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise ValueError(f"{source} must contain a JSON object")
    return config
