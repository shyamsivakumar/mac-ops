"""Replay complete Amp gate exports through scratch queue state."""
import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "coordinator/bin"), str(ROOT / "coordinator/overnight")]

import orb_bridge


def verdict_text(result):
    items = result["items"]
    return items[-1]["text"].splitlines()[-1].strip() if items else ""


def prove(source):
    receipts = json.loads((source / "dispatch-receipts.json").read_text())
    gates = [(key, thread) for key, thread in receipts.items() if key.startswith("gate:")]
    assert len(gates) == 3
    assert len(set(receipts[key] for key, _ in gates)) == 3
    with TemporaryDirectory(prefix="mo1298-proof-") as directory:
        queue = Path(directory)
        (queue / "dispatch-receipts.json").write_text(json.dumps(receipts))
        (queue / "orb-projects.json").write_text((source / "orb-projects.json").read_text())
        os.environ.update(COORDQ_DIR=directory, ORB_DISPATCH="0")
        coordq = runpy.run_path(str(ROOT / "coordinator/bin/coordq"))
        overnight = runpy.run_path(str(ROOT / "coordinator/overnight/overnight"))
        import lane_driver

        registry = queue / "orb-projects.json"
        needed = []
        for key, thread in gates:
            pr, head = key.removeprefix("gate:").rsplit(":", 1)
            repo, number = pr.rsplit("#", 1)
            assert not orb_bridge.registry()[1][thread].get("gateReport")
            native = subprocess.run(
                ["t3mcp", "call", "t3_thread_read", json.dumps({"threadId": thread})],
                capture_output=True, text=True, timeout=20,
            )
            assert native.returncode and "thread_not_found" in native.stdout + native.stderr
            snapshot = {"gatedHeads": {key: {"id": 1, "at": None}}}
            before = registry.read_bytes()
            _, read_only = coordq["read_dead_gate"](snapshot, key)
            report = verdict_text(read_only)
            assert report in {"VERDICT: PASS", "VERDICT: FAIL"}, (pr, read_only["thread"])
            assert registry.read_bytes() == before
            _, recorded = coordq["read_dead_gate"](snapshot, key, persist=True)
            assert verdict_text(recorded) == report
            assert orb_bridge.registry()[1][thread]["gateReport"].endswith(report)
            needed.append((repo, int(number), head, thread, report))
            print(f"{pr} {head} T3=thread_not_found Amp={report} persisted=yes")

        os.environ.update(ORB_DISPATCH="1", AMP_BIN=str(queue / "missing-amp"))
        with patch.object(lane_driver, "gate_score_on", return_value=False), patch.object(
            orb_bridge.orb, "launch", side_effect=AssertionError("unexpected gate launch")
        ):
            for repo, number, head, thread, report in needed:
                wanted = report.split()[-1]
                from_lane, gate, _ = lane_driver.gate_verdict(repo, number, head, "main", {})
                assert from_lane == wanted and gate["threadId"] == thread
                board = overnight["read_gate_report"](thread, time.monotonic() + 20, head)[0]
                assert board == wanted
                record, error = overnight["read_thread_record"](thread, time.monotonic() + 20)
                assert not error and verdict_text(record) == report
                assert not overnight["read_gate_report"](thread, time.monotonic() + 20, "0" * 40)[0]
                print(f"{repo}#{number} Amp unavailable: lane={from_lane} board={board} "
                      "parking=readable wrong-head=refused")


