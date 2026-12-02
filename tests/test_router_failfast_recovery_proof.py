"""Proof tests for task-router shared cooldown + fail-fast and lane_driver dead-run recovery (Refs #1368)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "coordinator/bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "coordinator/bin"))
if str(ROOT / "coordinator/overnight") not in sys.path:
    sys.path.insert(0, str(ROOT / "coordinator/overnight"))

import install_coordinator as ic  # noqa: E402
import lane_driver as lane  # noqa: E402
import models  # noqa: E402

SAMPLE_ROUTER = """/**
 * Task router.
 *
 * Ownership: old header.
 *
 * Routing policy: old policy.
 * Reviews are not routed here.
 */

import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const PROVIDER = "task";
const ROUTES: Record<string, string[]> = {
	standard: ["morph/morph-dsv41flash:medium"],
};
const BLOCKS_PATH = join(homedir(), ".pi", "agent", "task-router-blocks.json");
const QUOTA_BLOCK_MS = 60 * 60_000;
const RATE_LIMIT_BLOCK_MS = 2 * 60_000;

const HARD_QUOTA =
	/monthly usage limit reached|insufficient_quota|quota exceeded|billing|out of budget|available balance|insufficient.?balance|"code":"?402|^402:|"code":"1308"/i;
const OVERLOADED = /overloaded/i;
const LIMIT = /429|rate.?limit|limit|exhausted|usage|quota/i;
const QUOTA_LIKE = /quota|exhausted|usage|billing|budget|balance|1308|1310|limit reached|weekly|monthly/i;
const RESET_TIME = /(\\d{4}-\\d{2}-\\d{2})[T ](\\d{2}:\\d{2}(?::\\d{2})?)(Z|[+-]\\d{2}:?\\d{2})?/;

interface Entry { provider: string; id: string; key: string; level: string; }
type Block = { until: number; reason: string };

const chains: Record<string, Entry[]> = Object.fromEntries(
	Object.entries(ROUTES).map(([route, specs]) => [route, specs.map(parseEntry)]),
);

function parseEntry(spec: string): Entry {
	const colon = spec.lastIndexOf(":");
	const key = spec.slice(0, colon);
	const slash = key.indexOf("/");
	return { provider: key.slice(0, slash), id: key.slice(slash + 1), key, level: spec.slice(colon + 1) };
}

function readBlocks(): Record<string, Block> {
	if (!existsSync(BLOCKS_PATH)) return {};
	try { return JSON.parse(readFileSync(BLOCKS_PATH, "utf8")); } catch { return {}; }
}

function activeBlocks(): Record<string, Block> {
	const now = Date.now();
	return Object.fromEntries(Object.entries(readBlocks()).filter(([, block]) => block.until > now));
}

function writeBlocks(blocks: Record<string, Block>): void {
	const temp = `${BLOCKS_PATH}.${process.pid}.tmp`;
	writeFileSync(temp, JSON.stringify(blocks, null, 2));
	renameSync(temp, BLOCKS_PATH);
}

function blockDuration(errorMessage: string): number {
	const match = RESET_TIME.exec(errorMessage);
	if (match) {
		const reset = new Date(`${match[1]}T${match[2]}${match[3] ?? ""}`).getTime();
		if (reset > Date.now()) return reset - Date.now();
	}
	return QUOTA_LIKE.test(errorMessage) ? QUOTA_BLOCK_MS : RATE_LIMIT_BLOCK_MS;
}

function blockModel(key: string, errorMessage: string): void {
	writeBlocks({
		...activeBlocks(),
		[key]: { until: Date.now() + blockDuration(errorMessage), reason: errorMessage.slice(0, 200) },
	});
}

function usability(entry: Entry, ctx: any, blocks: Record<string, Block>): string | undefined {
	const model = ctx.modelRegistry.find(entry.provider, entry.id);
	if (!model) return "not in the model catalog";
	if (!ctx.modelRegistry.hasConfiguredAuth(model)) return "no credentials";
	const block = blocks[entry.key];
	if (block) return `blocked until ${new Date(block.until).toISOString()} (${block.reason})`;
	return undefined;
}

function pickEntry(route: string, ctx: any, after: number): { entry: Entry; index: number } | undefined {
	const blocks = activeBlocks();
	const chain = chains[route];
	for (let index = after + 1; index < chain.length; index++) {
		if (!usability(chain[index], ctx, blocks)) return { entry: chain[index], index };
	}
	return undefined;
}

