"""The live Coordinator runs the newest harness (Shyam, 2026-12-02): every installed file is compared with what
main renders, the journal records main sha and installed sha, and t56 reloads at idle and says its version."""
import json, os, shutil, subprocess, tempfile, unittest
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


if __name__ == "__main__":
    unittest.main()
