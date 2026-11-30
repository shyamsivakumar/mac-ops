"""What the merge pass does with a passing prompt change and with loop code.

Run it against a checkout to read that checkout's answers:

    python3 evidence/MO-1296/proof.py <repo root>

The same file runs on origin/main (before this change) and on the branch
(after it), so the two printed answers are the before and after of the one
decision: a prompt change's merge line in place of the hold line, and the
loop-code hold left alone.
"""
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
for folder in (ROOT / "coordinator" / "bin", ROOT / "coordinator" / "overnight"):
    sys.path.insert(0, str(folder))

import lane_driver  # noqa: E402
import prompt_paths  # noqa: E402

REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40
PR = {"number": 544, "baseRefName": "main", "labels": []}
GATE = {"threadId": "gate"}


def probe(state, labels=(), dry=True):
    """The line the merge pass writes for one path state."""
    raised, journaled = [], []
    lane_driver.CFG = {REPO: {"key": "MO", "projectId": "fixture"}}
    with patch.object(lane_driver, "DRY", dry), \
         patch.object(lane_driver, "prompt_pull", return_value=state), \
         patch.object(lane_driver, "publisher_status", return_value=None), \
         patch.object(lane_driver, "clear_gate_round_decision", return_value=True), \
         patch.object(lane_driver, "merge_mode", return_value="lane"), \
         patch.object(lane_driver, "publish_decision", lambda item: raised.append(item) or "wrote"), \
         patch.object(lane_driver, "journal_event", lambda event, repo, number, head, **f: journaled.append((event, f))):
        line = lane_driver.merge_passed_pr(REPO, 544, HEAD, {**PR, "labels": list(labels)}, 543, GATE, {})
    return line, [item["id"] for item in raised], journaled


def show(name, *args, **kwargs):
    line, raised, journaled = probe(*args, **kwargs)
    print(f"{name}: {line}")
    if raised:
        print(f"  board item: {', '.join(raised)}")
    for event, fields in journaled:
        print(f"  journal: {event} {fields}")


print(f"root: {ROOT}")
show("prompt change, dry run", prompt_paths.HOLD)
show("loop code, dry run", prompt_paths.LOOP_HOLD)
# A list that carries loop code and prompt text is loop code: merging is the
# direction that needs guarding.
mixed = ["skills/x/SKILL.md", "coordinator/overnight/lane_driver.py"]
print("mixed skill + loop code scans as:", prompt_paths.prompt_scan(mixed))
show("mixed skill + loop code, dry run", prompt_paths.prompt_scan(mixed))
show("loop code, no release label", prompt_paths.LOOP_HOLD, dry=False)
show("loop code, merge:human-ok label", prompt_paths.LOOP_HOLD,
     labels=[{"name": "merge:human-ok"}])

# The board's account of a prompt merge: the event carries `prompt: true`.
events = []
with patch.object(lane_driver, "DRY", False), \
     patch.object(lane_driver, "journal_event", lambda event, repo, number, head, **f: events.append((event, f))):
    lane_driver.CFG = {REPO: {"key": "MO", "projectId": "fixture"}}
    lane_driver.journal_merged("shyamsivakumar/fixture", 999999, HEAD, {},
                               thread="gate", base="main", landed_base="main", prompt=True)
print("prompt merge journal:", events)

import gate_policy  # noqa: E402

brief = gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/fixture", 543, 544, HEAD,
                                     False, prompt=True)
print("prompt gate brief heading:", brief.splitlines()[0])
print("prompt gate brief orders the merge:", "gh pr merge 544 -R shyamsivakumar/fixture" in brief)
print("prompt gate brief says never auto-merges:", "never auto-merges" in brief)
