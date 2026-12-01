import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "coordinator/bin"))

import models  # noqa: E402
import orb_bridge  # noqa: E402

SEED = ROOT / "coordinator/models.json"


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_orb_amp_test", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader("coordq_orb_amp_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class OrbAmpModelResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.models_file = self.dir / "models.json"
        self.models_file.write_text(SEED.read_text())
        self.tickets_file = self.dir / "tickets.json"
        self.tickets_file.write_text(json.dumps({
            "repos": {
                "shyamsivakumar/alpha-agent": {"projectId": "mcp:alpha", "key": "AT"},
                "shyamsivakumar/scripture-scroll": {"projectId": "mcp:sts", "key": "STS"},
                "shyamsivakumar/mac-ops": {"projectId": "mcp:mac-ops", "key": "MO", "builtBy": "harness"},
                "shyamsivakumar/openscan": {"projectId": "mcp:openscan", "key": "OPN"},
            }
        }))
        env = patch.dict(
            os.environ,
            {
                "COORDQ_DIR": str(self.dir),
                "COORDINATOR_MODELS": str(self.models_file),
                "COORDQ_TICKETS_CONFIG": str(self.tickets_file),
                "ORB_DISPATCH": "1",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORB_BUILDER_MODEL", None)
        os.environ.pop("ORB_REPOS", None)
        self.q = _load_coordq()
        self.q.DIR = str(self.dir)
        self.q.TICKETS_CONFIG = str(self.tickets_file)

    def _cool_router(self):
        for ident in models.selection_identities({"instanceId": "router", "model": "task/standard"}, "build"):
            models.cool_provider(models.selection_of(ident), reason="service_overloaded")

    def test_orb_fix_rebalance_skips_cursor_and_carbon(self):
        self._cool_router()
        args = {
            "projectId": "mcp:alpha",
            "taskType": "fix",
            "title": "AT#590 gate findings",
            "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "max"}]},
        }
        rebalanced = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2})
        self.assertIsNotNone(rebalanced)
        self.assertEqual(rebalanced["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})
        self.assertTrue(orb_bridge.supports_selection(rebalanced["modelSelection"]))

    def test_orb_risky_rebalance_skips_neon_and_cursor(self):
        args = {
            "projectId": "mcp:alpha",
            "taskType": "risky",
            "title": "SRW-2006 build",
            "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "max"}]},
        }
        # With sol at cap 2/2, must pick opus (not neon or cursor).
        rebalanced = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2})
        self.assertEqual(rebalanced["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-opus-5-5"})
        # With sol and opus both at cap 2/2, must spill to router (not neon or cursor).
        rebalanced2 = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2, "claudeAgent:claude-opus-5-5": 2})
        self.assertEqual(rebalanced2["modelSelection"], {"instanceId": "router", "model": "task/risky"})
        # With all Amp-compatible risky models at cap, waits (returns None) instead of picking neon or cursor.
        saturated = self.q.rebalance_launch_args(
            args,
            {"codex:gpt-6.2-sol": 2, "claudeAgent:claude-opus-5-5": 2, "router:risky": 3},
        )
        self.assertIsNone(saturated)

    def test_orb_standard_with_model_and_rebalance_skip_non_amp_and_reroute_explicit_cursor(self):
        # Unpinned standard launch on orb repo skips cursor/terra/carbon when router has load.
        resolved, refusal = self.q.with_model(
            {"projectId": "mcp:sts", "taskType": "standard", "title": "STS-28 build"},
            active_counts={"router:standard": 1},
        )
        self.assertIsNone(refusal)
        self.assertEqual(resolved["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})

        # Explicitly supplied non-Amp modelSelection on orb repo is rerouted cleanly in both with_model and rebalance.
        for bad in (
            {"instanceId": "cursor", "model": "default"},
            {"instanceId": "codex", "model": "gpt-6.1-terra"},
            {"instanceId": "antigravity", "model": "gemini-4-carbon"},
        ):
            with self.subTest(bad=bad):
                out_wm, err = self.q.with_model(
                    {"projectId": "mcp:sts", "taskType": "standard", "modelSelection": bad},
                    active_counts={},
                )
                self.assertIsNone(err)
                self.assertTrue(orb_bridge.supports_selection(out_wm["modelSelection"]))

                out_rb = self.q.rebalance_launch_args(
                    {"projectId": "mcp:sts", "taskType": "standard", "modelSelection": bad},
                    {},
                )
                self.assertIsNotNone(out_rb)
                self.assertTrue(orb_bridge.supports_selection(out_rb["modelSelection"]))

    def test_non_orb_and_scratch_keep_all_five_subscriptions(self):
        # Local repo (mac-ops) can still pick cursor when router has load.
        resolved_local, refusal = self.q.with_model(
            {"projectId": "mcp:mac-ops", "taskType": "standard"},
            active_counts={"router:standard": 1},
        )
        self.assertIsNone(refusal)
        self.assertEqual(resolved_local["modelSelection"], {"instanceId": "cursor", "model": "default"})

        # Scratch launches bypass Amp even on an orb repo.
        resolved_scratch, refusal = self.q.with_model(
            {"projectId": "mcp:alpha", "taskType": "standard", "scratch": True},
            active_counts={"router:standard": 1},
        )
        self.assertIsNone(refusal)
        self.assertEqual(resolved_scratch["modelSelection"], {"instanceId": "cursor", "model": "default"})

        # With ORB_DISPATCH=0, orb repos can still pick cursor.
        with patch.dict(os.environ, {"ORB_DISPATCH": "0"}):
            resolved_off, refusal = self.q.with_model(
                {"projectId": "mcp:alpha", "taskType": "standard"},
                active_counts={"router:standard": 1},
            )
            self.assertIsNone(refusal)
            self.assertEqual(resolved_off["modelSelection"], {"instanceId": "cursor", "model": "default"})

    def test_handle_build_launch_failure_picks_amp_model_on_orb_repo(self):
        self._cool_router()
        failed_sel = {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "max"}]}
        item = {
            "id": 99,
            "args": {
                "projectId": "mcp:alpha",
                "taskType": "fix",
                "title": "AT#590 gate findings",
                "modelSelection": dict(failed_sel),
            },
        }
        self.q.handle_build_launch_failure(item, failed_sel, "service_overloaded: retry", {})
        self.assertEqual(item["args"]["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})

    def test_orb_bridge_router_chain_skips_cooled_morph_model(self):
        project = {"id": "mcp:alpha", "title": "alpha-agent", "workspaceRoot": str(Path.home())}
        # First morph model cooled -> resolves to second model in chain.
        models.cool_provider(models.selection_of("pi:morph-dsv41flash"), reason="service_overloaded")
        with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-m2"}) as picked:
            out = orb_bridge.call(
                "t3_thread_launch",
                {
                    "projectId": "mcp:alpha",
                    "title": "AT#590 fix",
                    "message": "fix",
                    "modelSelection": {"instanceId": "router", "model": "task/standard"},
                },
                project,
            )
        self.assertEqual(out["thread"]["threadId"], "T-m2")
        self.assertEqual(picked.call_args.args[1], "morph/morph-dsv41flash-1017")

        # Both flash models cooled -> resolves to kimik31.
        models.cool_provider(models.selection_of("pi:morph-dsv41flash-1017"), reason="service_overloaded")
        with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-m3"}) as picked:
            orb_bridge.call(
                "t3_thread_launch",
                {
                    "projectId": "mcp:alpha",
                    "title": "AT#590 fix",
                    "message": "fix",
                    "modelSelection": {"instanceId": "router", "model": "task/standard"},
                },
                project,
            )
        self.assertEqual(picked.call_args.args[1], "morph/morph-kimik31")

        # Explicit ORB_BUILDER_MODEL env override still wins.
        with patch.dict(os.environ, {"ORB_BUILDER_MODEL": "anthropic/claude-sonnet-5-5"}):
            with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-env"}) as picked:
                orb_bridge.call(
                    "t3_thread_launch",
                    {
                        "projectId": "mcp:alpha",
                        "title": "AT#590 fix",
                        "message": "fix",
                        "modelSelection": {"instanceId": "router", "model": "task/standard"},
                    },
                    project,
                )
            self.assertEqual(picked.call_args.args[1], "anthropic/claude-sonnet-5-5")

    def test_orb_project_fallback_when_not_in_tickets_config(self):
        with patch.object(
            self.q,
            "orb_project",
            return_value={"id": "mcp:unknown", "repositoryIdentity": {"displayName": "shyamsivakumar/new-orb-repo"}},
        ) as lookup:
            resolved, refusal = self.q.with_model(
                {"projectId": "mcp:unknown", "taskType": "standard"},
                active_counts={"router:standard": 1},
            )
        self.assertIsNone(refusal)
        lookup.assert_called_once_with("mcp:unknown")
        self.assertEqual(resolved["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})


if __name__ == "__main__":
    unittest.main()
