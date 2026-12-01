import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
import close_check  # noqa: E402


VERBATIM_1388_BODY = """Type: standard change · task/standard

## Goal and why
After a product-repo PR passes its Astra gate and merges to `main`, `ticket close` runs `close_check.run_check`.

## Scope and non-goals
In:
- `coordinator/bin/close_check.py`
- `coordinator/bin/ticket`
- `coordinator/overnight/lane_driver.py`
- New proof test `tests/test_lane_close_product_scope_proof.py`
- `evidence/MO-1388/runs.md` and `evidence/MO-1388/check-proof.md`
Out:
- Existing test files (0 existing tests modified)
- `shyamsivakumar/mac-ops` strict close rules (strict scope, proof table, and MO-1068 cost report stay unchanged for `mac-ops`)
- Explicit `Out:` / `## Out of scope` exclusions (still enforced on all repos)

## Acceptance and proof
- On product repos (`repo != shyamsivakumar/mac-ops`), `close_check.run_check` still fails on unreadable file lists, explicit `Out:` exclusions, or missing `Builder check: PASS <head>` / `srw/agent-check`, but does not block closing when additional non-excluded files (`web/package.json`, `evidence/AT-94/*.cjs`, fixtures, etc.) were reviewed by the gate and merged; skips the `mac-ops`-only `MO-1068` cost-report GitHub lookup.
- On `shyamsivakumar/mac-ops`, `close_check.run_check` and direct `item_scope()` remain 100% strict.
- `ticket` `main()` exits 2 on `Refuse` (permanent refusal) and 1 on `GhError`; `lane_driver.close_after_merge` only locks `ledger[lkey] = "close failed"` and raises an owner card on permanent refusal (exit 2) or after bounded transient retries.
- `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1388/check-proof.md` passes.
"""

FILES_1390 = [
    "coordinator/bin/close_check.py",
    "coordinator/bin/ticket",
    "coordinator/overnight/lane_driver.py",
    "evidence/MO-1388/check-proof.md",
    "evidence/MO-1388/runs.md",
    "tests/test_lane_close_product_scope_proof.py",
]


class TestCloseCheckInlineCodeScope(unittest.TestCase):
    def test_issue_1388_verbatim_body_passes_strict_scope(self):
        result = close_check.item_scope(VERBATIM_1388_BODY, FILES_1390, strict=True)
        self.assertEqual(result["status"], close_check.PASS, result["detail"])

    def test_inline_backticked_markers_and_semicolons_do_not_switch_kind_or_split_spans(self):
        body = (
            "## Scope\n"
            "In:\n"
            "- `src/app.py`\n"
            "- `evidence/MO-1/check-proof.md`\n"
            "Out:\n"
            "- `src/secret.py` (keep explicit `Out:` and `In:` checks intact)\n"
            "\n"
            "## Acceptance\n"
            "- Rejects `Out: src/app.py`, `Excludes: evidence/MO-1/check-proof.md`, and `a; Out: src/app.py`.\n"
            "- Handles `do not touch` and `without changing` prose inside inline code on `src/app.py`.\n"
        )
        res_ok = close_check.item_scope(body, ["src/app.py", "evidence/MO-1/check-proof.md"], strict=True)
        self.assertEqual(res_ok["status"], close_check.PASS, res_ok["detail"])
        res_blocked = close_check.item_scope(body, ["src/app.py", "src/secret.py"], strict=True)
        self.assertEqual(res_blocked["status"], close_check.FAIL)
        self.assertIn("src/secret.py", res_blocked["detail"])

    def test_fenced_code_blocks_do_not_switch_section_intent(self):
        body = (
            "## Scope\n"
            "In:\n"
            "- `src/app.py`\n"
            "\n"
            "## Acceptance\n"
            "Example ticket snippet:\n"
            "```markdown\n"
            "## Out of scope\n"
            "Out: `src/app.py`\n"
            "Do not touch `src/app.py`.\n"
            "```\n"
            "~~~text\n"
            "Excludes: src/app.py\n"
            "~~~\n"
            "Mentions `src/app.py` after the fence.\n"
        )
        res_ok = close_check.item_scope(body, ["src/app.py"], strict=True)
        self.assertEqual(res_ok["status"], close_check.PASS, res_ok["detail"])

        # A fenced block inside an actual Out of scope section stays excluded.
        excl_body = (
            "## Scope\n"
            "In:\n"
            "- `src/app.py`\n"
            "## Out of scope\n"
            "```\n"
            "src/secret.py\n"
            "```\n"
        )
        res_excl = close_check.item_scope(excl_body, ["src/app.py", "src/secret.py"], strict=True)
        self.assertEqual(res_excl["status"], close_check.FAIL)
        self.assertIn("src/secret.py", res_excl["detail"])

    def test_real_unbackticked_prohibitions_and_without_clauses_with_backticked_paths_still_exclude(self):
        body = (
            "## Scope\n"
            "In:\n"
            "- `src/app.py`\n"
            "- Do not touch `src/forbidden.py`.\n"
            "- Update `src/app.py` without editing `src/other.py`.\n"
        )
        for bad in ("src/forbidden.py", "src/other.py"):
            res = close_check.item_scope(body, ["src/app.py", bad], strict=True)
            self.assertEqual(res["status"], close_check.FAIL, bad)
            self.assertIn(bad, res["detail"])

    def test_and_joined_bullets_in_scope_and_exclusions_have_no_spurious_connector_tokens(self):
        tokens = close_check.scope_tokens(
            "## Scope\nIn:\n- `evidence/MO-1/runs.md` and `evidence/MO-1/check-proof.md`\n"
        )
        self.assertEqual(tokens, {"evidence/MO-1/runs.md", "evidence/MO-1/check-proof.md"})

        excl = close_check.exclusion_tokens("- `src/a.py` and `src/b.py`\n- `src/c.py` / `src/d.py`\n- `src/e.py` or `src/f.py`\n")
        self.assertEqual(excl, {"src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py", "src/f.py"})
        self.assertNotIn("and", excl)
        self.assertNotIn("or", excl)
        self.assertNotIn("/", excl)

    def test_double_backticks_single_line_triple_backticks_unclosed_backtick_and_heading_backticks(self):
        body = (
            "## Scope\n"
            "In:\n"
            "- `src/app.py`\n"
            "\n"
            "## Support `Out:` parsing\n"
            "- Handles `` `Out: src/app.py` `` and ```Out: src/app.py``` inline.\n"
            "- `unclosed Out: src/secret.py\n"
        )
        res_ok = close_check.item_scope(body, ["src/app.py"], strict=True)
        self.assertEqual(res_ok["status"], close_check.PASS, res_ok["detail"])
        res_bad = close_check.item_scope(body, ["src/app.py", "src/secret.py"], strict=True)
        self.assertEqual(res_bad["status"], close_check.FAIL)
        self.assertIn("src/secret.py", res_bad["detail"])


if __name__ == "__main__":
    unittest.main()
