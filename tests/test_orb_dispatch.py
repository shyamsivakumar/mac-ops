import importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("orb_dispatch", ROOT / "coordinator/bin/orb_dispatch.py")
od = importlib.util.module_from_spec(spec); spec.loader.exec_module(od)
URL = "https://ampcode.com/threads/T-01a227b3-8b9a-73c3-b63e-6754b384d2a9"
BOOL = "## Assistant\n\nORB_OK\n"


def stub(tmp, body, code=0):
    path = Path(tmp) / "amp"; path.write_text(f"#!/bin/sh\n{body}\nexit {code}\n"); path.chmod(0o755); return str(path)


class OrbDispatch(unittest.TestCase):
    def runwith(self, body, code=0, call=None, **kw):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AMP_BIN": stub(tmp, body, code)}):
            return (call or od.launch)(**kw)

    def test_flag_and_model_policy(self):
        self.assertFalse(od.enabled({})); self.assertTrue(od.enabled({"ORB_DISPATCH": "1"}))
        self.assertEqual(od.model_for("build"), "morph/morph-dsv41flash")
        self.assertEqual(od.model_for("preread"), "morph/morph-kimik31")
        self.assertNotEqual(od.model_for("gate").split("/")[0], od.model_for("build").split("/")[0])

    def test_launch_reads_the_thread_id_and_refuses_a_lost_job(self):
        self.assertEqual(self.runwith(f"echo {URL}", brief="do it")["threadId"], URL.rsplit("/", 1)[1])
        for body, code in (("echo nothing", 0), ("echo boom >&2", 2)):
            with self.assertRaises(od.OrbError): self.runwith(body, code, brief="do it")
        with self.assertRaises(od.OrbError): self.runwith(f"echo {URL}", brief="  ")

    def test_transcript_states_and_429(self):
        self.assertEqual(self.runwith(f"printf '%s' '{BOOL}'", call=od.transcript, thread_id="T-1")["state"], "done")
        self.assertEqual(self.runwith("printf '## User\\nhi'", call=od.transcript, thread_id="T-1")["state"], "running")
        with self.assertRaises(od.RateLimited):
            self.runwith("printf '429 rate limit exceeded'", call=od.transcript, thread_id="T-1")

    def test_verdict_lines(self):
        v = od.verdict("noise\nPROVIDES: PASS abc\nCHECK: PASS abc\nVERDICT: PASS\n")
        self.assertEqual((v["provides"], v["verdict"]), ("PROVIDES: PASS abc", "VERDICT: PASS"))
        self.assertEqual(od.verdict("nothing here"), {})

    def test_bucket_refills_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = od.Bucket(Path(tmp) / "b.json", per_minute=100)
            self.assertTrue(b.take(80, now=0.0)); self.assertFalse(b.take(80, now=1.0))
            self.assertTrue(b.take(80, now=60.0))  # a full minute refills the bucket
            broken = od.Bucket(Path(tmp) / "x" / "b.json")
            broken.path.parent.mkdir(); broken.path.write_text("not json")
            with patch("sys.stderr"):
                self.assertFalse(broken.take(100, now=5.0))  # a corrupt file fails closed


if __name__ == "__main__":
    unittest.main()
