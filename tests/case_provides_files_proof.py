import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_pure_revert_scope_proof as revert_proof
from tests.test_close_check import close_check

REPO = "shyamsivakumar/mac-ops"
PROOF = "evidence/MO-1562/check-proof.md"
CLAIMS = """## Provides
- Add `src/new.py` and keep `src/gone.py`.
- Preserve `docs/keep.md`, `Makefile`, and `./run-proof`.
- `./src/new.py` is also used by the proof.
"""
NON_PATHS = """## Provides
- `coordq.scope_gate` reports `CHECK: PASS` after `python3 tests/probe.py` exits.
- It accepts `https://example.test/source.py` and describes `src/` and `src/*.py`.
- `gh pr close` accepts `-R/--repo` and `-c/--comment` for `owner/repo` off `origin/main`.
- `bin/coordq status 1` records pass/fail (`pass/fail`) in `providers-blocked.json`.
- Read `lanes-ledger.json` and keep `selftest.py`'s rule.
- Delete `src/gone.py` and `src/old.py`. `src/legacy.py` is removed.
<!-- `private/example.py` -->
~~~text
`fixtures/example.py`
~~~
## Proof
Run `tests/another.py`.
"""


class ProvidesFilesProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.repo = Path(scratch.name)
        cls.git("init", "-q")
        for name in ("src/app.py", "src/gone.py", "docs/keep.md", "Makefile", "run-proof", PROOF):
            path = cls.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("example\n")
        cls.base = cls.commit("base")
        (cls.repo / "src/app.py").write_text("change\n")
        (cls.repo / "src/gone.py").unlink()
        (cls.repo / PROOF).write_text("checks: passed\n")
        cls.missing = cls.commit("missing")
        for name in ("src/gone.py", "src/new.py"):
            (cls.repo / name).write_text("example\n")
        cls.complete = cls.commit("complete")

    @classmethod
    def git(cls, *args):
        return subprocess.check_output(["git", "-C", str(cls.repo), *args], text=True, timeout=15)

    @classmethod
    def commit(cls, message):
        cls.git("add", "-A")
        cls.git("-c", "user.name=Proof", "-c", "user.email=proof@example.test",
                "commit", "-qm", message)
        return cls.git("rev-parse", "HEAD").strip()

    def scope(self, head, claims, tree_error=None):
        check = close_check()
        files = self.git("diff", "--name-only", "--no-renames", self.base, head).splitlines()
        body = ("## Scope\nIn: src/, `docs/keep.md`, `docs/required.md`\n- Code writes `providers-blocked.json` at runtime.\n\n" + claims)

        def github(args):
            if args[:2] == ["pr", "view"]:
                return {"headRefOid": head, "mergeCommit": {"oid": self.complete},
                        "body": "Refs #1562", "changedFiles": len(files)}
            if args[:2] == ["issue", "view"]:
                return {"title": "MO-1521 · Provides files", "body": body}
            if args == ["api", f"repos/{REPO}/pulls/1562/files?per_page=100&page=1"]:
                return [{"filename": name} for name in files]
            if args == ["api", f"repos/{REPO}/git/trees/{head}?recursive=1"]:
                if tree_error == "timeout":
                    raise RuntimeError("GitHub tree read timed out")
                if tree_error == "malformed":
                    return {"truncated": False, "tree": [{"type": "blob"}]}
                entries = []
                for row in self.git("ls-tree", "-rz", head).split("\0"):
                    if row:
                        meta, path = row.split("\t", 1)
                        mode, kind, sha = meta.split()
                        entries.append({"mode": mode, "type": kind, "sha": sha, "path": path})
                return {"truncated": False, "tree": entries}
            self.fail(f"Unexpected GitHub read: {args}")

        def read(path, ref):
            return ("found", self.git("show", f"{ref}:{path}")) if path == PROOF else ("missing", None)

        with patch.object(check, "gh_json", side_effect=github) as api:
            result = check.run_check(REPO, 1562, reader=read)
        return result["items"][0], api

    def test_refuses_each_missing_file_at_the_head(self):
        item, _ = self.scope(self.missing, CLAIMS)
        self.assertEqual(item["status"], "fail", item)
        self.assertEqual(item["detail"], "missing Provides files at the PR head: src/gone.py, src/new.py")
        print(f"Missing files scope {item['status']}: {item['detail']}", flush=True)

    def test_accepts_provided_files_at_the_head(self):
        item, api = self.scope(self.complete, CLAIMS)
        self.assertEqual(item["status"], "pass", item)
        api.assert_any_call(["api", f"repos/{REPO}/git/trees/{self.complete}?recursive=1"])
        print(f"Complete files scope {item['status']}: {item['detail']}", flush=True)

    def test_no_file_claims_keep_the_existing_scope_result(self):
        item, api = self.scope(self.missing, NON_PATHS)
        self.assertEqual(item["status"], "pass", item)
        self.assertFalse(any("/git/trees/" in call.args[0][1] for call in api.call_args_list))
        print(f"Pathless Provides scope {item['status']}: {item['detail']}", flush=True)

    def test_commands_extensions_and_refs_do_not_name_files(self):
        examples = {
            "commands": "`coordinator/bin/ticket rescope`, `coordinator/bin/coordq dispatch`, "
                        "`scripts/mac_ops_fast_check.py --quick`, `./scripts/check.sh --quick`",
            "extensions": "`.py`, `.jsonl`",
            "refs": "`origin/main`, `mo/agent-check`, `shyamsivakumar/mac-ops`, `pass/fail`, `p95/p99`",
        }
        for kind, code in examples.items():
            with self.subTest(kind=kind):
                item, api = self.scope(self.missing, f"## Provides\nUses {code}.")
                self.assertEqual(item["status"], "pass", item)
                self.assertFalse(any("/git/trees/" in call.args[0][1] for call in api.call_args_list))
                print(f"{kind} scope {item['status']}: no tree lookup", flush=True)

    def test_bare_filename_can_match_a_tracked_file_in_a_subdirectory(self):
        item, api = self.scope(self.missing, "## Provides\nPreserve `keep.md`.")
        self.assertEqual(item["status"], "pass", item)
        api.assert_any_call(["api", f"repos/{REPO}/git/trees/{self.missing}?recursive=1"])
        print(f"Nested basename scope {item['status']}: docs/keep.md exists", flush=True)

    def test_repository_paths_and_external_references(self):
        claims = """## Provides
- `keep.md` stays available and `required.md` is added.
- Logs are written to `loop/ticks.log` and `loop/decisions.md`.
- Publish `docs/new.md` and `./new-folder/check.rs`.
"""
        item, _ = self.scope(self.missing, claims)
        self.assertEqual(item["status"], "fail", item)
        self.assertEqual(item["detail"], "missing Provides files at the PR head: docs/new.md, new-folder/check.rs, required.md")
        print(f"Mixed references scope {item['status']}: {item['detail']}", flush=True)

    def test_unreadable_tree_is_unknown(self):
        for error in ("timeout", "malformed"):
            with self.subTest(error=error):
                item, _ = self.scope(self.missing, CLAIMS, tree_error=error)
                self.assertEqual(item["status"], "fail", item)
                self.assertTrue(item["unknown"])
                self.assertEqual(item["detail"], "could not read the PR head tree to check Provides files")
                print(f"{error} tree scope {item['status']} (unknown): {item['detail']}", flush=True)


