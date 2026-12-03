import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/mac-ops"
SETTINGS = {"key": "MO", "projectId": "fixture"}
NUMBER = 91
MODEL = {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}


class GateTrustTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.q = load_coordq()
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(self.q, "DIR", str(self.root)))
        stack.enter_context(patch.object(self.q, "LANE_LEDGER", str(self.root / "lanes.json")))
        stack.enter_context(patch.dict(os.environ, {"COORDQ_DIR": str(self.root), "COORD_JOURNAL_DIR": str(self.root)}))
        self.emit = stack.enter_context(patch.object(self.q.journal, "emit"))
        self.native = self.q.t3_call
        self.launch = stack.enter_context(patch.object(self.q, "t3_call", return_value=(0, "fixture launch")))
        self.fresh = stack.enter_context(patch.object(self.q, "gh_json"))
        stack.enter_context(patch.object(self.q, "read_live_login", return_value="reviewer"))
        stack.enter_context(patch.object(self.q, "with_model", side_effect=lambda args, **kw: (args, None)))
        self.head, self.base = "a" * 40, "b" * 40
        self.key = f"gate:{REPO}#{NUMBER}:{self.head}"

    def pr(self):
        return {"state": "open", "head": {"sha": self.head}, "base": {"sha": self.base, "ref": "main"},
                "user": {"login": "contributor"}, "reviewerLogin": "reviewer", "builderThreadId": "builder"}

    def workspace(self, ref):
        return {"type": "worktree", "baseRef": ref, "startFromOrigin": True}

    def queued(self):
        args = self.q.gate_args(SETTINGS, REPO, 7, NUMBER, self.head, False, MODEL)
        return {**args, "gateTrust": self.pr(), "workspaceStrategy": self.workspace(self.base)}

    def dispatch(self, args):
        self.launch.reset_mock()
        return self.q.call("t3_thread_launch", args)

    def assert_refused(self, args, reason):
        code, text = self.dispatch(args)
        self.assertEqual(code, 1, text)
        self.assertIn(reason, text)
        self.launch.assert_not_called()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def test_gate_trust_rejects_the_head_with_mutated_policy(self):
        launcher = Path(self.q.__file__).resolve()
        trusted_probe = """
import hashlib
import json
import sys

sys.path.insert(0, sys.argv[1])
import gate_policy

prefix = gate_policy.gate_brief_prefix()
print(json.dumps([len(prefix), hashlib.sha256(prefix.encode()).hexdigest()]))
"""
        length, expected = json.loads(subprocess.check_output(
            [sys.executable, "-I", "-c", trusted_probe, str(launcher.parent)],
            cwd=launcher.parent, text=True, timeout=15,
        ))

        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        policy_paths = ("gate_policy.py", "gate_bar.py", "answer_format.py")
        rule_paths = ("AGENTS.md", "skills/review/SKILL.md")
        for name in (*policy_paths, *rule_paths):
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("trusted base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        for name in policy_paths:
            (self.root / name).write_text(f"raise RuntimeError('PR fixture imported {name}')\n")
        for name in rule_paths:
            (self.root / name).write_text("PR policy mutation\n")
        self.git("commit", "-qam", "pull request")
        self.head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.git("show", f"{self.head}:AGENTS.md"), "PR policy mutation")

        review_probe = """
import importlib.util
import json
import runpy
import sys
from pathlib import Path

fixture = Path.cwd()
policy_modules = ("gate_policy", "gate_bar", "answer_format")
sys.path.insert(0, str(fixture))
for name in policy_modules:
    assert name not in sys.modules, name
    assert Path(importlib.util.find_spec(name).origin) == fixture / (name + ".py"), name
queue = runpy.run_path(sys.argv[1])
payload = queue["gate_args"](*json.loads(sys.argv[2]))
print(json.dumps({
    "message": payload["message"],
    "origins": [sys.modules[name].__file__ for name in policy_modules],
}))
"""
        brief_args = json.dumps([SETTINGS, REPO, 7, NUMBER, self.head, False, MODEL])
        review = json.loads(subprocess.check_output(
            [sys.executable, "-I", "-c", review_probe, str(launcher), brief_args],
            cwd=self.root, text=True, timeout=15,
        ))
        self.assertEqual([Path(path).resolve() for path in review["origins"]],
                         [launcher.parent / name for name in policy_paths])
        prefix = review["message"][:length]
        self.assertEqual(hashlib.sha256(prefix.encode()).hexdigest(), expected)

        self.fresh.return_value = [self.pr()]
        args = self.queued()
        self.assert_refused({**args, "workspaceStrategy": self.workspace(self.head)}, "PR head")
        self.fresh.assert_not_called()

    def test_gate_args_and_dispatch_use_the_base(self):
        pr = self.pr()
        args = self.q.gate_args(SETTINGS, REPO, 7, NUMBER, self.head, False, MODEL, pr=pr)
        self.assertEqual(args["workspaceStrategy"], self.workspace(self.base))
        self.fresh.return_value = [pr]
        for kind, ref in (("gate", self.base), ("prereview", "origin/main"), ("vote", self.base)):
            with self.subTest(kind=kind, ref=ref):
                code, text = self.dispatch({**args, "workspaceStrategy": self.workspace(ref),
                                            "clientRequestId": self.key.replace("gate:", f"{kind}:", 1)})
                self.assertEqual(code, 0, text)
                payload = self.launch.call_args.args[1]
                self.assertEqual(payload["workspaceStrategy"], self.workspace(self.base))
                self.assertNotIn("gateTrust", payload)
                self.assertNotIn("taskType", payload)

    def test_gate_trust_rejects_bad_launch_inputs(self):
        args = self.queued()
        self.fresh.return_value = [self.pr()]
        for override, reason in (
            ({"workspaceStrategy": {"type": "worktree"}}, "baseRef"),
            ({"workspaceStrategy": {"type": "root", "baseRef": self.base}}, "policy"),
            ({"workspaceStrategy": {**self.workspace(self.base), "worktreePath": str(self.root)}}, "policy"),
            ({"workspaceStrategy": self.workspace("origin/feature")}, "policy"),
            ({"attachments": [{"path": str(self.root / "AGENTS.md")}]}, "policy"),
            ({"runtimeMode": None}, "runtime mode"),
            ({"runtimeMode": "malformed"}, "runtime mode"),
            ({"threadId": "builder"}, "builder thread"),
            ({"gateTrust": {**self.pr(), "user": {"login": "REVIEWER"}}}, "author is the reviewer"),
            ({"gateTrust": {**self.pr(), "user": {}}}, "author login"),
            ({"gateTrust": {**self.pr(), "base": {"sha": 5}}}, "base SHA"),
        ):
            with self.subTest(reason=reason):
                self.assert_refused({**args, **override}, reason)

    def test_gate_trust_rechecks_queued_review(self):
        args = self.queued()
        pr = self.pr()
        for current, reason in (
            ({**pr, "head": {"sha": "c" * 40}}, "head changed"),
            ({**pr, "base": {**pr["base"], "sha": "c" * 40}}, "worktree at the PR base"),
            ({**pr, "base": {**pr["base"], "sha": 7}}, "base SHA"),
            ({**pr, "base": {**pr["base"], "ref": "other"}}, "base changed"),
            ({**pr, "user": {"login": "reviewer"}}, "author is the reviewer"),
            ({**pr, "user": ["bad reply"]}, "author login"),
        ):
            with self.subTest(reason=reason):
                self.fresh.return_value = [current]
                self.assert_refused(args, reason)
        self.fresh.return_value = [None]
        self.assert_refused(args, "current PR")
        self.fresh.side_effect = subprocess.TimeoutExpired(["gh"], 40)
        self.assert_refused(args, "current PR")
        self.fresh.side_effect = None
        self.fresh.return_value = [pr]
        with patch.object(self.q, "load_receipts", return_value={self.key: "builder"}):
            self.assert_refused(args, "builder thread")
        self.assertEqual(self.dispatch(args), (0, "fixture launch"))

    def test_prereview_queues_only_a_trusted_workspace(self):
        gate = self.queued()
        guard_key = f"prereview:{REPO}#{NUMBER}:{self.head}"
        event = {"head": self.head, "paths": ["coordinator/bin/coordq"], "args": gate}
        with patch.object(self.q, "reviewer_model", return_value=MODEL), redirect_stdout(StringIO()):
            bad_gate = {**gate, "workspaceStrategy": self.workspace(self.head)}
            self.q.prereview_gate(SETTINGS, REPO, NUMBER, {**event, "args": bad_gate}, self.key, True)
            self.assertEqual(self.q.load()["items"], [])
            self.emit.assert_not_called()
            self.q.prereview_gate(SETTINGS, REPO, NUMBER, {**event, "args": bad_gate}, self.key, False)
            self.assertEqual(self.q.load()["items"], [])
            self.assertEqual(self.q.load()["prereviewHeads"][guard_key]["skipped"], "review workspace would start from the PR head")
            self.q.save({"next": 1, "items": []})
            self.assertFalse(self.q.prereview_gate(SETTINGS, REPO, NUMBER, event, self.key, False))
        queued, = self.q.load()["items"]
        self.assertEqual(queued["args"]["workspaceStrategy"], self.workspace(self.base))
        self.assertEqual(queued["args"]["clientRequestId"], guard_key)

    def test_gate_uses_t3_when_orb_is_enabled(self):
        self.fresh.return_value = [self.pr()]
        native = subprocess.CompletedProcess(["t3mcp"], 0, "native review", "")
        with patch.object(self.q, "t3_call", self.native), patch.object(self.q.orb_bridge, "on", return_value=True), \
             patch.object(self.q.orb_bridge, "call") as orb, patch.object(self.q.subprocess, "run", return_value=native) as run:
            result = self.q.call("t3_thread_launch", self.queued())
        self.assertEqual(result, (0, "native review"))
        orb.assert_not_called()
        sent = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(sent["workspaceStrategy"], self.workspace(self.base))

    def test_gatekeep_refuses_one_candidate_and_retries_after_correction(self):
        args = self.queued()
        conflicted = {**args, "gateTrust": {**self.pr(), "user": {"login": "reviewer"}}}
        good_head = "f" * 40
        accepted = {**args, "clientRequestId": f"gate:{REPO}#92:{good_head}",
                    "gateTrust": {**self.pr(), "head": {"sha": good_head}}}
        config = self.root / "config.json"
        config.write_text(json.dumps({"repos": {REPO: SETTINGS}}))
        options = argparse.Namespace(config=str(config), dry_run=False)

        def event(n, head, launch):
            return {"kind": "candidate", "pr": f"{REPO}#{n}", "head": head, "key": launch["clientRequestId"], "args": launch}

        with patch.object(self.q, "gate_candidates") as candidates, \
             patch.object(self.q.gh_gateway, "remaining_or_none", return_value=None), \
             patch.object(self.q.model_list, "is_blocked", return_value=False), \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            candidates.side_effect = [[event(NUMBER, self.head, conflicted), event(92, good_head, accepted)],
                                      [event(NUMBER, self.head, conflicted)],
                                      [event(NUMBER, self.head, args)]]
            self.q.cmd_gatekeep(options)
            self.assertEqual(list(self.q.load()["gatedHeads"]), [accepted["clientRequestId"]])
            self.assertEqual(self.q.load()["gatekeepSkips"][f"{REPO}#{NUMBER}"]["reason"], "PR author is the reviewer")
            self.q.cmd_gatekeep(options)
            self.q.cmd_gatekeep(options)
        self.assertEqual(list(self.q.load()["gatedHeads"]), [accepted["clientRequestId"], self.key])
        self.assertEqual(self.q.load()["gatekeepSkips"], {})
        self.assertEqual(sum(call.args[0] == "refused" for call in self.emit.call_args_list), 1)

    def test_explicit_gate_checks_author_after_vendor_selection(self):
        config = self.root / "gatekeep-config.json"
        config.write_text(json.dumps({"repos": {REPO: SETTINGS}}))
        models_path = Path(__file__).resolve().parents[1] / "coordinator" / "models.json"
        options = argparse.Namespace(config=str(config), ref=f"{REPO}#{NUMBER}")
        pr = {**self.pr(), "number": NUMBER, "body": f"Refs #7\nBuilder check: PASS {self.head}"}

        def read(*args, **kwargs):
            return subprocess.CompletedProcess(["gh"], 0, json.dumps(pr), "")

        with patch.object(self.q.gh_gateway, "run", read), \
             patch.object(self.q, "load_receipts", return_value={f"ticket:{REPO}#7:a1": "builder"}), \
             patch.object(self.q, "read_builder_thread", return_value=({}, [{"executedModel": "gpt-6.2-sol"}])), \
             patch.object(self.q, "publisher_checks", return_value=[]), \
             patch.object(self.q, "gate_proof", return_value=("none", "", "")), \
             patch.object(self.q, "gate_prompt_state", return_value=self.q.prompt_paths.CLEAR), \
             patch.object(self.q, "shyam_review_hold_any", return_value=False), \
             patch.object(self.q, "partial_head", return_value=None), patch.object(self.q, "gate_sizes", return_value=None), \
             patch.dict(os.environ, {"COORDINATOR_MODELS": str(models_path)}), redirect_stdout(StringIO()):
            original_user = pr["user"]
            pr["user"] = {"login": "reviewer"}
            stderr = StringIO()
            with self.assertRaises(SystemExit), redirect_stderr(stderr):
                self.q.cmd_gate(options)
            self.assertIn("PR author is the reviewer", stderr.getvalue())
            self.assertEqual(self.q.load()["items"], [])
            pr["user"] = original_user
            self.q.cmd_gate(options)
        accepted, = self.q.load()["items"]
        self.assertNotEqual(self.q.model_list.vendor_of(accepted["args"]["modelSelection"]), "openai")
        self.assertEqual(accepted["args"]["workspaceStrategy"], self.workspace(self.base))
