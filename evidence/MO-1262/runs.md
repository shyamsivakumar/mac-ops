# MO-1262 proof runs

## Ticket proof

Run the inline Python proof in [issue #1262](https://github.com/shyamsivakumar/mac-ops/issues/1262) from the repository root.

- Base `2597412c6d182b50ac211ee1df58eaf2eb202bd5` exited 1 with the expected `orb gate did not defer diagnostic` assertion.
- The branch exited 0 and printed `orb gate classified full diagnostics and checked the current head`. Both scan paths deferred ambiguous reads, recovered on confirmed absence, rejected the stale check after a head change, and scanned the next PR after a failure. The local read raised `cannot read builder run`.

## Existing fixtures

```sh
python3 -m unittest tests.test_gatekeep_backstop_reviewer tests.test_gatekeep_retry_limit tests.test_orb_bridge
```

44 tests passed. The cases cover queue deduplication, backstop logging, retry behavior, and orb list and read behavior.

## Model and retry proof

The inline command below exited 0 and printed `orb metadata, legacy listing, malformed export, and retry receipts passed`.

```sh
python3 - <<'PROOF'
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from tests import test_gatekeep_backstop_reviewer as scan
from tests import test_gatekeep_retry_limit as retry
from tests import test_orb_bridge as orbs

with TemporaryDirectory() as scratch, patch.dict(os.environ, {
    "COORD_JOURNAL_DIR": scratch,
    "COORDINATOR_MODELS": str(scan.ROOT / "coordinator/models.json"),
}):
    launch = orbs.OrbBridgeTests("test_launch_and_read_keep_the_existing_thread_shape")
    launch.setUp()
    try:
        gate = scan.load_coordq()
        bridge = gate.orb_bridge
        provider = bridge.orb
        model = "anthropic/claude-sonnet-5-5"
        ok = {"state": "done", "text": "fixture"}
        with patch.object(provider, "launch", return_value={"threadId": "T-new", "model": model}):
            bridge.call("t3_thread_launch", {"projectId": "p1", "title": "fixture",
                                            "message": "fixture"}, launch.project)
        with patch.object(provider, "transcript", return_value=ok):
            assert gate.builder_models(*gate.read_builder_thread("T-new")) == [model]
            assert bridge.thread_rows({"ticket": "T-new"}, "p1") == []
        with patch.object(provider, "transcript", side_effect=provider.OrbError("  no mirror\n")):
            assert gate.builder_models(*gate.read_builder_thread("T-new")) == [model]
        path, rows = bridge.registry()
        assert rows["T-new"]["state"] == "completed" and rows["T-new"]["model"] == model
        rows.update({"T-legacy": "p1", "T-listed": {"projectId": "p1"}})
        path.write_text(json.dumps(rows))
        with patch.object(provider, "transcript", side_effect=provider.OrbError("no mirror")):
            assert gate.builder_models(*gate.read_builder_thread("T-legacy")) == []
            assert gate.gate_model([])["model"].rsplit("/", 1)[-1] == "gpt-6.2-astra"
            assert [row["threadId"] for row in bridge.thread_rows({"ticket": "T-listed"}, "p1")] == ["T-listed"]
        with patch.object(provider, "transcript", side_effect=provider.RateLimited("fixture")):
            assert bridge.thread_rows({"ticket": "T-listed"}, "p1") == []
        with patch.object(provider, "_run", return_value='{"messages":[null]}'):
            try:
                gate.read_builder_thread("T-new")
            except bridge.BuilderReadDeferred:
                pass
            else:
                raise AssertionError("invalid export accepted")
    finally:
        launch.doCleanups()

with TemporaryDirectory() as scratch, patch.dict(os.environ, {
    "COORDQ_DIR": scratch, "COORD_JOURNAL_DIR": scratch, "ORB_DISPATCH": "1",
    "COORDINATOR_MODELS": str(retry.ROOT / "coordinator/models.json"),
}):
    retry.QUEUE_DIR = scratch
    retry.coordq = gate = retry.load_coordq()
    harness = retry.GateRetryOnceTest("test_the_retry_is_one_queue_write")
    harness.setUp()
    try:
        gate.gh_gateway.cached_login = lambda *_: "me"
        models = ["google/gemini-4-neon"]
        gate.load_receipts = lambda: {
            retry.RECEIPT["requestId"]: "builder-1", harness.key: "gate-1",
            "builder_models:gate-1": models,
        }
        gate.read_builder_thread = lambda _: ({}, [])
        harness.write_queue(heads={harness.key: 4})
        with patch.object(gate, "failed_gate_reviewer", wraps=gate.failed_gate_reviewer) as choose:
            _, errors = harness.run_gatekeep()
            assert choose.call_args.args[-1] == models
        assert harness.gate_items()[0]["builderModels"] == models
        assert "backstop " not in errors
        with patch.object(gate, "read_builder_thread", side_effect=AssertionError("read a gated head")):
            harness.run_gatekeep()
        assert len(harness.gate_items()) == 1
    finally:
        harness.doCleanups()

print("orb metadata, legacy listing, malformed export, and retry receipts passed")
PROOF
```
