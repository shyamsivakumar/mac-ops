"""Replay two rate-limited gate threads against a temporary queue and clock."""
import argparse
import io
import json
import os
import runpy
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def replay(root, scratch):
    with patch.dict(os.environ, {
        "COORDQ_DIR": str(scratch),
        "COORD_JOURNAL_DIR": str(scratch / "journal"),
        "COORDINATOR_MODELS": str(root / "coordinator/models.json"),
    }):
        replay_queue(root, scratch)


def replay_queue(root, scratch):
    run = runpy.run_path(str(root / "coordinator/bin/coordq"))["cmd_gatekeep"]
    queue = run.__globals__
    models = queue["model_list"]
    astra = next(entry["selection"] for entry in models.entries("review") if entry["id"] == "astra-api")
    repo = "example/mac-ops"
    pr = f"{repo}#1"
    head = "a" * 40
    key = f"gate:{pr}:{head}"
    config = scratch / "config.json"
    config.write_text(json.dumps({"repos": {}}))
    receipts = scratch / "dispatch-receipts.json"
    retries = queue["GATE_RETRY_LIMIT"]
    delay = queue["RATE_LIMIT_COOLDOWN_SECONDS"]
    now = [1_800_000_000]
    failure = {"thread": {"status": "failed", "latestRunId": "run",
                          "providerInstanceId": astra["instanceId"], "model": astra["model"]},
               "recentRuns": [{"runId": "run", "status": "failed",
                               "error": {"message": "429 Rate limit exceeded"}}]}

    def candidates(*_):
        for _ in range(2):
            yield {"kind": "candidate", "pr": pr, "head": head, "key": key,
                   "args": {"title": "gate", "modelSelection": astra}}

    def tick():
        run(argparse.Namespace(config=str(config), dry_run=False))
        return queue["load"]()

    with patch.dict(queue, {"gate_candidates": candidates, "lane_ledger": dict,
                            "call": lambda *_: (0, json.dumps(failure))}), \
         patch.object(queue["gh_gateway"], "remaining_or_none", return_value=None), \
         patch.object(queue["time"], "time", side_effect=lambda: now[0]), \
         redirect_stdout(io.StringIO()):
        for entry in models.entries("review"):
            if entry["selection"] != astra:
                models.block_provider(entry["selection"], now[0] + 3600)
        state = {"next": 2, "items": [], "gatedHeads": {key: {"id": 1, "retries": retries}}}
        request_ids = set()
        for dead in ("failed-first", "failed-second"):
            queue["save"](state)
            receipts.write_text(json.dumps({key: dead}))
            deferred = tick()
            assert not deferred["gatedHeads"][key].get("givenUp"), "rate limit permanently gave up the head"
            assert deferred["items"] == [], "queued a gate before cooldown"
            identity = models.identity(astra)
            expires = models.read_blocked_file(models.blocked_path())["blocked"][identity]["expires_at"]
            assert expires == now[0] + delay

            now[0] += delay - 1
            assert tick() == deferred, "another pass changed the deferred gate"
            assert models.read_blocked_file(models.blocked_path())["blocked"][identity]["expires_at"] == expires

            now[0] += 2
            state = tick()
            item, = state["items"]
            assert item["args"]["modelSelection"] == astra
            assert state["gatedHeads"][key]["retries"] == retries
            request_ids.add(item["args"]["clientRequestId"])
            state["items"] = []
        assert len(request_ids) == 2, "two different failures reused a launch request"


if __name__ == "__main__":
    repo_root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
    with TemporaryDirectory(prefix="mo1236-cooldown-") as tmp:
        replay(repo_root, Path(tmp))
    print("PASS: the last reviewer cooled twice and the same head queued once after each cooldown")