def failure_fixtures():
    thread = "T-diagnostic"
    head = "1" * 40
    text = f"PROVIDES: PASS {head}\nCHECK: PASS {head}\nVERDICT: PASS"
    blocks = [{"type": "text", "text": text}]
    payload = {"messages": [{"role": "assistant", "content": [*blocks, {"type": "tool_use"}]}]}
    with TemporaryDirectory(prefix="mo1298-failures-") as directory, patch.dict(
        os.environ, {"COORDQ_DIR": directory}
    ):
        path = Path(directory, "orb-projects.json")
        path.write_text("{}")
        with patch.object(orb_bridge.orb, "_run", return_value=json.dumps(payload)):
            result = orb_bridge.read_thread(thread, head, persist=True)
            assert result["thread"]["status"] == "running"
        print("tool-pending export: running, no receipt")
        for export in ("not-json", '{"messages":[null]}'):
            with patch.object(orb_bridge.orb, "_run", return_value=export):
                result = orb_bridge.read_thread(thread, head, persist=True)
                assert result["thread"]["status"] == "preparing"
        print("malformed exports: preparing, no receipt")
        with patch.object(orb_bridge.orb, "_run", side_effect=orb_bridge.orb.OrbError("timeout")):
            assert orb_bridge.read_thread(thread, head, persist=True)["thread"]["status"] == "preparing"
        print("Amp read timeout: preparing, no receipt")
        assert path.read_text() == "{}"


def review_fixes():
    """The four cases a self-review found: a report for another head, a report
    a run classified `failed`, a last-round footer, and a rate limit."""
    head, other = "a" * 40, "b" * 40
    thread = "T-11111111-2222-3333-4444-555555555555"
    wrong = f"PROVIDES: FAIL {other}\nCHECK: FAIL {other}\nVERDICT: FAIL"
    with TemporaryDirectory(prefix="mo1298-review-") as directory, patch.dict(
        os.environ, {"COORDQ_DIR": directory, "AMP_BIN": str(Path(directory, "missing-amp"))}
    ):
        path = Path(directory, "orb-projects.json")

        def read(report):
            path.write_text(json.dumps({thread: {"projectId": "p", "state": "running",
                                                 "model": "openai/gpt-6.2-astra",
                                                 "providerInstanceId": "openai-api"}}))
            export = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": report}]}]}
            with patch.object(orb_bridge.orb, "_run", return_value=json.dumps(export)):
                result = orb_bridge.read_thread(thread, head, persist=True)
            return result["thread"]["status"], bool(orb_bridge.registry()[1][thread].get("gateReport"))

        assert read(wrong) == ("preparing", False)
        assert read(wrong + "\nError: command failed") == ("preparing", False)
        assert read(f"CHECK: PASS {other}\nVERDICT: PASS") == ("preparing", False)
        assert read(f"CHECK: FAIL {head}\nOpen critical or major findings: 2\nVERDICT: FAIL") == ("completed", True)
        print("other-head and failed-run reports refused; last-round footer kept")
        path.write_text(json.dumps({thread: {"model": "openai/gpt-6.2-astra", "providerInstanceId": "openai-api"}}))
        with patch.object(orb_bridge.orb, "_run", side_effect=orb_bridge.orb.RateLimited("429 rate limit exceeded")):
            limited = orb_bridge.read_thread(thread)["thread"]
        assert limited["status"] == "failed" and limited["error"]["code"] == "rate_limited"
        assert limited["providerInstanceId"] == "openai-api" and limited["model"] == "openai/gpt-6.2-astra"
        print("rate limit: thread.error names the reviewer, launch selection kept")
        path.write_text(json.dumps({thread: {
            "title": f"gate:r/x#1:{head}", "state": "completed", "gateReport": f"CHECK: FAIL {head}\nVERDICT: FAIL"}}))
        Path(directory, "dispatch-receipts.json").write_text(json.dumps({f"gate:r/x#1:{head}": thread}))
        os.environ["ORB_DISPATCH"] = "1"
        import lane_driver
        lane_driver.RECEIPTS = str(Path(directory, "dispatch-receipts.json"))
        assert lane_driver.gate_verdict("r/x", 1, head, "main", {})[0] == "FAIL"
        path.write_text(json.dumps({thread: {"title": f"gate:r/x#1:{head}", "state": "completed", "gateReport": wrong}}))
        assert lane_driver.gate_verdict("r/x", 1, head, "main", {})[0] != "FAIL"
        print("lane with Amp missing: own head FAIL, other head no verdict")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("scratch_queue", type=Path, nargs="?")
    args = parser.parse_args()
    failure_fixtures()
    if args.scratch_queue:
        prove(args.scratch_queue)
    review_fixes()
