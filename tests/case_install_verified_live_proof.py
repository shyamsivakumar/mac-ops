"""The live Coordinator runs the newest harness (Shyam, 2026-12-02): every installed file is compared with what
main renders, the journal records main sha and installed sha, and t56 reloads at idle and says its version."""
import json, os, shutil, subprocess, tempfile, unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which("bun")
inst = SourceFileLoader("install_verify", str(ROOT / "install_coordinator.py")).load_module()


def coordinator_labels():
    return {
        label for data, _ in inst.render_plists(ROOT, ROOT)
        if (label := inst.plist_label(data)) and label.startswith("dev.coordinator.")
    }


def fake_launchctl(loaded, disabled=(), **overrides):
    list_output = "PID\tStatus\tLabel\n" + "".join(f"-\t0\t{label}\n" for label in sorted(loaded))
    disabled_output = "\ndisabled services = {\n" + "".join(
        f'\t"{label}" => disabled\n' for label in sorted(disabled)
    ) + "\t}\n"
    responses = {"list": list_output, "print-disabled": disabled_output, **overrides}
    run = subprocess.run

    def dispatch(argv, *args, **kwargs):
        if argv[0] != "launchctl":
            return run(argv, *args, **kwargs)
        response = responses[argv[1]]
        if isinstance(response, Exception):
            raise response
        return subprocess.CompletedProcess(argv, 0, stdout=response, stderr="")

    return mock.patch.object(inst.subprocess, "run", side_effect=dispatch)


def setUpModule():
    for patch in (mock.patch.object(inst, "require_real_home"), fake_launchctl(coordinator_labels())):
        patch.start()
        unittest.addModuleCleanup(patch.stop)


class VerifyInstalledFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()  # /var is a symlink on macOS; the installer refuses symlinked parents
        env = mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.home / "journal")}); env.start(); self.addCleanup(env.stop)
        self.receipt = self.home / ".local/state/mac-ops" / inst.RECEIPT_NAME
        self.receipt.parent.mkdir(parents=True)
        self.receipt.write_text(json.dumps({"source_sha": "old"}))
        self.session = None

    def run_verify(self, checkout=ROOT, *, fetch=False):
        main_ref = "refs/remotes/origin/main" if fetch else "HEAD"
        return inst.verify(checkout, self.home, self.home / "coordinator", main_ref=main_ref,
                           fetch=fetch, session=lambda h: self.session)

    def write_matching_install(self, checkout=ROOT):
        for target, data, mode in inst.changes(checkout, self.home, self.home / "coordinator"):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)

    def rows(self):
        rows = [json.loads(l) for f in (self.home / "journal").glob("*.jsonl") for l in f.read_text().splitlines()]
        return [{**r, **r["data"]} for r in rows]

    def test_differing_install_is_reported_with_the_old_installed_sha(self):
        result = self.run_verify()
        self.assertFalse(result["match"]); self.assertTrue(result["differ"]); self.assertEqual(result["installed_sha"], "old")
        row = self.rows()[-1]
        self.assertEqual((row["event"], row["match"], row["installed_sha"]), ("install_verified", False, "old"))

    def test_matching_install_records_main_as_the_installed_sha(self):
        self.write_matching_install()
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        result = self.run_verify()
        self.assertEqual((result["match"], result["differ"], result["installed_sha"]), (True, [], head))
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual(receipt["verified_sha"], head)
        row = self.rows()[-1]
        self.assertEqual((row["main_sha"], row["installed_sha"], row["match"]), (head, head, True))


    def test_preserved_local_diff_prevents_verification(self):
        self.write_matching_install()
        target = self.home / ".pi/agent-coordinator/coordinator.sb"
        target.write_bytes(target.read_bytes() + b"\n")
        with mock.patch.object(inst, "MODS_DIR", ".pi/agent-coordinator"):
            result = self.run_verify()
        self.assertEqual(result["kept_local"], [str(target)])
        self.assertEqual((result["match"], result["differ"], result["installed_sha"]),
                         (False, [str(target)], "old"))
        self.assertEqual(json.loads(self.receipt.read_text()), {"source_sha": "old"})

    def test_dirty_checkout_cannot_supply_expected_install_bytes(self):
        origin = self.home / "origin.git"
        checkout = self.home / "checkout"
        subprocess.run(["git", "clone", "--quiet", "--bare", "--shared", "--template=", str(ROOT), origin],
                       check=True, timeout=30)
        subprocess.run(["git", "-C", origin, "update-ref", "refs/heads/main", "HEAD"],
                       check=True, timeout=30)
        subprocess.run(["git", "clone", "--quiet", "--shared", "--template=", "--branch", "main", origin, checkout],
                       check=True, timeout=30)
        self.write_matching_install(checkout)
        source = checkout / "coordinator/config/AGENT-RULES.md"
        target = self.home / ".coordinator/AGENT-RULES.md"
        committed = target.read_bytes()
        local = committed + b"\nlocal edit\n"
        source.write_bytes(local)
        target.write_bytes(local)

        result = self.run_verify(checkout, fetch=True)
        self.assertEqual((result["match"], result["differ"], result["installed_sha"]),
                         (False, [str(target)], "old"))
        self.assertEqual(json.loads(self.receipt.read_text()), {"source_sha": "old"})
        target.write_bytes(committed)
        self.assertTrue(self.run_verify(checkout, fetch=True)["match"])

    def test_session_behind_is_recorded_not_acted_on(self):
        rules = self.home / ".pi/agent-coordinator/extensions/coordinator.ts"; rules.parent.mkdir(parents=True)
        rules.write_text("old"); os.utime(rules, (1000, 1000))
        self.session = {"terminal": "t56", "pid": 1, "started": 2000.0}
        self.assertFalse(self.run_verify()["coordinator_session"]["behind"])
        rules.write_text("new")  # installed after the session started
        live = self.run_verify()["coordinator_session"]
        self.assertEqual((live["behind"], live["newer"]), (True, ["extensions/coordinator.ts"]))
        self.assertIs(self.rows()[-1]["session_behind"], True)

    def test_verify_never_signals_or_reloads_the_session(self):
        src = (ROOT / "install_coordinator.py").read_text()
        body = src[src.index("def coordinator_session"):src.index("def flatten_keys")]
        for word in ("kill", "sendUserMessage", "harness-reload", "herdr", "t3_thread_send"):
            self.assertNotIn(word, body)


