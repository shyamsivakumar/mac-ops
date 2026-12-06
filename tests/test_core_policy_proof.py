from __future__ import annotations

import ast
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from coordinator.bin import core_policy
from scripts import mac_ops_fast_check, part_map_check

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import gate_reply
import gate_state
import lane_briefs
REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40
HEAD_2 = "b" * 40
HEAD_3 = "c" * 40
CHECK = f"CHECK: PASS {HEAD}"
PROVIDES = f"PROVIDES: PASS {HEAD}"
EVIDENCE = f"{CHECK}\n{PROVIDES}"
MINOR = {"severity": "minor", "path": "a.py", "line": 1, "text": "Wording"}


def json_block(verdict_value: str, findings: list[dict[str, object]]) -> str:
    return f"```json\n{json.dumps({'verdict': verdict_value, 'findings': findings})}\n```"


class CorePolicyPurityAndRegistrationProof(unittest.TestCase):
    def test_tier0_purity_stdlib_only_no_local_imports(self) -> None:
        source = (ROOT / "coordinator/bin/core_policy.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {
            "subprocess", "urllib", "http", "socket", "os", "pathlib",
            "core_store", "gate_state", "gate_reply", "lane_briefs", "pr_refs", "coordq", "journal",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import not allowed: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import not allowed: {name}")

    def test_script_mode_import_and_registrations(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_policy; "
            "r = core_policy.read('CHECK: PASS ' + 'a'*40 + '\\nPROVIDES: PASS ' + 'a'*40 + '\\nVERDICT: PASS', 'a'*40); "
            "print(core_policy.GATE_ROUND_CAP, r.verdict, r.complete)"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT / "coordinator/bin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "3 PASS True")
        self.assertIn("coordinator/bin/core_policy.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_policy.py", part_map_check.ADDITIONAL_FILES["Gate"])
        self.assertEqual(part_map_check.main([]), 0)


class CorePolicyGateStateParityProof(unittest.TestCase):
    def test_constants_and_read_helpers_match_gate_state(self) -> None:
        self.assertEqual(core_policy.GATE_ROUND_CAP, gate_state.GATE_ROUND_CAP)
        ledgers: list[dict[str, object]] = [
            {},
            {f"rounds:{REPO}#42": {"count": 1, "head": HEAD}},
            {
                f"rounds:{REPO}#42": {"count": 1, "head": HEAD},
                f"fix:{REPO}#42:{HEAD_2}": True,
                f"failed:{REPO}#42:{HEAD_3}": True,
                f"fix:{REPO}#42:": True,
                f"fix:other/repo#42:{HEAD}": True,
            },
            {
                f"merge-pass:{REPO}#42:{HEAD}:gate": "FAIL",
                f"merge-pass:{REPO}#42:{HEAD_2}:gate": "PASS",
                f"merge-pass:{REPO}#42:{HEAD_3}:gate": "FAIL",
                f"merge-pass:{REPO}#42::gate": "FAIL",
            },
            {f"rounds:{REPO}#42": "corrupt"},
            {f"rounds:{REPO}#42": None},
            {f"rounds:{REPO}#42": {"count": -1, "head": HEAD}},
            {f"rounds:{REPO}#42": {"count": True, "head": HEAD}},
            {f"rounds:{REPO}#42": {"count": "2", "head": HEAD}},
            {f"rounds:{REPO}#42": {}},
        ]
        for ledger in ledgers:
            with self.subTest(ledger=ledger):
                self.assertEqual(
                    core_policy.failed_reviews(REPO, 42, ledger),
                    gate_state.failed_reviews(REPO, 42, ledger),
                )
                self.assertEqual(
                    core_policy.rounds(REPO, 42, ledger),
                    gate_state.rounds(REPO, 42, ledger),
                )
                for extra in (0, 1, 2, -1, True):
                    self.assertEqual(
                        core_policy.used(REPO, 42, ledger, extra),
                        gate_state.used(REPO, 42, ledger, extra),
                    )

    def test_used_honors_custom_cap(self) -> None:
        ledger = {f"rounds:{REPO}#7": {"count": 2, "head": HEAD}}
        self.assertTrue(core_policy.used(REPO, 7, ledger, cap=2))
        self.assertFalse(core_policy.used(REPO, 7, ledger, extra=1, cap=2))
        self.assertFalse(core_policy.used(REPO, 7, ledger, cap=3))
        self.assertTrue(core_policy.used(REPO, 7, {f"rounds:{REPO}#7": {"count": -1}}, cap=99))

    def test_record_failed_matches_gate_state_and_custom_cap(self) -> None:
        scenarios: list[tuple[dict[str, object], list[str]]] = [
            ({}, [HEAD, HEAD, HEAD_2, HEAD_3]),
            ({f"fix:{REPO}#42:{HEAD}": True}, [HEAD, HEAD_2]),
            ({f"merge-pass:{REPO}#42:{HEAD}:a": "FAIL", f"merge-pass:{REPO}#42:{HEAD_2}:a": "FAIL"}, [HEAD, HEAD_3]),
            ({f"merge-pass:{REPO}#42:{HEAD}:a": "FAIL", f"merge-pass:{REPO}#42:{HEAD_2}:a": "FAIL",
              f"merge-pass:{REPO}#42:{HEAD_3}:a": "FAIL"}, [HEAD]),
            ({f"rounds:{REPO}#42": {"count": -1}}, [HEAD]),
            ({f"rounds:{REPO}#42": {"count": False}}, [HEAD]),
            ({f"rounds:{REPO}#42": "bad"}, [HEAD]),
        ]
        for initial, heads in scenarios:
            with self.subTest(initial=initial, heads=heads):
                ours = copy.deepcopy(initial)
                theirs = copy.deepcopy(initial)
                for head in heads:
                    self.assertEqual(
                        core_policy.record_failed(REPO, 42, head, ours),
                        gate_state.record_failed(REPO, 42, head, theirs),
                    )
                    self.assertEqual(ours, theirs)

        two_merge_fails = {
            f"merge-pass:{REPO}#9:{HEAD}:a": "FAIL",
            f"merge-pass:{REPO}#9:{HEAD_2}:a": "FAIL",
        }
        ledger_low = dict(two_merge_fails)
        self.assertEqual(core_policy.record_failed(REPO, 9, HEAD, ledger_low, cap=2), (2, True))
        ledger_high = dict(two_merge_fails)
        self.assertEqual(core_policy.record_failed(REPO, 9, HEAD, ledger_high, cap=3), (2, False))


class CorePolicyGateReplyParityProof(unittest.TestCase):
    def test_constants_and_low_level_parsers_match_gate_reply(self) -> None:
        self.assertEqual(core_policy.OPEN_FINDINGS_NONE, lane_briefs.OPEN_FINDINGS_NONE)
        self.assertEqual(core_policy.EVIDENCE_STATUS.pattern, gate_reply.EVIDENCE_STATUS.pattern)
        self.assertEqual(core_policy.JSON_BLOCK.pattern, gate_reply.JSON_BLOCK.pattern)

        for report in (
            "",
            "   \n\n",
            "VERDICT: PASS",
            "**VERDICT: FAIL**",
            "`VERDICT: PASS`.",
            "notes\nVERDICT: MAYBE",
            "VERDICT: PASS\ntrailing commentary",
        ):
            with self.subTest(verdict_report=report):
                self.assertEqual(core_policy.verdict(report), gate_reply.verdict(report))

        for reply in (
            None,
            "",
            f"{EVIDENCE}   \nVERDICT: PASS",
            f"```text\n{EVIDENCE}\n```\nCHECK: PASS {HEAD}\nVERDICT: PASS",
        ):
            with self.subTest(evidence_reply=reply):
                self.assertEqual(core_policy.evidence_lines(reply), gate_reply.evidence_lines(reply))

        status_samples = [
            ([CHECK, PROVIDES], HEAD),
            ([f"CHECK: PASS {HEAD}", f"CHECK: FAIL {HEAD_2}"], HEAD),
            ([f"CHECK: PASS {HEAD}", f"CHECK: FAIL {HEAD_2}"], None),
            ([f"CHECK: PASS {HEAD}", f"PROVIDES: PASS {HEAD_2}", f"CHECK: FAIL {HEAD_3}"], None),
            (["**CHECK: PASS**", "PROVIDES: FAIL"], None),
        ]
        for lines, head in status_samples:
            with self.subTest(lines=lines, head=head):
                self.assertEqual(
                    core_policy.evidence_statuses(lines, head),
                    gate_reply.evidence_statuses(lines, head),
                )

        for entry in (
            MINOR,
            {"severity": "major", "path": "x.py", "line": None, "text": "missing"},
            {"severity": "minor", "path": "x.py", "line": True, "text": "bool line"},
            {"severity": "minor", "path": "x.py", "text": "no line key"},
            {"severity": 1, "path": "x.py", "line": 2, "text": "bad sev"},
            "not-a-dict",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(core_policy.valid_finding(entry), gate_reply.valid_finding(entry))

        for report in (
            "no block",
            "```json\n{not json}\n```",
            json_block("PASS", []),
            f"{json_block('FAIL', [MINOR])}\n{json_block('PASS', [])}",
            f"{json_block('FAIL', [MINOR])}\n```json\n{{\"verdict\": \"NOPE\", \"findings\": []}}\n```",
            "```json\n{\"verdict\": \"FAIL\", \"findings\": [{\"severity\": \"minor\", \"path\": \"a.py\", \"line\": true, \"text\": \"x\"}]}\n```",
        ):
            with self.subTest(parse_report=report):
                self.assertEqual(core_policy.parse_verdict(report), gate_reply.parse_verdict(report))

    def test_read_verdict_and_read_match_gate_reply(self) -> None:
        major = dict(MINOR, severity="major")
        none_line = core_policy.OPEN_FINDINGS_NONE
        replies = [
            f"{EVIDENCE}\nVERDICT: PASS",
            f"{EVIDENCE}\n**VERDICT: PASS**",
            f"{EVIDENCE}\nVERDICT: PASS.",
            f"{CHECK}\nVERDICT: PASS",
            f"CHECK: PASS {HEAD_2}\n{PROVIDES}\nVERDICT: PASS",
            f"{json_block('FAIL', [])}\n{EVIDENCE}\nVERDICT: PASS",
            f"CHECK: FAIL {HEAD}\n{EVIDENCE}\nVERDICT: PASS",
            f"CHECK: FAIL {HEAD_2}\n{EVIDENCE}\nVERDICT: PASS",
            f"```text\n{EVIDENCE}\n```\nVERDICT: PASS",
            f"{json_block('FAIL', [MINOR])}\n{EVIDENCE}\nVERDICT: FAIL",
            f"{json_block('FAIL', [MINOR])}\n**{CHECK}**\n**{PROVIDES}**\nVERDICT: FAIL",
            f"{json_block('FAIL', [major])}\n{EVIDENCE}\nVERDICT: FAIL",
            f"[major] a.py:12 Needs fix\n{CHECK}\nVERDICT: FAIL",
            f"{CHECK}\n{none_line}\nVERDICT: FAIL",
            f"{CHECK}\n {none_line}\nVERDICT: FAIL",
            f"{json_block('FAIL', [])}\n{CHECK}\nVERDICT: FAIL",
            f"{json_block('FAIL', [])}\n{CHECK}\nCHECK: FAIL {HEAD}\nVERDICT: FAIL",
            "```json\n{bad}\n```",
            "",
        ]
        for reply in replies:
            for head in (HEAD, None, ""):
                with self.subTest(reply=reply, head=head):
                    self.assertEqual(
                        core_policy.read_verdict(reply, head),
                        gate_reply.read_verdict(reply, head),
                    )
                    for provides in (True, False):
                        self.assertEqual(
                            tuple(core_policy.read(reply, head, provides)),
                            tuple(gate_reply.read(reply, head, provides)),
                        )
                        self.assertEqual(
                            core_policy.minor_only_pass(reply, head, provides),
                            gate_reply.minor_only_pass(reply, head, provides),
                        )
                        self.assertEqual(
                            core_policy.complete_pass(reply, head, provides),
                            gate_reply.complete_pass(reply, head, provides),
                        )

    def test_read_supports_custom_open_findings_none(self) -> None:
        custom = "No open blockers"
        reply = f"{CHECK}\n{custom}\nVERDICT: FAIL"
        self.assertFalse(core_policy.read(reply, HEAD).no_open_findings)
        self.assertTrue(core_policy.read(reply, HEAD, open_findings_none=custom).no_open_findings)


if __name__ == "__main__":
    unittest.main()
