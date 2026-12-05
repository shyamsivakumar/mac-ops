import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator/bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import orb_bridge as bridge  # noqa: E402
import orb_dispatch as od  # noqa: E402


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_stale_claim_proof", str(BIN / "coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class OrbRetryAndStaleClaimProof(unittest.TestCase):
    def _fake_amp(self, directory, body):
        script = Path(directory) / "amp"
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)
        return str(script)

    def test_executor_nonzero_without_thread_url_marks_runner_job_retryable(self):
        with tempfile.TemporaryDirectory() as tmp:
            amp_fail = self._fake_amp(tmp, "echo 'unknown model' >&2\nexit 1")
            reg_path = Path(tmp) / "orb-projects.json"
            args = {
                "projectId": "mcp:at",
                "title": "AT-PR review #761",
                "message": "review PR",
                "clientRequestId": "gate:shyamsivakumar/alpha-agent#761:" + "1" * 40,
                "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"},
            }
            job = "runner:" + "a" * 64
            with patch.dict(os.environ, {"AMP_BIN": amp_fail, "COORDQ_DIR": tmp}, clear=False):
                with self.assertRaises(od.LaunchRefused):
                    bridge.start_runner_job(
                        job, args["clientRequestId"], args, "openai/gpt-6.2-sol", tmp, None,
                        args["modelSelection"],
                    )
                rows = bridge.read_rows(reg_path.name, strict=True)[1] if reg_path.exists() else {}
                self.assertEqual(rows[job]["state"], "retryable")

            amp_ok = self._fake_amp(tmp, "echo 'https://ampcode.com/threads/T-recovered-761'\nexit 0")
            with patch.dict(os.environ, {"AMP_BIN": amp_ok, "COORDQ_DIR": tmp}, clear=False):
                reply = bridge.start_runner_job(
                    job, args["clientRequestId"], args, "openai/gpt-6.2-astra", tmp, None,
                    {"instanceId": "codex", "model": "gpt-6.2-astra"},
                )
                self.assertEqual(reply["thread"]["threadId"], job)
                self.assertEqual(bridge.provider_thread(job), "T-recovered-761")

    def test_executor_nonzero_with_thread_url_stays_non_retryable_orb_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            amp_partial = self._fake_amp(tmp, "echo 'https://ampcode.com/threads/T-partial-1'\nexit 1")
            with patch.dict(os.environ, {"AMP_BIN": amp_partial}, clear=False):
                with self.assertRaises(od.OrbError) as ctx:
                    od.launch("review PR", model="openai/gpt-6.2-astra", cwd=tmp)
            self.assertNotIsInstance(ctx.exception, od.LaunchRefused)

    def test_executor_rate_limit_without_thread_url_stays_rate_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            amp_429 = self._fake_amp(tmp, "echo 'HTTP 429 rate limit exceeded' >&2\nexit 1")
            with patch.dict(os.environ, {"AMP_BIN": amp_429}, clear=False):
                with self.assertRaises(od.RateLimited):
                    od.launch("review PR", model="openai/gpt-6.2-astra", cwd=tmp)

    def test_reconcile_launch_attempts_clears_dead_claim_on_handover(self):
        q = _load_coordq()
        logs = []
        record = {
            "fields": {"item": 20771, "started": time.time() - 60},
            "thread": "T-live",
            "claim": "76079b6d636f4fdb84e301db53926335",
            "claimExpiry": time.time() - 10,
        }
        queue = {"items": [], q.LAUNCH_ATTEMPTS: {"ticket:org/repo#714:a1": record}}
        with patch.object(q.claims, "_change", side_effect=q.claims.Refused("no live claim with ID 76079b6d636f4fdb84e301db53926335")) as chg, \
             patch.object(q, "log", side_effect=logs.append), \
             patch.object(q, "live_runner", return_value=None):
            changed = q.reconcile_launch_attempts(queue, {"T-live"}, {}, None)
        self.assertTrue(changed)
        self.assertNotIn("claim", record)
        self.assertNotIn("claimExpiry", record)
        self.assertEqual(logs, [])
        chg.assert_called_once()

    def test_reconcile_launch_attempts_still_logs_other_claim_errors(self):
        q = _load_coordq()
        logs = []
        record = {
            "fields": {"item": 20771, "started": time.time() - 60},
            "thread": "T-live",
            "claim": "deadbeef",
            "claimExpiry": time.time() - 10,
        }
        queue = {"items": [], q.LAUNCH_ATTEMPTS: {"ticket:org/repo#714:a1": record}}
        with patch.object(q.claims, "_change", side_effect=q.claims.Refused("claims store busy")), \
             patch.object(q, "log", side_effect=logs.append), \
             patch.object(q, "live_runner", return_value=None):
            q.reconcile_launch_attempts(queue, {"T-live"}, {}, None)
        self.assertEqual(record.get("claim"), "deadbeef")
        self.assertEqual(logs, ["claims: claims store busy"])


if __name__ == "__main__":
    unittest.main()
