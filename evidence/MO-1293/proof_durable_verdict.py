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
    import tempfile
    import os

    # The close writes a `ticket_closed` row; a proof run must not touch the
    # live journal, so only that write is stubbed.
    journal.emit = lambda *a, **k: None
    ticket = load_ticket()
    print(f"ticket close on {REPO}#{ISSUE} --pr {PR} --head {HEAD} --gate-thread {THREAD}")

    live = ticket.t3_call("t3_thread_read", {"threadId": THREAD, "view": "messages", "limit": 5})
    print(f"the gate thread now: {json.dumps(live)[:160]}")

    reader = getattr(ticket, "recorded_pass", None)
    record = reader(REPO, PR, HEAD) if reader else None
    print(f"live legacy record for {HEAD[:8]} (no recorded CHECK/PROVIDES lines): {json.dumps(record)}")

    calls = []
    outcome, out = close(ticket, HEAD, calls)
    print(f"legacy row without CHECK/PROVIDES outcome: {outcome}")
    print(f"legacy issue close calls: {[cmd for cmd in calls if cmd[:2] == ['issue', 'close']]}")

    # Now test a durable journal row containing the recorded PROVIDES/CHECK/VERDICT lines.
    proof_lines = f"PROVIDES: PASS {HEAD}\nCHECK: PASS {HEAD}\nVERDICT: PASS"
    with tempfile.TemporaryDirectory() as scratch:
        Path(scratch, "events-2026-11.jsonl").write_text(
            json.dumps({
                "v": 1, "ts": 1, "event": "gate_verdict", "actor": "lane", "repo": REPO,
                "ticket": ISSUE, "pr": PR, "head": HEAD, "thread": THREAD, "kind": "gate",
                "data": {"verdict": "PASS", "lines": proof_lines, "base": "main"},
            }) + "\n"
        )
        old_dir = os.environ.get("COORD_JOURNAL_DIR")
        os.environ["COORD_JOURNAL_DIR"] = scratch
        try:
            dur_calls = []
            dur_outcome, dur_out = close(ticket, HEAD, dur_calls)
            for line in dur_out.strip().splitlines():
                print(f"  print| {line}")
            print(f"durable row with CHECK/PROVIDES outcome: {dur_outcome}")
            print(f"durable issue close calls: {[cmd for cmd in dur_calls if cmd[:2] == ['issue', 'close']]}")

            other = "b" * 40
            o_outcome, _ = close(ticket, other, [])
            print(f"head with no recorded PASS ({other[:8]}): {o_outcome}")
            print(f"record for that head: {json.dumps(reader(REPO, PR, other)) if reader else 'none'}")

            import lane_driver as lane

            def gone(tool, args):
                raise __import__("subprocess").CalledProcessError(
                    1, ["t3mcp"], output=json.dumps([{"type": "text", "text": '{"code": "thread_not_found"}'}]))

            lane.t3 = gone
            lane.DRY = True
            receipts = Path(scratch, "receipts.json")
            receipts.write_text(json.dumps({f"gate:{REPO}#{PR}:{HEAD}": THREAD, f"base:{THREAD}": "main"}))
            saved_receipts = lane.RECEIPTS
            lane.RECEIPTS = str(receipts)
            try:
                print(f"lane gate_verdict on {HEAD[:8]} (durable lines): {lane.gate_verdict(REPO, PR, HEAD, 'main', {})[0]}")
                print(f"lane gate_verdict on {other[:8]} (no record): {lane.gate_verdict(REPO, PR, other, 'main', {})[0]}")
            finally:
                lane.RECEIPTS = saved_receipts
        finally:
            if old_dir is None:
                os.environ.pop("COORD_JOURNAL_DIR", None)
            else:
                os.environ["COORD_JOURNAL_DIR"] = old_dir

    # The live check reads a bold verdict as a PASS, so the record it writes
    # has to read back the same way.
    import gate_policy

    bold = gate_policy.pass_lines(f"**PROVIDES: PASS {HEAD}**\n**CHECK: PASS {HEAD}**\n**VERDICT: PASS**\n")
    print(f"recorded from a bold reply: {bold.splitlines()}")
    print(f"complete_pass on those recorded lines: {gate_policy.complete_pass(bold, HEAD)}")


if __name__ == "__main__":
    main()
