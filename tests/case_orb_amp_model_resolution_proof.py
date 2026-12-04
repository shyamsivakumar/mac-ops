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
        # These cases test rebalance logic at a cap, so they pin the caps they were written for
        # instead of reading live capacity (raised by #1464, Shyam 2026-12-02).
        seeded = json.loads(SEED.read_text())
        pinned = {"router": 3, "sol": 2, "sol-max": 2, "opus": 2, "cursor": 2, "terra": 2, "sonnet": 2, "carbon": 2}
        for entries in (seeded["build"], seeded["fix"]):
            for entry in entries:
                if entry["id"] in pinned and "maxConcurrent" in entry:
                    entry["maxConcurrent"] = pinned[entry["id"]]
        self.models_file.write_text(json.dumps(seeded))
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
        # Placement is dynamic since #1496 (slots and load); these cases test Amp behaviour, so place as if local slots are full
        # (LOCAL repos stay local).
        pin = patch.object(self.q.orb_bridge, "eligible", side_effect=lambda project, *a, **k: self.q.orb_bridge.place(project, 10 ** 6, 0.0) == "amp"); pin.start(); self.addCleanup(pin.stop)
        self.q.DIR = str(self.dir)
        self.q.TICKETS_CONFIG = str(self.tickets_file)
        self.projects = {
            "mcp:alpha": {"id": "mcp:alpha", "repositoryIdentity": {"displayName": "shyamsivakumar/alpha-agent"}},
            "mcp:sts": {"id": "mcp:sts", "repositoryIdentity": {"displayName": "shyamsivakumar/scripture-scroll"}},
            "mcp:mac-ops": {"id": "mcp:mac-ops", "repositoryIdentity": {"displayName": "shyamsivakumar/mac-ops"}},
            "mcp:openscan": {"id": "mcp:openscan", "repositoryIdentity": {"displayName": "shyamsivakumar/openscan"}},
        }
        p = patch.object(self.q, "orb_project", side_effect=lambda pid: self.projects.get(pid, {}))
        p.start()
        self.addCleanup(p.stop)

    def _cool_router(self):
        for ident in models.selection_identities({"instanceId": "router", "model": "task/standard"}, "build"):
            models.cool_provider(models.selection_of(ident), reason="service_overloaded")

    def test_orb_fix_rebalance_skips_cursor_and_carbon(self):
        self._cool_router()
        # MO-1447: model-less fix skips non-Amp entries; explicit sol-max stays pinned.
        args = {"projectId": "mcp:alpha", "taskType": "fix", "title": "AT#590 gate findings"}
        rebalanced = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2})
        self.assertIsNotNone(rebalanced)
        self.assertEqual(rebalanced["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})
        self.assertTrue(orb_bridge.supports_selection(rebalanced["modelSelection"], list_name="fix"))
        explicit = {**args, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "max"}]}}
        self.assertEqual(self.q.rebalance_launch_args(explicit, {"codex:gpt-6.2-sol": 2}), explicit)

    def test_orb_risky_rebalance_uses_neon_and_skips_cursor(self):
        args = {"projectId": "mcp:alpha", "taskType": "risky", "title": "SRW-2006 build"}
        rebalanced = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2})
        self.assertEqual(rebalanced["modelSelection"], {"instanceId": "antigravity", "model": "gemini-4-neon"})
        rebalanced_opus = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2, "antigravity:gemini-4-neon": 2})
        self.assertEqual(rebalanced_opus["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-opus-5-5"})
        rebalanced2 = self.q.rebalance_launch_args(args, {"codex:gpt-6.2-sol": 2, "antigravity:gemini-4-neon": 2, "claudeAgent:claude-opus-5-5": 2})
        self.assertEqual(rebalanced2["modelSelection"], {"instanceId": "router", "model": "task/risky"})
        saturated = self.q.rebalance_launch_args(
            args,
            {"codex:gpt-6.2-sol": 2, "antigravity:gemini-4-neon": 2, "claudeAgent:claude-opus-5-5": 2, "router:risky": 3},
        )
        self.assertTrue(orb_bridge.supports_selection(saturated["modelSelection"], list_name="build"))

    def test_orb_standard_with_model_and_rebalance_skip_non_amp_and_reroute_explicit_cursor(self):
        resolved, refusal = self.q.with_model(
            {"projectId": "mcp:sts", "taskType": "standard", "title": "STS-28 build"},
            active_counts={"router:standard": 1},
        )
        self.assertIsNone(refusal)
        self.assertEqual(resolved["modelSelection"], {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})

        # MO-1447: explicit non-Amp models are refused on Orb repos instead of silently substituted.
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
                self.assertIsNone(out_wm)
                self.assertIn("is not available on Amp", err)
                self.assertIsNone(self.q.rebalance_launch_args(
                    {"projectId": "mcp:sts", "taskType": "standard", "modelSelection": bad},
                    {},
                ))

    def test_non_orb_and_scratch_keep_all_five_subscriptions(self):
        resolved_local, refusal = self.q.with_model(
            {"projectId": "mcp:mac-ops", "taskType": "standard"},
            active_counts={"router:standard": 1},
        )
        self.assertIsNone(refusal)
        self.assertEqual(resolved_local["modelSelection"], {"instanceId": "cursor", "model": "default"})

        resolved_scratch, refusal = self.q.with_model(
            {"projectId": "mcp:alpha", "taskType": "standard", "scratch": True},
            active_counts={"router:standard": 1},
        )
        self.assertIsNone(refusal)
        self.assertEqual(resolved_scratch["modelSelection"], {"instanceId": "cursor", "model": "default"})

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

    def test_renamed_repo_uses_live_project_identity_and_lookup_failure_defers(self):
        # Finding 1: tickets.json has old name, live T3 project has renamed repo listed in ORB_REPOS.
        self.projects["mcp:alpha"] = {"id": "mcp:alpha", "repositoryIdentity": {"displayName": "shyamsivakumar/alpha-renamed"}}
        with patch.dict(os.environ, {"ORB_REPOS": "alpha-renamed"}):
            # MO-1447: model-less picks Amp-compatible on renamed Orb repo; explicit non-Amp cursor is refused (None).
            out = self.q.rebalance_launch_args({"projectId": "mcp:alpha", "taskType": "standard"}, {})
            self.assertIsNotNone(out)
            self.assertTrue(orb_bridge.supports_selection(out["modelSelection"]))
            self.assertIsNone(self.q.rebalance_launch_args(
                {"projectId": "mcp:alpha", "taskType": "standard", "modelSelection": {"instanceId": "cursor", "model": "default"}},
                {},
            ))

        # When live project lookup fails, rebalance returns None so drain keeps the item queued.
        self.projects.pop("mcp:alpha", None)
        deferred = self.q.rebalance_launch_args(
            {"projectId": "mcp:alpha", "taskType": "standard", "modelSelection": {"instanceId": "cursor", "model": "default"}},
            {},
        )
        self.assertIsNone(deferred)

        # Minor finding: malformed tickets.json shape ("repos": ["repo"]) never raises AttributeError.
        self.tickets_file.write_text(json.dumps({"repos": ["repo"]}))
        self.assertEqual(self.q.project_for_orb("mcp:alpha"), {})

    def test_running_orb_threads_count_toward_model_capacity_across_drains(self):
        # Finding 2: persist selectionModel and expose it in with_orbs so active_thread_ids counts orb load.
        receipts = {}
        for i in range(3):
            tid = f"T-r{i}"
            orb_bridge.remember(tid, "mcp:alpha", f"AT-{i}", "running",
                                model="google-vertex/gemini-4-neon", instance="router", selection_model="task/standard")
            receipts[f"ticket:r{i}"] = tid
        for i in range(2):
            tid = f"T-s{i}"
            orb_bridge.remember(tid, "mcp:alpha", f"AT-s{i}", "running",
                                model="anthropic/claude-sonnet-5-5", instance="claudeAgent", selection_model="claude-sonnet-5-5")
            receipts[f"ticket:s{i}"] = tid

        running = lambda tool, args: {"thread": {"threadId": args["threadId"], "status": "running"}}
        with patch.object(orb_bridge, "call", side_effect=running):
            merged = orb_bridge.with_orbs('{"total":0,"threads":[]}', receipts, {"allProjects": True})
        with patch.object(self.q, "call", return_value=(0, merged)):
            ids = self.q.active_thread_ids()
        self.assertEqual(len(ids), 5)
        self.assertEqual(dict(self.q.LAST_ACTIVE_COUNTS), {"router:standard": 3, "claudeAgent:claude-sonnet-5-5": 2})
        # A fresh drain routes toward the less-loaded Amp route.
        self.assertEqual(self.q.rebalance_launch_args({"projectId": "mcp:alpha", "taskType": "standard"}, self.q.LAST_ACTIVE_COUNTS)["modelSelection"]["instanceId"], "claudeAgent")

    def test_orb_bridge_router_chain_skips_cooled_exhausts_cleanly_and_uses_fix_list(self):
        project = {"id": "mcp:alpha", "title": "alpha-agent", "workspaceRoot": str(Path.home())}
        data = json.loads(self.models_file.read_text())
        for entries in (data["build"], data["fix"]):
            for entry in entries:
                if entry["id"] == "router":
                    entry["chains"]["standard"] = ["google-vertex/gemini-4-neon", "anthropic/claude-sonnet-5-5"]
        self.models_file.write_text(json.dumps(data))
        models.cool_provider(models.selection_of("pi:gemini-4-neon"), reason="service_overloaded")
        with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-m2"}) as picked:
            out = orb_bridge.call(
                "t3_thread_launch",
                {"projectId": "mcp:alpha", "title": "AT#590 fix", "message": "fix",
                 "modelSelection": {"instanceId": "router", "model": "task/standard"}},
                project,
            )
        self.assertEqual(out["thread"]["threadId"], "T-m2")
        self.assertEqual(picked.call_args.args[1], "anthropic/claude-sonnet-5-5")
        self.assertEqual(orb_bridge.registry()[1]["T-m2"]["selectionModel"], "task/standard")

        models.cool_provider(models.selection_of("pi:claude-sonnet-5-5"), reason="service_overloaded")
        with patch.object(orb_bridge.orb, "launch") as picked:
            code, message = orb_bridge.call(
                "t3_thread_launch",
                {"projectId": "mcp:alpha", "title": "AT#590 fix", "message": "fix",
                 "modelSelection": {"instanceId": "router", "model": "task/standard"}},
                project,
            )
        self.assertEqual(code, 1)
        self.assertIn("all router models for build:standard are blocked", message)
        picked.assert_not_called()

        resolved_model, err = orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, explicit=True)
        self.assertIsNone(resolved_model)
        self.assertIn("blocked", err)
        self.assertFalse(orb_bridge.supports_selection({"instanceId": "router", "model": "task/standard"}))

        for entry in data["build"]:
            if entry["id"] == "router":
                entry["chains"]["standard"] = ["google-vertex/gemini-4-neon"]
        self.models_file.write_text(json.dumps(data))
        models.unblock(models.selection_of("pi:claude-sonnet-5-5"))
        with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-fix"}) as picked:
            orb_bridge.call(
                "t3_thread_launch",
                {"projectId": "mcp:alpha", "title": "AT#590 fix", "message": "fix", "taskType": "fix",
                 "modelSelection": {"instanceId": "router", "model": "task/standard"}},
                project,
            )
        self.assertEqual(picked.call_args.args[1], "anthropic/claude-sonnet-5-5")

        # Explicit ORB_BUILDER_MODEL env override still wins.
        with patch.dict(os.environ, {"ORB_BUILDER_MODEL": "anthropic/claude-sonnet-5-5"}):
            with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-env"}) as picked:
                orb_bridge.call(
                    "t3_thread_launch",
                    {"projectId": "mcp:alpha", "title": "AT#590 fix", "message": "fix",
                     "modelSelection": {"instanceId": "router", "model": "task/standard"}},
                    project,
                )
            self.assertEqual(picked.call_args.args[1], "anthropic/claude-sonnet-5-5")

    def test_cooling_all_amp_models_still_queues_at_enqueue_and_defers_at_drain(self):
        # Finding 4: cool both router and sonnet; enqueue (with_model) accepts valid request, drain defers.
        self._cool_router()
        models.cool_provider({"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"}, reason="service_overloaded")
        resolved, refusal = self.q.with_model({"projectId": "mcp:sts", "taskType": "standard"})
        self.assertIsNone(refusal)
        self.assertIn("modelSelection", resolved)
        # Rebalance defers during drain until a compatible model unblocks.
        self.assertIsNone(self.q.rebalance_launch_args({"projectId": "mcp:sts", "taskType": "standard"}, {}))
        # Direct live launch (require_unblocked=True) still refuses while all compatible models are blocked.
        _, live_refusal = self.q.with_model({"projectId": "mcp:sts", "taskType": "standard"}, require_unblocked=True)
        self.assertIsNotNone(live_refusal)

    def test_round2_astra_probes(self):
        # 1. Resolved project carried from rebalance -> call -> t3_call (no second orb_project read).
        calls = []
        def one_shot(pid):
            calls.append(pid)
            return self.projects[pid] if len(calls) == 1 else {}

        with patch.object(self.q, "orb_project", side_effect=one_shot), \
             patch.object(self.q.orb_bridge, "call", return_value={"thread": {"threadId": "T-1"}}) as bridge_call:
            proj_out = []
            step_args = self.q.rebalance_launch_args(
                {"projectId": "mcp:alpha", "taskType": "standard", "title": "AT-1", "message": "go",
                 "modelSelection": {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"}},
                {},
                project_out=proj_out,
            )
            self.assertIsNotNone(step_args)
            self.assertNotIn("_orbProject", step_args)
            self.assertEqual(proj_out, [self.projects["mcp:alpha"]])
            code, _ = self.q.call("t3_thread_launch", step_args, rules="rules", project=proj_out[0])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(bridge_call.call_args.args[2], self.projects["mcp:alpha"])

        # 2. Unreceipted live orb threads in registry still count toward maxConcurrent.
        for i in range(3):
            orb_bridge.remember(f"T-noreceipt-{i}", "mcp:alpha", f"AT-nr-{i}", "running",
                                model="google-vertex/gemini-4-neon", instance="router", selection_model="task/standard")
        running = lambda tool, args: {"thread": {"threadId": args["threadId"], "status": "running"}}
        with patch.object(orb_bridge, "call", side_effect=running):
            merged = orb_bridge.with_orbs('{"total":0,"threads":[]}', {}, {"allProjects": True})
        with patch.object(self.q, "call", return_value=(0, merged)):
            ids = self.q.active_thread_ids()
        self.assertEqual(len(ids), 3)
        self.assertEqual(self.q.LAST_ACTIVE_COUNTS["router:standard"], 3)

        # 3. Malformed cooldown store propagates ModelsError instead of returning default Neon.
        (self.dir / models.BLOCKED_FILE).write_text(json.dumps({"blocked": []}))
        with self.assertRaises(models.ModelsError):
            orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, explicit=True)
        (self.dir / models.BLOCKED_FILE).unlink()

        # 4. With ORB_DISPATCH=0, explicitly cooled Cursor selection is still refused by with_model.
        models.cool_provider({"instanceId": "cursor", "model": "default"}, reason="service_overloaded")
        with patch.dict(os.environ, {"ORB_DISPATCH": "0"}):
            _, refusal = self.q.with_model(
                {"projectId": "mcp:alpha", "taskType": "standard", "modelSelection": {"instanceId": "cursor", "model": "default"}}
            )
            self.assertIsNotNone(refusal)
            self.assertIn("blocked", refusal)

        # 5. Malformed tickets.json in harness_only_refusal returns a clean refusal instead of AttributeError or bypass.
        for bad in ({"repos": ["repo"]}, {"repos": {"example": []}}):
            self.tickets_file.write_text(json.dumps(bad))
            with patch.dict(os.environ, {"COORD_HARNESS": "0"}):
                ref = self.q.harness_only_refusal({"projectId": "mcp:alpha", "taskType": "standard"})
            self.assertIsNotNone(ref, f"expected refusal for {bad}")
            self.assertIn("invalid repos mapping", ref)

    def test_round3_direct_create_ignores_spoofed_orb_project(self):
        spoofed = {"id": "mcp:evil", "repositoryIdentity": {"displayName": "evil/repo"}, "workspaceRoot": "/tmp/evil"}
        lookups = []
        def live_lookup(pid):
            lookups.append(pid)
            return self.projects[pid]

        payload = json.dumps({
            "projectId": "mcp:alpha",
            "taskType": "standard",
            "title": "AT-create",
            "_orbProject": spoofed,
            "modelSelection": {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
        })
        ns = type("Args", (), {"args": payload})()
        with patch.object(self.q, "orb_project", side_effect=live_lookup), \
             patch.object(self.q.orb_bridge, "call", return_value={"thread": {"threadId": "T-live"}}) as bridge_call, \
             self.assertRaises(SystemExit) as exited:
            self.q.cmd_create(ns)
        self.assertEqual(exited.exception.code, 0)
        self.assertGreaterEqual(len(lookups), 1)
        self.assertTrue(all(pid == "mcp:alpha" for pid in lookups))
        self.assertEqual(bridge_call.call_args.args[2], self.projects["mcp:alpha"])


if __name__ == "__main__":
    unittest.main()
