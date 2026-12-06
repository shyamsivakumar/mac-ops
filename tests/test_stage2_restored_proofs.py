"""Restored Stage 2 proofs for MO-2096 (#1992, #2006, #2025 gate findings)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "coordinator" / "bin"
OVERNIGHT_DIR = ROOT / "coordinator" / "overnight"
for entry in (str(ROOT), str(BIN_DIR), str(OVERNIGHT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import gate_policy
import install_coordinator
import lane_driver
from tests import case_merge_watch_proof, test_core_status_proof

WORKTREE_SCRIPT = ROOT / "scripts" / "worktree_create.py"
TICKET_BIN = BIN_DIR / "ticket"


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=check,
    )


def _init_temp_repo(path: Path, remote_url: str | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _run(["git", "-C", str(path), "init", "-b", "main"])
    _run(["git", "-C", str(path), "config", "user.email", "proof@example.invalid"])
    _run(["git", "-C", str(path), "config", "user.name", "Proof"])
    (path / "README.md").write_text("proof\n", encoding="utf-8")
    _run(["git", "-C", str(path), "add", "README.md"])
    _run(["git", "-C", str(path), "commit", "-m", "init"])
    if remote_url:
        _run(["git", "-C", str(path), "remote", "add", "origin", remote_url])


class TestMergeWatchJournalChurnCap(unittest.TestCase):
    """Restored #1992/#2007 check: journal churn counts toward the 150-line cap."""

    def test_journal_insert_churn_exceeds_cap(self) -> None:
        case = case_merge_watch_proof.MergeWatchProof("test_runtime_size_within_cap")
        with patch("pathlib.Path.read_text", return_value="x\n" * 75), patch(
            "subprocess.check_output", return_value="1 0 coordinator/bin/journal.py\n"
        ):
            with self.assertRaises(AssertionError):
                case.test_runtime_size_within_cap()

    def test_journal_delete_churn_exceeds_cap(self) -> None:
        case = case_merge_watch_proof.MergeWatchProof("test_runtime_size_within_cap")
        with patch("pathlib.Path.read_text", return_value="x\n" * 75), patch(
            "subprocess.check_output", return_value="0 1 coordinator/bin/journal.py\n"
        ):
            with self.assertRaises(AssertionError):
                case.test_runtime_size_within_cap()

    def test_exact_cap_without_churn_passes(self) -> None:
        case = case_merge_watch_proof.MergeWatchProof("test_runtime_size_within_cap")
        with patch("pathlib.Path.read_text", return_value="x\n" * 75), patch(
            "subprocess.check_output", return_value=""
        ):
            case.test_runtime_size_within_cap()

    def test_real_head_files_within_cap(self) -> None:
        case = case_merge_watch_proof.MergeWatchProof("test_runtime_size_within_cap")
        case.test_runtime_size_within_cap()


class TestCoreStatusModuleBound(unittest.TestCase):
    """Restored #2006/#2010 check: core_status.py enforces a tight module line bound."""

    def test_bound_matches_current_layout_and_passes(self) -> None:
        bound = test_core_status_proof.CORE_STATUS_MAX_LINES
        actual = len((BIN_DIR / "core_status.py").read_text(encoding="utf-8").splitlines())
        self.assertIsInstance(bound, int)
        self.assertEqual(bound, 924)
        self.assertLessEqual(actual, bound)
        case = test_core_status_proof.CoreStatusPurityAndRegistrationProof(
            "test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax"
        )
        case.test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax()

    def test_growth_past_bound_is_rejected(self) -> None:
        bound = test_core_status_proof.CORE_STATUS_MAX_LINES
        oversized = "\n".join(["x = 1"] * (bound + 1)) + "\n"
        case = test_core_status_proof.CoreStatusPurityAndRegistrationProof(
            "test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax"
        )
        with patch("pathlib.Path.read_text", return_value=oversized):
            with self.assertRaises(AssertionError):
                case.test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax()

    def test_exact_bound_is_accepted(self) -> None:
        bound = test_core_status_proof.CORE_STATUS_MAX_LINES
        at_bound = "\n".join(["x = 1"] * bound) + "\n"
        case = test_core_status_proof.CoreStatusPurityAndRegistrationProof(
            "test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax"
        )
        with patch("pathlib.Path.read_text", return_value=at_bound):
            case.test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax()


