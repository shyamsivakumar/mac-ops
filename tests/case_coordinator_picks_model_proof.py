"""Empirical proof tests for MO-1447: Coordinator picks the model per task; provider blocks expire."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import math
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT / "coordinator/bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)

import models  # noqa: E402

SEED = ROOT / "tests/fixtures/models_routing.json"


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_mod_1447", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


coordq = _load_coordq()


class CoordinatorPicksModelProofTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.blocked_file = self.dir / models.BLOCKED_FILE
        self.receipts_file = self.dir / "dispatch-receipts.json"
        env = patch.dict(os.environ, {"COORDQ_DIR": str(self.dir), "COORDINATOR_MODELS": str(SEED)})
        env.start()
        self.addCleanup(env.stop)
        self.orig_dir = coordq.DIR
        coordq.DIR = str(self.dir)
        self.addCleanup(lambda: setattr(coordq, "DIR", self.orig_dir))

    def test_explicit_model_kept_for_all_task_types_and_guards_held(self):
        selections = [
            {"instanceId": "antigravity", "model": "gemini-4-neon"},
            {"instanceId": "cursor", "model": "default"},
            {"instanceId": "claudeAgent", "model": "claude-fable-5-2"},
            {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "high"}]},
        ]
        with patch.object(coordq.orb_bridge, "on", return_value=False):
            for task_type in ("standard", "large", "ui", "research", "rca", "chore", "worker", "risky", "design", "fix", "review", "panel"):
                for sel in selections:
                    resolved, refusal = coordq.with_model({"taskType": task_type, "modelSelection": sel})
                    self.assertIsNone(refusal, f"{task_type} + {sel} unexpectedly refused: {refusal}")
                    self.assertEqual(resolved["modelSelection"], sel)
                    kept = coordq.rebalance_launch_args(resolved, {})
                    self.assertEqual(kept["modelSelection"], sel)
            # Retired Morph and router:task/* selections resolve cleanly to Neon for build/fix task types.
            for retired in ({"instanceId": "morph", "model": "morph-dsv41flash"}, {"instanceId": "router", "model": "task/standard"}):
                resolved, refusal = coordq.with_model({"taskType": "standard", "modelSelection": retired})
                self.assertIsNone(refusal)
                self.assertEqual(resolved["modelSelection"], {"instanceId": "antigravity", "model": "gemini-4-neon"})

            # Shape guard still refuses bad inputs, while any healthy explicit non-router provider (including openai-api) is kept.
            for bad in ({}, "", [], {"instanceId": "morph", "model": " "}, {"instanceId": "codex", "model": "task/gpt-6.2-sol"},
                        {"instanceId": "router", "model": "task/bogus"}, {"instanceId": "codex", "model": "openai//gpt-6.2-sol"}):
                res, ref = coordq.with_model({"taskType": "standard", "modelSelection": bad})
                self.assertIsNone(res)
                self.assertIsNotNone(ref)
            oa = {"instanceId": "openai-api", "model": "openai/gpt-6.2-astra"}
            res, ref = coordq.with_model({"taskType": "standard", "modelSelection": oa})
            self.assertIsNone(ref)
            self.assertEqual(res["modelSelection"], oa)

        # Amp guard on Orb repo still refuses Amp-incompatible explicit models.
        orb_proj = {"id": "mcp:at", "repositoryIdentity": {"displayName": "shyamsivakumar/alpha-agent"}}
        with patch.object(coordq.orb_bridge, "on", return_value=True),              patch.object(coordq.orb_bridge, "eligible", return_value=True):
            res, ref = coordq.with_model(
                {"taskType": "standard", "projectId": "mcp:at", "modelSelection": {"instanceId": "deepseek", "model": "deepseek-flash"}},
                project=orb_proj,
            )
            self.assertIsNone(res)
            self.assertIn("is not available on Amp", ref)

    def test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry(self):
        now = time.time()
        neon = {"instanceId": "antigravity", "model": "gemini-4-neon"}
        fable = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
        # Record active blocks with reasons (both listed and out-of-list).
        models.block_provider(neon, now + 3600, now=now, reason="quota exhausted")
        models.block_provider(fable, now + 3600, now=now, reason="usage limit")

        with patch.object(coordq.orb_bridge, "on", return_value=False):
            for task_type, sel, expected_reason in (("standard", neon, "quota exhausted"), ("fix", fable, "usage limit")):
                res, ref = coordq.with_model({"taskType": task_type, "modelSelection": sel})
                self.assertIsNone(res)
                self.assertIn("is blocked", ref)
                self.assertIn(expected_reason, ref)

            # Mid-wait state change: an already-queued explicit selection that becomes blocked is refused (not substituted) at rebalance.
            logged = []
            with patch.object(coordq, "log", side_effect=logged.append):
                refused_rb = coordq.rebalance_launch_args({"taskType": "standard", "modelSelection": neon}, {})
            self.assertIsNone(refused_rb)
            self.assertTrue(any("quota exhausted" in msg for msg in logged), logged)

        # After expiry, blocks are dropped on read, logged to stderr, pruned on disk, and model is accepted again.
        stderr = io.StringIO()
        with patch.object(models.time, "time", return_value=now + 3601),              patch.object(coordq.orb_bridge, "on", return_value=False),              redirect_stderr(stderr):
            res, ref = coordq.with_model({"taskType": "standard", "modelSelection": neon})
        self.assertIsNone(ref)
        self.assertEqual(res["modelSelection"], neon)
        self.assertIn("dropped expired block antigravity:gemini-4-neon", stderr.getvalue())
        self.assertIn("dropped expired block claudeAgent:claude-fable-5-2", stderr.getvalue())
        self.assertEqual(json.loads(self.blocked_file.read_text())["blocked"], {})

    def test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active(self):
        now = 1_800_000_000.0
        neon = {"instanceId": "antigravity", "model": "gemini-4-neon"}
        cursor = {"instanceId": "cursor", "model": "default"}

        # Manual block via block_provider(sel) defaults to 6h (21600s) and never inf.
        models.block_provider(neon, now=now, reason="manual pause")
        stored = json.loads(self.blocked_file.read_text())["blocked"]["antigravity:gemini-4-neon"]
        self.assertEqual(stored["expires_at"], now + 6 * 3600)
        self.assertEqual(stored["by"], "manual")
        self.assertTrue(math.isfinite(models.expiry({"by": "manual"}, now=now)))
        self.assertEqual(models.expiry({"by": "manual", "blocked_at": now}), now + 6 * 3600)

        # Infinite or malformed expires_at passed explicitly is refused.
        with self.assertRaises(models.ModelsError):
            models.block_provider(cursor, math.inf, now=now)

        # Legacy manual block on disk (no expires_at/until/blocked_at) + active 10h block: partial expiry after 7h.
        self.blocked_file.write_text(json.dumps({"blocked": {
            "antigravity:gemini-4-neon": {"reason": "manual hold"},
            "cursor:default": {"expires_at": now + 10 * 3600, "blocked_at": now, "reason": "quota"},
        }}))
        os.utime(self.blocked_file, (now, now))

        # At +5h, both are still active.
        with patch.object(models.time, "time", return_value=now + 5 * 3600):
            self.assertEqual(models.blocked_identities(), {"antigravity:gemini-4-neon", "cursor:default"})

        # At +7h, legacy manual block expired & dropped on read and logged; active 10h block stays.
        stderr = io.StringIO()
        with patch.object(models.time, "time", return_value=now + 7 * 3600), redirect_stderr(stderr):
            remaining = models.blocked_identities()
        self.assertEqual(remaining, {"cursor:default"})
        self.assertIn("dropped expired block antigravity:gemini-4-neon", stderr.getvalue())
        self.assertEqual(set(json.loads(self.blocked_file.read_text())["blocked"]), {"cursor:default"})

        # Partial failure: reading expired block while blocked_lock is held still drops in-memory without deadlocking.
        self.blocked_file.write_text(json.dumps({"blocked": {"antigravity:gemini-4-neon": {"expires_at": now}}}))
        stderr2 = io.StringIO()
        with models.blocked_lock(), patch.object(models.time, "time", return_value=now + 10), redirect_stderr(stderr2):
            self.assertEqual(models.blocked_identities(), set())
        self.assertIn("dropped expired block antigravity:gemini-4-neon", stderr2.getvalue())

    def test_block_failed_provider_sets_expiry_and_reason(self):
        neon = {"instanceId": "antigravity", "model": "gemini-4-neon"}
        with patch.object(coordq, "log"), patch.object(coordq.journal, "emit"):
            coordq.block_failed_provider(neon, "quota exhausted on account", "ticket:shyamsivakumar/mac-ops#1447:a1")
        stored = json.loads(self.blocked_file.read_text())["blocked"]["antigravity:gemini-4-neon"]
        self.assertTrue(math.isfinite(stored["expires_at"]))
        self.assertEqual(stored["reason"], "quota exhausted")
        with patch.object(coordq.orb_bridge, "on", return_value=False):
            res, ref = coordq.with_model({"taskType": "standard", "modelSelection": neon})
        self.assertIsNone(res)
        self.assertIn("quota exhausted", ref)

    def test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked(self):
        head = "a" * 40
        neon = {"instanceId": "antigravity", "model": "gemini-4-neon"}
        self.receipts_file.write_text(json.dumps({
            f"gate:shyamsivakumar/mac-ops#99:{head}": "gate-t1",
            "builder_model:gate-t1": "gemini-4-neon",
            "ticket:shyamsivakumar/mac-ops#1447:a1": "build-t1",
            "model:build-t1": neon,
        }))

        with patch.object(coordq.orb_bridge, "on", return_value=False):
            # Model-less fix launch reuses PR builder model from gate receipt.
            fix_args = {"taskType": "fix", "clientRequestId": f"fix:shyamsivakumar/mac-ops#99:{head}", "title": "MO#99 fix"}
            res_fix, err_fix = coordq.with_model(fix_args)
            self.assertIsNone(err_fix)
            self.assertEqual(res_fix["modelSelection"], neon)
            self.assertEqual(coordq.rebalance_launch_args(fix_args, {})["modelSelection"], neon)

            # Model-less check launch (before any gate) reuses PR builder model from ticket launch receipt.
            chk_args = {"taskType": "fix", "clientRequestId": f"check:shyamsivakumar/mac-ops#100:{head}",
                        "title": "MO#100 check", "message": "Refs #1447 run check"}
            res_chk, err_chk = coordq.with_model(chk_args)
            self.assertIsNone(err_chk)
            self.assertEqual(res_chk["modelSelection"], neon)
            self.assertEqual(coordq.rebalance_launch_args(chk_args, {})["modelSelection"], neon)

            # Mid-wait state change: once PR builder's model is blocked, fix/check falls back to healthy model.
            models.block_provider(neon, time.time() + 3600, reason="quota exhausted")
            fallback_fix, err_fb = coordq.with_model(fix_args)
            self.assertIsNone(err_fb)
            self.assertNotEqual(fallback_fix["modelSelection"], neon)
            self.assertNotEqual(coordq.rebalance_launch_args(fix_args, {})["modelSelection"], neon)

            # _fresh_fix_args (used by coordq fix) reuses builder thread's model when unblocked.
            tickets_cfg = self.dir / "tickets.json"
            tickets_cfg.write_text(json.dumps({"repos": {"shyamsivakumar/mac-ops": {"projectId": "mcp:mac-ops", "key": "MO"}}}))
            models.unblock(neon)
            fake_thread = json.dumps({"thread": {"providerInstanceId": "antigravity", "model": "gemini-4-neon", "status": "completed"}})
            with patch.object(coordq, "TICKETS_CONFIG", str(tickets_cfg)),                  patch.object(coordq, "call", return_value=(0, fake_thread)):
                fresh_args, _ = coordq._fresh_fix_args(
                    "shyamsivakumar/mac-ops", 99, head, {"head": {"ref": "mo1447-fix"}},
                    "build-t1", "fix findings", f"fix:shyamsivakumar/mac-ops#99:{head}",
                )
            self.assertEqual(fresh_args["modelSelection"], neon)

    def test_corrupt_block_store_fails_closed_and_leaves_file_alone(self):
        self.blocked_file.write_text("{corrupt")
        err_out = io.StringIO()
        with redirect_stderr(err_out), self.assertRaises(models.ModelsError):
            models.block_provider({"instanceId": "cursor", "model": "default"}, reason="quota")
        self.assertEqual(self.blocked_file.read_text(), "{corrupt")
        self.assertIn("refusing to write", err_out.getvalue())
        with self.assertRaises(models.ModelsError):
            models.blocked_identities()

    def test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite(self):
        now = 1_800_000_000.0
        neon = {"instanceId": "antigravity", "model": "gemini-4-neon"}
        # 1a. Retired pi:morph and router:task/* selections resolve cleanly to Neon through with_model, rebalance, and fix reuse.
        pi_sel = {"instanceId": "pi", "model": "morph/morph-dsv41flash"}
        with patch.object(coordq.orb_bridge, "on", return_value=False):
            kept_wm, kept_ref = coordq.with_model({"taskType": "standard", "modelSelection": pi_sel})
            self.assertIsNone(kept_ref)
            self.assertEqual(kept_wm["modelSelection"], neon)
            kept_rb = coordq.rebalance_launch_args({"taskType": "standard", "modelSelection": pi_sel}, {})
            self.assertEqual(kept_rb["modelSelection"], neon)

        rca_route = {"instanceId": "router", "model": "task/rca"}
        with patch.object(coordq.orb_bridge, "on", return_value=False):
            r_wm, r_ref = coordq.with_model({"taskType": "standard", "modelSelection": rca_route})
            self.assertIsNone(r_ref)
            self.assertEqual(r_wm["modelSelection"], neon)
            self.assertEqual(coordq.rebalance_launch_args({"taskType": "standard", "modelSelection": rca_route}, {})["modelSelection"], neon)
            h = "c" * 40
            self.receipts_file.write_text(json.dumps({"ticket:shyamsivakumar/mac-ops#1447:a3": "b-rca", "model:b-rca": rca_route}))
            rf_wm, rf_ref = coordq.with_model({"taskType": "fix", "clientRequestId": f"fix:shyamsivakumar/mac-ops#88:{h}", "message": "Refs #1447 fix"})
            self.assertIsNone(rf_ref)
            self.assertEqual(rf_wm["modelSelection"], neon)

        # 1b. Active load does not replace an explicit healthy route.
        sol_sel = {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "max"}]}
        with patch.object(coordq.orb_bridge, "on", return_value=False):
            self.assertEqual(coordq.rebalance_launch_args({"taskType": "risky", "modelSelection": sol_sel}, {"codex:gpt-6.2-sol": 99})["modelSelection"], sol_sel)

        # 1c. Retired pi:morph is never blocked; active explicit model is refused when blocked.
        models.block_provider(pi_sel, now + 3600, now=now, reason="rate exhausted")
        self.assertNotIn("pi:morph-dsv41flash", models.blocked_identities())
        cursor = {"instanceId": "cursor", "model": "default"}
        models.block_provider(cursor, now + 3600, now=now, reason="rate exhausted")
        with patch.object(models.time, "time", return_value=now + 10), patch.object(coordq.orb_bridge, "on", return_value=False):
            res, ref = coordq.with_model({"taskType": "standard", "modelSelection": cursor}, require_unblocked=True)
        self.assertIsNone(res)
        self.assertIn("rate exhausted", ref)

        # 2. Blocking Neon causes retired router:task/rca to fall back to the next healthy build model (sol).
        self.blocked_file.write_text(json.dumps({"blocked": {"antigravity:gemini-4-neon": {"expires_at": now + 3600, "reason": "neon outage"}}}))
        with patch.object(models.time, "time", return_value=now + 10), patch.object(coordq.orb_bridge, "on", return_value=False):
            res, ref = coordq.with_model({"taskType": "rca", "modelSelection": {"instanceId": "router", "model": "task/rca"}})
        self.assertIsNone(ref)
        self.assertEqual(res["modelSelection"]["instanceId"], "codex")

        # 3. Non-finite blocked_at (1e309) cannot create an infinite deadline.
        self.assertTrue(math.isfinite(models.expiry({"blocked_at": float("inf")}, now=now)))
        self.assertEqual(models.expiry({"blocked_at": float("inf")}, now=now), now + 6 * 3600)

        # 4. Pruning expired sibling or unblocking a sibling materializes surviving legacy manual deadline (no mtime slide).
        self.blocked_file.write_text(json.dumps({"blocked": {
            "antigravity:gemini-4-neon": {"reason": "manual hold"},
            "cursor:default": {"expires_at": now + 100, "blocked_at": now, "reason": "temp"},
        }}))
        os.utime(self.blocked_file, (now, now))
        with patch.object(models.time, "time", return_value=now + 200), redirect_stderr(io.StringIO()):
            self.assertEqual(models.blocked_identities(), {"antigravity:gemini-4-neon"})
        materialized = json.loads(self.blocked_file.read_text())["blocked"]["antigravity:gemini-4-neon"]["expires_at"]
        self.assertEqual(materialized, now + 6 * 3600)
        # Subsequent sibling unblock keeps original deadline fixed.
        models.block_provider({"instanceId": "cursor", "model": "default"}, now + 5000, now=now + 1000)
        with patch.object(models.time, "time", return_value=now + 2000):
            models.unblock({"instanceId": "cursor", "model": "default"})
        self.assertEqual(json.loads(self.blocked_file.read_text())["blocked"]["antigravity:gemini-4-neon"]["expires_at"], now + 6 * 3600)

        # 5. Stale head gate receipt does not override newer ticket builder receipt.
        old_head, new_head = "a" * 40, "b" * 40
        fable = {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}
        self.receipts_file.write_text(json.dumps({
            f"gate:shyamsivakumar/mac-ops#77:{old_head}": "gate-old",
            "builder_model:gate-old": "cursor:default",
            "ticket:shyamsivakumar/mac-ops#1447:a2": "build-new",
            "model:build-new": fable,
        }))
        with patch.object(models.time, "time", return_value=now + 10),              patch.object(coordq.orb_bridge, "on", return_value=False):
            fix_res, fix_err = coordq.with_model({
                "taskType": "fix",
                "clientRequestId": f"fix:shyamsivakumar/mac-ops#77:{new_head}",
                "message": "Refs #1447 fix findings",
            })
        self.assertIsNone(fix_err)
        self.assertEqual(fix_res["modelSelection"], fable)

    def test_gate_model_excludes_builder_executed_vendor(self):
        # Provides 3: a Sol/OpenAI-built PR never gets a Sol/OpenAI gate; it gets Anthropic (Opus) instead,
        # and if every independent vendor is blocked, gate_model defers.
        sol_dict = [{"providerInstanceId": "codex", "model": "gpt-6.2-sol"}]
        picked = coordq.gate_model(sol_dict)
        self.assertIsNotNone(picked)
        self.assertEqual(models.vendor_of(picked), "anthropic")
        self.assertEqual(models.vendor_of(coordq.gate_model(["gpt-6.2-sol"])), "anthropic")
        # Non-OpenAI builder (e.g. Neon or Morph) still gets OpenAI first.
        self.assertEqual(models.vendor_of(coordq.gate_model(["gemini-4-neon"])), "openai")
        # Anthropic builder excludes Anthropic and gets OpenAI.
        self.assertEqual(models.vendor_of(coordq.gate_model(["claude-opus-5-5"])), "openai")
        # If all non-builder reviewers are blocked, Sol-built PR returns None (never falls back to OpenAI).
        for entry in models.entries("review"):
            if entry["vendor"] != "openai":
                models.block_provider(entry["selection"], time.time() + 3600)
        self.assertIsNone(coordq.gate_model(sol_dict))


if __name__ == "__main__":
    unittest.main()
