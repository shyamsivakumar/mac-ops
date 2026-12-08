#!/usr/bin/env python3
import json, sys
from pathlib import Path

if __package__:
    from . import core_scheduler
else:
    _BIN = str(Path(__file__).resolve().parent)
    if _BIN not in sys.path:
        sys.path.insert(0, _BIN)
    import core_scheduler

time = core_scheduler.time
ROOT = core_scheduler.ROOT
quota_path = core_scheduler.quota_path
day_of = core_scheduler.day_of
parse_iso = core_scheduler.parse_iso
_num = core_scheduler._num
_load = core_scheduler._load
_cursor = core_scheduler._cursor
spend_through = core_scheduler.spend_through
_locked = core_scheduler._locked
_turn = core_scheduler._turn
_runner_enabled = core_scheduler._runner_enabled
_runner_rows = core_scheduler._runner_rows
read_rows = core_scheduler.read_rows
refusal = core_scheduler.refusal
reset_event = core_scheduler.reset_event
state = core_scheduler.state
sample = core_scheduler.sample
report = core_scheduler.report

if __name__ == "__main__":
    a = sys.argv[1:]; p = None
    if a[:1] == ["--path"]: p, a = a[1], a[2:]
    c = a[0] if a else "report"
    if c == "report": report(path=p)
    elif c == "sample": print(json.dumps(sample(path=p)))
    elif c == "state": print(json.dumps(state(a[1], path=p)))
    elif c == "refusal": print(json.dumps(refusal(a[1], path=p)))
    elif c == "reset": print(json.dumps(reset_event(a[1], a[2], a[3], path=p)))
    else: raise SystemExit("usage: quota.py [--path FILE] sample|refusal|reset|state|report")
