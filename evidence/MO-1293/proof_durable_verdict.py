"""MO-1293 proof: a merged PASS closes its issue when the gate thread is gone.

Runs the real `ticket close` path and the real lane `gate_verdict` against the
live journal record for alpha-agent PR 434 head c8d499a7, with every write
stubbed, so the proof closes nothing and merges nothing. Then shows a head
with no recorded PASS is still refused.
"""

import importlib.util
import io
import json
import sys
import contextlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
sys.path.insert(0, str(ROOT / "coordinator" / "overnight"))

REPO, ISSUE, PR = "shyamsivakumar/alpha-agent", 426, 434
HEAD = "c8d499a7195f9ad59a340ca4b684bc7e59d671ec"
THREAD = "T-01a22b91-6fbb-7006-9b3e-00b3ef75986e"
MERGE = "52ebafaeb88199ff69f92586a60e7ba1382d904b"


def load_ticket():
    spec = importlib.util.spec_from_loader(
        "ticket", importlib.machinery.SourceFileLoader("ticket", str(ROOT / "coordinator" / "bin" / "ticket")))
    module = importlib.util.module_from_spec(spec)
    sys.modules["ticket"] = module
    spec.loader.exec_module(module)
    return module


def args_for(head, thread=THREAD):
    from argparse import Namespace
    return Namespace(ref=f"{REPO}#{ISSUE}", pr=PR, head=head, gate_thread=thread)


def close(ticket, head, record_calls):
    """Run cmd_close with every write stubbed; return the outcome line."""
    pull = {"state": "MERGED", "headRefOid": head, "body": f"Refs #{ISSUE}", "mergeCommit": {"oid": MERGE},
            "baseRefName": "main"}

    class Checklist:
        def run_check(self, *a, **k):
            return {"items": [{"item": "proof file", "status": "pass", "detail": "stubbed by the proof"}]}

        def blocking(self, items):
            return []

        def report(self, items, target=""):
            return "stubbed by the proof"

    out = io.StringIO()
    with contextlib.redirect_stdout(out), \
            counts("gh_json", lambda *a, **k: pull), \
            counts("close_check_module", lambda: Checklist()), \
            counts("gh", lambda cmd: record_calls.append(cmd) or "stubbed"):
        try:
            ticket.cmd_close(args_for(head))
        except ticket.Refuse as exc:
            return f"REFUSED: {exc}", out.getvalue()
    return out.getvalue().strip().splitlines()[-1], out.getvalue()


class counts:
    """Replace one function on the ticket module for the duration of a `with`."""

    def __init__(self, name, replacement):
        self.name, self.replacement = name, replacement

    def __enter__(self):
        self.module = sys.modules["ticket"]
        self.saved = getattr(self.module, self.name)
        setattr(self.module, self.name, self.replacement)
        return self

    def __exit__(self, *exc):
        setattr(self.module, self.name, self.saved)


def main():
    import journal

    # The close writes a `ticket_closed` row; a proof run must not touch the
    # live journal, so only that write is stubbed.
    journal.emit = lambda *a, **k: None
    ticket = load_ticket()
    print(f"ticket close on {REPO}#{ISSUE} --pr {PR} --head {HEAD} --gate-thread {THREAD}")

    live = ticket.t3_call("t3_thread_read", {"threadId": THREAD, "view": "messages", "limit": 5})
    print(f"the gate thread now: {json.dumps(live)[:160]}")

    reader = getattr(ticket, "recorded_pass", None)
    record = reader(REPO, PR, HEAD) if reader else None
    print(f"durable record for {HEAD[:8]}: "
          f"{json.dumps(record) if reader else 'this build has no durable reader'}")

    calls = []
    outcome, out = close(ticket, HEAD, calls)
    for line in out.strip().splitlines():
        print(f"  print| {line}")
    print(f"outcome: {outcome}")
    print(f"issue close calls: {[cmd for cmd in calls if cmd[:2] == ['issue', 'close']]}")

    other = "b" * 40
    outcome, out = close(ticket, other, [])
    print(f"head with no recorded PASS ({other[:8]}): {outcome}")
    print(f"record for that head: {json.dumps(reader(REPO, PR, other)) if reader else 'none'}")

    # The lane reads the same record, so its close step is reached at all.
    import lane_driver as lane

    def gone(tool, args):
        raise __import__("subprocess").CalledProcessError(
            1, ["t3mcp"], output=json.dumps([{"type": "text", "text": '{"code": "thread_not_found"}'}]))

    lane.t3 = gone
    lane.DRY = True
    if not hasattr(lane.gate_policy, "recorded_pass"):
        print("this build has no lane reader either: the lane never reaches its close step")
        return
    ledger = {}
    print(f"lane gate_verdict on {HEAD[:8]}: {lane.gate_verdict(REPO, PR, HEAD, 'main', ledger)[0]}")
    print(f"lane gate_verdict on {other[:8]} (no record, no gate attempt): "
          f"{lane.gate_verdict(REPO, PR, other, 'main', ledger)[0]}")

    # The live check reads a bold verdict as a PASS, so the record it writes
    # has to read back the same way.
    import gate_policy

    bold = gate_policy.pass_lines(f"**PROVIDES: PASS {HEAD}**\n**CHECK: PASS {HEAD}**\n**VERDICT: PASS**\n")
    print(f"recorded from a bold reply: {bold.splitlines()}")
    print(f"complete_pass on those recorded lines: {gate_policy.complete_pass(bold, HEAD)}")


if __name__ == "__main__":
    main()
