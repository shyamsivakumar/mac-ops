#!/usr/bin/env python3
"""Print one factory status line from the last 24 h of journal and provider blocks."""

import argparse, json, os, sys

if __package__:
    from . import core_status
else:
    _BIN_DIR = os.path.dirname(os.path.realpath(__file__))
    if _BIN_DIR not in sys.path:
        sys.path.insert(0, _BIN_DIR)
    import core_status

MONTH_FILE = core_status.MONTH_FILE
FRACTION = core_status.FRACTION
GATE_CLEARS = core_status.GATE_CLEARS
CAP_CLEARS = core_status.CAP_CLEARS
ATTEMPT_ENDS = core_status.ATTEMPT_ENDS
_finite = core_status._finite
_scalar = core_status._scalar
_expiry = core_status._expiry
count_blocked_providers = core_status.count_blocked_providers
read_journal = core_status.read_journal
summarize = core_status.summarize
learner_notice = core_status.learner_notice
format_line = core_status.format_line


def main(argv=None):
    p = argparse.ArgumentParser(description="One-line factory status from the last 24 h of journal.")
    p.add_argument("--json", action="store_true", dest="as_json")
    p.add_argument("--journal-dir", default=os.environ.get("COORD_JOURNAL_DIR") or os.path.expanduser("~/.local/state/coordinator/journal"))
    p.add_argument("--blocked-file", default=os.path.join(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), "providers-blocked.json"))
    p.add_argument("--hours", type=float, default=24.0)
    p.add_argument("--stall-minutes", type=float, default=120.0)
    p.add_argument("--now", type=float, default=None)
    a = p.parse_args(argv)
    if _finite(a.hours) is None or a.hours <= 0 or _finite(a.stall_minutes) is None or a.stall_minutes < 0 or (a.now is not None and _finite(a.now) is None):
        print("status_line: invalid numeric option", file=sys.stderr); return 2
    s = summarize(a.journal_dir, a.blocked_file, now=a.now, hours=a.hours, stall_minutes=a.stall_minutes)
    print(json.dumps(s, sort_keys=True) if a.as_json else format_line(s))
    return 0

if __name__ == "__main__": sys.exit(main())
