"""Proof tests for multi-model fallback and shared cooldown breaker in coord-tick (Refs #1369)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "coordinator/bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "coordinator/bin"))

import models  # noqa: E402


def _load_tick():
    path = ROOT / "coordinator/pi/bin/coord-tick"
    loader = importlib.machinery.SourceFileLoader("coord_tick_fallback_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeProcess:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.pid = 99999

    def communicate(self, timeout=None):
        return self._stdout, self._stderr

    def poll(self):
        return self.returncode


class CoordTickFallbackProofTests(unittest.TestCase):
    def test_plist_preserves_primary_model_and_adds_verified_fallback_list(self):
        plist = ROOT / "coordinator/launchd/dev.coordinator.tick.plist"
        env = plistlib.loads(plist.read_bytes())["EnvironmentVariables"]
        self.assertEqual(env["COORD_TICK_MODEL"], "morph/morph-dsv41flash")
        self.assertEqual(
            env["COORD_TICK_MODELS"].split(","),
            [
                "morph/morph-dsv41flash",
                "morph/morph-dsv41flash-1017",
                "morph/morph-kimik31",
                "claude-team/claude-sonnet-5-5",
                "cursor-acp/default",
            ],
        )

    def test_tick_models_resolution_and_skipping_cooled_models(self):
        tick = _load_tick()
        with tempfile.TemporaryDirectory() as td:
            env = {
                "COORDQ_DIR": td,
                "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
                "COORD_TICK_MODELS": "morph/morph-dsv41flash,morph/morph-dsv41flash-1017,morph/morph-kimik31,claude-team/claude-sonnet-5-5",
            }
            with patch.dict(os.environ, env):
                models.cool_provider({"instanceId": "pi", "model": "morph/morph-dsv41flash"}, reason="service_overloaded")
                models.cool_provider({"instanceId": "pi", "model": "morph/morph-dsv41flash-1017"}, reason="service_overloaded")
                self.assertEqual(
                    tick.candidate_models(),
                    ["morph/morph-kimik31", "claude-team/claude-sonnet-5-5"],
                )
                # When every candidate is cooled, fall back to the full list rather than returning empty.
                models.cool_provider({"instanceId": "pi", "model": "morph/morph-kimik31"}, reason="service_overloaded")
                models.cool_provider({"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"}, reason="rate_limit")
                self.assertEqual(
                    tick.candidate_models(),
                    [
                        "morph/morph-dsv41flash",
                        "morph/morph-dsv41flash-1017",
                        "morph/morph-kimik31",
                        "claude-team/claude-sonnet-5-5",
                    ],
                )

    def test_service_overloaded_cools_shared_store_and_falls_through_in_same_tick(self):
        tick = _load_tick()
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "tick.log"
            env = {
                "COORDQ_DIR": td,
                "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
                "COORD_TICK_MODELS": "morph/morph-dsv41flash,morph/morph-kimik31,claude-team/claude-sonnet-5-5",
            }
            called_models = []

            def fake_popen(cmd, **_kwargs):
                model = cmd[cmd.index("--model") + 1]
                called_models.append(model)
                if model == "morph/morph-dsv41flash":
                    return FakeProcess(
                        1,
                        stderr='429: {"message":"Service overloaded","type":"rate_limit_error","code":"service_overloaded"}',
                    )
                return FakeProcess(0, stdout="NOOP\n")

            with patch.dict(os.environ, env), \
                 patch.object(tick, "LOG_PATH", log_path), \
                 patch.object(tick, "RUNNING", []), \
                 patch.object(tick, "deliver"), \
                 patch.object(tick.subprocess, "Popen", side_effect=fake_popen):
                tick._LAST_MODEL_LIST[0] = None
                code = tick.run_tick({}, os.open(os.devnull, 0))
                self.assertEqual(code, 0)
                self.assertEqual(called_models, ["morph/morph-dsv41flash", "morph/morph-kimik31"])
                self.assertIn("pi:morph-dsv41flash", models.blocked_identities())
                self.assertNotIn("pi:morph-kimik31", models.blocked_identities())
            log_text = log_path.read_text()
            self.assertIn("cooled shared provider pi:morph-dsv41flash", log_text)
            self.assertIn("fallback: morph/morph-dsv41flash -> morph/morph-kimik31", log_text)

    def test_non_limit_failure_does_not_cool_provider_or_fall_back(self):
        tick = _load_tick()
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "tick.log"
            env = {
                "COORDQ_DIR": td,
                "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
                "COORD_TICK_MODELS": "morph/morph-dsv41flash,morph/morph-kimik31",
            }
            called_models = []

            def fake_popen(cmd, **_kwargs):
                called_models.append(cmd[cmd.index("--model") + 1])
                return FakeProcess(2, stderr="syntax error in tool output")

            with patch.dict(os.environ, env), \
                 patch.object(tick, "LOG_PATH", log_path), \
                 patch.object(tick, "RUNNING", []), \
                 patch.object(tick, "deliver"), \
                 patch.object(tick.subprocess, "Popen", side_effect=fake_popen):
                tick._LAST_MODEL_LIST[0] = None
                code = tick.run_tick({}, os.open(os.devnull, 0))
                self.assertEqual(code, 2)
                self.assertEqual(called_models, ["morph/morph-dsv41flash"])
                self.assertEqual(models.blocked_identities(), set())

    def test_corrupt_blocked_store_is_never_clobbered_and_all_failures_return_nonzero(self):
        tick = _load_tick()
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "tick.log"
            blocked_file = Path(td) / "providers-blocked.json"
            blocked_file.write_text("{corrupt")
            env = {
                "COORDQ_DIR": td,
                "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
                "COORD_TICK_MODELS": "morph/morph-dsv41flash,morph/morph-kimik31",
            }
            called_models = []

            def fake_popen(cmd, **_kwargs):
                called_models.append(cmd[cmd.index("--model") + 1])
                return FakeProcess(1, stderr='429: {"code":"service_overloaded"}')

            with patch.dict(os.environ, env), \
                 patch.object(tick, "LOG_PATH", log_path), \
                 patch.object(tick, "RUNNING", []), \
                 patch.object(tick, "deliver"), \
                 patch.object(tick.subprocess, "Popen", side_effect=fake_popen):
                tick._LAST_MODEL_LIST[0] = None
                code = tick.run_tick({}, os.open(os.devnull, 0))
            self.assertEqual(code, 1)
            self.assertEqual(called_models, ["morph/morph-dsv41flash", "morph/morph-kimik31"])
            self.assertEqual(blocked_file.read_text(), "{corrupt")
            # Confirm valid JSON was not corrupted by a missing file case too.
            self.assertIn("all tick models failed on provider limits", log_path.read_text())

    def test_model_available_checks_any_candidate_and_filters_unavailable_models(self):
        tick = _load_tick()
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "tick.log"
            env = {
                "COORDQ_DIR": td,
                "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
                "COORD_TICK_MODELS": "morph/morph-dsv41flash,morph/morph-dsv41flash-1017,claude-team/claude-sonnet-5-5",
            }
            with patch.dict(os.environ, env), \
                 patch.object(tick, "LOG_PATH", log_path):
                # When morph-dsv41flash-1017 is listed but morph-dsv41flash is dropped, substring matching must NOT falsely match morph-dsv41flash.
                overlap = "morph            morph-dsv41flash-1017      1M       32K      yes       yes\n"
                with patch.object(tick.subprocess, "Popen", return_value=FakeProcess(0, stdout=overlap)):
                    self.assertTrue(tick.model_available({}))
                    self.assertFalse(tick.model_listed(overlap, "morph/morph-dsv41flash"))
                    self.assertTrue(tick.model_listed(overlap, "morph/morph-dsv41flash-1017"))
                    self.assertEqual(tick.candidate_models(tick._LAST_MODEL_LIST[0]), ["morph/morph-dsv41flash-1017"])
                # Provider mismatch must not match either (cursor-acp sonnet != claude-team sonnet).
                wrong_provider = "cursor-acp       claude-sonnet-5-5          1M       65.5K    yes       yes\n"
                self.assertFalse(tick.model_listed(wrong_provider, "claude-team/claude-sonnet-5-5"))
                with patch.object(tick.subprocess, "Popen", return_value=FakeProcess(0, stdout="claude-team  claude-sonnet-5-5\n")):
                    self.assertTrue(tick.model_available({}))
                    self.assertEqual(tick.candidate_models(tick._LAST_MODEL_LIST[0]), ["claude-team/claude-sonnet-5-5"])
                with patch.object(tick.subprocess, "Popen", return_value=FakeProcess(0, stdout="other  unrelated-model\n")):
                    self.assertFalse(tick.model_available({}))


if __name__ == "__main__":
    unittest.main()
