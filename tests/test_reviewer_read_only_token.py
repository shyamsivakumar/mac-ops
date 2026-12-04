import contextlib, io, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/bin"))
import cli_runner  # noqa: E402
from tests.test_gatekeep_backstop_reviewer import load_coordq  # noqa: E402

KEYCHAIN = "mac-ops-reviewer-gh"
TOKEN = "fixture-read-only-token"
SECURITY = ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN, "-w"]
PR = {"base": {"ref": "main", "sha": "b" * 40}, "user": {"login": "dev"}}


def job(**extra):
    settings = {"key": "MO", "projectId": "fixture", **extra}
    return load_coordq().gate_args(settings, "shyamsivakumar/mac-ops", 1, 2, "a" * 40, "dev", {}, pr=PR)


def security(code, out=""):
    return lambda argv, **kwargs: subprocess.CompletedProcess(argv, code, out, "")


class GateArgs(unittest.TestCase):
    def test_keychain_name_rides_in_gate_trust_only(self):
        args = job(reviewerTokenKeychain=KEYCHAIN)
        self.assertEqual(args["gateTrust"]["tokenKeychain"], KEYCHAIN)
        self.assertNotIn(KEYCHAIN, json.dumps({k: v for k, v in args.items() if k != "gateTrust"}))

    def test_absent_setting_is_none(self):
        self.assertIsNone(job()["gateTrust"]["tokenKeychain"])


class Environment(unittest.TestCase):
    def test_found(self):
        with patch.object(cli_runner.subprocess, "run", side_effect=security(0, TOKEN + "\n")) as run, \
                patch.object(cli_runner.journal, "emit") as emit:
            self.assertEqual(cli_runner.environment(KEYCHAIN, "j"), {"GH_TOKEN": TOKEN})
        self.assertEqual(run.call_args.args[0], SECURITY)
        emit.assert_not_called()

    def test_missing_cases_journal_and_return_empty(self):
        timeout = subprocess.TimeoutExpired(SECURITY, 10)
        for side_effect in (security(44), timeout):
            with patch.object(cli_runner.subprocess, "run", side_effect=side_effect), \
                    patch.object(cli_runner.journal, "emit") as emit:
                self.assertEqual(cli_runner.environment(KEYCHAIN, "j"), {})
            emit.assert_called_once_with("reviewer_token_missing", "cli-runner", job_id="j", keychain=KEYCHAIN)

    def test_no_keychain_skips_security(self):
        with patch.object(cli_runner.subprocess, "run") as run, patch.object(cli_runner.journal, "emit") as emit:
            self.assertEqual(cli_runner.environment(None, "j"), {})
        run.assert_not_called()
        emit.assert_called_once()


class Start(unittest.TestCase):
    def launch(self, code, out=""):
        spawned, captured = {}, io.StringIO()

        async def spawn(*argv, **kwargs):
            spawned.update(kwargs["env"])

            async def communicate(data=None):
                return (b"review text\nVERDICT: PASS\n", b"")

            return SimpleNamespace(communicate=communicate, returncode=0, pid=4242)

        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as scratch:
            checkout = Path(scratch) / "checkout"
            checkout.mkdir()

            @contextlib.contextmanager
            def fake_checkout(*args):
                yield str(checkout), {"PATH": "/usr/bin:/bin", "TMPDIR": scratch}

            runner = cli_runner.CliRunner("codex", "/unused", home, included_only=True)
            with patch.dict(os.environ, {}, clear=False), patch.object(cli_runner, "_checkout", fake_checkout), \
                    patch.object(cli_runner.subprocess, "run", side_effect=security(code, out)) as run, \
                    patch.object(cli_runner.journal, "emit") as emit, patch.object(cli_runner.os, "killpg"), \
                    patch.object(cli_runner.asyncio, "create_subprocess_exec", spawn), \
                    contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                for name in ("GH_TOKEN", "GITHUB_TOKEN"):
                    os.environ.pop(name, None)
                result = runner.start(job(reviewerTokenKeychain=KEYCHAIN))
                self.assertNotIn("GH_TOKEN", os.environ)
        return result, spawned, captured.getvalue(), run, emit

    def test_token_reaches_child_env_only(self):
        (code, reply), spawned, output, run, emit = self.launch(0, TOKEN + "\n")
        self.assertEqual(code, 0)
        self.assertEqual(spawned["GH_TOKEN"], TOKEN)
        self.assertEqual(run.call_args.args[0], SECURITY)
        for seen in (output, reply, repr(emit.call_args_list)):
            self.assertNotIn(TOKEN, seen)

    def test_missing_item_runs_without_token(self):
        (code, _), spawned, _, _, emit = self.launch(44)
        self.assertEqual(code, 0)
        self.assertNotIn("GH_TOKEN", spawned)
        self.assertEqual(emit.call_args.args[0], "reviewer_token_missing")


if __name__ == "__main__":
    unittest.main()
