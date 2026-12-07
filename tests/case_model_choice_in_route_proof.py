import hashlib
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator/bin"
JOURNAL_LAUNCHES = (
    (19355, "review", "codex", "gpt-6.2-astra"),
    (19622, "standard", "antigravity", "gemini-4-neon"),
    (19634, "standard", "antigravity", "gemini-4-neon"),
    (19668, "standard", "router", "task/standard"),
    (19725, "review", "codex", "gpt-6.2-astra"),
    (19767, "standard", "cursor", "default"),
    (19834, "standard", "codex", "gpt-6.1-terra"),
    (19837, "standard", "codex", "gpt-6.1-terra"),
    (20176, "risky", "codex", "gpt-6.2-sol", "max"),
    (20259, "standard", "codex", "gpt-6.2-sol", "max"),
)
BASE_OUTPUT_SHA256 = "9d44b58c816a618a0f06487f3c855e3ea3ac31c6df3b2f3d0cb7429469ded758"


def load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_model_choice_proof", str(BIN / "coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(BIN), *sys.path]):
        loader.exec_module(module)
    return module


def replay_launch_args():
    blocked = {"codex:gpt-6.1-terra", "codex:gpt-6.2-sol"}
    with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, {
        "COORDQ_DIR": scratch,
        "COORD_JOURNAL_DIR": scratch,
        "COORDINATOR_MODELS": str(ROOT / "tests/fixtures/models_routing.json"),
    }):
        coordq = load_coordq()
        with (
            patch.object(coordq.orb_bridge, "on", return_value=False),
            patch.object(coordq.model_list, "blocked_identities", return_value=blocked),
            patch.object(coordq.route, "signals", return_value=[]),
            patch.object(coordq, "log"),
        ):
            results = {}
            for item, task, provider, model, *effort in JOURNAL_LAUNCHES:
                selection = {"instanceId": provider, "model": model}
                if effort:
                    selection["options"] = [{"id": "reasoningEffort", "value": effort[0]}]
                args = {"taskType": task, "modelSelection": selection}
                after_refusal = item in {19837, 20259}
                refused = {coordq.model_list.identity(selection)} if after_refusal else ()
                results[item] = coordq.rebalance_launch_args(
                    args, {}, after_refusal=after_refusal, refused=refused,
                )
    return json.dumps(results, separators=(",", ":")).encode()


class ModelChoiceInRouteProof(unittest.TestCase):
    def test_recorded_launch_args_match_base_bytes(self):
        self.assertEqual(hashlib.sha256(replay_launch_args()).hexdigest(), BASE_OUTPUT_SHA256)

    def test_launch_rechecks_current_blocks_and_retains_refusal_precedence(self):
        route = load_coordq().route
        selection = {"instanceId": "codex", "model": "gpt-6.2-sol"}
        args = {"modelSelection": selection}
        state = dict(entry=None, blocked=set(), refused=set(), unsupported=False, after_refusal=False)
        self.assertEqual(route.rebalance_launch_args(args, **state), "keep")
        self.assertEqual(route.rebalance_launch_args({}, **state), "reuse")
        self.assertEqual(route.rebalance_launch_args(args, **{**state, "unsupported": True}), "unsupported")
        state["refused"] = {"codex:gpt-6.2-sol"}
        state["unsupported"] = True
        self.assertEqual(route.rebalance_launch_args(args, **state), "blocked")
        state["after_refusal"] = True
        self.assertEqual(route.rebalance_launch_args(args, **state), "replace")

    def test_reviewer_uses_supplied_state_and_keeps_builder_vendor_excluded(self):
        coordq = load_coordq()
        astra = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        opus = {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}
        candidates = [
            {"vendor": "openai", "selection": astra},
            {"vendor": "anthropic", "selection": opus},
        ]
        table = {"build": [{"vendor": "openai", "selection": {"model": "custom-model"}}]}
        with patch.object(coordq.model_list, "load", side_effect=AssertionError("unexpected catalog read")):
            state = dict(table=table, candidates=candidates, rows=[], blocked=set(),
                         exclude_vendors=("anthropic",), now=100)
            builders = [{"model": "example/custom-model"}, "gemini-4-neon"]
            self.assertEqual(coordq.route.gate_model(builders, **state), opus)
            state["blocked"] = {"claudeAgent:claude-opus-5-5"}
            self.assertIsNone(coordq.route.gate_model(builders, **state))


if __name__ == "__main__":
    unittest.main()