function soonestRateLimited(route: string, ctx: any): Entry | undefined {
	return chains[route][0];
}

function exhausted(route: string, ctx: any, failedKey?: string, failedNote?: string): Error {
	return new Error(`task/${route} has no usable model left (${failedKey}: ${failedNote})`);
}

function route(request: any, ctx: any): any {
	const name = request.model.id;
	const chain = chains[name];
	let after = -1;
	let state: any = request.state?.retried ? {} : undefined;
	let failedKey: string | undefined;
	let failedNote: string | undefined;

	if (request.reason === "retry" && request.failed) {
		const { model, message } = request.failed;
		failedKey = `${model.provider}/${model.id}`;
		const errorMessage = message.errorMessage ?? "";
		failedNote = `failed: ${errorMessage.slice(0, 200)}`;
		after = chain.findIndex((entry) => entry.key === failedKey);
		const limitHit = LIMIT.test(errorMessage) && !OVERLOADED.test(errorMessage);
		if (limitHit) {
			blockModel(failedKey, errorMessage);
		} else if (request.state?.retried !== failedKey && after >= 0) {
			return { model, thinkingLevel: request.failed.thinkingLevel ?? chain[after].level, state: { retried: failedKey } };
		}
	}

	const picked = pickEntry(name, ctx, after);
	const entry = picked?.entry ?? soonestRateLimited(name, ctx);
	if (!entry) throw exhausted(name, ctx, failedKey, failedNote);
	const model = ctx.modelRegistry.find(entry.provider, entry.id)!;
	return { model, thinkingLevel: entry.level, state };
}

export default function (pi: any) {
	for (const name of Object.keys(ROUTES)) pi.registerVirtualModel({ provider: PROVIDER, id: name, route });
}
"""


def _find_bun() -> str:
    found = shutil.which("bun") or str(Path.home() / ".bun/bin/bun")
    if not Path(found).exists():
        raise unittest.SkipTest("bun not installed")
    return found


class RouterFailFastProofTests(unittest.TestCase):
    def test_task_router_text_is_idempotent_and_upgrades_handlers(self):
        routes, identities = ic.checkout_pi_models(ROOT)
        once = ic.task_router_text(SAMPLE_ROUTER, routes, identities)
        twice = ic.task_router_text(once, routes, identities)
        self.assertEqual(once, twice)
        self.assertIn("recordSharedCooldown(key, errorMessage);", once)
        self.assertIn("LIMIT.test(errorMessage) || OVERLOADED.test(errorMessage)", once)
        self.assertIn("\tconst entry = picked?.entry;\n", once)
        self.assertNotIn("soonestRateLimited(name, ctx)", once)
        self.assertIn("morph/morph-dsv41flash-1017:medium", once)
        self.assertIn("antigravity-acp/gemini-4-neon:medium", once)

    def test_generated_router_cools_chain_and_fails_fast_under_bun(self):
        bun = _find_bun()
        routes, identities = ic.checkout_pi_models(ROOT)
        rendered = ic.task_router_text(SAMPLE_ROUTER, routes, identities)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            (home / ".pi/agent").mkdir(parents=True)
            queue = root / "queue"
            queue.mkdir()
            (root / "router.ts").write_text(rendered)
            harness = root / "harness.ts"
            harness.write_text(
                """import register from "./router.ts";
