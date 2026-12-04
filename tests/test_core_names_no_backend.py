import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from scripts.design_matrix import DIRS, ROOT, git
from tests.test_gatekeep_backstop_reviewer import load_coordq

ADAPTERS = ("t3_runner.py", "amp_runner.py", "cli_runner.py", "orb_dispatch.py")
BACKEND = re.compile(
    r"(?<![A-Za-z0-9])(?:t3|amp)(?:_\w+)?\b|\b(?:t3|amp|cli)runner\b"
    r"|['\"]cli(?::[^'\"\s]*)?['\"]|\bCOORD_CLI_BUILD_HOME\b"
    r"|t3mcp|\bthreadId\b|(?-i:\bORB_DISPATCH\b)|['\"]T-|\bcli_runner\b"
    r"|\bcodex(?:\s+|['\"]\s*,\s*['\"])exec\b|\b(?:claude|pi)(?:\s+|['\"]\s*,\s*['\"])-p\b",
    re.IGNORECASE,
)
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")


def added_backend_names(root):
    base = git(root, "merge-base", "origin/main", "HEAD").decode().strip()
    diff = git(root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
               "--no-prefix", "--no-relative", "--text", "--unified=0", "--inter-hunk-context=0", base,
               "--", *DIRS, ":(exclude,glob,icase)**/*.md",
               *(f":(exclude)coordinator/bin/{name}" for name in ADAPTERS))
    sites = []
    path, number = "", 0
    for line in diff.decode(errors="replace").split("\n"):
        if line.startswith("diff --git "):
            number = 0
        elif not number and line.startswith("+++ "):
            path = line[4:].removesuffix("\t")
        elif hunk := HUNK.match(line):
            number = int(hunk[1])
        elif number and line.startswith(("+", " ")):
            if line.startswith("+") and (match := BACKEND.search(line[1:])):
                sites.append(f"{path}:{number}: {match[0]}")
            number += 1
    return sites


class CoreNamesTests(unittest.TestCase):
    def test_core_files_add_no_backend_names(self):
        self.assertEqual(added_backend_names(ROOT), [])

    def test_rejects_new_sites_even_when_the_old_total_does_not_grow(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            git(root, "init", "-q")
            core = root / "coordinator/bin/coordq"
            core.parent.mkdir(parents=True)
            core.write_text('read = "t3_thread_read"\n')
            git(root, "add", ".")
            git(root, "-c", "user.email=fixture@example.com", "-c", "user.name=Fixture",
                "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
            with self.assertRaises(subprocess.CalledProcessError):
                added_backend_names(root)
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")

            for name in ADAPTERS:
                core.with_name(name).write_text('read = "t3_thread_read"\n')
            core.with_name("README.MD").write_text("Run T3 through the CLI.\n")
            git(root, "add", ".")
            self.assertEqual(added_backend_names(root), [])

            core.write_text('read = "t3_thread_send"\n')
            self.assertEqual(added_backend_names(root), ["coordinator/bin/coordq:1: t3_thread_send"])

            core.write_text('read = "t3_thread_read"\n')
            new_file = root / "coordinator/overnight/new core.py"
            new_file.parent.mkdir()
            new_file.write_text('backend = "cli"\nuse = is_amp_thread(handle)\n'
                                'runner = T3Runner(config)\nlocal = CliRunner(config)\n'
                                'fallback = "amp"\ndispatch = ["codex", "exec"]\n'
                                'selection = "cli:codex"\nif selection.startswith("cli:"):\n'
                                '    env["COORD_CLI_BUILD_HOME"]\n')
            git(root, "add", ".")
            self.assertEqual(added_backend_names(root), [
                'coordinator/overnight/new core.py:1: "cli"',
                "coordinator/overnight/new core.py:2: amp_thread",
                "coordinator/overnight/new core.py:3: T3Runner",
                "coordinator/overnight/new core.py:4: CliRunner",
                "coordinator/overnight/new core.py:5: amp",
                'coordinator/overnight/new core.py:6: codex", "exec',
                'coordinator/overnight/new core.py:7: "cli:codex"',
                'coordinator/overnight/new core.py:8: "cli:"',
                "coordinator/overnight/new core.py:9: COORD_CLI_BUILD_HOME",
            ])

    def test_status_reads_keep_the_same_results_with_the_flag_off(self):
        with tempfile.TemporaryDirectory() as scratch:
            config = Path(scratch) / "tickets.json"
            q = load_coordq()
            from orb_dispatch import LiveRunner

            reply = {"thread": {"status": "running"},
                     "recentRuns": [{"runId": "old", "status": "completed"}]}
            with patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(config)), \
                 patch.object(q, "_read_transport", return_value=(0, json.dumps(reply))), \
                 patch.object(q.orb_bridge, "read_thread", return_value=reply) as special, \
                 patch.object(LiveRunner, "read", autospec=True, side_effect=LiveRunner.read) as read:
                for enabled in (False, True):
                    with self.subTest(enabled=enabled):
                        config.write_text(json.dumps({"RUNNER_PORT": enabled}))
                        read.reset_mock()
                        self.assertEqual(q.thread_status("local"), "running")
                        self.assertEqual(q.thread_status("local", 2, run_id="old"), "completed")
                        self.assertEqual(q.thread_status("T-job", 2, run_id="old"), "completed")
                        special.assert_called_with("T-job", timeout=2)
                        self.assertEqual(read.call_count, 3)

    def test_prereview_uses_the_runner_when_the_state_changes(self):
        q = load_coordq()
        repo, head = "shyamsivakumar/mac-ops", "a" * 40
        key = f"prereview:{repo}#2:{head}"
        event = {"paths": ["coordinator/bin/coordq"], "head": head}
        queue = {"prereviewHeads": {key: {"at": q.time.time()}}}
        runner = Mock()
        runner.read.side_effect = [
            (0, '{"thread":{"status":"running"}}'),
            (0, '{"thread":{"status":"completed"}}'),
            (1, "unreadable"),
            (0, "malformed"),
        ]
        with patch.object(q, "load", return_value=queue), \
             patch.object(q, "load_receipts", return_value={key: "prereview"}), \
             patch.object(q, "LiveRunner", return_value=runner), \
             patch.object(q, "prereview_skip", return_value=True) as skip:
            self.assertEqual([q.prereview_gate({}, repo, "2", event, f"gate:{repo}#2:{head}", True)
                              for _ in range(4)], [False, True, True, True])
        self.assertEqual(runner.read.call_args_list, [call("prereview", limit=1)] * 4)
        self.assertEqual(skip.call_args_list, [
            call(key, "the pre-review thread could not be read", True),
            call(key, "the pre-review thread read was not valid JSON", True),
        ])