class TestRestoredWorktreeCreateFallback(unittest.TestCase):
    """Restored behavioral cases for scripts/worktree_create.py."""

    def test_worktree_fallback_and_input_validation_cases(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "CLOVE_WORKTREES"}
        env_on = {**base_env, "CLOVE_WORKTREES": "1"}

        with tempfile.TemporaryDirectory(prefix="stage2-wt-") as tmp_raw:
            tmp = Path(tmp_raw)

            off_repo = tmp / "personal-off"
            _init_temp_repo(off_repo)
            out1 = json.loads(
                _run(
                    [
                        sys.executable,
                        str(WORKTREE_SCRIPT),
                        "--repo",
                        str(off_repo),
                        "--branch",
                        "clove-off",
                        "--base",
                        "main",
                        "--path",
                        str(tmp / "wt-off"),
                        "--json",
                    ],
                    env=base_env,
                ).stdout
            )
            self.assertEqual((out1["backend"], out1["fallback_reason"]), ("git-worktree", "flag_off"))
            _run(["git", "-C", str(off_repo), "worktree", "remove", out1["path"]])

            for name, remote in (
                ("slash-eureka/demo-app", "git@github.com:slash-eureka/demo-app.git"),
                ("cairn", None),
                ("strata", None),
            ):
                repo_dir = tmp / name
                _init_temp_repo(repo_dir, remote)
                out = json.loads(
                    _run(
                        [
                            sys.executable,
                            str(WORKTREE_SCRIPT),
                            "--repo",
                            str(repo_dir),
                            "--branch",
                            "test-excl",
                            "--base",
                            "main",
                            "--path",
                            str(tmp / f"wt-{name.replace('/', '-')}"),
                            "--json",
                        ],
                        env=env_on,
                    ).stdout
                )
                self.assertEqual((out["backend"], out["fallback_reason"]), ("git-worktree", "excluded_repo"))
                _run(["git", "-C", str(repo_dir), "worktree", "remove", out["path"]])

            plain_repo = tmp / "personal-uninit"
            _init_temp_repo(plain_repo)

            uninit_bin = tmp / "uninit-bin"
            uninit_bin.mkdir()
            uninit_clove = uninit_bin / "clove"
            uninit_clove.write_text('#!/bin/sh\necho \'{"managed": false}\'\n', encoding="utf-8")
            uninit_clove.chmod(0o755)
            out3 = json.loads(
                _run(
                    [
                        sys.executable,
                        str(WORKTREE_SCRIPT),
                        "--repo",
                        str(plain_repo),
                        "--branch",
                        "test-uninit",
                        "--base",
                        "main",
                        "--path",
                        str(tmp / "wt-uninit"),
                        "--json",
                    ],
                    env={**env_on, "PATH": f"{uninit_bin}:/usr/bin:/bin"},
                ).stdout
            )
            self.assertEqual((out3["backend"], out3["fallback_reason"]), ("git-worktree", "repo_not_inited"))
            _run(["git", "-C", str(plain_repo), "worktree", "remove", out3["path"]])

            out4 = json.loads(
                _run(
                    [
                        sys.executable,
                        str(WORKTREE_SCRIPT),
                        "--repo",
                        str(plain_repo),
                        "--branch",
                        "test-noclove",
                        "--base",
                        "main",
                        "--path",
                        str(tmp / "wt-noclove"),
                        "--json",
                    ],
                    env={**env_on, "PATH": "/usr/bin:/bin"},
                ).stdout
            )
            self.assertEqual((out4["backend"], out4["fallback_reason"]), ("git-worktree", "clove_missing"))
            _run(["git", "-C", str(plain_repo), "worktree", "remove", out4["path"]])

            fake_bin = tmp / "fakebin"
            fake_bin.mkdir()
            for mode, body in (
                ("fail", 'echo "{\\"error\\": \\"boom\\"}"; exit 3'),
                ("junk", "echo not-json; exit 0"),
            ):
                fake = fake_bin / "clove"
                fake.write_text(
                    '#!/bin/sh\ncase "$*" in *"hook check"*) echo \'{"managed": true}\';; *) '
                    + body
                    + ";; esac\n",
                    encoding="utf-8",
                )
                fake.chmod(0o755)
                out6 = json.loads(
                    _run(
                        [
                            sys.executable,
                            str(WORKTREE_SCRIPT),
                            "--repo",
                            str(plain_repo),
                            "--branch",
                            f"test-{mode}",
                            "--base",
                            "main",
                            "--json",
                        ],
                        env={**env_on, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                    ).stdout
                )
                self.assertEqual((out6["backend"], out6["fallback_reason"]), ("git-worktree", "clove_new_failed"))
                _run(["git", "-C", str(plain_repo), "worktree", "remove", out6["path"]])

            out7 = json.loads(
                _run(
                    [
                        sys.executable,
                        str(WORKTREE_SCRIPT),
                        "--repo",
                        str(plain_repo),
                        "--branch",
                        "test-path",
                        "--base",
                        "main",
                        "--path",
                        str(tmp / "wt-path"),
                        "--json",
                    ],
                    env={**env_on, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                ).stdout
            )
            self.assertEqual((out7["backend"], out7["fallback_reason"]), ("git-worktree", "path_requested"))
            self.assertEqual(Path(out7["path"]), (tmp / "wt-path").resolve())
            _run(["git", "-C", str(plain_repo), "worktree", "remove", out7["path"]])

            clove_ok_bin = tmp / "clove-ok-bin"
            clove_ok_bin.mkdir()
            clone_dest = (tmp / "clove-clone").resolve()
            fake_ok = clove_ok_bin / "clove"
            fake_ok.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                '  *"hook check"*) echo \'{"managed": true}\';;\n'
                "  *)\n"
                f'    git clone -q "{plain_repo}" "{clone_dest}" || exit 1\n'
                f'    git -C "{clone_dest}" checkout -q -b clove-ok || exit 1\n'
                f'    printf \'{{"path": "{clone_dest}", "branch": "clove-ok"}}\\n\'\n'
                "    ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_ok.chmod(0o755)
            out_ok = json.loads(
                _run(
                    [
                        sys.executable,
                        str(WORKTREE_SCRIPT),
                        "--repo",
                        str(plain_repo),
                        "--branch",
                        "clove-ok",
                        "--base",
                        "main",
                        "--json",
                    ],
                    env={**env_on, "PATH": f"{clove_ok_bin}:/usr/bin:/bin"},
                ).stdout
            )
            self.assertEqual((out_ok["backend"], out_ok["fallback_reason"]), ("clove", None))
            clone_path = Path(out_ok["path"])
            self.assertEqual(clone_path.resolve(), clone_dest)
            self.assertEqual(_run(["git", "-C", str(clone_path), "status", "--porcelain"]).stdout.strip(), "")
            self.assertEqual([p.name for p in clone_path.rglob(".env*")], [])

            bad_branch = _run(
                [
                    sys.executable,
                    str(WORKTREE_SCRIPT),
                    "--repo",
                    str(plain_repo),
                    "--branch",
                    "bad..branch",
                    "--base",
                    "main",
                ],
                env=base_env,
                check=False,
            )
            self.assertEqual(bad_branch.returncode, 2)
            self.assertIn("invalid branch name", bad_branch.stderr)


class TestRestoredCoordinatorHomeGuard(unittest.TestCase):
    """Restored behavioral cases for install_coordinator HOME refusal and status."""

    def test_temp_home_refuses_install_and_launchctl_without_writes(self) -> None:
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            root = Path(folder)
            home = root / "home"
            (home / "Library/LaunchAgents").mkdir(parents=True)
            binary = root / "bin"
            binary.mkdir()
            calls = root / "calls"
            fake = binary / "launchctl"
            fake.write_text(f'#!/bin/sh\necho called >> "{calls}"\n', encoding="utf-8")
            fake.chmod(0o755)
            env = {
                "HOME": str(home),
                "PATH": f"{binary}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            }
            with patch.dict(os.environ, env, clear=False), patch.object(
                install_coordinator, "require_main_source", return_value="a" * 40
            ):
                with self.assertRaisesRegex(RuntimeError, "Refusing"):
                    install_coordinator.run_quiet(["launchctl", "list"])
                with self.assertRaisesRegex(RuntimeError, "Refusing"):
                    install_coordinator.run_status(["launchctl", "list"])
                with self.assertRaisesRegex(RuntimeError, "Refusing"):
                    install_coordinator.install(ROOT, dry_run=False, home=home)
            self.assertFalse(calls.exists())
            self.assertEqual(set(home.rglob("*")), {home / "Library", home / "Library/LaunchAgents"})

    def test_status_reports_json_and_exits_nonzero_on_unsourced_code(self) -> None:
        with tempfile.TemporaryDirectory(prefix="stage2-status-") as folder:
            root = Path(folder).resolve()
            home = root / "home"
            coord = home / "Code" / "coordinator"
            coord.mkdir(parents=True)
            with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    install_coordinator.status(ROOT, coord, smoke=False)
                report = json.loads(buf.getvalue())
                self.assertEqual(report["unsourced_code"], [])
                self.assertIn("in_sync", report)
                self.assertIn("retired_jobs", report)

                (coord / "rogue.sh").write_text("#!/bin/sh\n", encoding="utf-8")
                buf2 = io.StringIO()
                with redirect_stdout(buf2), self.assertRaises(SystemExit) as cm:
                    install_coordinator.status(ROOT, coord, smoke=False)
                self.assertEqual(cm.exception.code, 1)
                report2 = json.loads(buf2.getvalue())
                self.assertEqual(report2["unsourced_code"], ["rogue.sh"])


class TestRestoredGateBriefSizes(unittest.TestCase):
    """Restored behavioral cases for gate_policy.size_text and build_gate_brief."""

    def test_gate_brief_computed_size_counts(self) -> None:
        head = "a" * 40
        files = [
            {"filename": "coordinator/bin/ticket", "status": "modified", "additions": 100, "deletions": 20},
            {"filename": "scripts/proof_big.sh", "status": "added", "additions": 300, "deletions": 0},
            {"filename": "evidence/MO-1/check-proof.md", "status": "added", "additions": 40, "deletions": 0},
            {"filename": "README.md", "status": "modified", "additions": 5, "deletions": 0},
        ]
        plain = gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 1, 2, head, False)
        sized = gate_policy.build_gate_brief(
            {"key": "MO"},
            "shyamsivakumar/mac-ops",
            1,
            2,
            head,
            False,
            sizes=gate_policy.size_text(files, 150, 3),
        )
        line = next(row for row in sized.splitlines() if row.startswith("Computed counts"))
        self.assertIn("runtime 100 code lines in 1 code files", line)
        self.assertIn("proof, fixture and evidence lines 340", line)
        self.assertIn("caps 150 lines, 3 files", line)
        self.assertNotIn("Computed counts", plain)
        self.assertEqual(sized.replace(line + "\n", ""), plain)


class TestRestoredLocalOnlyCodeExemption(unittest.TestCase):
    """Restored behavioral cases for install_coordinator.unsourced_code."""

    def test_exempts_local_env_scripts_and_flags_rogue_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="stage2-local-only-") as td:
            coord = Path(td)
            for name in (
                "set-posthog.sh",
                "set-posthog-prod.sh",
                "set-alpha-staging-vars.sh",
                "rogue.sh",
                "stray.py",
            ):
                (coord / name).write_text("#!/bin/sh\n", encoding="utf-8")
            found = install_coordinator.unsourced_code(ROOT, coord)
            self.assertEqual(found, ["rogue.sh", "stray.py"])


class TestRestoredTicketSizeCommand(unittest.TestCase):
    """Restored behavioral cases for `ticket size` CLI."""

    def test_ticket_size_caps_edits_renames_and_missing_base(self) -> None:
        with tempfile.TemporaryDirectory(prefix="stage2-tsize-") as tmp_raw:
            tmp = Path(tmp_raw)
            repo = tmp / "repo"
            repo.mkdir()
            fake_bin = tmp / "bin"
            fake_bin.mkdir()
            fake_gh = fake_bin / "gh"
            fake_gh.write_text('#!/bin/sh\necho \'{"body": ""}\'\n', encoding="utf-8")
            fake_gh.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            _run(["git", "init", "-q", "-b", "main", "."], cwd=repo)
            _run(["git", "config", "user.email", "proof@example.com"], cwd=repo)
            _run(["git", "config", "user.name", "proof"], cwd=repo)
            for rel in ("coordinator", "scripts", "tests", "evidence/MO-1"):
                (repo / rel).mkdir(parents=True, exist_ok=True)
            (repo / "coordinator/a.py").write_text("base\n", encoding="utf-8")
            (repo / "tests/test_a.py").write_text("base\n", encoding="utf-8")
            (repo / "evidence/MO-1/check-proof.md").write_text("old proof\n", encoding="utf-8")
            (repo / "coordinator/move_me.py").write_text(
                "\n".join(str(i) for i in range(1, 181)) + "\n", encoding="utf-8"
            )
            _run(["git", "add", "-A"], cwd=repo)
            _run(["git", "commit", "-qm", "base"], cwd=repo)
            _run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=repo)

            def branch(name: str) -> None:
                _run(["git", "checkout", "-q", "main"], cwd=repo)
                _run(["git", "checkout", "-q", "-b", name], cwd=repo)

            def commit(msg: str) -> None:
                _run(["git", "add", "-A"], cwd=repo)
                _run(["git", "commit", "-qm", msg], cwd=repo)

            def run_size() -> subprocess.CompletedProcess[str]:
                return _run(
                    [sys.executable, str(TICKET_BIN), "size", "--issue", "7"],
                    cwd=repo,
                    env=env,
                    check=False,
                )

            branch("small")
            (repo / "coordinator/b.py").write_text(
                "\n".join(str(i) for i in range(1, 41)) + "\n", encoding="utf-8"
            )
            (repo / "evidence/MO-7").mkdir(parents=True, exist_ok=True)
            (repo / "evidence/MO-7/check-proof.md").write_text("new proof\n", encoding="utf-8")
            commit("small")
            res = run_size()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("runtime lines: 40 (guidance 150)", res.stdout)
            self.assertIn("code files: 1 (guidance 3)", res.stdout)
            self.assertIn("evidence/MO-7/check-proof.md present", res.stdout)

            branch("proofonly")
            (repo / "scripts/proof_b.sh").write_text(
                "\n".join(str(i) for i in range(1, 401)) + "\n", encoding="utf-8"
            )
            commit("proofonly")
            res = run_size()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("runtime lines: 0 (guidance 150)", res.stdout)
            self.assertIn("proof lines: 400", res.stdout)
            self.assertIn("evidence/MO-7/check-proof.md missing", res.stdout)

            branch("big")
            (repo / "coordinator/c.py").write_text(
                "\n".join(str(i) for i in range(1, 161)) + "\n", encoding="utf-8"
            )
            commit("big")
            res = run_size()
            # mac-ops cap lifted (Shyam, 2026-12-06): 160 lines is over the guidance, not refused.
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("runtime lines: 160 (guidance 150)", res.stdout)

            branch("edit")
            with open(repo / "tests/test_a.py", "a", encoding="utf-8") as fh:
                fh.write("more\n")
            commit("edit")
            res = run_size()
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("edited an existing proof or test: tests/test_a.py", res.stdout + res.stderr)

            branch("editev")
            with open(repo / "evidence/MO-1/check-proof.md", "a", encoding="utf-8") as fh:
                fh.write("more\n")
            commit("editev")
            res = run_size()
            self.assertNotEqual(res.returncode, 0)
            self.assertIn(
                "edited an existing proof or test: evidence/MO-1/check-proof.md",
                res.stdout + res.stderr,
            )

            branch("move")
            _run(["git", "mv", "coordinator/move_me.py", "coordinator/moved_me.py"], cwd=repo)
            commit("move")
            res = run_size()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("runtime lines: 0 (guidance 150)", res.stdout)

            branch("nobase")
            _run(["git", "update-ref", "-d", "refs/remotes/origin/main"], cwd=repo)
            res = run_size()
            self.assertNotEqual(res.returncode, 0)