const virtual: Record<string, any> = {};
register({ registerVirtualModel(def: any) { virtual[def.id] = def; } });
const ctx = {
	modelRegistry: {
		find(provider: string, id: string) { return { provider, id }; },
		hasConfiguredAuth() { return true; },
	},
};
const err429 = '429: {"message":"Service temporarily overloaded","type":"rate_limit_error","code":"service_overloaded"}';
const r0 = virtual.standard.route({ model: { id: "standard" }, reason: "initial" }, ctx);
const r1 = virtual.standard.route({ model: { id: "standard" }, reason: "retry", failed: { model: r0.model, message: { errorMessage: err429 } } }, ctx);
const r2 = virtual.standard.route({ model: { id: "standard" }, reason: "retry", failed: { model: r1.model, message: { errorMessage: err429 } } }, ctx);
const r3 = virtual.standard.route({ model: { id: "standard" }, reason: "retry", failed: { model: r2.model, message: { errorMessage: err429 } } }, ctx);
let exhaustedError = "";
try {
	virtual.standard.route({ model: { id: "standard" }, reason: "retry", failed: { model: r3.model, message: { errorMessage: err429 } } }, ctx);
} catch (err: any) {
	exhaustedError = String(err?.message ?? err);
}
console.log(JSON.stringify({ picked: [r0.model.id, r1.model.id, r2.model.id, r3.model.id], exhaustedError }));
"""
            )
            env = {**os.environ, "HOME": str(home), "COORDQ_DIR": str(queue)}
            proc = subprocess.run([bun, "run", str(harness)], capture_output=True, text=True, env=env, check=True)
            result = json.loads(proc.stdout.strip())
            self.assertEqual(result["picked"], ["morph-dsv41flash", "morph-dsv41flash-1017", "morph-kimik31", "gemini-4-neon"])
            self.assertIn("task/standard has no usable model left", result["exhaustedError"])

            blocked_file = queue / "providers-blocked.json"
            data = json.loads(blocked_file.read_text())
            for ident in ("pi:morph-dsv41flash", "pi:morph-dsv41flash-1017", "pi:morph-kimik31", "pi:gemini-4-neon"):
                entry = data["blocked"][ident]
                self.assertIs(entry["cooldown"], True)
                self.assertEqual(entry["strikes"], 1)
                self.assertGreater(entry["probe_after"], entry["blocked_at"])
                self.assertGreaterEqual(entry["expires_at"], entry["blocked_at"] + 900)

            # Verify Python models.py consumes the TypeScript-written cooldown identically.
            with patch.dict(os.environ, {"COORDQ_DIR": str(queue), "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}):
                self.assertEqual(
                    models.blocked_identities(),
                    {"pi:morph-dsv41flash", "pi:morph-dsv41flash-1017", "pi:morph-kimik31", "pi:gemini-4-neon"},
                )
                future_due = models.due_cooldown_probes(now=time.time() + 200)
                self.assertEqual(
                    future_due,
                    ["pi:gemini-4-neon", "pi:morph-dsv41flash", "pi:morph-dsv41flash-1017", "pi:morph-kimik31"],
                )

    def test_shared_blocks_preserves_manual_quota_and_corrupt_files(self):
        bun = _find_bun()
        routes, identities = ic.checkout_pi_models(ROOT)
        rendered = ic.task_router_text(SAMPLE_ROUTER, routes, identities)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            (home / ".pi/agent").mkdir(parents=True)
            queue = root / "queue"
            queue.mkdir()
            (root / "router.ts").write_text(rendered)
            harness = root / "harness.ts"
            harness.write_text(
                """import register from "./router.ts";
const virtual: Record<string, any> = {};
register({ registerVirtualModel(def: any) { virtual[def.id] = def; } });
const ctx = {
	modelRegistry: {
		find(provider: string, id: string) { return { provider, id }; },
		hasConfiguredAuth() { return true; },
	},
};
const err429 = '429: {"code":"service_overloaded"}';
let exhaustedError = "";
try {
	virtual.standard.route({
		model: { id: "standard" },
		reason: "retry",
		failed: { model: { provider: "morph", id: "morph-dsv41flash" }, message: { errorMessage: err429 } },
	}, ctx);
} catch (err: any) {
	exhaustedError = String(err?.message ?? err);
}
console.log(JSON.stringify({ exhaustedError }));
"""
            )
            env = {**os.environ, "HOME": str(home), "COORDQ_DIR": str(queue)}
            blocked_file = queue / "providers-blocked.json"
            past = int(time.time()) - 100
            # Manual block on dsv41flash + expired non-cooldown quota block on dsv41flash-1017:
            # neither may be overwritten or treated as expired.
            seed = {
                "blocked": {
                    "pi:morph-dsv41flash": {"reason": "manual hold"},
                    "pi:morph-dsv41flash-1017": {"blocked_at": past - 3600, "expires_at": past},
                    "pi:morph-kimik31": {"reason": "manual hold"},
                    "pi:gemini-4-neon": {"reason": "manual hold"},
                }
            }
            blocked_file.write_text(json.dumps(seed))
            proc = subprocess.run([bun, "run", str(harness)], capture_output=True, text=True, env=env, check=True)
            self.assertIn("task/standard has no usable model left", json.loads(proc.stdout.strip())["exhaustedError"])
            after = json.loads(blocked_file.read_text())
            self.assertEqual(after["blocked"], seed["blocked"])

            # Corrupt file is never clobbered.
            blocked_file.write_text("{corrupt")
            subprocess.run([bun, "run", str(harness)], capture_output=True, text=True, env=env)
            self.assertEqual(blocked_file.read_text(), "{corrupt")

    def test_concurrent_router_writes_do_not_lose_blocks(self):
        bun = _find_bun()
        routes, identities = ic.checkout_pi_models(ROOT)
        rendered = ic.task_router_text(SAMPLE_ROUTER, routes, identities)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            (home / ".pi/agent").mkdir(parents=True)
            queue = root / "queue"
            queue.mkdir()
            (root / "router.ts").write_text(rendered)
            worker = root / "worker.ts"
            worker.write_text(
                """import register from "./router.ts";
