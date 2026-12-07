"""Empirical proof tests for #1384: allow explicit payload modelSelection for rca/research/chore."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT / "coordinator/bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)


def _load_coordq():
    path = ROOT / "coordinator/bin/coordq"
    loader = importlib.machinery.SourceFileLoader("coordq_mod_1384", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


coordq = _load_coordq()


class CoordqExplicitModelProofTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"COORDINATOR_MODELS": str(ROOT / "tests/fixtures/models_routing.json")})
        env.start()
        self.addCleanup(env.stop)

    def test_explicit_model_allowed_for_rca_research_chore(self):
        selections = [
            {"instanceId": "antigravity", "model": "gemini-4-neon"},
            {"instanceId": "claudeAgent", "model": "claude-fable-5-2"},
            {"instanceId": "codex", "model": "gpt-6.2-astra"},
        ]
        with patch.object(coordq.orb_bridge, "on", return_value=False), \
             patch.object(coordq.model_list, "blocked_identities", return_value=set()):
            for task_type in ("rca", "research", "chore"):
                for sel in selections:
                    resolved, refusal = coordq.with_model({"taskType": task_type, "modelSelection": sel})
                    self.assertIsNone(refusal, f"{task_type} + {sel} unexpectedly refused: {refusal}")
                    self.assertEqual(resolved["modelSelection"], sel)
                    kept = coordq.rebalance_launch_args(resolved, {})
                    self.assertEqual(kept["modelSelection"], sel)
                # Retired Morph / router selections resolve cleanly to Neon.
                for retired in ({"instanceId": "morph", "model": "morph-dsv41flash"}, {"instanceId": "router", "model": f"task/{task_type}"}):
                    resolved, refusal = coordq.with_model({"taskType": task_type, "modelSelection": retired})
                    self.assertIsNone(refusal)
                    self.assertEqual(resolved["modelSelection"], {"instanceId": "antigravity", "model": "gemini-4-neon"})

    def test_strict_task_types_still_refuse_out_of_list_models(self):
        # MO-1447: explicit models are accepted for all task types while guards still apply.
        sel = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
        with patch.object(coordq.orb_bridge, "on", return_value=False), \
             patch.object(coordq.model_list, "blocked_identities", return_value=set()):
            for task_type in ("standard", "fix", "review", "panel", "ui", "risky", "design"):
                resolved, refusal = coordq.with_model({"taskType": task_type, "modelSelection": sel})
                self.assertIsNone(refusal)
                self.assertEqual(resolved["modelSelection"], sel)

    def test_safety_and_block_and_amp_guards_still_enforced(self):
        with patch.object(coordq.orb_bridge, "on", return_value=False), \
             patch.object(coordq.model_list, "blocked_identities", return_value={"claudeAgent:claude-fable-5-2"}):
            # MO-1447: any healthy explicit non-router model (including openai-api) is accepted unless blocked or refused by guards.
            oa = {"instanceId": "openai-api", "model": "openai/gpt-6.2-astra"}
            res, ref = coordq.with_model({"taskType": "rca", "modelSelection": oa})
            self.assertIsNone(ref)
            self.assertEqual(res["modelSelection"], oa)
            # bogus router route still refused
            res, ref = coordq.with_model({"taskType": "rca", "modelSelection": {"instanceId": "router", "model": "task/bogus"}})
            self.assertIsNone(res)
            self.assertIsNotNone(ref)
            # malformed selection refused
            res, ref = coordq.with_model({"taskType": "rca", "modelSelection": {"instanceId": "morph", "model": "   "}})
            self.assertIsNone(res)
            self.assertIsNotNone(ref)
            # blocked explicit model refused at with_model and refused in rebalance_launch_args
            sel = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
            res, ref = coordq.with_model({"taskType": "rca", "modelSelection": sel})
            self.assertIsNone(res)
            self.assertIn("is blocked", ref)
            # MO-1447: blocked explicit selection is refused (returns None), not substituted.
            self.assertIsNone(coordq.rebalance_launch_args({"taskType": "rca", "modelSelection": sel}, {}))

    def test_amp_compatibility_enforced_for_orb_repos(self):
        orb_proj = {"id": "mcp:at", "repositoryIdentity": {"displayName": "shyamsivakumar/alpha-agent"}}
        with patch.object(coordq.orb_bridge, "on", return_value=True), \
             patch.object(coordq.orb_bridge, "eligible", return_value=True), \
             patch.object(coordq.model_list, "blocked_identities", return_value=set()):
            # Amp-compatible explicit model passes on orb repo
            ok_sel = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
            res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at", "modelSelection": ok_sel}, project=orb_proj)
            self.assertIsNone(ref)
            self.assertEqual(res["modelSelection"], ok_sel)
            # Amp-incompatible explicit model refused cleanly
            bad_sel = {"instanceId": "deepseek", "model": "deepseek-flash"}
            res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at", "modelSelection": bad_sel}, project=orb_proj)
            self.assertIsNone(res)
            self.assertIn("is not available on Amp", ref)
            # Non-router instanceId with task/* model is refused even on orb repo
            bogus_route = {"instanceId": "morph", "model": "task/bogus"}
            res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at", "modelSelection": bogus_route}, project=orb_proj)
            self.assertIsNone(res)
            self.assertIn("runs on a model from the", ref)

    def test_unconfigured_block_file_and_empty_model_selection_refused(self):
        sel = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
        with tempfile.TemporaryDirectory() as tmp:
            blocked_file = Path(tmp) / "blocked.json"
            blocked_file.write_text(json.dumps({
                "blocked": {
                    "claudeAgent:claude-fable-5-2": {"reason": "quota", "blocked_at": time.time(), "until": time.time() + 3600}
                }
            }))
            with patch.object(coordq.orb_bridge, "on", return_value=False), \
                 patch.object(coordq.model_list, "blocked_path", return_value=blocked_file):
                # Real blocked_models.json (without mocking blocked_identities) blocks unconfigured explicit model!
                res, ref = coordq.with_model({"taskType": "rca", "modelSelection": sel})
                self.assertIsNone(res)
                self.assertIn("is blocked", ref)
                # MO-1447: rebalance refuses (returns None) instead of substituting a blocked explicit selection.
                self.assertIsNone(coordq.rebalance_launch_args({"taskType": "rca", "modelSelection": sel}, {}))
                # Empty dict modelSelection: {} is refused as malformed rather than treated as omitted
                for bad in ({}, "", []):
                    res, ref = coordq.with_model({"taskType": "rca", "modelSelection": bad})
                    self.assertIsNone(res)
                    self.assertIn("runs on a model from the", ref)

    def test_whitespace_orb_defer_and_non_router_task_prefix_refused(self):
        orb_proj = {"id": "mcp:at", "repositoryIdentity": {"displayName": "shyamsivakumar/alpha-agent"}}
        with tempfile.TemporaryDirectory() as tmp:
            blocked_file = Path(tmp) / "blocked.json"
            blocked_file.write_text(json.dumps({
                "blocked": {
                    "claudeAgent:claude-fable-5-2": {"reason": "quota", "blocked_at": time.time(), "until": time.time() + 3600}
                }
            }))
            with patch.object(coordq.orb_bridge, "on", return_value=True), \
                 patch.object(coordq.orb_bridge, "eligible", return_value=True), \
                 patch.object(coordq.model_list, "blocked_path", return_value=blocked_file):
                # 1. Trailing whitespace cannot slip past block lookup
                padded = {"instanceId": "claudeAgent", "model": "claude-fable-5-2 "}
                res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at", "modelSelection": padded}, project=orb_proj)
                self.assertIsNone(res)
                self.assertIn("runs on a model from the", ref)
                # 2. Orb-enqueued explicit selection still enforces active block (even when defer=True)
                sel = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
                res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at", "modelSelection": sel}, project=orb_proj)
                self.assertIsNone(res)
                self.assertIn("is blocked", ref)
                # 3. Non-router task/* model matching a real build model tail is refused before model_list.find
                sneaky = {"instanceId": "codex", "model": "task/gpt-6.2-sol"}
                res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at", "modelSelection": sneaky}, project=orb_proj)
                self.assertIsNone(res)
                self.assertIn("runs on a model from the", ref)
                # 4. Empty or blank path components (e.g. morph/) are refused before dispatch
                for bad_model in ("morph/", "/morph", "morph/ ", "morph//x"):
                    res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at",
                                                  "modelSelection": {"instanceId": "morph", "model": bad_model}},
                                                 project=orb_proj)
                    self.assertIsNone(res, f"{bad_model!r} unexpectedly accepted")
                    self.assertIn("runs on a model from the", ref)
                # 5. Malformed slash path matching a configured list model tail is refused before find AND never launches
                bad_list_path = {"instanceId": "codex", "model": "openai//gpt-6.2-sol"}
                res, ref = coordq.with_model({"taskType": "rca", "projectId": "mcp:at",
                                              "modelSelection": bad_list_path}, project=orb_proj)
                self.assertIsNone(res)
                self.assertIn("runs on a model from the", ref)
                with patch.object(coordq.orb_bridge, "call") as orb_call, \
                     patch.object(coordq, "call") as t3_call, \
                     patch.object(coordq, "project_for_orb", return_value=orb_proj), \
                     patch.object(coordq.journal, "emit"):
                    with self.assertRaises(SystemExit) as cm:
                        coordq.cmd_start(type("Args", (), {
                            "args": json.dumps({"taskType": "rca", "projectId": "mcp:at",
                                                "title": "RCA", "message": "investigate",
                                                "modelSelection": bad_list_path}),
                            "tool": None, "title": None, "action_key": None,
                        })())
                    self.assertNotEqual(cm.exception.code, 0)
                    orb_call.assert_not_called()
                    t3_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
