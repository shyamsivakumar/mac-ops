"""Prove the empirical rule reaches the build brief, and name the other briefs.

Runs against whichever checkout it lives in, so the same script gives the red
run on origin/main and the green run on the branch. origin/main already carries
the rule in the gate brief (through gate_bar.GATE_BAR, Refs #1292) and in the
ticket cutter text; the build brief is the gap this branch fills. The script
checks the whole set so a later deletion of either source is visible.

The script measures: does each brief carry the rule, and does the gate brief
carry it exactly once (the branch adds no duplicate)?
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

# shyamsivakumar/alpha-agent#436, read with gh pr view; the brief text does
# not depend on the head value beyond echoing it.
HEAD = "d245d78193686dab60a6ef6e5bc32e93c1cb2934"
GATE_RULE = "be empirical, prove it empirically"
BUILD_RULE = "Be empirical. Prove every claim by running it."
CUTTER_RULE = "each acceptance check and the output or before/after number"

gate = gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 1291, 2, HEAD, False)
reviewer = gate_policy.build_gate_brief({"key": "AA"}, "shyamsivakumar/alpha-agent", 438, 436, HEAD, False)
item = {"url": "https://github.com/shyamsivakumar/mac-ops/issues/1291",
        "reviewerAlias": "kimi", "type": "standard", "body": "Brief text change."}
build = ticket.assemble_brief(ticket.load_config(), item,
                              "ticket:shyamsivakumar/mac-ops#1291:a1", {"comments": []})
cutter = lane_briefs.RECUT_BRIEF

cases = [
    ("gate brief (lane mode)", gate, GATE_RULE),
    ("reviewer gate brief", reviewer, GATE_RULE),
    ("build brief", build, BUILD_RULE),
    ("ticket cutter", cutter, CUTTER_RULE),
]
failed = 0
for name, text, needle in cases:
    ok = needle in text
    failed += 0 if ok else 1
    line = next((l for l in text.splitlines() if needle in l), "")
    print(f"{'PASS' if ok else 'FAIL'} {name}")
    print(f"  {line.strip()[:200]}")

copies = gate.lower().count("be empirical")
print(f"{'PASS' if copies == 1 else 'FAIL'} gate brief carries the rule once (found {copies})")
failed += 0 if copies == 1 else 1
sys.exit(1 if failed else 0)