const virtual: Record<string, any> = {};
register({ registerVirtualModel(def: any) { virtual[def.id] = def; } });
const ctx = {
	modelRegistry: {
		find(provider: string, id: string) { return { provider, id }; },
		hasConfiguredAuth() { return true; },
	},
};
const modelId = process.argv[2];
try {
	virtual.standard.route({
		model: { id: "standard" },
		reason: "retry",
		failed: { model: { provider: "morph", id: modelId }, message: { errorMessage: '429: {"code":"service_overloaded"}' } },
	}, ctx);
} catch {}
"""
            )
            env = {**os.environ, "HOME": str(home), "COORDQ_DIR": str(queue)}
            procs = [
                subprocess.Popen([bun, "run", str(worker), model_id], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for model_id in ("morph-dsv41flash", "morph-dsv41flash-1017")
            ]
            for proc in procs:
                proc.wait(timeout=15)
                self.assertEqual(proc.returncode, 0)
            data = json.loads((queue / "providers-blocked.json").read_text())
            self.assertEqual(
                set(data["blocked"]),
                {"pi:morph-dsv41flash", "pi:morph-dsv41flash-1017"},
            )

    def test_router_quota_block_expires_on_clock_and_allows_reselection(self):
        bun = _find_bun()
        routes, identities = ic.checkout_pi_models(ROOT)
        rendered = ic.task_router_text(SAMPLE_ROUTER, routes, identities)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            (home / ".pi/agent").mkdir(parents=True)
            queue = root / "queue"
            queue.mkdir()
            (root / "router.ts").write_text(rendered)
            harness = root / "quota.ts"
            harness.write_text(
                """import register from "./router.ts";