class TestRestoredVerdictFailureClass(unittest.TestCase):
    """Restored behavioral cases for lane_driver.failure_class."""

    def test_prose_and_structured_verdict_classification(self) -> None:
        rows = (
            (
                "size",
                "Major: 616 changed lines against a hard 150 cap: runtime 145, the 471-line admission proof script pushes it over.",
            ),
            (
                "size",
                "Major: 176 counted lines against the 150 aggregate, and a fourth runtime file outside the three-file scope.",
            ),
            (
                "proof",
                "Major: Two required cases unproved: two lanes competing for one contract, and a timed-out reservation.",
            ),
            (
                "proof",
                "Major: The proof hashes a body and calls laneStore.apply instead of sending an HMAC-signed save.",
            ),
            (
                "scope",
                "Major: Edits an existing restart proof so the gate passes, which #2689 forbids.",
            ),
            (
                "scope",
                "Major: 379 changed code lines across four files and it edits two proofs #2708 excludes.",
            ),
            (
                "logic",
                "Major: A frozen account still permits a buy when the daily rule is off. Secondary: 161 changed lines over the 150-line cap.",
            ),
            (
                "logic",
                "Major: bot2_service.js:103 reports the pair blocked when Lane 2 is occupied.",
            ),
        )
        for want, text in rows:
            with self.subTest(want=want, text=text[:40]):
                report = f"{text}\n\nCHECK: FAIL {'a' * 40}\nVERDICT: FAIL"
                self.assertEqual(lane_driver.failure_class(report, "ok", {}), want)

        structured = (
            '```json\n{"verdict": "FAIL", "findings": '
            '[{"severity": "minor", "path": "a.py", "line": 1, "text": "150 cap"}]}\n```\nVERDICT: FAIL'
        )
        for report, want in (
            (structured, "minor_only"),
            ("VERDICT: FAIL", "logic"),
            ("fails the same on origin/main\nVERDICT: FAIL", "environment"),
        ):
            with self.subTest(want=want):
                self.assertEqual(lane_driver.failure_class(report, "ok", {}), want)


if __name__ == "__main__":
    unittest.main()
