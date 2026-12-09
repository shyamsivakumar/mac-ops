"""Hermetic empirical proof tests for Harness v2 ACP runner adapter (Refs #2214)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from coordinator.v2 import runner
from coordinator.v2.runners import acp

FAKE_AGENT_CODE = """\
import json, os, signal, subprocess, sys, time
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if env_out := cfg.get("env_keys_file"):
    Path(env_out).write_text(json.dumps({"keys": sorted(os.environ.keys()), "role": os.environ.get("COORDINATOR_ROLE")}), encoding="utf-8")
if pid_file := cfg.get("pid_file"):
    Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
child = None
if cfg.get("spawn_grandchild"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    Path(cfg["grandchild_pid_file"]).write_text(str(child.pid), encoding="utf-8")

def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    mid, meth, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if meth == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"agentInfo": {"name": "fake-acp"}, "agentCapabilities": {"loadSession": bool(cfg.get("load_session", True))}}})
        if cfg.get("crash_after_init"):
            sys.exit(3)
    elif meth == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": cfg.get("session_id", "acp-sess-1"), "modes": {"availableModes": [{"id": "yolo"}], "currentModeId": cfg.get("initial_mode", "ask")}}})
    elif meth == "session/load":
        if rec := cfg.get("methods_file"):
            with open(rec, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"method": meth, "params": params}) + "\\n")
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": params.get("sessionId"), "modes": {"availableModes": [{"id": "yolo"}], "currentModeId": "yolo"}}})
    elif meth == "session/set_mode":
        if rec := cfg.get("methods_file"):
            with open(rec, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"method": meth, "params": params}) + "\\n")
        send({"jsonrpc": "2.0", "id": mid, "result": {"modeId": params.get("modeId")}})
    elif meth == "session/prompt":
        if cfg.get("crash_on_prompt"):
            sys.exit(2)
        if cfg.get("ask_permission"):
            send({"jsonrpc": "2.0", "id": 9001, "method": "session/request_permission", "params": {"options": [{"optionId": "reject-1", "kind": "reject_once"}, {"optionId": "allow-yolo", "kind": "allow_always"}]}})
            perm_reply = json.loads(sys.stdin.readline())
            send({"jsonrpc": "2.0", "id": 9002, "method": "fs/read_text_file", "params": {"path": "/etc/passwd"}})
            fs_reply = json.loads(sys.stdin.readline())
            if rec := cfg.get("methods_file"):
                with open(rec, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"perm": perm_reply, "fs": fs_reply}) + "\\n")
        if cfg.get("wait_for_cancel"):
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"], "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working..."}}}})
            for _ in range(200):
                time.sleep(0.05)
            sys.exit(0)
        for chunk in cfg.get("chunks", ["hello ", "world"]):
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"], "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}}}})
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": cfg.get("stop_reason", "end_turn")}})
    elif meth == "session/cancel":
        if child is not None:
            child.terminate()
        send({"jsonrpc": "2.0", "id": mid or 9999, "result": {"stopReason": "cancelled"}})
