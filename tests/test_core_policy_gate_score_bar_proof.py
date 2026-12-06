from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import close_check, core_policy, gate_bar, gate_score  # noqa: E402
from scripts import design_matrix  # noqa: E402

BAR_CONSTANTS = ("_MERGE_BAR", "SEVERITY_BAR", "_REST", "GATE_BAR")
SCORE_CONSTANTS = (
    ("SEVERITY_BAR", "SEVERITY_BAR"),
    ("KEEP_AT", "KEEP_AT"),
    ("BLOCKING_WORD", "BLOCKING_WORD"),
    ("FENCE", "FENCE"),
    ("FOOTER", "FOOTER"),
    ("MISSING", "MISSING"),
    ("ASK", "SCORE_ASK"),
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
HEAD = "a" * 40


def _report(
    findings: list[dict[str, object]],
    *,
    verdict: str = "FAIL",
    check: str = "PASS",
    provides: str = "PASS",
    prose: str = "Summary of findings.",
) -> str:
    payload = json.dumps({"verdict": verdict, "findings": findings})
    return "\n".join([
        prose,
        f"```json\n{payload}\n```",
        f"CHECK: {check} {HEAD}",
        f"PROVIDES: {provides} {HEAD}",
        f"VERDICT: {verdict}",
    ])


def _finding(
    severity: str,
    text: str,
    *,
    path: str = "coordinator/bin/sample.py",
    line: int | None = 12,
) -> dict[str, object]:
    return {"severity": severity, "path": path, "line": line, "text": text}


class CorePolicyGateBarScoreDelegationAndPurityProof(unittest.TestCase):
    def test_gate_bar_and_gate_score_delegate_and_deduplicate_ast(self) -> None:
        for name in BAR_CONSTANTS:
            with self.subTest(bar_constant=name):
                self.assertIs(getattr(gate_bar, name), getattr(core_policy, name))

        self.assertEqual(
            core_policy.GATE_BAR,
            core_policy._MERGE_BAR + "\n\n" + core_policy.SEVERITY_BAR + "\n\n" + core_policy._REST,
        )

        bar_tree = ast.parse((ROOT / "coordinator/bin/gate_bar.py").read_text(encoding="utf-8"))
        bar_defs = {node.name for node in bar_tree.body if isinstance(node, ast.FunctionDef)}
        self.assertEqual(bar_defs, set())
        bar_strings = [
            node.value for node in ast.walk(bar_tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertFalse(any("Merge bar (Shyam" in s or "Severity bar (Shyam" in s for s in bar_strings))

        for score_name, core_name in SCORE_CONSTANTS:
            with self.subTest(score_constant=score_name):
                self.assertIs(getattr(gate_score, score_name), getattr(core_policy, core_name))

        self.assertIs(gate_score.blocking, core_policy.score_blocking)
        self.assertIs(gate_score.findings_of, core_policy.findings_of)
        self.assertIs(gate_score.without, core_policy.without)

        score_tree = ast.parse((ROOT / "coordinator/bin/gate_score.py").read_text(encoding="utf-8"))
        score_defs = {node.name: node for node in score_tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in ("blocking", "findings_of", "without"):
            self.assertNotIn(absorbed, score_defs, f"gate_score.py must not locally define {absorbed}")
        for wrapper in ("scores_for", "score_findings"):
            self.assertIn(wrapper, score_defs)
            self.assertEqual(len(score_defs[wrapper].body), 1, f"{wrapper} must be a single-statement shim")
            self.assertIsInstance(score_defs[wrapper].body[0], ast.Return)
        self.assertIn("pi_call", score_defs)

    def test_close_check_blocking_and_gate_score_blocking_do_not_collide(self) -> None:
        self.assertIs(close_check.blocking, core_policy.blocking)
        self.assertIs(gate_score.blocking, core_policy.score_blocking)
        self.assertIsNot(core_policy.blocking, core_policy.score_blocking)
        self.assertIsNot(close_check.blocking, gate_score.blocking)

        items = [
            {"item": "scope", "status": core_policy.PASS, "required": True},
            {"item": "checks", "status": core_policy.FAIL, "required": True},
            {"item": "cost", "status": core_policy.SKIPPED, "required": False},
            {"item": "proof", "status": core_policy.SKIPPED, "required": True},
        ]
        self.assertEqual([i["item"] for i in close_check.blocking(items)], ["checks", "proof"])
        self.assertEqual(close_check.blocking(items), core_policy.blocking(items))

        self.assertTrue(gate_score.blocking({"severity": "Critical"}))
        self.assertTrue(gate_score.blocking({"severity": "MAJOR"}))
        self.assertFalse(gate_score.blocking({"severity": "minor"}))
        self.assertFalse(gate_score.blocking({}))

    def test_core_policy_purity_zero_backend_strings_and_design_matrix(self) -> None:
        source = (ROOT / "coordinator/bin/core_policy.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {
            "os", "pathlib", "subprocess", "socket", "urllib", "http", "shutil", "tempfile",
            "gate_bar", "gate_score", "gate_policy", "models", "core_store", "journal",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec)
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import: {name}")

        self.assertEqual(BACKEND_RE.findall(source), [], "core_policy.py must contain zero backend strings")

        rows = design_matrix.measure()
        for src in ("coordinator/bin/gate_bar.py", "coordinator/bin/gate_score.py"):
            self.assertIn(("import", Path(src), Path("coordinator/bin/core_policy.py")), rows)
            self.assertNotIn(f"import {src} -> coordinator/bin/core_policy.py", design_matrix.violations(rows))

    def test_script_package_and_source_file_loader_import_parity(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        script_env = {**base_env, "PYTHONPATH": BIN_DIR}
        script_probe = (
            "import core_policy, gate_bar, gate_score; "
            "assert gate_bar.GATE_BAR is core_policy.GATE_BAR; "
            "assert gate_bar.SEVERITY_BAR is core_policy.SEVERITY_BAR; "
            "assert gate_score.blocking is core_policy.score_blocking; "
            "assert gate_score.findings_of is core_policy.findings_of; "
            "assert gate_score.without is core_policy.without; "
            "print(gate_score.KEEP_AT, gate_score.MISSING)"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=BIN_DIR, env=script_env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "7 verdict_block_missing")

        pkg_env = {**base_env, "PYTHONPATH": str(ROOT)}
        pkg_probe = (
            "from coordinator.bin import core_policy, gate_bar, gate_score; "
            "assert gate_bar.GATE_BAR is core_policy.GATE_BAR; "
            "assert gate_score.blocking is core_policy.score_blocking; "
            "print(len(gate_bar.SEVERITY_BAR) > 0, gate_score.ASK is core_policy.SCORE_ASK)"
        )
        res_pkg = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=pkg_env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(res_pkg.returncode, 0, res_pkg.stderr)
        self.assertEqual(res_pkg.stdout.strip(), "True True")

        loader_probe = "\n".join([
            "import importlib.machinery, importlib.util",
            "def load(name, path):",
            "    loader = importlib.machinery.SourceFileLoader(name, path)",
            "    spec = importlib.util.spec_from_loader(name, loader)",
            "    mod = importlib.util.module_from_spec(spec)",
            "    loader.exec_module(mod)",
            "    return mod",
            f"gb = load('gb_direct', {str(ROOT / 'coordinator/bin/gate_bar.py')!r})",
            f"gs = load('gs_direct', {str(ROOT / 'coordinator/bin/gate_score.py')!r})",
            "assert gb.SEVERITY_BAR == gs.SEVERITY_BAR",
            "print(gs.blocking({'severity': 'major'}), gs.blocking({'severity': 'minor'}))",
        ])
        res_loader = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd=str(ROOT), env=base_env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(res_loader.returncode, 0, res_loader.stderr)
        self.assertEqual(res_loader.stdout.strip(), "True False")


class CorePolicyGateScoreBehaviorAndSeamsProof(unittest.TestCase):
    def test_findings_of_scores_for_and_error_handling(self) -> None:
        self.assertIsNone(core_policy.findings_of("plain text without json"))
        f_crit = _finding("critical", "Data loss on retry")
        f_minor = _finding("minor", "Formatting nit")
        f_major = _finding("major", "Queue stays stuck")
        rep = _report([f_crit, f_minor, f_major])
        self.assertEqual(core_policy.findings_of(rep), [f_crit, f_major])

        prompts: list[str] = []

        def ok_fenced(prompt: str) -> str:
            prompts.append(prompt)
            return "```json\n[9, 3]\n```"

        self.assertEqual(core_policy.scores_for([f_crit, f_major], ok_fenced), [9, 3])
        self.assertIn(core_policy.SEVERITY_BAR, prompts[0])
        self.assertIn("1. Data loss on retry\n2. Queue stays stuck", prompts[0])

        # Raw JSON and boundary scores 0 and 10
        self.assertEqual(core_policy.scores_for([f_crit, f_major], lambda _: "[0, 10]"), [0, 10])
        # Invalid outputs: bool, out-of-range, wrong count, non-list, bad JSON, empty
        for bad in ("[true, 5]", "[-1, 5]", "[5, 11]", "[5]", '{"a": 1}', "not json", "", None):
            with self.subTest(bad=bad):
                self.assertIsNone(core_policy.scores_for([f_crit, f_major], lambda _, b=bad: b))

        # OSError / ValueError caught by default in core_policy
        def raise_os(_: str) -> str:
            raise OSError("pipe broken")

        self.assertIsNone(core_policy.scores_for([f_crit], raise_os))

        # Custom call_errors in core_policy and SubprocessError in gate_score
        def raise_timeout(_: str) -> str:
            raise subprocess.TimeoutExpired(["cmd"], 5)

        with self.assertRaises(subprocess.TimeoutExpired):
            core_policy.scores_for([f_crit], raise_timeout)
        self.assertIsNone(
            core_policy.scores_for([f_crit], raise_timeout, call_errors=(OSError, ValueError, subprocess.SubprocessError))
        )
        self.assertIsNone(gate_score.scores_for([f_crit], raise_timeout))

    def test_without_and_score_findings_edges(self) -> None:
        self.assertEqual(core_policy.without("no block", []), "no block")

        f1 = _finding("major", "Low-likelihood edge case\nSecond detail line")
        f2 = _finding("critical", "Real fleet data corruption")
        f_minor = _finding("minor", "Small wording tweak")

        # Non-FAIL or failing CHECK/PROVIDES -> untouched without calling scorer
        calls = 0

        def fail_if_called(_: str) -> str:
            nonlocal calls
            calls += 1
            return "[0]"

        for unchanged in (
            _report([], verdict="PASS"),
            _report([f1], check="FAIL"),
            _report([f1], provides="FAIL"),
            f"No JSON block\nCHECK: PASS {HEAD}\nVERDICT: FAIL",
            _report([f1], prose="Prose mentions a major issue separately."),
            _report([_finding("major", "Both critical and major words in text")]),
            _report([f_minor], verdict="FAIL"),
        ):
            with self.subTest(unchanged=unchanged[:40]):
                out, dropped = core_policy.score_findings(unchanged, fail_if_called)
                self.assertEqual((out, dropped), (unchanged, []))
        self.assertEqual(calls, 0)

        # Partial drop keeps FAIL verdict and drops only score < KEEP_AT
        two = _report([f1, f2, f_minor])
        scored, dropped = core_policy.score_findings(two, lambda _: "[4, 8]")
        self.assertEqual(dropped, ["Low-likelihood edge case"])
        self.assertTrue(scored.startswith("Second pass scored these below the merge bar and dropped them:\n- dropped: Low-likelihood edge case\n\n"))
        self.assertEqual(core_policy.read_verdict(scored, HEAD)[0], "FAIL")
        self.assertEqual(core_policy.findings_of(scored), [f2])

        # All blocking findings dropped -> flips VERDICT and JSON verdict to PASS
        one = _report([f1, f_minor])
        passed, dropped_all = core_policy.score_findings(one, lambda _: "[2]")
        self.assertEqual(dropped_all, ["Low-likelihood edge case"])
        self.assertEqual(core_policy.read_verdict(passed, HEAD)[0], "PASS")
        parsed = core_policy.parse_verdict(passed)
        assert parsed is not None
        self.assertEqual(parsed["verdict"], "PASS")
        self.assertEqual(parsed["findings"], [f_minor])
        self.assertIn(f"CHECK: PASS {HEAD}", passed)
        self.assertIn(f"PROVIDES: PASS {HEAD}", passed)
        self.assertIn("VERDICT: PASS", passed)

        # All kept (>= KEEP_AT) -> untouched
        same_rep, none_dropped = core_policy.score_findings(one, lambda _: "[7]")
        self.assertEqual((same_rep, none_dropped), (one, []))

        # Long title truncated to 160 chars; empty text safe
        long_text = "x" * 200
        _, long_dropped = core_policy.score_findings(_report([_finding("major", long_text)]), lambda _: "[1]")
        self.assertEqual(long_dropped, ["x" * 160])
        _, empty_dropped = core_policy.score_findings(_report([_finding("major", "")]), lambda _: "[1]")
        self.assertEqual(empty_dropped, [""])

    def test_gate_score_monkeypatch_seams(self) -> None:
        f1 = _finding("major", "Borderline finding")
        rep = _report([f1])

        # Patching KEEP_AT on gate_score does not mutate core_policy.KEEP_AT
        with patch.object(gate_score, "KEEP_AT", 5):
            self.assertEqual(core_policy.KEEP_AT, 7)
            _, dropped = gate_score.score_findings(rep, lambda _: "[5]")
            self.assertEqual(dropped, [])
            _, dropped_low = gate_score.score_findings(rep, lambda _: "[4]")
            self.assertEqual(dropped_low, ["Borderline finding"])

        # Patching SEVERITY_BAR and ASK on gate_score flows into prompts
        seen: list[str] = []
        with patch.object(gate_score, "SEVERITY_BAR", "CUSTOM BAR"), \
             patch.object(gate_score, "ASK", "BAR={bar}|N={count}|{findings}"):
            self.assertNotEqual(core_policy.SEVERITY_BAR, "CUSTOM BAR")
            gate_score.scores_for([f1], lambda p: seen.append(p) or "[8]")
        self.assertEqual(seen, ["BAR=CUSTOM BAR|N=1|1. Borderline finding"])

        # Patching gate_score.scores_for is honored by gate_score.score_findings
        with patch.object(gate_score, "scores_for", return_value=[0]) as mock_scores:
            out, dropped = gate_score.score_findings(rep, lambda _: "[9]")
        mock_scores.assert_called_once()
        self.assertEqual(dropped, ["Borderline finding"])
        self.assertIn("VERDICT: PASS", out)


if __name__ == "__main__":
    unittest.main()
