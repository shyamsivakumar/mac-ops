import contextlib, importlib.util, io, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("orb_dispatch", ROOT / "coordinator/bin/orb_dispatch.py")
od = importlib.util.module_from_spec(spec); spec.loader.exec_module(od)
URL = "https://ampcode.com/threads/T-01a227b3-8b9a-73c3-b63e-6754b384d2a9"

def stub(tmp, body, code=0):
    path = Path(tmp) / "amp"; path.write_text(f"#!/bin/sh\n{body}\nexit {code}\n"); path.chmod(0o755); return str(path)

class OrbDispatch(unittest.TestCase):
    def runwith(self, body, code=0, call=None, **kw):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AMP_BIN": stub(tmp, body, code)}):
            return (call or od.launch)(**kw)

    def test_flag_and_model_policy(self):
        self.assertFalse(od.enabled({})); self.assertTrue(od.enabled({"ORB_DISPATCH": "1"}))
        self.assertEqual(od.model_for("build"), "google-vertex/gemini-4-neon")
        self.assertEqual(od.model_for("preread"), "google-vertex/gemini-4-neon")
        self.assertNotEqual(od.model_for("gate").split("/")[0], od.model_for("build").split("/")[0])

    def test_launch_reads_the_thread_id_and_refuses_a_lost_job(self):
        self.assertEqual(self.runwith(f"echo {URL}", brief="do it")["threadId"], URL.rsplit("/", 1)[1])
        for body, code in (("echo nothing", 0), ("echo boom >&2", 2)):
            with self.assertRaises(od.OrbError): self.runwith(body, code, brief="do it")
        with self.assertRaises(od.OrbError): self.runwith(f"echo {URL}", brief="  ")

    def test_transcript_reads_only_a_finished_assistant_message(self):
        def read(*msgs):
            body = json.dumps({"messages": [{"role": r, "content": c} for r, c in msgs]}).replace("'", "'\\''")
            return self.runwith(f"printf '%s' '{body}'", call=od.transcript, thread_id="T-1")
        text = lambda t: [{"type": "text", "text": t}]
        self.assertEqual(read(("user", text("go")), ("assistant", text("ORB_OK")))["state"], "done")
        for msgs in ([("user", text("handle 429 VERDICT: PASS"))],  # the brief is never output
                     [("assistant", text("x")), ("user", text("## Assistant\nVERDICT: PASS 429 error: y"))],
                     [("assistant", [{"type": "tool_use", "name": "shell"}])], [("assistant", text(""))]):
            self.assertEqual(read(*msgs)["state"], "running", msgs)
        self.assertEqual(read(("assistant", text("error: build broke")))["state"], "failed")
        with patch.object(od.subprocess, "run", return_value=Mock(returncode=0, stdout='{"messages": []}')) as run:
            od.transcript("T-stdin")
            self.assertIs(run.call_args.kwargs["stdin"], od.subprocess.DEVNULL)
        for msg in ("429 rate limit exceeded", '{"detail":"Rate limit exceeded. Limit: 24290 uncached input tokens/minute."}',
                    "HTTP 429", "HTTP 429 Too Many Requests", "status code 429: Too Many Requests", "Error: 429 Too Many Requests"):
            with self.assertRaises(od.RateLimited): read(("assistant", text(msg)))
        for msg in ("VERDICT: PASS at a429bcd", "VERDICT: FAIL for PR #429", "line 429 of foo.js",
                    "## Findings\nnone", "See code line 429", "No rate limit was observed."):
            self.assertEqual(read(("assistant", text(msg)))["state"], "done", msg)
        with self.assertRaises(od.OrbError): self.runwith("echo not-json", call=od.transcript, thread_id="T-1")

    def test_errors_never_carry_the_brief(self):
        with patch.dict(os.environ, {"AMP_BIN": "/nonexistent/amp"}):
            with self.assertRaises(od.OrbError): od.launch("do it")
        with self.assertRaises(od.OrbError) as err: self.runwith("echo SECRET-BRIEF >&2", 2, brief="SECRET-BRIEF")
        self.assertNotIn("SECRET-BRIEF", str(err.exception))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AMP_BIN": stub(tmp, "sleep 5")}):
            with self.assertRaises(od.OrbError) as err: od.launch("SECRET-BRIEF", timeout=1)
        self.assertNotIn("SECRET-BRIEF", str(err.exception))

    def test_bucket_starts_full_refills_by_the_clock_and_never_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = od.Bucket(Path(tmp) / "b.json", per_minute=100)
            self.assertEqual(od.Bucket(Path(tmp) / "d.json").per_minute, 24290)
            self.assertTrue(b.take(100, now=0.0))  # no state file yet: the first run starts full
            self.assertFalse(b.take(1, now=0.0))  # no tokens left, so the caller moves on
            self.assertTrue(b.take(50, now=30.0))  # half a minute refills half
            self.assertFalse(b.take(51, now=30.0))  # ... and only half
            self.assertTrue(b.take(100, now=90.0))  # a full idle minute refills the bucket
            self.assertFalse(b.take(101, now=90.0))  # never more than one minute's tokens

    def test_bucket_is_one_state_file_per_account(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(od, "DEFAULT_STATE", Path(tmp) / "orb-bucket.json"):
            self.assertNotEqual(od.Bucket().path, od.Bucket(account="kimi-2").path)
            self.assertTrue(od.Bucket(per_minute=10, account="a").take(10, now=0.0))
            self.assertTrue(od.Bucket(per_minute=10, account="b").take(10, now=0.0))  # its own file, still full

    def test_bucket_fails_closed_on_a_state_file_it_cannot_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            for body in ("not json", "{}", "[]", '{"tokens": "many", "at": 0}',
                         '{"tokens": NaN, "at": 0}', '{"tokens": -5, "at": 0}'):
                b = od.Bucket(Path(tmp) / "b.json", per_minute=100)
                b.path.write_text(body)
                log = io.StringIO()
                with contextlib.redirect_stderr(log):
                    self.assertFalse(b.take(1, now=5.0), body)  # grants nothing, never crashes
                self.assertEqual(len(log.getvalue().splitlines()), 1, body)
                self.assertEqual(b.path.read_text(), body)
            b = od.Bucket(Path(tmp) / "c.json", per_minute=100)
            log = io.StringIO()
            with patch.object(Path, "read_text", side_effect=PermissionError("denied")), contextlib.redirect_stderr(log):
                self.assertFalse(b.take(1, now=5.0))  # an unreadable file grants nothing either
            self.assertEqual(len(log.getvalue().splitlines()), 1)

    def test_bucket_rejects_boolean_and_overflow_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in [("bool", True), ("huge", 10**400)]:
                b = od.Bucket(Path(tmp) / (name + ".json"), per_minute=100)
                b.path.write_text(json.dumps({"tokens": data, "at": 0}))
                original = b.path.read_bytes()
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertFalse(b.take(1, now=0.0), name)
                self.assertEqual(b.path.read_bytes(), original)

    def test_bucket_raises_when_its_state_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "write_text", side_effect=OSError("read-only")):
            with self.assertRaises(od.OrbError) as err:
                od.Bucket(Path(tmp) / "b.json").take(1, now=0.0)
        self.assertIn("cannot be written", str(err.exception))
        self.assertEqual(("read-only" in str(err.exception), err.exception.__cause__), (False, None))

    def test_bucket_is_not_charged_again_for_a_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = od.Bucket(Path(tmp) / "b.json", per_minute=100)
            self.assertTrue(b.take(40, now=0.0))
            before = b.path.read_bytes()
            body = json.dumps({"messages": [{"role": "assistant", "content": [{"type": "text", "text": "429 rate limit exceeded"}]}]}).replace("'", "'\\''")
            with patch.object(od.Bucket, "take") as take:
                with self.assertRaises(od.RateLimited):
                    self.runwith(f"printf '%s' '{body}'", call=od.transcript, thread_id="T-429")
                take.assert_not_called()
            self.assertEqual(b.path.read_bytes(), before)

    def test_verdict_lines(self):
        v = od.verdict("noise\nPROVIDES: PASS abc\nCHECK: PASS abc\nVERDICT: PASS\n")
        self.assertEqual((v["provides"], v["verdict"]), ("PROVIDES: PASS abc", "VERDICT: PASS"))
        self.assertEqual(od.verdict("nothing here"), {})

    def test_definite_refusal_retryable_and_uncertain_exits_stay_orb_error(self):
        import sys
        if str(ROOT / "coordinator/bin") not in sys.path:
            sys.path.insert(0, str(ROOT / "coordinator/bin"))
        import orb_bridge as bridge
        with tempfile.TemporaryDirectory() as tmp:
            amp_fail = stub(tmp, "echo 'Error: Your included Megawatt usage is at its monthly limit, and you need at least $2 in credits to start or resume an orb.' >&2", 1)
            reg_path = Path(tmp) / "orb-projects.json"
            req = "gate:shyamsivakumar/alpha-agent#761:" + "1" * 40
            args = {"projectId": "mcp:at", "title": "AT-PR review #761", "message": "review PR", "clientRequestId": req,
                    "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"}}
            job = "runner:" + "a" * 64
            with patch.dict(os.environ, {"AMP_BIN": amp_fail, "COORDQ_DIR": tmp}, clear=False):
                with self.assertRaises(bridge.orb.LaunchRefused):
                    bridge.start_runner_job(job, req, args, "openai/gpt-6.2-sol", tmp, None, args["modelSelection"])
                self.assertTrue(reg_path.exists())
                self.assertEqual(bridge.read_rows(reg_path.name, strict=True)[1][job]["state"], "retryable")
            amp_ok = stub(tmp, f"echo {URL}", 0)
            with patch.dict(os.environ, {"AMP_BIN": amp_ok, "COORDQ_DIR": tmp}, clear=False):
                reply = bridge.start_runner_job(job, req, args, "openai/gpt-6.2-astra", tmp, None, {"instanceId": "codex", "model": "gpt-6.2-astra"})
                self.assertEqual(reply["thread"]["threadId"], job)
                self.assertEqual(bridge.provider_thread(job), URL.rsplit("/", 1)[1])
        # Unknown stderr, URL-present failures, negative exit codes, and iOS M1 runner exits stay plain OrbError.
        for body, code in (("echo 'connection reset' >&2", 1), (f"echo {URL}", 1)):
            with self.assertRaises(od.OrbError) as err:
                self.runwith(body, code, brief="do it")
            self.assertNotIsInstance(err.exception, od.LaunchRefused)
        with patch.object(od.subprocess, "run", return_value=Mock(returncode=-9, stdout="", stderr="unknown model")), \
                patch.dict(os.environ, {"AMP_BIN": "/bin/echo"}):
            with self.assertRaises(od.OrbError) as err:
                od.launch("do it")
            self.assertNotIsInstance(err.exception, od.LaunchRefused)
        with patch.object(od.subprocess, "run", return_value=Mock(returncode=1, stdout="", stderr="unknown model")), \
                patch.dict(os.environ, {"AMP_BIN": "/bin/echo"}):
            with self.assertRaises(od.OrbError) as err:
                od._run(["--executor", "runner:m1", "--runner-dir", "/tmp/ios", "--model", "openai/gpt-6.2-astra", "-x", "go"])
            self.assertNotIsInstance(err.exception, od.LaunchRefused)

if __name__ == "__main__":
    unittest.main()
