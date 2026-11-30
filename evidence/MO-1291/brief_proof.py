"""Prove the empirical rule reaches every brief text, and the ticket cutter.

Runs against whichever checkout it lives in, so the same script gives the red
run on origin/main and the green run on the branch.
"""
import importlib.machinery
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BIN = ROOT / "coordinator" / "bin"
sys.path.insert(0, str(BIN))
ticket = importlib.machinery.SourceFileLoader("ticket", str(BIN / "ticket")).load_module()
import gate_policy  # noqa: E402
import lane_briefs  # noqa: E402

# alpha-agent#436 is an open pull request; d245d78 is its head when this ran.
HEAD = "d245d78193686dab60a6ef6e5bc32e93c1cb2934"
RULE = "Be empirical"

gate = gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 1291, 2, HEAD, False)
reviewer = gate_policy.build_gate_brief({"key": "AA"}, "shyamsivakumar/alpha-agent", 438, 436, HEAD, False)
item = {"url": "https://github.com/shyamsivakumar/mac-ops/issues/1291",
        "reviewerAlias": "kimi", "type": "standard", "body": "Brief text change."}
build = ticket.assemble_brief(ticket.load_config(), item,
                              "ticket:shyamsivakumar/mac-ops#1291:a1", {"comments": []})
cutter = lane_briefs.RECUT_BRIEF

cases = [
    ("gate brief (lane mode)", gate, RULE),
    ("reviewer gate brief", reviewer, RULE),
    ("build brief", build, RULE),
    ("ticket cutter", cutter, "every acceptance line name the command that proves it"),
]
failed = 0
for name, text, needle in cases:
    ok = needle in text
    failed += 0 if ok else 1
    line = next((l for l in text.splitlines() if needle in l), "")
    print(f"{'PASS' if ok else 'FAIL'} {name}")
    print(f"  {line.strip()[:200]}")
sys.exit(1 if failed else 0)
