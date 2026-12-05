"""Proof tests for Amp launch stderr capture, reconciliation, retry, and fallback (Refs #1910)."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import orb_bridge as bridge  # noqa: E402
import orb_dispatch as orb  # noqa: E402

SEED_MODELS = ROOT / "coordinator" / "models.json"
REPO = "shyamsivakumar/alpha-agent"
PROJECT_ID = "mcp:92fa409f-f141-45d3-8306-1c79355025c8"
EMPTY_LIST = "Title                 Last Updated  Visibility  Messages  Thread URL\n────────────────────  ────────────  ──────────  ────────  ──────────\n"


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_amp_launch_test", str(BIN / "coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _make_amp_stub(directory, body, name="fake-amp"):
    path = Path(directory) / name
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


class RegistrationGuard(unittest.TestCase):
    def test_guard_covers_native_registration(self):
        job = "runner:example"

        def remember(*args, **kwargs):
            if kwargs.get("native"):
                self.assertTrue(bridge._is_in_flight(job), "job is reclaimable before native registration")
            return True

        with TemporaryDirectory() as tmp, \
                patch.object(bridge, "_inflight_lock", return_value=Path(tmp) / "lock"), \
                patch.object(bridge, "remember", side_effect=remember), \
                patch.object(bridge.orb, "launch", return_value={"threadId": "T-ok"}), \
                patch.object(bridge, "provider_thread", return_value="T-ok"), \
                patch.object(bridge.orb, "amp_launch_reply"):
            bridge.start_runner_job(job, "request", {"projectId": "project"}, "model", tmp, None, {})


class GatewayAck(unittest.TestCase):
    def test_gateway_failure_does_not_relaunch(self):
        def start(*args, **kwargs):
            return bridge.orb._run(["--executor", "orb", "-x", "job"])

        response = subprocess.CompletedProcess([], 1, "", "Error: 502 Bad Gateway")
        with patch.dict("os.environ", {"AMP_BIN": "fake", "ORB_LAUNCH_RECOVERY": "1"}), \
                patch.object(bridge.orb.subprocess, "run", return_value=response) as executor, \
                patch.object(bridge, "start_runner_job", side_effect=start), \
                patch.object(bridge, "_fallback_candidates", return_value=[("first", {}), ("second", {})]):
            bridge._launch_with_fallback("runner:example", "request", {}, "first", {}, ".", None, "fix", False, False)
        self.assertEqual(executor.call_count, 1)


class RecoveryWindow(unittest.TestCase):
    def test_older_accepted_thread_is_not_declared_absent(self):
        tag = "req:abcdef123456"
        rows = [f"new-{i} https://ampcode.com/threads/T-{i}" for i in range(50)]
        first = "Title Thread URL\n" + "\n".join(rows)
        older = f"Title Thread URL\n{tag} https://ampcode.com/threads/T-old"
        with patch.object(orb, "_run", side_effect=[first, older]):
            try:
                found = orb.find_thread_by_title(tag)
            except orb.OrbError:
                return
        self.assertEqual(found, "T-old")


class ListingHeader(unittest.TestCase):
    def test_title_does_not_hide_page_two(self):
        rows = [f"job-{i} https://ampcode.com/threads/T-{i}" for i in range(49)]
        rows.append("Fix thread URL parsing https://ampcode.com/threads/T-extra")
        first = "Title Thread URL\n" + "\n".join(rows)
        second = "Title Thread URL\nreq:older https://ampcode.com/threads/T-old"
        with patch.object(orb, "_run", side_effect=[first, second]):
            self.assertEqual(orb.find_thread_by_title("req:older"), "T-old")

    def test_listing_edge_cases_header_words_embedded_url_and_bad_lines(self):
        rows = [f"job-{i} https://ampcode.com/threads/T-{i}" for i in range(49)]
        rows.append("No threads left bug https://ampcode.com/threads/T-nothr")
        first = "Title Thread URL\n" + "\n".join(rows)
        second = "Title Thread URL\nreq:older see https://ampcode.com/threads/T-ref 1m ago Private 1 https://ampcode.com/threads/T-actual"
        with patch.object(orb, "_run", side_effect=[first, second]):
            self.assertEqual(orb.find_thread_by_title("req:older"), "T-actual")
        for bad in (
            "Title Thread URL\nFix thread URL parsing",
            "Title Thread URL\njob-0 https://ampcode.com/threads/T-0\nTitle Thread URL",
            "Title Thread URL\nTitle Thread URL",
            "Title Thread URL\n───\n───",
            "Title Thread URL\nNo threads found.",
            "No threads found.\nTitle Thread URL",
            "No threads could be retrieved",
            "───",
            "Title Thread URL\nreq:older see https://ampcode.com/threads/T-ref 1m ago Private 1 INVALID",
            "Title Thread URL\nreq:older 1m ago Private 1 https://ampcode.com/threads/T-trunc…",
            "req:older https://ampcode.com/threads/T-noheader",
            "No threads found.\nreq:older https://ampcode.com/threads/T-after-empty",
            "---",
        ):
            with patch.object(orb, "_run", return_value=bad):
                with self.assertRaises(orb.OrbError, msg=bad):
                    orb.find_thread_by_title("req:older")


class CooldownOwner(unittest.TestCase):
    def test_workers_with_same_journal_agree(self):
        import journal

        with patch.object(journal, "journal_dir", return_value="fixture"),                 patch.object(journal, "recent_rows", return_value=[]),                 patch.object(bridge, "_overflow_provider", return_value="amp"):
            with patch.object(bridge, "_QUOTA_COOLDOWNS", {("fixture", "amp"): 200}, create=True):
                writer = bridge._orb_quota_cooled({}, now=100)
            with patch.object(bridge, "_QUOTA_COOLDOWNS", {}, create=True):
                peer = bridge._orb_quota_cooled({}, now=100)
            self.assertEqual(writer, peer)
        self.assertFalse(hasattr(bridge, "_QUOTA_COOLDOWNS"))


class AmpLaunchFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue_dir = self.root / "queue"
        self.queue_dir.mkdir()
        self.journal_dir = self.root / "journal"
        self.journal_dir.mkdir()
        self.models_path = self.root / "models.json"
        self.models_path.write_text(SEED_MODELS.read_text(encoding="utf-8"), encoding="utf-8")
        self.tickets_path = self.root / "tickets.json"
        self.tickets_path.write_text(json.dumps({
            "RUNNER_PORT": True,
            "repos": {REPO: {"projectId": PROJECT_ID, "key": "AT"}},
        }), encoding="utf-8")
        (self.queue_dir / "config.json").write_text(json.dumps({"cap": 10, "localSlots": 4}), encoding="utf-8")
        self.rules_path = self.root / "AGENT-RULES.md"
        self.rules_path.write_text("rules\n", encoding="utf-8")
        self.project = {
            "id": PROJECT_ID,
            "title": "alpha-agent",
            "repositoryIdentity": {"displayName": REPO},
            "workspaceRoot": str(self.root),
        }
        self.env = patch.dict(os.environ, {
            "ORB_DISPATCH": "1",
            "ORB_LAUNCH_RECOVERY": "1",
            "COORDQ_DIR": str(self.queue_dir),
            "COORD_JOURNAL_DIR": str(self.journal_dir),
            "COORDINATOR_MODELS": str(self.models_path),
            "COORDQ_TICKETS_CONFIG": str(self.tickets_path),
            "COORDQ_RULES": str(self.rules_path),
            "COORD_QUOTA_PATH": str(self.root / "quota.jsonl"),
            "COORD_INBOX_HOOK": "off",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("ORB_BUILDER_MODEL", None)
        os.environ.pop("ORB_GATE_MODEL", None)
        self.load_patch = patch.object(bridge, "_read_load", return_value=100.0)
        self.load_patch.start()
        self.addCleanup(self.load_patch.stop)

    def _journal_rows(self, event=None):
        rows = []
        for path in sorted(self.journal_dir.glob("events-*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if event is None or row.get("event") == event:
                    rows.append(row)
        return rows

    def _drain_item(self, item, amp_bin, *, t3mcp_bin=None, passes=4, force_eligible=True):
        q = _load_coordq()
        q.DIR = str(self.queue_dir)
        q.TICKETS_CONFIG = str(self.tickets_path)
        q.RULES_PATH = str(self.rules_path)
        q.save({"next": item["id"] + 1, "items": [item]})
        patches = [
            patch.dict(os.environ, {"AMP_BIN": amp_bin}, clear=False),
            patch.object(q, "live", return_value=0),
            patch.object(q, "active_thread_ids", return_value=set()),
            patch.object(q, "orb_project", return_value=self.project),
            patch.object(q, "T3MCP", t3mcp_bin or str(self.root / "no-t3mcp")),
        ]
        if force_eligible:
            patches.append(patch.object(q.orb_bridge, "eligible", return_value=True))
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            if force_eligible:
                with patches[5]:
                    for _ in range(passes):
                        q.drain()
            else:
                for _ in range(passes):
                    q.drain()
        return q.load()

    def test_fake_executor_exit_1_records_every_stderr_in_drop_row(self):
        calls_log = self.root / "calls.log"
        amp = _make_amp_stub(
            self.root,
            f'''model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
if [ -n "$model" ]; then echo "$model" >> "{calls_log}"; fi
case "$model" in
  *gemini-4-neon*) echo "Error: unknown model neon-err" >&2 ;;
  *gpt-6.2-sol*) echo "Error: invalid model sol-err" >&2 ;;
  *claude-sonnet-5-5*) echo "Error: unsupported model sonnet-err" >&2 ;;
  *) echo "Error: unknown model other" >&2 ;;
esac
exit 1''',
        )
        req = f"check:{REPO}#763:{'a' * 40}"
        item = {
            "id": 21241,
            "priority": 1,
            "tool": "t3_thread_launch",
            "title": f"AT#763 check {'a' * 40}",
            "args": {
                "projectId": PROJECT_ID,
                "taskType": "fix",
                "title": f"AT#763 check {'a' * 40}",
                "message": "run check",
                "clientRequestId": req,
                "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
            },
        }
        state = self._drain_item(item, amp)
        self.assertEqual(state["items"], [])
        self.assertEqual(len(state["failed"]), 1)
        last_error = state["failed"][0]["last_error"]
        for needle in ("neon-err", "sol-err", "sonnet-err"):
            self.assertIn(needle, last_error)
        dispatch_log = (self.queue_dir / "dispatch.log").read_text(encoding="utf-8")
        self.assertIn("DROPPED #21241 after 3 attempts:", dispatch_log)
        dropped = self._journal_rows("dropped")
        self.assertEqual(len(dropped), 1)
        for needle in ("neon-err", "sol-err", "sonnet-err"):
            self.assertIn(needle, dropped[0]["data"]["error"])

    def test_real_megawatt_warning_and_error_stderr_bounded_in_drop_row(self):
        amp = _make_amp_stub(
            self.root,
            '''echo "Warning: No Amp project matches the Git remotes in the current directory; running the orb without a repository" >&2
echo "Error: unknown model gemini-4-neon for this orb workspace. Extra padding text to exceed two hundred characters cleanly so drop-row truncation and warning filtering are exercised." >&2
exit 1''',
        )
        req = f"check:{REPO}#763:{'b' * 40}"
        item = {
            "id": 21246,
            "priority": 1,
            "tool": "t3_thread_launch",
            "title": f"AT#763 check {'b' * 40}",
            "args": {
                "projectId": PROJECT_ID,
                "taskType": "fix",
                "title": f"AT#763 check {'b' * 40}",
                "message": "run check",
                "clientRequestId": req,
                "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
            },
        }
        state = self._drain_item(item, amp)
        self.assertEqual(len(state["failed"]), 1)
        err = state["failed"][0]["last_error"]
        self.assertLessEqual(len(err), 196)
        self.assertIn("unknown model", err)
        self.assertNotIn("Warning:", err)

        # Long model names cannot starve diagnostics in format_launch_errors.
        formatted = orb.format_launch_errors([
            ("vendor/extremely-long-model-identifier-alpha-v1", "amp --executor exited 1: diag-alpha"),
            ("vendor/extremely-long-model-identifier-beta-v2", "amp --executor exited 1: diag-beta"),
            ("vendor/extremely-long-model-identifier-gamma-v3", "amp --executor exited 1: diag-gamma"),
        ])
        self.assertLessEqual(len(formatted), 196)
        for diag in ("diag-alpha", "diag-beta", "diag-gamma"):
            self.assertIn(diag, formatted)

    def test_fallback_order_middle_entry_router_chain_and_review_task_filter(self):
        # 1. Middle entry (gpt-6.2-sol in fix list [neon, sol-max, sonnet]) continues to sonnet, never wraps to neon.
        calls_log = self.root / "mid-calls.log"
        amp = _make_amp_stub(
            self.root,
            f'''model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
if [ -n "$model" ]; then echo "$model" >> "{calls_log}"; fi
if [ "$model" = "openai/gpt-6.2-sol" ]; then
  echo "Error: unknown model $model" >&2
  exit 1
fi
echo "https://ampcode.com/threads/T-mid-ok"
exit 0''',
        )
        req = f"check:{REPO}#763:{'c' * 40}"
        with patch.dict(os.environ, {"AMP_BIN": amp}, clear=False):
            reply = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 mid", "message": "fix",
                "clientRequestId": req, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(reply, dict)
        self.assertEqual(calls_log.read_text(encoding="utf-8").splitlines(),
                         ["openai/gpt-6.2-sol", "anthropic/claude-sonnet-5-5"])

        # 2. Router chain and task-restricted review entry are resolved and filtered properly.
        custom = json.loads(SEED_MODELS.read_text(encoding="utf-8"))
        custom["build"].insert(0, {
            "id": "router",
            "vendor": "router",
            "selection": {"instanceId": "router", "model": "task/standard"},
            "chains": {"standard": ["openai/gpt-6.2-sol", "anthropic/claude-sonnet-5-5"]},
            "routes": {"standard": "standard"},
        })
        custom["review"].insert(0, {
            "id": "restricted-only-audit",
            "vendor": "xai",
            "selection": {"instanceId": "cursor", "model": "grok-4.7"},
            "only": ["audit"],
        })
        self.models_path.write_text(json.dumps(custom), encoding="utf-8")
        cands_build = [m for m, _ in bridge._fallback_candidates(
            "openai/gpt-6.2-sol", {"instanceId": "router", "model": "task/standard"}, "build", "standard", False)]
        self.assertEqual(cands_build[:2], ["openai/gpt-6.2-sol", "anthropic/claude-sonnet-5-5"])
        cands_rev = [m for m, _ in bridge._fallback_candidates(
            "openai/gpt-6.2-astra", {"instanceId": "codex", "model": "gpt-6.2-astra"}, "review", "review", True)]
        self.assertNotIn("xai/grok-4.7", cands_rev)
        self.assertEqual(cands_rev[0], "openai/gpt-6.2-astra")

    def test_missing_thread_registration_reconciles_retries_once_then_falls_back(self):
        # 1. Dead starting row whose remote thread ALREADY exists in amp threads list -> adopts without relaunch.
        req_adopt = f"gate:{REPO}#761:{'1' * 40}"
        job_adopt = "runner:" + sha256(req_adopt.encode("utf-8")).hexdigest()
        tag_adopt = orb.job_tag(job_adopt)
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_adopt: {"projectId": PROJECT_ID, "title": "AT-PR #761", "state": "starting", "model": "openai/gpt-6.2-sol"},
        }), encoding="utf-8")
        adopt_calls = self.root / "adopt-calls.log"
        amp_adopt = _make_amp_stub(
            self.root,
            f'''echo "$1 $2" >> "{adopt_calls}"
if [ "$1" = "threads" ] && [ "$2" = "list" ]; then
  printf '%s\n' "{EMPTY_LIST}{tag_adopt}  1m ago  Private  1  https://ampcode.com/threads/T-adopted-1"
  exit 0
fi
echo "SHOULD NOT LAUNCH" >&2
exit 99''',
            name="amp-adopt",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_adopt}, clear=False):
            res_adopt = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT-PR #761", "message": "fix",
                "clientRequestId": req_adopt, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(res_adopt, dict)
        self.assertEqual(bridge.provider_thread(job_adopt), "T-adopted-1")
        self.assertEqual(adopt_calls.read_text(encoding="utf-8").splitlines(), ["threads list"])

        # 2. Dead starting row when threads list is unreadable -> fails closed, marks unacknowledged, zero relaunch.
        req_unavail = f"gate:{REPO}#761:{'2' * 40}"
        job_unavail = "runner:" + sha256(req_unavail.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_unavail: {"projectId": PROJECT_ID, "title": "AT-PR #761", "state": "starting"},
        }), encoding="utf-8")
        amp_unavail = _make_amp_stub(self.root, 'echo "network error" >&2\nexit 1', name="amp-unavail")
        with patch.dict(os.environ, {"AMP_BIN": amp_unavail}, clear=False):
            res_u = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT-PR #761", "message": "fix",
                "clientRequestId": req_unavail, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(res_u, (1, "runner job has no registered thread"))
        self.assertTrue(bridge.registry()[1][job_unavail].get("unacknowledged"))

        # 3. Dead starting row confirmed absent by threads list -> retries once on sol, falls back to sonnet.
        req_fb = f"fix:{REPO}#761:{'3' * 40}"
        job_fb = "runner:" + sha256(req_fb.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_fb: {"projectId": PROJECT_ID, "title": "AT#761 fix", "state": "starting", "model": "openai/gpt-6.2-sol"},
        }), encoding="utf-8")
        fb_calls = self.root / "unreg-fb.log"
        amp_fb = _make_amp_stub(
            self.root,
            f'''if [ "$1" = "threads" ] && [ "$2" = "list" ]; then
  printf '%s' "{EMPTY_LIST}"
  exit 0
fi
model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
echo "$model" >> "{fb_calls}"
if [ "$model" = "openai/gpt-6.2-sol" ]; then
  echo "Error: unknown model sol" >&2
  exit 1
fi
echo "https://ampcode.com/threads/T-retried-fb"
exit 0''',
            name="amp-fb",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_fb}, clear=False):
            res_fb = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761 fix", "message": "fix",
                "clientRequestId": req_fb, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(res_fb, dict)
        self.assertEqual(bridge.provider_thread(job_fb), "T-retried-fb")
        self.assertEqual(bridge.registry()[1][job_fb].get("unregisteredRetries"), 1)
        self.assertEqual(fb_calls.read_text(encoding="utf-8").splitlines(),
                         ["openai/gpt-6.2-sol", "anthropic/claude-sonnet-5-5"])

    def test_no_duplicate_launch_during_post_launch_registration_and_unknown_exits(self):
        # 1. Barrier immediately AFTER orb.launch returns and BEFORE native registration finishes.
        req_reg = f"fix:{REPO}#763:{'4' * 40}"
        args_reg = {
            "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 barrier", "message": "go",
            "clientRequestId": req_reg, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
        }
        at_register, release = Event(), Event()
        launch_calls = []
        orig_remember = bridge.remember

        def slow_remember(*a, **kw):
            if kw.get("native"):
                at_register.set()
                self.assertTrue(release.wait(3))
            return orig_remember(*a, **kw)

        def fake_launch(brief, model, root, **kw):
            launch_calls.append(model)
            return {"threadId": "T-barrier-1", "model": model}

        with patch.object(bridge, "remember", side_effect=slow_remember), \
                patch.object(orb, "launch", side_effect=fake_launch), \
                ThreadPoolExecutor(1) as pool:
            fut = pool.submit(bridge.call, "t3_thread_launch", args_reg, self.project)
            try:
                self.assertTrue(at_register.wait(3))
                second = bridge.call("t3_thread_launch", args_reg, self.project)
                self.assertEqual(second, (1, "runner job has no registered thread"))
            finally:
                release.set()
            first = fut.result(timeout=3)
        self.assertIsInstance(first, dict)
        self.assertEqual(launch_calls, ["openai/gpt-6.2-sol"])

        # 2. Unrecognized failure (e.g. "failed to write response" / 502) does NOT fall back or duplicate.
        calls_log = self.root / "unk.log"
        amp_unk = _make_amp_stub(
            self.root,
            f'echo x >> "{calls_log}"\necho "Error: failed to write response" >&2\nexit 1',
            name="amp-unk",
        )
        req_unk = f"fix:{REPO}#763:{'5' * 40}"
        args_unk = {
            "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 unk", "message": "go",
            "clientRequestId": req_unk, "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
        }
        with patch.dict(os.environ, {"AMP_BIN": amp_unk}, clear=False):
            r1 = bridge.call("t3_thread_launch", args_unk, self.project)
            r2 = bridge.call("t3_thread_launch", args_unk, self.project)
        self.assertEqual(r1[0], 1)
        self.assertIn("failed to write response", r1[1])
        self.assertEqual(r2, (1, "runner job has no registered thread"))
        self.assertEqual(len(calls_log.read_text(encoding="utf-8").splitlines()), 1)

    def test_diagnostics_preserved_across_rate_limit_and_ambiguous_after_refusal(self):
        # Model 1 refuses (unknown model), Model 2 hits 429 -> keeps "rate limit exceeded" AND Model 1 stderr.
        amp_rl = _make_amp_stub(
            self.root,
            '''model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
if [ "$model" = "openai/gpt-6.2-sol" ]; then
  echo "Error: unknown model sol-missing" >&2
  exit 1
fi
echo "HTTP 429 Too Many Requests" >&2
exit 1''',
            name="amp-rl",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_rl}, clear=False):
            code, err = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 rl", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'6' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("rate limit exceeded"))
        self.assertIn("sol-missing", err)

        # Model 1 refuses, Model 2 hits 502 Bad Gateway -> preserves BOTH diagnostics.
        amp_gw = _make_amp_stub(
            self.root,
            '''model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
if [ "$model" = "openai/gpt-6.2-sol" ]; then
  echo "Error: unknown model sol-first" >&2
  exit 1
fi
echo "Error: 502 Bad Gateway" >&2
exit 1''',
            name="amp-gw",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_gw}, clear=False):
            code2, err2 = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 gw", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'7' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(code2, 1)
        self.assertIn("sol-first", err2)
        self.assertIn("502 Bad Gateway", err2)

    def test_partial_brief_echo_malformed_state_cleanup_and_rollback(self):
        # 1. Partial brief substring, short multiline line, and secret token never reach drop row.
        secret = "ghp_1234567890abcdefghij1234567890"
        brief = "Please inspect alpha-private-9988 in service\npqr"
        amp_echo = _make_amp_stub(
            self.root,
            f'echo "Error: unknown model near alpha-private-9988 and pqr token={secret}" >&2\nexit 1',
            name="amp-echo",
        )
        item = {
            "id": 21249,
            "priority": 1,
            "tool": "t3_thread_launch",
            "title": "AT#763 scrub",
            "args": {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 scrub", "message": brief,
                "clientRequestId": f"check:{REPO}#763:{'8' * 40}",
                "modelSelection": {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
            },
        }
        state = self._drain_item(item, amp_echo)
        last_error = state["failed"][0]["last_error"]
        self.assertIn("unknown model", last_error)
        self.assertNotIn("alpha-private-9988", last_error)
        self.assertNotIn("pqr", last_error)
        self.assertNotIn(secret, last_error)

        # 2. Malformed recovery state and unreadable receipt file fail closed without launch.
        for label, row_extra in (
            ("neg", {"unregisteredRetries": -1}),
            ("str", {"unregisteredRetries": "bad"}),
            ("bool", {"unregisteredRetries": True}),
            ("list-native", {"nativeThread": []}),
            ("bad-unack", {"unacknowledged": "yes"}),
        ):
            req_b = f"fix:{REPO}#763:{sha256(label.encode()).hexdigest()[:40]}"
            job_b = "runner:" + sha256(req_b.encode("utf-8")).hexdigest()
            (self.queue_dir / "orb-projects.json").write_text(json.dumps({
                job_b: {"projectId": PROJECT_ID, "title": "bad", "state": "starting", **row_extra},
            }), encoding="utf-8")
            with patch.object(orb, "launch", side_effect=AssertionError("must not launch")):
                res_b = bridge.call("t3_thread_launch", {
                    "projectId": PROJECT_ID, "taskType": "fix", "title": "bad", "message": "go",
                    "clientRequestId": req_b, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
                }, self.project)
            self.assertEqual(res_b, (1, "runner job has no registered thread"), label)

        req_cr = f"fix:{REPO}#763:{'9' * 40}"
        job_cr = "runner:" + sha256(req_cr.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_cr: {"projectId": PROJECT_ID, "title": "corrupt-rcpt", "state": "starting"},
        }), encoding="utf-8")
        (self.queue_dir / job_cr).write_text("{corrupt", encoding="utf-8")
        with patch.object(orb, "launch", side_effect=AssertionError("must not launch")):
            res_cr = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "corrupt-rcpt", "message": "go",
                "clientRequestId": req_cr, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(res_cr, (1, "runner registry unreadable"))

        # 3. _inflight_guard cleans up _IN_FLIGHT if lock setup fails.
        job_setup = "runner:" + "f" * 64
        with patch.object(bridge, "_inflight_lock", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                with bridge._inflight_guard(job_setup):
                    pass
        self.assertFalse(bridge._is_in_flight(job_setup))

        # 4. Good launch is unchanged and idempotent; ORB_LAUNCH_RECOVERY=0 rolls back.
        good_calls = self.root / "good.log"
        amp_good = _make_amp_stub(self.root, f'echo x >> "{good_calls}"\necho "https://ampcode.com/threads/T-good-1"\nexit 0', name="amp-good")
        args_good = {
            "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 good", "message": "ok",
            "clientRequestId": f"check:{REPO}#763:{'e' * 40}",
            "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
        }
        with patch.dict(os.environ, {"AMP_BIN": amp_good}, clear=False):
            r_good1 = bridge.call("t3_thread_launch", args_good, self.project)
            r_good2 = bridge.call("t3_thread_launch", args_good, self.project)
        self.assertEqual(r_good1, r_good2)
        self.assertEqual(len(good_calls.read_text(encoding="utf-8").splitlines()), 1)

        off_calls = self.root / "off.log"
        amp_off = _make_amp_stub(self.root, f'echo x >> "{off_calls}"\necho "Error: unknown model hidden" >&2\nexit 1', name="amp-off")
        with patch.dict(os.environ, {"AMP_BIN": amp_off, "ORB_LAUNCH_RECOVERY": "0"}, clear=False):
            self.assertEqual(bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 off", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'d' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project), (1, "amp --executor exited 1"))
        self.assertEqual(len(off_calls.read_text(encoding="utf-8").splitlines()), 1)


    def test_recovery_window_pagination_truncation_stall_and_reclaim_under_local_placement(self):
        # 1. Crossing a full page without a match fails closed (deletion between pages can shift row 51);
        #    a full page with a malformed row or short page 2 with only seen IDs also fails closed.
        page1 = "Title Thread URL\n" + "\n".join(f"new-{i} https://ampcode.com/threads/T-{i}" for i in range(50))
        with patch.object(orb, "_run", side_effect=[page1, "No threads found.\n"]) as run_mock:
            with self.assertRaises(orb.OrbError):
                orb.find_thread_by_title("req:absent123456")
        self.assertEqual(run_mock.call_count, 2)
        self.assertIn("--offset", run_mock.call_args_list[1].args[0])
        self.assertIn("50", run_mock.call_args_list[1].args[0])
        malformed_full = "Title Thread URL\n" + "\n".join(f"new-{i} https://ampcode.com/threads/T-{i}" for i in range(49)) + "\nbroken-row-no-url"
        with patch.object(orb, "_run", return_value=malformed_full):
            with self.assertRaises(orb.OrbError):
                orb.find_thread_by_title("req:malformed123")
        with patch.object(orb, "_run", side_effect=[page1, "Title Thread URL\nnew-0 https://ampcode.com/threads/T-0"]):
            with self.assertRaises(orb.OrbError):
                orb.find_thread_by_title("req:seenonly1234")

        # 2. Truncated full pages fail closed (OrbError), mark unacknowledged, and never relaunch.
        page2 = "Title Thread URL\n" + "\n".join(f"old-{i} https://ampcode.com/threads/T-old-{i}" for i in range(50))
        req_tr = f"fix:{REPO}#761:{'a' * 40}"
        job_tr = "runner:" + sha256(req_tr.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_tr: {"projectId": PROJECT_ID, "title": "AT#761 trunc", "state": "starting"},
        }), encoding="utf-8")
        with patch.object(orb, "_LIST_MAX_PAGES", 2), \
             patch.object(orb, "_run", side_effect=[page1, page2]), \
             patch.object(orb, "launch", side_effect=AssertionError("must not relaunch")):
            res_tr = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761 trunc", "message": "go",
                "clientRequestId": req_tr, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(res_tr, (1, "runner job has no registered thread"))
        self.assertTrue(bridge.registry()[1][job_tr].get("unacknowledged"))

        # 3. Non-advancing page (same IDs repeated), bad timeout, and unreadable page 2 all fail closed.
        with patch.object(orb, "_run", side_effect=[page1, page1]) as stuck_mock:
            with self.assertRaises(orb.OrbError):
                orb.find_thread_by_title("req:stuck1234567")
        self.assertEqual(stuck_mock.call_count, 2)
        with self.assertRaises(orb.OrbError):
            orb.find_thread_by_title("req:timeout12345", timeout=0)
        with self.assertRaises(orb.OrbError):
            orb.find_thread_by_title("req:nan123456789", timeout=float("nan"))
        with patch.object(orb, "_run", side_effect=[page1, "corrupt garbage"]):
            with self.assertRaises(orb.OrbError):
                orb.find_thread_by_title("req:badpage23456")

        # 4. Unresolved starting Amp job when place() is now local: adopts remote thread if found,
        #    fails closed if truncated, and returns None (for local T3) only when absence is confirmed.
        req_loc = f"fix:{REPO}#761:{'b' * 40}"
        job_loc = "runner:" + sha256(req_loc.encode("utf-8")).hexdigest()
        tag_loc = orb.job_tag(job_loc)
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_loc: {"projectId": PROJECT_ID, "title": "AT#761 local-reclaim", "state": "starting"},
        }), encoding="utf-8")
        older_match = f"Title Thread URL\n{tag_loc} https://ampcode.com/threads/T-adopted-page2"
        with patch.object(bridge, "eligible", return_value=False), \
             patch.object(orb, "_run", side_effect=[page1, older_match]):
            adopted = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761 local-reclaim", "message": "go",
                "clientRequestId": req_loc, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(adopted, dict)
        self.assertEqual(bridge.provider_thread(job_loc), "T-adopted-page2")

        req_abs = f"fix:{REPO}#761:{'c' * 40}"
        job_abs = "runner:" + sha256(req_abs.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_abs: {"projectId": PROJECT_ID, "title": "AT#761 abs-local", "state": "starting"},
        }), encoding="utf-8")
        with patch.object(bridge, "eligible", return_value=False), \
             patch.object(orb, "_run", return_value=EMPTY_LIST), \
             patch.object(orb, "launch", side_effect=AssertionError("must not call amp launch")):
            re_placed = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761 abs-local", "message": "go",
                "clientRequestId": req_abs, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsNone(re_placed)
        self.assertEqual(bridge.registry()[1][job_abs]["state"], "local")

    def test_megawatt_quota_circuit_breaker_places_local_and_launches_in_same_pass(self):
        amp_calls = self.root / "mw-amp.log"
        t3_calls = self.root / "mw-t3.log"
        amp = _make_amp_stub(
            self.root,
            f'''echo "$1 $2" >> "{amp_calls}"
echo "Warning: No Amp project matches the Git remotes in the current directory; running the orb without a repository" >&2
echo "Error: Your included Megawatt usage is at its monthly limit, and you need at least \\$2 in credits to start or resume an orb." >&2
exit 1''',
            name="amp-megawatt",
        )
        t3mcp = _make_amp_stub(
            self.root,
            f'''if [ "$2" = "t3_thread_launch" ]; then
  cat >> "{t3_calls}"
  echo "" >> "{t3_calls}"
  echo '{{"thread":{{"threadId":"t3-local-21264","projectId":"{PROJECT_ID}","status":"running"}}}}'
  exit 0
fi
echo '{{"total":0,"threads":[]}}'
exit 0''',
            name="fake-t3mcp",
        )
        req1 = f"check:{REPO}#763:{'1' * 40}"
        item1 = {
            "id": 21264,
            "priority": 1,
            "tool": "t3_thread_launch",
            "title": f"AT#763 check {'1' * 40}",
            "args": {
                "projectId": PROJECT_ID,
                "taskType": "fix",
                "title": f"AT#763 check {'1' * 40}",
                "message": "run check",
                "clientRequestId": req1,
                "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
            },
        }
        before = bridge.time.time()
        state = self._drain_item(item1, amp, t3mcp_bin=t3mcp, passes=1, force_eligible=False)
        self.assertEqual(state["items"], [])
        self.assertEqual(state.get("failed", []), [])
        self.assertEqual(len(amp_calls.read_text(encoding="utf-8").splitlines()), 1)
        t3_lines = [ln for ln in t3_calls.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(t3_lines), 1)
        self.assertEqual(json.loads(t3_lines[0])["clientRequestId"], req1)
        receipts = json.loads((self.queue_dir / "dispatch-receipts.json").read_text(encoding="utf-8"))
        self.assertEqual(receipts.get(req1), "t3-local-21264")

        exhausted = self._journal_rows("provider_exhausted")
        self.assertEqual(len(exhausted), 1)
        ev = exhausted[0]
        self.assertEqual(ev["actor"], "orb_bridge")
        self.assertEqual(ev["data"]["provider"], "amp")
        self.assertEqual(ev["data"]["refusal_kind"], "quota_or_billing")
        self.assertIn("monthly limit", ev["data"]["reason"])
        self.assertNotIn("Warning:", ev["data"]["reason"])
        reset_at = ev["data"]["reset_at"]
        self.assertGreaterEqual(reset_at, before + 86390)
        self.assertLessEqual(reset_at, before + 86420)

        # While cooldown is active, orb_bridge.place returns local in BOTH RUNNER_PORT and legacy modes.
        self.assertEqual(bridge.place(self.project, 4, 100.0), "local")
        self.assertEqual(bridge.place(self.project, 4, 100.0, settings={}), "local")

        # Next job skips Amp completely and launches directly on local T3.
        req2 = f"check:{REPO}#763:{'2' * 40}"
        item2 = {
            "id": 21265,
            "priority": 1,
            "tool": "t3_thread_launch",
            "title": f"AT#763 check {'2' * 40}",
            "args": {
                "projectId": PROJECT_ID,
                "taskType": "fix",
                "title": f"AT#763 check {'2' * 40}",
                "message": "run check 2",
                "clientRequestId": req2,
                "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
            },
        }
        state2 = self._drain_item(item2, amp, t3mcp_bin=t3mcp, passes=1, force_eligible=False)
        self.assertEqual(state2["items"], [])
        self.assertEqual(state2.get("failed", []), [])
        self.assertEqual(len(amp_calls.read_text(encoding="utf-8").splitlines()), 1)
        self.assertEqual(len([ln for ln in t3_calls.read_text(encoding="utf-8").splitlines() if ln.strip()]), 2)

        # Once cooldown expires, place() resumes overflowing to amp.
        import route
        with patch.object(route.time, "time", return_value=reset_at + 1):
            self.assertEqual(bridge.place(self.project, 4, 100.0), "amp")
        with patch.object(bridge.time, "time", return_value=reset_at + 1):
            self.assertEqual(bridge.place(self.project, 4, 100.0, settings={}), "amp")

    def test_quota_reset_parsing_partial_thread_guard_custom_provider_and_rollback(self):
        # 1. Reported reset timestamps (delay, UTC clock, ISO date/timestamp) are honored; past/bad -> None.
        now = 1796192280.0
        self.assertEqual(orb.parse_quota_reset("usage limit; requested 3600s retry delay", now), now + 3600)
        self.assertEqual(orb.parse_quota_reset("monthly limit; resets at 2027-01-01T00:00:00Z", now), 1798761600.0)
        self.assertEqual(orb.parse_quota_reset("monthly limit; resets on 2027-01-01", now), 1798761600.0)
        self.assertIsNone(orb.parse_quota_reset("monthly limit; resets at 2020-01-01T00:00:00Z", now))
        self.assertIsNone(orb.parse_quota_reset("monthly limit; resets on 2027-99-99", now))

        # 2. Reported reset propagates to provider_exhausted and custom placement.providers.amp name.
        self.tickets_path.write_text(json.dumps({
            "RUNNER_PORT": True,
            "placement": {"providers": {"amp": "amp-orb"}},
            "repos": {REPO: {"projectId": PROJECT_ID, "key": "AT"}},
        }), encoding="utf-8")
        amp_rst = _make_amp_stub(
            self.root,
            'echo "Error: monthly limit; requested 7200s retry delay" >&2\nexit 1',
            name="amp-rst",
        )
        t0 = bridge.time.time()
        with patch.dict(os.environ, {"AMP_BIN": amp_rst}, clear=False):
            res = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 rst", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'3' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsNone(res)
        ev = self._journal_rows("provider_exhausted")[-1]
        self.assertEqual(ev["data"]["provider"], "amp-orb")
        self.assertGreaterEqual(ev["data"]["reset_at"], t0 + 7190)
        self.assertLessEqual(ev["data"]["reset_at"], t0 + 7220)
        self.assertEqual(bridge.place(self.project, 4, 100.0), "local")

        # 3. Partial failure: if a thread URL was already printed before exit 1 with quota text, do NOT place locally.
        amp_partial = _make_amp_stub(
            self.root,
            'echo "https://ampcode.com/threads/T-already-started"\necho "Error: Your included Megawatt usage is at its monthly limit" >&2\nexit 1',
            name="amp-partial",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_partial}, clear=False), \
             patch.object(bridge, "eligible", return_value=True):
            res_p = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 partial", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'4' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(res_p, tuple)
        self.assertEqual(res_p[0], 1)

        # 4. Rollback flag (ORB_LAUNCH_RECOVERY=0) disables the quota circuit breaker.
        amp_mw = _make_amp_stub(
            self.root,
            'echo "Error: Your included Megawatt usage is at its monthly limit, and you need at least $2 in credits" >&2\nexit 1',
            name="amp-mw-off",
        )
        before_rows = len(self._journal_rows("provider_exhausted"))
        with patch.dict(os.environ, {"AMP_BIN": amp_mw, "ORB_LAUNCH_RECOVERY": "0"}, clear=False), \
             patch.object(bridge, "eligible", return_value=True):
            res_off = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 off-mw", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'5' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(res_off, (1, "amp --executor exited 1"))
        self.assertEqual(len(self._journal_rows("provider_exhausted")), before_rows)


    def test_self_review_regressions_transport_claim_classification_breaker_and_storage(self):
        # F2: Two callers seeing a reclaimable starting row with local_if_absent=True never reach orb.launch;
        #     QuotaRefused also persists state="local" under guard so a competing caller cannot launch on Amp.
        req_race = f"fix:{REPO}#763:{'6' * 40}"
        job_race = "runner:" + sha256(req_race.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_race: {"projectId": PROJECT_ID, "title": "AT#763 race", "state": "starting"},
        }), encoding="utf-8")
        race_args = {"projectId": PROJECT_ID, "title": "AT#763 race", "message": "real brief", "clientRequestId": req_race}
        with patch.object(orb, "_run", return_value=EMPTY_LIST), \
             patch.object(orb, "launch", side_effect=AssertionError("must never call orb.launch")):
            self.assertIsNone(bridge.start_runner_job(job_race, req_race, race_args, None, None, REPO, {}, reclaim_unregistered=True, local_if_absent=True))
            self.assertIsNone(bridge.start_runner_job(job_race, req_race, race_args, None, None, REPO, {}, reclaim_unregistered=True, local_if_absent=True))
            self.assertIsNone(bridge.call("t3_thread_launch", {**race_args, "taskType": "fix", "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"}}, self.project))
        self.assertEqual(bridge.registry()[1][job_race]["state"], "local")

        # F3: Echoed brief containing "monthly limit" after connection reset is OrbError (not QuotaRefused),
        #     while HTTP 429 + insufficient_quota IS QuotaRefused (takes precedence over RateLimited).
        amp_echo_q = _make_amp_stub(
            self.root,
            'echo "Error: connection reset" >&2\necho "Brief: investigate monthly limit" >&2\nexit 1',
            name="amp-echo-q",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_echo_q}, clear=False):
            with self.assertRaises(orb.OrbError) as cm_conn:
                orb._run(["--executor", "orb", "-x", "investigate monthly limit"])
        self.assertNotIsInstance(cm_conn.exception, orb.QuotaRefused)
        self.assertNotIsInstance(cm_conn.exception, orb.LaunchRefused)

        amp_429_q = _make_amp_stub(
            self.root,
            'echo "Error: HTTP 429: insufficient_quota" >&2\nexit 1',
            name="amp-429-q",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_429_q}, clear=False):
            with self.assertRaises(orb.QuotaRefused):
                orb._run(["--executor", "orb", "-x", "run check"])

        # F4: Cooled overflow transport is excluded even when both local and amp providers are cooled or share a name;
        #     ORB_LAUNCH_RECOVERY=0 ignores breaker-recorded rows while preserving unrelated route resets.
        import route
        self.tickets_path.write_text(json.dumps({
            "RUNNER_PORT": True,
            "placement": {"providers": {"local": "shared-prov", "amp": "shared-prov"}},
            "repos": {REPO: {"projectId": PROJECT_ID, "key": "AT"}},
        }), encoding="utf-8")
        amp_mw = _make_amp_stub(
            self.root,
            'echo "Error: Your included Megawatt usage is at its monthly limit" >&2\nexit 1',
            name="amp-f4",
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_mw}, clear=False), \
             patch.object(bridge, "eligible", return_value=True):
            self.assertIsNone(bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 f4", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'7' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project))
        self.assertEqual(bridge.place(self.project, 4, 100.0), "local")
        self.tickets_path.write_text(json.dumps({
            "RUNNER_PORT": True,
            "placement": {"providers": {"amp": "shared-prov"}},
            "repos": {REPO: {"projectId": PROJECT_ID, "key": "AT"}},
        }), encoding="utf-8")
        with patch.dict(os.environ, {"ORB_LAUNCH_RECOVERY": "0"}, clear=False):
            self.assertEqual(bridge.place(self.project, 4, 100.0), "amp")
            unrelated = {"kind": "reset", "at": bridge.time.time() + 3600, "provider": "shared-prov"}
            with patch.object(route, "signals", return_value=[unrelated]):
                self.assertEqual(bridge.place(self.project, 4, 100.0), "local")

        # F5 / single owner: Failed journal write still places current job local and logs, without a process-local cache;
        # unreadable/corrupt journal fails safe to local.
        bad_jdir = self.root / "ro-journal"
        bad_jdir.mkdir()
        import io
        stderr_buf = io.StringIO()
        req_f5 = f"fix:{REPO}#763:{'8' * 40}"
        job_f5 = "runner:" + sha256(req_f5.encode("utf-8")).hexdigest()
        with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(bad_jdir), "AMP_BIN": amp_mw}, clear=False), \
             patch("journal.emit", return_value=None), \
             patch.object(bridge.sys, "stderr", stderr_buf):
            self.assertIsNone(bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 f5", "message": "go",
                "clientRequestId": req_f5,
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project))
            self.assertEqual(bridge.registry()[1][job_f5]["state"], "local")
            self.assertIn("orb quota cooldown journal write failed", stderr_buf.getvalue())
            self.assertEqual(bridge.place(self.project, 4, 100.0), "amp")

        corrupt_jdir = self.root / "corrupt-journal"
        corrupt_jdir.mkdir()
        import journal
        Path(journal.journal_path(bridge.time.time())).parent.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(corrupt_jdir)}, clear=False):
            jfile = Path(journal.journal_path(bridge.time.time()))
            jfile.write_bytes(b"\xff\xfe\x00bad-utf8\n")
            self.assertEqual(bridge.place(self.project, 4, 100.0), "local")
            self.assertEqual(bridge.place(self.project, 4, 100.0, settings={}), "local")
            # Malformed UTF-8-valid JSON also fails safe to local, while ORB_LAUNCH_RECOVERY=0 still bypasses it.
            jfile.write_text('{"event":"provider_exhausted"\n', encoding="utf-8")
            self.assertEqual(bridge.place(self.project, 4, 100.0), "local")
            self.assertEqual(bridge.place(self.project, 4, 100.0, settings={}), "local")
            with patch.dict(os.environ, {"ORB_LAUNCH_RECOVERY": "0"}, clear=False):
                self.assertEqual(bridge.place(self.project, 4, 100.0), "amp")
            # Unreadable existing journal file also fails safe to local.
            jfile.write_text("", encoding="utf-8")
            jfile.chmod(0)
            try:
                self.assertEqual(bridge.place(self.project, 4, 100.0), "local")
                self.assertEqual(bridge.place(self.project, 4, 100.0, settings={}), "local")
            finally:
                jfile.chmod(0o644)

        # Minor #1: Fractional-second ISO timestamps and explicit reset precedence over retry delay.
        now = 1796192280.0
        self.assertEqual(orb.parse_quota_reset("monthly limit; resets at 2027-01-01T00:00:00.123Z", now), 1798761600.0)
        self.assertEqual(
            orb.parse_quota_reset("requested 60s retry delay; resets at 2027-01-01T00:00:00Z", now),
            1798761600.0,
        )


if __name__ == "__main__":
    unittest.main()
