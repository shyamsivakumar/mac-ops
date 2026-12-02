"""The live Coordinator runs the newest harness (Shyam, 2026-12-02): every installed file is compared with what
main renders, the journal records main sha and installed sha, and t56 reloads at idle and says its version."""
import json, os, shutil, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which("bun")
inst = SourceFileLoader("install_verify", str(ROOT / "install_coordinator.py")).load_module()


class VerifyInstalledFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()  # /var is a symlink on macOS; the installer refuses symlinked parents
        env = mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.home / "journal")}); env.start(); self.addCleanup(env.stop)
        (self.home / ".local/state/mac-ops").mkdir(parents=True)
        (self.home / ".local/state/mac-ops" / inst.RECEIPT_NAME).write_text(json.dumps({"source_sha": "old"}))
        self.session = None

    def run_verify(self):
        return inst.verify(ROOT, self.home, self.home / "coordinator", main_ref="HEAD", fetch=False, session=lambda h: self.session)

    def rows(self):
        rows = [json.loads(l) for f in (self.home / "journal").glob("*.jsonl") for l in f.read_text().splitlines()]
        return [{**r, **r["data"]} for r in rows]

    def test_differing_install_is_reported_with_the_old_installed_sha(self):
        result = self.run_verify()
        self.assertFalse(result["match"]); self.assertTrue(result["differ"]); self.assertEqual(result["installed_sha"], "old")
        row = self.rows()[-1]
        self.assertEqual((row["event"], row["match"], row["installed_sha"]), ("install_verified", False, "old"))

    def test_matching_install_records_main_as_the_installed_sha(self):
        for target, data, mode in inst.changes(ROOT, self.home, self.home / "coordinator"):
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(data); target.chmod(mode)
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        result = self.run_verify()
        self.assertEqual((result["match"], result["differ"], result["installed_sha"]), (True, [], head))
        receipt = json.loads((self.home / ".local/state/mac-ops" / inst.RECEIPT_NAME).read_text())
        self.assertEqual(receipt["verified_sha"], head)
        row = self.rows()[-1]
        self.assertEqual((row["main_sha"], row["installed_sha"], row["match"]), (head, head, True))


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


if __name__ == "__main__":
    unittest.main()