const virtual: Record<string, any> = {};
register({ registerVirtualModel(def: any) { virtual[def.id] = def; } });
const ctx = {
	modelRegistry: {
		find(provider: string, id: string) { return { provider, id }; },
		hasConfiguredAuth() { return true; },
	},
};
const mode = process.argv[2];
if (mode === "fail") {
	const r = virtual.standard.route({
		model: { id: "standard" },
		reason: "retry",
		failed: { model: { provider: "morph", id: "morph-dsv41flash" }, message: { errorMessage: "insufficient_quota: out of credits" } },
	}, ctx);
	console.log(JSON.stringify({ picked: r.model.id }));
} else {
	const r = virtual.standard.route({ model: { id: "standard" }, reason: "initial" }, ctx);
	console.log(JSON.stringify({ picked: r.model.id }));
}
"""
            )
            env = {**os.environ, "HOME": str(home), "COORDQ_DIR": str(queue)}
            proc = subprocess.run([bun, "run", str(harness), "fail"], capture_output=True, text=True, env=env, check=True)
            self.assertEqual(json.loads(proc.stdout.strip())["picked"], "morph-dsv41flash-1017")
            blocked_file = queue / "providers-blocked.json"
            data = json.loads(blocked_file.read_text())
            entry = data["blocked"]["pi:morph-dsv41flash"]
            self.assertIs(entry["cooldown"], True)
            self.assertGreaterEqual(entry["expires_at"], entry["blocked_at"] + 3600)
            self.assertGreater(entry["probe_after"], entry["blocked_at"])

            # A second process sharing COORDQ_DIR skips morph-dsv41flash while active.
            home2 = root / "home2"
            (home2 / ".pi/agent").mkdir(parents=True)
            env2 = {**os.environ, "HOME": str(home2), "COORDQ_DIR": str(queue)}
            proc2 = subprocess.run([bun, "run", str(harness), "pick"], capture_output=True, text=True, env=env2, check=True)
            self.assertEqual(json.loads(proc2.stdout.strip())["picked"], "morph-dsv41flash-1017")

            # After expires_at passes, both sharedBlocked() and Python models.py allow reselection and fresh writes.
            entry["expires_at"] = int(time.time()) - 5
            blocked_file.write_text(json.dumps(data))
            with patch.dict(os.environ, {"COORDQ_DIR": str(queue), "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}):
                self.assertEqual(models.blocked_identities(), set())
            proc3 = subprocess.run([bun, "run", str(harness), "pick"], capture_output=True, text=True, env=env2, check=True)
            self.assertEqual(json.loads(proc3.stdout.strip())["picked"], "morph-dsv41flash")
            subprocess.run([bun, "run", str(harness), "fail"], capture_output=True, text=True, env=env2, check=True)
            refreshed = json.loads(blocked_file.read_text())["blocked"]["pi:morph-dsv41flash"]
            self.assertGreater(refreshed["expires_at"], int(time.time()))


class MergeRepoDeadRunRecoveryProofTests(unittest.TestCase):
    def test_recover_dead_runs_scans_merge_repos_and_fails_over_on_overload_or_shared_block(self):
        alpha = "shyamsivakumar/alpha-agent"
        harness_repo = "shyamsivakumar/mac-ops"
        dead_threads = [
            {"threadId": "thr-532", "title": "AT-121 · Overload text", "settled": False},
            {"threadId": "thr-533", "title": "AT-122 · Empty reply while cooled", "settled": False},
        ]
        wt = {"thr-532": "/tmp/wt-532", "thr-533": "/tmp/wt-533"}
        replies = {
            "thr-532": '429: {"message":"Service temporarily overloaded","code":"service_overloaded"}',
            "thr-533": "",
        }
        launches, settled = [], []

        def t3(tool, args):
            if tool == "t3_thread_list":
                if args.get("statuses") == ["failed", "interrupted"]:
                    if args.get("projectId") == "proj-alpha":
                        return {"threads": dead_threads}
                    return {"threads": [{"threadId": "thr-harness", "title": "MO-1 · Harness", "settled": False}]}
                return {"threads": []}
            if tool == "t3_thread_read":
                tid = args["threadId"]
                return {
                    "thread": {
                        "threadId": tid,
                        "worktreePath": wt.get(tid, "/tmp/wt-h"),
                        "providerInstanceId": "pi",
                        "model": "task/standard",
                    }
                }
            if tool == "t3_thread_organize":
                settled.append(args["threadId"])
                return {}
            raise AssertionError(tool)

        def fake_run(cmd):
            if cmd[0] == "git":
                return "\n".join(f"worktree {p}" for p in wt.values()) + "\n"
            launches.append(json.loads(cmd[2]))
            return "queued #77"

        receipts = {
            f"ticket:{alpha}#532:a1": "thr-532",
            f"ticket:{alpha}#533:a1": "thr-533",
            f"ticket:{harness_repo}#1:a1": "thr-harness",
        }
        cfg = {
            alpha: {"projectId": "proj-alpha"},
            harness_repo: {"projectId": "proj-harness", "builtBy": "harness"},
        }
        with tempfile.TemporaryDirectory() as td:
            env = {"COORDQ_DIR": td, "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}
            with patch.dict(os.environ, env):
                # Cool just one Morph model so router isn't globally blocked, proving empty-reply thr-533 still fails over.
                models.cool_provider({"instanceId": "pi", "model": "morph/morph-dsv41flash"}, reason="service_overloaded")
                with patch.object(lane, "LANE_REPOS", []), \
                     patch.object(lane, "MERGE_REPOS", [alpha, harness_repo, "shyamsivakumar/unconfigured"]), \
                     patch.object(lane, "PATHS", {alpha: "alpha-agent", harness_repo: "mac-ops"}), \
                     patch.object(lane, "CFG", cfg), patch.object(lane, "DRY", False), \
                     patch.object(lane, "t3", side_effect=t3), \
                     patch.object(lane, "last_reply", side_effect=lambda tid: replies.get(tid, "")), \
                     patch.object(lane, "stall_receipts", return_value=receipts), \
                     patch.object(lane, "read_json", return_value={"state": "OPEN"}), \
                     patch.object(lane, "run", side_effect=fake_run):
                    ledger = {}
                    lane.recover_dead_runs(ledger)

        self.assertEqual(len(launches), 2)
        for launch in launches:
            self.assertEqual(launch["modelSelection"], {"instanceId": "cursor", "model": "default"})
        self.assertEqual(settled, ["thr-532", "thr-533"])
        self.assertIn("dead-relaunch-harness:thr-harness", ledger)


if __name__ == "__main__":
    unittest.main()
