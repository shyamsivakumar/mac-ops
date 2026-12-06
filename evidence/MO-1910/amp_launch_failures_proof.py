"""Proof tests for Amp launch stderr capture, unregistered-thread retry, and model fallback (Refs #1910)."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "coordinator" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import orb_bridge as bridge  # noqa: E402
import orb_dispatch as orb  # noqa: E402

SEED_MODELS = ROOT / "coordinator" / "models.json"
REPO = "shyamsivakumar/alpha-agent"
PROJECT_ID = "mcp:92fa409f-f141-45d3-8306-1c79355025c8"


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_amp_launch_test", str(BIN / "coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _make_amp_stub(directory, body):
    path = Path(directory) / "fake-amp"
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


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

    def _drain_item(self, item, amp_bin):
        q = _load_coordq()
        q.DIR = str(self.queue_dir)
        q.TICKETS_CONFIG = str(self.tickets_path)
        q.RULES_PATH = str(self.rules_path)
        q.save({"next": item["id"] + 1, "items": [item]})
        with patch.dict(os.environ, {"AMP_BIN": amp_bin}, clear=False), \
             patch.object(q, "live", return_value=0), \
             patch.object(q, "active_thread_ids", return_value=set()), \
             patch.object(q, "orb_project", return_value=self.project), \
             patch.object(q.orb_bridge, "eligible", return_value=True), \
             patch.object(q, "T3MCP", str(self.root / "no-t3mcp")):
            for _ in range(4):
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
  *gpt-6.2-sol*) echo "Error: sol-boom model down" >&2 ;;
  *gemini-4-neon*) echo "Error: neon-boom vertex 503" >&2 ;;
  *claude-sonnet-5-5*) echo "Error: sonnet-boom backend 503" >&2 ;;
  *) echo "Error: other-boom" >&2 ;;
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
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            },
        }
        state = self._drain_item(item, amp)
        self.assertEqual(state["items"], [])
        self.assertEqual(len(state["failed"]), 1)
        last_error = state["failed"][0]["last_error"]
        for needle in ("sol-boom", "neon-boom", "sonnet-boom"):
            self.assertIn(needle, last_error)
        dispatch_log = (self.queue_dir / "dispatch.log").read_text(encoding="utf-8")
        self.assertIn("DROPPED #21241 after 3 attempts:", dispatch_log)
        for needle in ("sol-boom", "neon-boom", "sonnet-boom"):
            self.assertIn(needle, dispatch_log)
        dropped = self._journal_rows("dropped")
        self.assertEqual(len(dropped), 1)
        for needle in ("sol-boom", "neon-boom", "sonnet-boom"):
            self.assertIn(needle, dropped[0]["data"]["error"])

    def test_real_megawatt_warning_and_error_stderr_fits_in_drop_row(self):
        amp = _make_amp_stub(
            self.root,
            '''echo "Warning: No Amp project matches the Git remotes in the current directory; running the orb without a repository" >&2
echo "Error: Your included Megawatt usage is at its monthly limit, and you need at least \\$2 in credits to start or resume an orb." >&2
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
                "modelSelection": {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
            },
        }
        state = self._drain_item(item, amp)
        self.assertEqual(len(state["failed"]), 1)
        err = state["failed"][0]["last_error"]
        self.assertIn("monthly limit", err)
        self.assertIn("at least $2 in credits", err)
        self.assertNotIn("Warning:", err)

    def test_executor_failure_falls_back_to_next_model_for_fix_and_review(self):
        calls_log = self.root / "fb-calls.log"
        amp = _make_amp_stub(
            self.root,
            f'''model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
if [ -n "$model" ]; then echo "$model" >> "{calls_log}"; fi
if [ "$model" = "openai/gpt-6.2-sol" ] || [ "$model" = "openai/gpt-6.2-astra" ]; then
  echo "Error: unknown model $model" >&2
  exit 1
fi
echo "https://ampcode.com/threads/T-fallback-ok"
exit 0''',
        )
        req_fix = f"check:{REPO}#763:{'c' * 40}"
        item_fix = {
            "id": 21243,
            "priority": 1,
            "tool": "t3_thread_launch",
            "title": "AT#763 check",
            "args": {
                "projectId": PROJECT_ID,
                "taskType": "fix",
                "title": "AT#763 check",
                "message": "fix build",
                "clientRequestId": req_fix,
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            },
        }
        state = self._drain_item(item_fix, amp)
        self.assertEqual(state["items"], [])
        self.assertEqual(state.get("failed", []), [])
        called = calls_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(called, ["openai/gpt-6.2-sol", "google-vertex/gemini-4-neon"])
        job_fix = "runner:" + sha256(req_fix.encode("utf-8")).hexdigest()
        row = bridge.registry()[1][job_fix]
        self.assertEqual(row["nativeThread"], "T-fallback-ok")
        self.assertEqual(row["model"], "google-vertex/gemini-4-neon")

        # Review / gate launch falls back along the review list.
        calls_log.unlink()
        req_gate = f"gate:{REPO}#761:{'d' * 40}"
        with patch.dict(os.environ, {"AMP_BIN": amp}, clear=False):
            reply = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID,
                "taskType": "review",
                "title": "AT-PR review #761",
                "message": "review PR",
                "clientRequestId": req_gate,
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-astra"},
            }, self.project)
        self.assertIsInstance(reply, dict)
        self.assertEqual(calls_log.read_text(encoding="utf-8").splitlines(),
                         ["openai/gpt-6.2-astra", "anthropic/claude-opus-5-5"])

    def test_missing_thread_registration_retries_once_then_falls_back(self):
        # 1. Pre-existing wedged "starting" row (no nativeThread): retries once and succeeds.
        req1 = f"gate:{REPO}#761:{'1' * 40}"
        job1 = "runner:" + sha256(req1.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job1: {"projectId": PROJECT_ID, "title": "AT-PR review #761", "state": "starting",
                   "model": "openai/gpt-6.2-sol", "clientRequestId": req1},
        }), encoding="utf-8")
        amp_ok = _make_amp_stub(self.root, 'echo "https://ampcode.com/threads/T-retried-1"\nexit 0')
        with patch.dict(os.environ, {"AMP_BIN": amp_ok}, clear=False):
            res1 = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761", "message": "fix",
                "clientRequestId": req1, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(res1, dict)
        self.assertEqual(bridge.provider_thread(job1), "T-retried-1")
        self.assertEqual(bridge.registry()[1][job1].get("unregisteredRetries"), 1)

        # 2. Pre-existing wedged "starting" row whose retry fails: retried once, then falls back to next model.
        req2 = f"fix:{REPO}#761:{'2' * 40}"
        job2 = "runner:" + sha256(req2.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job2: {"projectId": PROJECT_ID, "title": "AT#761 fix", "state": "starting",
                   "model": "openai/gpt-6.2-sol", "clientRequestId": req2},
        }), encoding="utf-8")
        calls_log = self.root / "unreg-calls.log"
        amp_fb = _make_amp_stub(
            self.root,
            f'''model=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--model" ]; then shift; model="$1"; fi
  shift
done
if [ -n "$model" ]; then echo "$model" >> "{calls_log}"; fi
if [ "$model" = "openai/gpt-6.2-sol" ]; then
  echo "Error: sol dead" >&2
  exit 1
fi
echo "https://ampcode.com/threads/T-retried-fb"
exit 0''',
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_fb}, clear=False):
            res2 = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761 fix", "message": "fix",
                "clientRequestId": req2, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(res2, dict)
        self.assertEqual(bridge.provider_thread(job2), "T-retried-fb")
        self.assertEqual(calls_log.read_text(encoding="utf-8").splitlines(),
                         ["openai/gpt-6.2-sol", "google-vertex/gemini-4-neon"])

        # 3. Fresh launch returning missing/invalid thread registration: retries once on first model, then falls back.
        req3 = f"fix:{REPO}#761:{'3' * 40}"
        seen_models = []

        def fake_launch(brief, model, root, **kw):
            seen_models.append(model)
            if model == "openai/gpt-6.2-sol":
                return {"threadId": "invalid-no-prefix", "model": model}
            return {"threadId": "T-after-retry", "model": model}

        with patch.object(orb, "launch", side_effect=fake_launch):
            res3 = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#761 fresh", "message": "fix",
                "clientRequestId": req3, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertIsInstance(res3, dict)
        self.assertEqual(seen_models, ["openai/gpt-6.2-sol", "openai/gpt-6.2-sol", "google-vertex/gemini-4-neon"])

    def test_good_launch_is_unchanged_and_idempotent(self):
        calls_log = self.root / "good-calls.log"
        amp = _make_amp_stub(
            self.root,
            f'echo "$*" >> "{calls_log}"\necho "https://ampcode.com/threads/T-good-launch"\nexit 0',
        )
        req = f"check:{REPO}#763:{'e' * 40}"
        args = {
            "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 good", "message": "ok",
            "clientRequestId": req, "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
        }
        with patch.dict(os.environ, {"AMP_BIN": amp}, clear=False):
            first = bridge.call("t3_thread_launch", args, self.project)
            second = bridge.call("t3_thread_launch", args, self.project)
        self.assertEqual(first, second)
        self.assertEqual(first["thread"]["status"], "running")
        self.assertEqual(len(calls_log.read_text(encoding="utf-8").splitlines()), 1)

    def test_no_duplicate_launch_on_inflight_receipt_or_ambiguous_failure(self):
        # 1. Mid-wait concurrent start in-flight must never duplicate.
        req_live = f"fix:{REPO}#763:{'4' * 40}"
        args_live = {
            "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 live", "message": "go",
            "clientRequestId": req_live, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
        }
        entered, release = Event(), Event()
        launch_calls = []

        def slow_launch(brief, model, root, **kw):
            launch_calls.append(model)
            entered.set()
            self.assertTrue(release.wait(3))
            return {"threadId": "T-single-live", "model": model}

        with patch.object(orb, "launch", side_effect=slow_launch), ThreadPoolExecutor(1) as pool:
            fut = pool.submit(bridge.call, "t3_thread_launch", args_live, self.project)
            try:
                self.assertTrue(entered.wait(3))
                second = bridge.call("t3_thread_launch", args_live, self.project)
                self.assertEqual(second, (1, "runner job has no registered thread"))
            finally:
                release.set()
            first = fut.result(timeout=3)
        self.assertIsInstance(first, dict)
        self.assertEqual(launch_calls, ["openai/gpt-6.2-sol"])

        # 2. Mid-wait receipt written separately prevents duplicate launch even if orb-projects.json lacks nativeThread.
        req_rcpt = f"fix:{REPO}#763:{'5' * 40}"
        job_rcpt = "runner:" + sha256(req_rcpt.encode("utf-8")).hexdigest()
        (self.queue_dir / "orb-projects.json").write_text(json.dumps({
            job_rcpt: {"projectId": PROJECT_ID, "title": "AT#763 rcpt", "state": "starting"},
        }), encoding="utf-8")
        (self.queue_dir / job_rcpt).write_text(json.dumps({
            job_rcpt: {"projectId": PROJECT_ID, "nativeThread": "T-from-receipt"},
        }), encoding="utf-8")
        with patch.object(orb, "launch", side_effect=AssertionError("must not launch")):
            res_rcpt = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 rcpt", "message": "go",
                "clientRequestId": req_rcpt, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(res_rcpt["thread"]["threadId"], job_rcpt)

        # 3. Network-ambiguous failure (connection reset) and exit-0 missing URL never retry or fall back.
        for suffix, stub_body in (("6", "echo 'connection reset' >&2\nexit 1"), ("7", "echo 'no url here'\nexit 0")):
            calls_log = self.root / f"ambig-{suffix}.log"
            amp_ambig = _make_amp_stub(self.root, f'echo x >> "{calls_log}"\n{stub_body}')
            req_a = f"fix:{REPO}#763:{suffix * 40}"
            args_a = {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 ambig", "message": "go",
                "clientRequestId": req_a, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }
            with patch.dict(os.environ, {"AMP_BIN": amp_ambig}, clear=False):
                r1 = bridge.call("t3_thread_launch", args_a, self.project)
                r2 = bridge.call("t3_thread_launch", args_a, self.project)
            self.assertEqual(r1[0], 1)
            self.assertEqual(r2, (1, "runner job has no registered thread"))
            self.assertEqual(len(calls_log.read_text(encoding="utf-8").splitlines()), 1)

    def test_bad_inputs_redaction_brief_scrubbing_and_flag_rollback(self):
        # 1. Brief and secrets are scrubbed from executor stderr.
        secret = "ghp_1234567890abcdefghij1234567890"
        brief = "SENSITIVE-BRIEF-MARKER-99"
        amp_sec = _make_amp_stub(
            self.root,
            f'echo "Error: failed on {brief} with token={secret} boom-reason" >&2\nexit 1',
        )
        with patch.dict(os.environ, {"AMP_BIN": amp_sec}, clear=False):
            with self.assertRaises(orb.OrbError) as exc:
                orb.launch(brief, "openai/gpt-6.2-sol", str(self.root))
        msg = str(exc.exception)
        self.assertIn("boom-reason", msg)
        self.assertIn("[redacted]", msg)
        self.assertNotIn(secret, msg)
        self.assertNotIn(brief, msg)

        # 2. Bad input: malformed unregisteredRetries stays fail-safe (not reclaimed).
        for bad_retries in ("bad", True, 1):
            req_bad = f"fix:{REPO}#763:{str(bad_retries)[0] * 40}"
            job_bad = "runner:" + sha256(req_bad.encode("utf-8")).hexdigest()
            (self.queue_dir / "orb-projects.json").write_text(json.dumps({
                job_bad: {"projectId": PROJECT_ID, "title": "AT#763 bad", "state": "starting",
                          "unregisteredRetries": bad_retries},
            }), encoding="utf-8")
            with patch.object(orb, "launch", side_effect=AssertionError("must not launch")):
                res = bridge.call("t3_thread_launch", {
                    "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 bad", "message": "go",
                    "clientRequestId": req_bad, "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
                }, self.project)
            self.assertEqual(res, (1, "runner job has no registered thread"))

        # 3. Bad input: corrupt models.json degrades safely to trying only the requested model.
        self.models_path.write_text("{corrupt", encoding="utf-8")
        amp_fail = _make_amp_stub(self.root, 'echo "Error: single-model-err" >&2\nexit 1')
        with patch.dict(os.environ, {"AMP_BIN": amp_fail}, clear=False):
            code, err = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 corrupt", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'8' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual(code, 1)
        self.assertIn("single-model-err", err)
        self.models_path.write_text(SEED_MODELS.read_text(encoding="utf-8"), encoding="utf-8")

        # 4. Rollback flag ORB_LAUNCH_RECOVERY=0 restores bare exit error and disables fallback/reclaim.
        calls_log = self.root / "off-calls.log"
        amp_off = _make_amp_stub(self.root, f'echo x >> "{calls_log}"\necho "Error: hidden-when-off" >&2\nexit 1')
        with patch.dict(os.environ, {"AMP_BIN": amp_off, "ORB_LAUNCH_RECOVERY": "0"}, clear=False):
            code, err = bridge.call("t3_thread_launch", {
                "projectId": PROJECT_ID, "taskType": "fix", "title": "AT#763 off", "message": "go",
                "clientRequestId": f"fix:{REPO}#763:{'9' * 40}",
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }, self.project)
        self.assertEqual((code, err), (1, "amp --executor exited 1"))
        self.assertEqual(len(calls_log.read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