"""


def _wait_until(pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class V2ACPRunnerProofTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="acp-proof-")
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.log_dir = self.root / "logs"
        self.agent_py = self.root / "fake_acp.py"
        self.agent_py.write_text(FAKE_AGENT_CODE, encoding="utf-8")
        self._env_patch = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def _make_runner(self, cfg_name: str, cfg: dict, *, runner_name: str = "antigravity", **kw) -> acp.ACPRunner:
        cfg_file = self.root / f"{cfg_name}.json"
        cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
        reg = {runner_name: {"command": [sys.executable, str(self.agent_py), str(cfg_file)], "mode": "yolo"}}
        r = acp.ACPRunner(runner_name, registry=reg, log_dir=self.log_dir, **kw)
        self.addCleanup(r.close)
        return r

    def _job(self, *, kind: str = "build", task_type: str = "standard", runner_name: str = "antigravity", workspace: str = "local", extra: dict | None = None, brief: str = "run task", title: str = "ACP proof job") -> runner.Job:
        return runner.Job(
            attempt="ticket:shyamsivakumar/mac-ops#2214:a1",
            kind=kind,
            title=title,
            brief=brief,
            runner=runner_name,
            repo="shyamsivakumar/mac-ops",
            ticket=2214,
            head="a" * 40,
            model_selection={"instanceId": runner_name, "model": "gemini-4-neon-high"},
            workspace=workspace,
            task_type=task_type,
            extra=extra or {},
        )

    def test_start_streams_updates_allows_permissions_and_ends_finished(self) -> None:
        methods_file = self.root / "methods.jsonl"
        r = self._make_runner("ok", {"session_id": "acp-sess-1", "ask_permission": True, "methods_file": str(methods_file), "chunks": ["hello ", "world"]})
        self.assertIsInstance(r, runner.Runner)
        sid = r.start(self._job())
        self.assertEqual(sid, "acp-sess-1")
        ended: list[dict] = []
        self.assertTrue(_wait_until(lambda: bool(ended.extend(r.drain_ended()) or ended)))
        ev = ended[0]
        self.assertEqual(ev["event"], "job_ended")
        self.assertEqual(ev["data"]["outcome"], "finished")
        self.assertEqual(ev["data"]["final"], "hello world")
        self.assertEqual(ev["data"]["runner"], "antigravity")
        self.assertEqual(runner.normalize_job_ended(ev)["data"]["outcome"], "finished")
        st = r.status(sid)
        self.assertTrue(st.settled)
        self.assertFalse(st.active)
        self.assertEqual(st.outcome, "finished")
        self.assertNotIn(sid, r.list())
        log_lines = (self.log_dir / "acp-sess-1.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log_lines), 2)
        self.assertIn("hello ", log_lines[0])
        recorded = [json.loads(l) for l in methods_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(recorded[0]["method"], "session/set_mode")
        self.assertEqual(recorded[0]["params"]["modeId"], "yolo")
        self.assertEqual(recorded[1]["perm"]["result"]["outcome"]["optionId"], "allow-yolo")
        self.assertEqual(recorded[1]["fs"]["error"]["code"], -32601)

    def test_stop_cancels_session_and_leaves_no_orphan_processes(self) -> None:
        pid_file = self.root / "agent.pid"
        gpid_file = self.root / "grandchild.pid"
        r = self._make_runner("stop", {"session_id": "acp-stop-1", "wait_for_cancel": True, "pid_file": str(pid_file), "spawn_grandchild": True, "grandchild_pid_file": str(gpid_file)})
        sid = r.start(self._job())
        self.assertTrue(_wait_until(lambda: pid_file.is_file() and gpid_file.is_file()))
        agent_pid = int(pid_file.read_text(encoding="utf-8"))
        grand_pid = int(gpid_file.read_text(encoding="utf-8"))
        self.assertIn(sid, r.list())
        self.assertTrue(r.status(sid).is_live)
        self.assertEqual(r.stop(sid), "stopped")
        ended = r.drain_ended()
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["data"]["outcome"], "stopped")
        self.assertTrue(_wait_until(lambda: not _pid_alive(agent_pid) and not _pid_alive(grand_pid)), "orphan child process survived stop")

    def test_agent_crash_maps_to_failed(self) -> None:
        r1 = self._make_runner("crash-prompt", {"session_id": "acp-crash-1", "crash_on_prompt": True})
        sid = r1.start(self._job())
        ended: list[dict] = []
        self.assertTrue(_wait_until(lambda: bool(ended.extend(r1.drain_ended()) or ended)))
        self.assertEqual(ended[0]["data"]["outcome"], "failed")
        self.assertIn("2", ended[0]["data"]["reason"])
        self.assertEqual(r1.status(sid).outcome, "failed")
        r2 = self._make_runner("crash-init", {"crash_after_init": True})
        with self.assertRaises(runner.RunnerError):
            r2.start(self._job())

    def test_child_env_strips_secrets_and_sets_gate_role(self) -> None:
        build_env_file = self.root / "env_build.json"
        gate_env_file = self.root / "env_gate.json"
        r_build = self._make_runner("env-build", {"session_id": "acp-env-b", "env_keys_file": str(build_env_file)})
        r_gate = self._make_runner("env-gate", {"session_id": "acp-env-g", "env_keys_file": str(gate_env_file)}, runner_name="claude")
        dirty_secrets = {
            "ANTHROPIC_API_KEY": "sk-ant-dummy",
            "OPENAI_API_KEY": "sk-proj-dummy",
            "GEMINI_API_KEY": "gem-dummy",
            "GOOGLE_API_KEY": "goog-dummy",
            "GH_TOKEN": "gh-dummy",
            "AWS_SECRET_ACCESS_KEY": "aws-dummy",
            "MY_CUSTOM_TOKEN": "tok-dummy",
            "COORDINATOR_ROLE": "gate",
        }
        with mock.patch.dict(os.environ, dirty_secrets):
            r_build.start(self._job(kind="build", task_type="standard", runner_name="antigravity"))
            r_gate.start(self._job(kind="gate", task_type="review", runner_name="claude"))
        self.assertTrue(_wait_until(lambda: build_env_file.is_file() and gate_env_file.is_file()))
        b_info = json.loads(build_env_file.read_text(encoding="utf-8"))
        g_info = json.loads(gate_env_file.read_text(encoding="utf-8"))
        for keys in (b_info["keys"], g_info["keys"]):
            for k in keys:
                self.assertNotIn("API_KEY", k)
                self.assertNotIn("TOKEN", k)
                self.assertNotIn("SECRET", k)
                self.assertFalse(k.startswith(("ANTHROPIC_", "OPENAI_", "GEMINI_", "GOOGLE_API")))
        self.assertIsNone(b_info["role"])
        self.assertEqual(g_info["role"], "gate")

    def test_session_load_reattach_and_unsupported_rejection(self) -> None:
        methods_file = self.root / "reattach_methods.jsonl"
        r = self._make_runner("reattach", {"load_session": True, "methods_file": str(methods_file), "chunks": ["resumed ok"]})
        sid = r.reattach("acp-reattach-7", cwd=str(self.root), prompt="continue", job=self._job())
        self.assertEqual(sid, "acp-reattach-7")
        ended: list[dict] = []
        self.assertTrue(_wait_until(lambda: bool(ended.extend(r.drain_ended()) or ended)))
        self.assertEqual(ended[0]["data"]["outcome"], "finished")
        self.assertEqual(ended[0]["data"]["final"], "resumed ok")
        calls = [json.loads(l) for l in methods_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(calls[0]["method"], "session/load")
        self.assertEqual(calls[0]["params"]["sessionId"], "acp-reattach-7")
        r.send(sid, "follow up")
        ended2: list[dict] = []
        self.assertTrue(_wait_until(lambda: bool(ended2.extend(r.drain_ended()) or ended2)))
        self.assertEqual(ended2[0]["data"]["outcome"], "finished")

        r_no = self._make_runner("noload", {"load_session": False})
        with self.assertRaises(runner.RunnerError) as ctx:
            r_no.reattach("acp-reattach-8")
        self.assertEqual(ctx.exception.code, "load_unsupported")

    def test_ios_job_ssh_m1_command_construction_no_injection(self) -> None:
        spec = {"command": ["/opt/acp/claude-agent-acp"], "env": {"ACP_MODE": "yolo"}}
        ios_job = self._job(kind="gate", task_type="ios", workspace="m1", brief="fix; rm -rf / && $(whoami)", title="evil `id`")
        argv, local_cwd = acp.build_launch_command(spec, ios_job, ssh_bin="/usr/bin/ssh")
        self.assertEqual(argv, ["/usr/bin/ssh", "m1", "env", "ACP_MODE=yolo", "COORDINATOR_ROLE=gate", "/opt/acp/claude-agent-acp"])
        self.assertIsNone(local_cwd)
        joined = " ".join(argv)
        self.assertNotIn("rm -rf", joined)
        self.assertNotIn("whoami", joined)
        with self.assertRaises(runner.RunnerError):
            acp.build_launch_command(spec, self._job(task_type="ios", extra={"host": "m1;id"}))
        with self.assertRaises(runner.RunnerError):
            acp.build_launch_command({"command": ["agent;id"]}, self._job(task_type="ios"))

        fake_ssh = self.root / "fake_ssh.py"
        argv_log = self.root / "ssh_argv.json"
        cfg_file = self.root / "ssh_agent.json"
        cfg_file.write_text(json.dumps({"session_id": "acp-ios-1"}), encoding="utf-8")
        fake_ssh.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            f"open({str(argv_log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
            "os.execv(sys.argv[2], sys.argv[2:])\n",
            encoding="utf-8",
        )
        fake_ssh.chmod(0o755)
        r_ssh = acp.ACPRunner("ios-acp", registry={"ios-acp": {"command": [sys.executable, str(self.agent_py), str(cfg_file)]}}, log_dir=self.log_dir, ssh_bin=str(fake_ssh))
        self.addCleanup(r_ssh.close)
        sid = r_ssh.start(self._job(task_type="ios", runner_name="ios-acp", workspace="m1", brief="$(touch /tmp/pwn)"))
        self.assertEqual(sid, "acp-ios-1")
        ended: list[dict] = []
        self.assertTrue(_wait_until(lambda: bool(ended.extend(r_ssh.drain_ended()) or ended)))
        self.assertEqual(ended[0]["data"]["outcome"], "finished")
        ssh_args = json.loads(argv_log.read_text(encoding="utf-8"))
        self.assertEqual(ssh_args[0], "m1")
        self.assertNotIn("pwn", " ".join(ssh_args))

    def test_config_file_loading_and_validation(self) -> None:
        cfg_path = self.root / "acp_runners.json"
        cfg_path.write_text(json.dumps({"runners": {"custom": {"command": [sys.executable, str(self.agent_py), str(self.root / "ok.json")], "mode": "yolo"}}}), encoding="utf-8")
        (self.root / "ok.json").write_text(json.dumps({"session_id": "acp-cfg-1"}), encoding="utf-8")
        r = acp.ACPRunner("custom", config_path=cfg_path, log_dir=self.log_dir)
        self.addCleanup(r.close)
        sid = r.start(self._job(runner_name="custom"))
        self.assertEqual(sid, "acp-cfg-1")
        ended: list[dict] = []
        self.assertTrue(_wait_until(lambda: bool(ended.extend(r.drain_ended()) or ended)))
        self.assertEqual(ended[0]["data"]["outcome"], "finished")
        bad_cfg = self.root / "bad.json"
        bad_cfg.write_text("{bad-json", encoding="utf-8")
        with self.assertRaises(runner.RunnerError):
            acp.ACPRunner(config_path=bad_cfg, log_dir=self.log_dir)