class ProvidesFilesRevertProof(unittest.TestCase):
    def test_only_a_verified_inverse_skips_original_file_claims(self):
        fixture = revert_proof.PureRevertScopeProof()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source, old, new = revert_proof.SOURCE, revert_proof.OLD_BINARY, revert_proof.NEW_BINARY
        ticket = {"title": "MO-1530 · Routing",
                  "body": f"In: `{source}`, `{old}`, `{new}`\n\n## Provides\nAdd `./{new}`."}

        def github(args):
            return ticket if args[:2] == ["issue", "view"] else fixture.github(args)

        fixture.api.side_effect = github
        scope = fixture.items()["scope"]
        self.assertEqual(scope["status"], "pass", scope)
        self.assertEqual(scope["detail"], "the diff reverses the merged changes from PR #1543")
        print(f"Exact revert scope {scope['status']}: {scope['detail']}", flush=True)

        fixture.trees[revert_proof.REVERT][source] = revert_proof.blob("f")
        scope = fixture.items()["scope"]
        self.assertEqual(scope["status"], "fail", scope)
        self.assertEqual(scope["detail"], f"missing Provides files at the PR head: {new}")
        print(f"Inexact revert scope {scope['status']}: {scope['detail']}", flush=True)

if __name__ == "__main__":
    unittest.main()
