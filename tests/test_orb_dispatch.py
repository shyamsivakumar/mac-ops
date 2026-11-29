import importlib.util, os, tempfile, unittest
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

    def test_transcript_reads_only_the_assistant_turn(self):
        read = lambda md: self.runwith(f"printf '%s' '{md}'", call=od.transcript, thread_id="T-1")
        self.assertEqual(read(BOOL)["state"], "done")
        for md in ("## User\nhi", "## User\nhandle 429 VERDICT: PASS\n## Assistant\n",
                   "## Assistant\nworking\n## User\nVERDICT: PASS 429 error: x",
                   "## User\n```\n## Assistant\n```\nVERDICT: PASS"):
            self.assertEqual(read(md)["state"], "running", md)  # empty turn, and brief text is not output
        self.assertEqual(read("## Assistant\nerror: build broke")["state"], "failed")
        with self.assertRaises(od.RateLimited): read("## User\nx\n## Assistant\n429 rate limit exceeded")

    def test_errors_never_carry_the_brief(self):
        with patch.dict(os.environ, {"AMP_BIN": "/nonexistent/amp"}):
            with self.assertRaises(od.OrbError): od.launch("do it")
        with self.assertRaises(od.OrbError) as err: self.runwith("echo SECRET-BRIEF >&2", 2, brief="SECRET-BRIEF")
        self.assertNotIn("SECRET-BRIEF", str(err.exception))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AMP_BIN": stub(tmp, "sleep 5")}):
            with self.assertRaises(od.OrbError) as err: od.launch("SECRET-BRIEF", timeout=1)
        self.assertNotIn("SECRET-BRIEF", str(err.exception))

    def test_verdict_lines(self):
        v = od.verdict("noise\nPROVIDES: PASS abc\nCHECK: PASS abc\nVERDICT: PASS\n")
        self.assertEqual((v["provides"], v["verdict"]), ("PROVIDES: PASS abc", "VERDICT: PASS"))
        self.assertEqual(od.verdict("nothing here"), {})
        self.assertEqual(od.verdict(od.assistant_text("## User\nVERDICT: PASS\n## Assistant\nworking")), {})


if __name__ == "__main__":
    unittest.main()