class VerifyJobs(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.runtime = self.home / "coordinator"
        self.holds = self.home / ".coordinator/job-holds.json"
        self.receipt = self.home / ".local/state/mac-ops" / inst.RECEIPT_NAME
        self.receipt.parent.mkdir(parents=True)
        self.receipt.write_text(json.dumps({"source_sha": "old", "verified_sha": "last-verified"}))
        env = mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.home / "journal")})
        env.start()
        self.addCleanup(env.stop)
        for target, data, mode in inst.changes(ROOT, self.home, self.runtime):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)
        self.labels = coordinator_labels()
        self.tick = "dev.coordinator.tick"

    def verify(self):
        return inst.verify(ROOT, self.home, self.runtime, main_ref="HEAD", fetch=False, session=lambda _: None)

    def journal_row(self):
        journal, = (self.home / "journal").glob("*.jsonl")
        return json.loads(journal.read_text().splitlines()[-1])

    def test_disabled_job_requires_hold(self):
        with fake_launchctl(self.labels - {self.tick}, disabled={self.tick}):
            result = self.verify()
            self.assertFalse(result["jobs_ok"])
            self.assertFalse(result["match"])
            self.assertEqual(result["jobs"][self.tick],
                             {"loaded": False, "disabled": True, "held": False, "retired": False})
            self.assertEqual(result["installed_basis"], "measured")
            self.assertEqual(result["installed_sha"], result["main_sha"])
            self.assertEqual(json.loads(self.receipt.read_text())["verified_sha"], "last-verified")
            row = self.journal_row()
            self.assertEqual(row["event"], "install_verified")
            self.assertEqual(row["data"]["jobs_bad"], {"count": 1, "labels": [self.tick]})

            self.holds.write_text(json.dumps({self.tick: {"reason": "paused for proof"}}))
            held = self.verify()
            self.assertTrue(held["jobs"][self.tick]["held"])
            self.assertTrue(held["jobs_ok"])
            self.assertTrue(held["match"])
            self.assertEqual(self.journal_row()["data"]["jobs_bad"], {"count": 0, "labels": []})

    def test_multiple_job_labels_include_unloaded_and_retired(self):
        lanes = "dev.coordinator.lanes"
        retired = inst.RETIRED_JOBS[0]
        with fake_launchctl((self.labels - {lanes}) | {retired}, disabled={self.tick}):
            result = self.verify()
        self.assertFalse(result["match"])
        self.assertEqual(result["jobs"][retired],
                         {"loaded": True, "disabled": False, "held": False, "retired": True})
        self.assertEqual(result["jobs"][lanes]["loaded"], False)
        self.assertTrue(result["jobs"][self.tick]["loaded"])
        self.assertEqual(result["jobs_bad"], {"count": 3, "labels": sorted([lanes, retired, self.tick])})
        with fake_launchctl(self.labels, disabled={retired}):
            self.assertTrue(self.verify()["match"])

    def test_launchctl_read_errors_fail_closed(self):
        cases = (
            ("list", FileNotFoundError("launchctl missing"), "launchctl missing", None),
            ("list", "missing header\n", "invalid output", None),
            ("print-disabled", subprocess.CalledProcessError(1, [], stderr="cannot read domain"),
             "cannot read domain", True),
            ("print-disabled", subprocess.TimeoutExpired(["launchctl", "print-disabled"], 15),
             "timed out", True),
            ("print-disabled", 'disabled services = {\n"dev.coordinator.tick" => unknown\n}',
             "invalid output", True),
        )
        for command, response, detail, loaded in cases:
            with self.subTest(command=command, detail=detail), fake_launchctl(self.labels, **{command: response}):
                result = self.verify()
                self.assertFalse(result["jobs_ok"])
                self.assertFalse(result["match"])
                self.assertIn(detail, result["jobs_error"])
                self.assertIs(result["jobs"][self.tick]["loaded"], loaded)
                self.assertIsNone(result["jobs"][self.tick]["disabled"])
                self.assertIn(self.tick, self.journal_row()["data"]["jobs_bad"]["labels"])

    def test_malformed_holds_cannot_excuse_a_job(self):
        self.holds.write_text(json.dumps({self.tick: {"reason": None}}))
        result = self.verify()
        self.assertFalse(result["match"])
        self.assertFalse(result["jobs_ok"])
        self.assertIn("Invalid job holds", result["jobs_error"])
        self.assertIsNone(result["jobs"][self.tick]["held"])

    def test_file_difference_uses_receipt_even_when_jobs_match(self):
        (self.home / ".coordinator/AGENT-RULES.md").unlink()
        result = self.verify()
        self.assertTrue(result["jobs_ok"])
        self.assertFalse(result["match"])
        self.assertEqual(result["installed_basis"], "receipt")
        self.assertEqual(result["installed_sha"], "last-verified")


if __name__ == "__main__":
    unittest.main()
