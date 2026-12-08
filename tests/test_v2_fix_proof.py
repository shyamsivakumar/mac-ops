"""Proof tests and strictly non-circular 2026-12-05 journal replay for coordinator/v2/fix.py (Refs #2113)."""
from __future__ import annotations

import ast
import datetime
import json
import os
from pathlib import Path
import pwd
import types
import unittest

from coordinator.v2 import fix

ROOT = Path(__file__).resolve().parents[1]
FIX_PATH = ROOT / "coordinator" / "v2" / "fix.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL

REPO = "shyamsivakumar/alpha-agent"
REPO_B = "shyamsivakumar/mac-ops"
HEAD_1 = "1" * 40
HEAD_2 = "2" * 40
HEAD_3 = "3" * 40
HEAD_4 = "4" * 40


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_FIX_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    return rows


def replay_day(path: Path, day: str = "2026-12-05", *, build_here_repos: frozenset[str] = frozenset(),
               strip_receipts: bool = True) -> dict:
    """Strictly non-circular replay: cuts input at gate_verdict (before any legacy decision receipt).

    When `strip_receipts=True` (default), also strips prior `round_cap` and `fix_skipped_owned`
    receipts so round counts and fix decisions derive solely from failed reviews, fix sends,
    pre-verdict waivers, and repo configuration.
    """
    all_rows = _load_jsonl(path)
    day_indices = [
        i for i, r in enumerate(all_rows)
        if isinstance(r.get("ts"), (int, float))
        and datetime.datetime.fromtimestamp(r["ts"], datetime.timezone.utc).strftime("%Y-%m-%d") == day
    ]
    if not day_indices:
        return {"day": day, "real_total": 0, "agree": 0, "mismatches": [], "max_unknown": 0}
    d_start, d_end = day_indices[0], day_indices[-1]
    day_rows = all_rows[d_start:d_end + 1]

    targets: list[tuple[int, tuple[str, int, str]]] = []
    seen: set[tuple[str, int, str]] = set()
    for rel_i, r in enumerate(day_rows):
        if (r.get("event") == "gate_verdict"
                and (r.get("data") or {}).get("verdict") == "FAIL"
                and r.get("thread") != "gate"):
            key = (r["repo"], r["pr"], r["head"])
            if key not in seen:
                seen.add(key)
                targets.append((d_start + rel_i, key))

    agree = 0
    auto_total = 0
    auto_agree = 0
    briefs_checked = 0
    max_unknown = 0
    mismatches: list[dict] = []

    for v_idx, (repo, pr, head) in targets:
        same_day = [r for r in day_rows if r.get("repo") == repo and r.get("pr") == pr and r.get("head") == head]
        old_fix_sent = any(r.get("event") in ("fix_sent", "fix_resent") for r in same_day)
        old_owned = any(r.get("event") == "fix_skipped_owned" for r in same_day)
        old_rcap = any(r.get("event") == "round_cap" for r in same_day)
        old_waived = any(r.get("event") == "gate_cap_waived" for r in same_day)
        old_merged = any(r.get("event") in ("merged", "partial_merged") for r in same_day)
        old_action = (
            "send-fix" if old_fix_sent
            else "give-up" if (old_rcap and not old_waived)
            else "wait" if (old_owned or old_merged)
            else "other"
        )

        # Cut strictly at v_idx: never feed any post-verdict legacy decision receipt into decide()
        pr_history = [r for r in all_rows[:v_idx + 1] if r.get("repo") == repo and r.get("pr") == pr]
        if strip_receipts:
            pr_history = [r for r in pr_history if r.get("event") not in ("round_cap", "fix_skipped_owned")]

        pr_arg: dict = {"repo": repo, "pr": pr, "head": head}
        if repo in build_here_repos:
            pr_arg["build"] = "here"

        dec = fix.decide(pr_history, pr_arg)
        max_unknown = max(max_unknown, len(dec.unknown))
        if dec.action == "send-fix":
            assert dec.brief and head in dec.brief and f"{repo}#{pr}" in dec.brief
            for bf in dec.findings:
                txt = str(bf.get("text") or "").strip()
                if txt:
                    assert txt[:40] in dec.brief or txt[-40:] in dec.brief, f"missing finding text in brief for {repo}#{pr}"
                path = bf.get("path") or (bf["paths"][0] if bf.get("paths") else None)
                if path and len(str(txt)) <= fix.BRIEF_LIMIT:
                    assert str(path) in dec.brief, f"missing finding path {path} in brief for {repo}#{pr}"
            briefs_checked += 1
        if repo != REPO_B:
            auto_total += 1
            if dec.action == old_action:
                auto_agree += 1
        if dec.action == old_action:
            agree += 1
        else:
            waived_after = old_waived and not any(
                r.get("event") == "gate_cap_waived" and r.get("head") == head for r in pr_history
            )
            cls = (
                "waiver_logged_after_verdict" if waived_after
                else "build_here_without_pre_receipt" if repo == REPO_B
                else "mismatch"
            )
            mismatches.append({
                "repo": repo, "pr": pr, "head": head,
                "old": old_action, "v2": dec.action, "reason": dec.reason,
                "rounds": dec.rounds, "class": cls,
            })

    return {
        "day": day, "real_total": len(targets), "agree": agree,
        "auto_total": auto_total, "auto_agree": auto_agree,
        "briefs_checked": briefs_checked, "max_unknown": max_unknown,
        "mismatches": mismatches, "all_rows": all_rows, "d_start": d_start, "d_end": d_end,
    }


def _fail_verdict(repo: str, pr: int, head: str, *, cls: str = "logic", reply: str | None = None) -> dict:
    data: dict = {"verdict": "FAIL", "class": cls}
    if reply is not None:
        data["reply"] = reply
    return {"event": "gate_verdict", "repo": repo, "pr": pr, "head": head, "thread": f"T-g-{head[:6]}", "kind": "gate", "data": data}


def _finding(repo: str, pr: int, head: str, severity: str | None, text: str, path: str = "a.py", line: int | None = 10) -> dict:
    return {
        "event": "gate_finding", "repo": repo, "pr": pr, "head": head,
        "data": {"severity": severity, "path": path, "paths": [path] if path else [], "line": line, "text": text},
    }


class V2FixConstraintsTests(unittest.TestCase):
    def test_pure_stdlib_only_no_io(self) -> None:
        source = FIX_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 450, f"fix.py has {len(lines)} lines")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "json", "re", "typing", "coordinator.v2"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module)
                else:
                    imported.update(a.name for a in node.names)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, {"open", "eval", "exec"}, f"forbidden builtin call: {node.func.id}")
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")


class V2FixPolicyTests(unittest.TestCase):
    def test_send_fix_brief_skips_minors_and_accepts_all_input_shapes(self) -> None:
        events = [
            _finding(REPO, 10, HEAD_1, "critical", "Crash on null payload", "bot.py", 12),
            _finding(REPO, 10, HEAD_1, "major", "Missing retry backoff", "bot.py", 44),
            _finding(REPO, 10, HEAD_1, "minor", "Nit: rename temp var", "bot.py", 88),
            _fail_verdict(REPO, 10, HEAD_1),
        ]
        for state_fn in (
            lambda: events,
            lambda: iter(events),
            lambda: {"events": events, "prs": {(REPO, 10): {"head": HEAD_1}}},
            lambda: types.SimpleNamespace(events=events, prs={(REPO, 10): types.SimpleNamespace(head=HEAD_1)}),
        ):
            for pr_arg in (
                {"repo": REPO, "pr": 10, "head": HEAD_1},
                (REPO, 10),
                (REPO, 10, HEAD_1),
                f"{REPO}#10",
                f"{REPO}#10@{HEAD_1}",
                types.SimpleNamespace(repo=REPO, pr=10, head=HEAD_1),
            ):
                dec = fix.decide(state_fn(), pr_arg)
                self.assertEqual(dec.action, "send-fix")
                self.assertEqual(dec.reason, "failed_gate")
                self.assertEqual(dec.head, HEAD_1)
                self.assertEqual(dec.rounds, 1)
                self.assertEqual(len(dec.findings), 2)
                self.assertIsNotNone(dec.brief)
                assert dec.brief is not None
                self.assertIn("Crash on null payload", dec.brief)
                self.assertIn("Missing retry backoff", dec.brief)
                self.assertNotIn("Nit: rename temp var", dec.brief)
                self.assertEqual(dec.unknown, ())

    def test_minor_only_and_partial_finding_reconciled_with_reply(self) -> None:
        minor_events = [
            _finding(REPO, 11, HEAD_1, "minor", "Style nit", "a.py", 5),
            _fail_verdict(REPO, 11, HEAD_1),
        ]
        dec_minor = fix.decide(minor_events, (REPO, 11, HEAD_1))
        self.assertEqual((dec_minor.action, dec_minor.reason, dec_minor.brief), ("wait", "minor_only", None))
        self.assertEqual(dec_minor.rounds, 0)

        cls_minor = [_fail_verdict(REPO, 11, HEAD_1, cls="minor_only")]
        self.assertEqual((fix.decide(cls_minor, (REPO, 11, HEAD_1)).action, fix.decide(cls_minor, (REPO, 11, HEAD_1)).reason), ("wait", "minor_only"))

        # Partial itemized minor row + completed FAIL reply containing a major -> MUST NOT misclassify as minor_only
        full_block = json.dumps({
            "verdict": "FAIL",
            "findings": [
                {"severity": "minor", "path": "a.py", "line": 5, "text": "Style nit"},
                {"severity": "major", "path": "a.py", "line": 42, "text": "Unchecked None dereference"},
            ],
        })
        partial_plus_reply = [
            _finding(REPO, 11, HEAD_1, "minor", "Style nit", "a.py", 5),
            _fail_verdict(REPO, 11, HEAD_1, reply=f"```json\n{full_block}\n```\nVERDICT: FAIL"),
        ]
        dec_reconciled = fix.decide(partial_plus_reply, (REPO, 11, HEAD_1))
        self.assertEqual((dec_reconciled.action, dec_reconciled.reason), ("send-fix", "failed_gate"))
        assert dec_reconciled.brief is not None
        self.assertIn("Unchecked None dereference", dec_reconciled.brief)
        self.assertIn("a.py:42", dec_reconciled.brief)
        self.assertNotIn("Style nit", dec_reconciled.brief)

        # Reply with JSON minor-only findings (without PROVIDES: PASS -> gate says FAIL, fix still skips)
        minor_json = json.dumps({"verdict": "FAIL", "findings": [{"severity": "minor", "path": "a.py", "line": 3, "text": "nit"}]})
        reply_minor = f"```json\n{minor_json}\n```\nCHECK: PASS {HEAD_1}\nVERDICT: FAIL"
        dec_rm = fix.decide([_fail_verdict(REPO, 11, HEAD_1, reply=reply_minor)], (REPO, 11, HEAD_1))
        self.assertEqual((dec_rm.action, dec_rm.reason), ("wait", "minor_only"))

        # Reply with Open critical or major findings: none + CHECK: PASS
        reply_none = f"CHECK: PASS {HEAD_1}\nOpen critical or major findings: none\nVERDICT: FAIL"
        dec_none = fix.decide([_fail_verdict(REPO, 11, HEAD_1, reply=reply_none)], (REPO, 11, HEAD_1))
        self.assertEqual((dec_none.action, dec_none.reason), ("wait", "no_open_findings"))

        # Minor-only head 1 does NOT consume a round against the 3-round cap
        stream = [
            _finding(REPO, 11, HEAD_1, "minor", "nit"), _fail_verdict(REPO, 11, HEAD_1),
            _finding(REPO, 11, HEAD_2, "major", "bug 1"), _fail_verdict(REPO, 11, HEAD_2),
            _finding(REPO, 11, HEAD_3, "major", "bug 2"), _fail_verdict(REPO, 11, HEAD_3),
        ]
        dec_3 = fix.decide(stream, (REPO, 11, HEAD_3))
        self.assertEqual((dec_3.action, dec_3.rounds), ("send-fix", 2))

    def test_round_cap_waiver_extension_and_interrupted_findings_not_counted(self) -> None:
        # Interrupted reviews with gate_finding rows but NO completed FAIL verdict must NOT consume rounds
        interrupted = [
            _finding(REPO, 12, HEAD_1, "major", "interrupted 1"),
            _finding(REPO, 12, HEAD_2, "critical", "interrupted 2"),
            _finding(REPO, 12, HEAD_3, "major", "real fail"),
            _fail_verdict(REPO, 12, HEAD_3),
        ]
        dec_int = fix.decide(interrupted, (REPO, 12, HEAD_3))
        self.assertEqual((dec_int.action, dec_int.reason, dec_int.rounds), ("send-fix", "failed_gate", 1))

        stream = [
            _finding(REPO, 12, HEAD_1, "major", "bug 1"), _fail_verdict(REPO, 12, HEAD_1),
            _finding(REPO, 12, HEAD_2, "major", "bug 2"), _fail_verdict(REPO, 12, HEAD_2),
            _finding(REPO, 12, HEAD_3, "major", "bug 3"), _fail_verdict(REPO, 12, HEAD_3),
        ]
        self.assertEqual(fix.decide(stream[:2], (REPO, 12, HEAD_1)).action, "send-fix")
        self.assertEqual(fix.decide(stream[:4], (REPO, 12, HEAD_2)).action, "send-fix")
        dec_cap = fix.decide(stream, (REPO, 12, HEAD_3))
        self.assertEqual((dec_cap.action, dec_cap.reason, dec_cap.rounds, dec_cap.brief), ("give-up", "round_cap", 3, None))

        waived_stream = stream + [{"event": "gate_cap_waived", "repo": REPO, "pr": 12, "head": HEAD_3, "data": {}}]
        self.assertEqual((fix.decide(waived_stream, (REPO, 12, HEAD_3)).action, fix.decide(waived_stream, (REPO, 12, HEAD_3)).reason), ("send-fix", "round_cap_waived"))
        dec_lbl = fix.decide(stream, {"repo": REPO, "pr": 12, "head": HEAD_3, "labels": [{"name": "gate:keep-fixing"}]})
        self.assertEqual((dec_lbl.action, dec_lbl.reason), ("send-fix", "round_cap_waived"))

        stream4 = waived_stream + [_finding(REPO, 12, HEAD_4, "major", "bug 4"), _fail_verdict(REPO, 12, HEAD_4)]
        self.assertEqual((fix.decide(stream4, (REPO, 12, HEAD_4)).action, fix.decide(stream4, (REPO, 12, HEAD_4)).rounds), ("give-up", 4))

        ext_stream = stream + [{"event": "round_cap_extended", "repo": REPO, "pr": 12, "head": HEAD_3, "data": {"base": "main"}}]
        self.assertEqual((fix.decide(ext_stream, (REPO, 12, HEAD_3)).action, fix.decide(ext_stream, (REPO, 12, HEAD_3)).reason), ("send-fix", "round_cap_extended"))
        ext4 = ext_stream + [
            _finding(REPO, 12, HEAD_4, "major", "bug 4"), _fail_verdict(REPO, 12, HEAD_4),
            {"event": "round_cap_extended", "repo": REPO, "pr": 12, "head": HEAD_4, "data": {"base": "main"}},
        ]
        self.assertEqual(fix.decide(ext4, (REPO, 12, HEAD_4)).action, "give-up")

    def test_mid_wait_state_changes_and_reused_thread_resend(self) -> None:
        att1 = f"fix:{REPO}#14:{HEAD_1}"
        att2 = f"continue:{REPO}#14:{HEAD_1}:resend"
        stream = [
            {"event": "gate_queued", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 1, "kind": "gate"},
            _finding(REPO, 14, HEAD_1, "major", "race condition", "worker.py", 91),
            _fail_verdict(REPO, 14, HEAD_1),
            {"event": "fix_sent", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 100, "kind": "fix"},
            {"event": "dropped", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 100, "kind": "fix"},
            {"event": "fix_sent", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 101, "attempt": att1, "thread": "T-shared", "kind": "fix"},
            {"event": "launched", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 101, "thread": "T-shared", "attempt": att1, "kind": "fix"},
            {"event": "job_ended", "attempt": att1, "data": {"outcome": "finished"}},
            # Reused thread T-shared for new item=102 must stay active (fix_in_flight), NOT inherit item=101's ended status!
            {"event": "fix_resent", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 102, "attempt": att2, "thread": "T-shared", "kind": "continue", "data": {"suffix": "resend"}},
            {"event": "attempt_ended", "item": 102, "data": {"status": "completed"}},
        ]
        self.assertEqual((fix.decide(stream[:1], (REPO, 14, HEAD_1)).action, fix.decide(stream[:1], (REPO, 14, HEAD_1)).reason), ("wait", "gate_running"))
        self.assertEqual((fix.decide(stream[:3], (REPO, 14, HEAD_1)).action, fix.decide(stream[:3], (REPO, 14, HEAD_1)).reason), ("send-fix", "failed_gate"))
        self.assertEqual((fix.decide(stream[:4], (REPO, 14, HEAD_1)).action, fix.decide(stream[:4], (REPO, 14, HEAD_1)).reason), ("wait", "fix_in_flight"))
        self.assertEqual((fix.decide(stream[:5], (REPO, 14, HEAD_1)).action, fix.decide(stream[:5], (REPO, 14, HEAD_1)).reason), ("send-fix", "dropped_retry"))
        self.assertEqual((fix.decide(stream[:7], (REPO, 14, HEAD_1)).action, fix.decide(stream[:7], (REPO, 14, HEAD_1)).reason), ("wait", "fix_in_flight"))
        self.assertEqual((fix.decide(stream[:8], (REPO, 14, HEAD_1)).action, fix.decide(stream[:8], (REPO, 14, HEAD_1)).reason), ("send-fix", "idle_resend"))
        self.assertEqual((fix.decide(stream[:9], (REPO, 14, HEAD_1)).action, fix.decide(stream[:9], (REPO, 14, HEAD_1)).reason), ("wait", "fix_in_flight"))
        self.assertEqual((fix.decide(stream, (REPO, 14, HEAD_1)).action, fix.decide(stream, (REPO, 14, HEAD_1)).reason), ("give-up", "fix_idle_exhausted"))

        next_pass = stream + [
            {"event": "gate_verdict", "repo": REPO, "pr": 14, "head": HEAD_2, "thread": "T-g2", "kind": "gate",
             "data": {"verdict": "PASS", "lines": f"PROVIDES: PASS {HEAD_2}\nCHECK: PASS {HEAD_2}\nVERDICT: PASS"}},
        ]
        self.assertEqual((fix.decide(next_pass, (REPO, 14)).action, fix.decide(next_pass, (REPO, 14)).reason), ("wait", "gate_passed"))
        merged = next_pass + [{"event": "merged", "repo": REPO, "pr": 14, "head": HEAD_2, "data": {}}]
        self.assertEqual((fix.decide(merged, (REPO, 14)).action, fix.decide(merged, (REPO, 14)).reason), ("wait", "pr_merged"))

    def test_owned_recut_split_and_repo_access_blocks(self) -> None:
        base = [_finding(REPO_B, 15, HEAD_1, "major", "bug"), _fail_verdict(REPO_B, 15, HEAD_1)]
        owned = base + [{"event": "fix_skipped_owned", "repo": REPO_B, "pr": 15, "head": HEAD_1, "data": {"owner": "Shyam"}}]
        self.assertEqual((fix.decide(owned, (REPO_B, 15, HEAD_1)).action, fix.decide(owned, (REPO_B, 15, HEAD_1)).reason), ("wait", "owned_by_live_builder"))
        expired = owned + [{"event": "owner_grace_expired", "repo": REPO_B, "pr": 15, "head": HEAD_1, "data": {"owner": "Shyam"}}]
        self.assertEqual(fix.decide(expired, (REPO_B, 15, HEAD_1)).action, "send-fix")

        owned_at_cap = [
            _finding(REPO_B, 15, HEAD_1, "major", "bug 1"), _fail_verdict(REPO_B, 15, HEAD_1),
            _finding(REPO_B, 15, HEAD_2, "major", "bug 2"), _fail_verdict(REPO_B, 15, HEAD_2),
            {"event": "fix_skipped_owned", "repo": REPO_B, "pr": 15, "head": HEAD_3, "data": {"owner": "Shyam"}},
            _finding(REPO_B, 15, HEAD_3, "major", "bug 3"), _fail_verdict(REPO_B, 15, HEAD_3),
        ]
        dec_cap = fix.decide(owned_at_cap, (REPO_B, 15, HEAD_3))
        self.assertEqual((dec_cap.action, dec_cap.reason), ("give-up", "round_cap"))

        self.assertEqual(fix.decide(base + [{"event": "recut", "repo": REPO_B, "pr": 15, "head": HEAD_1, "data": {}}], (REPO_B, 15, HEAD_1)).reason, "recut")
        split_reply = f"```json\n{json.dumps({'verdict': 'PASS', 'findings': []})}\n```\nCHECK: PASS {HEAD_1}\nVERDICT: FAIL"
        split = [{"event": "gate_verdict", "repo": REPO, "pr": 16, "head": HEAD_1, "thread": "T1", "kind": "gate", "data": {"verdict": "SPLIT", "reply": split_reply}}]
        self.assertEqual((fix.decide(split, (REPO, 16, HEAD_1)).action, fix.decide(split, (REPO, 16, HEAD_1)).reason), ("give-up", "gate_split"))

        acc_ev = base + [{"event": "repo_access_blocked", "repo": REPO_B, "pr": 15, "head": HEAD_1, "data": {"reason": "403"}}]
        self.assertEqual((fix.decide(acc_ev, (REPO_B, 15, HEAD_1)).action, fix.decide(acc_ev, (REPO_B, 15, HEAD_1)).reason), ("give-up", "repo_access_blocked"))
        acc_txt = [
            _finding(REPO, 17, HEAD_1, "major", "fatal: repository not found", path="", line=None),
            _fail_verdict(REPO, 17, HEAD_1),
        ]
        self.assertEqual((fix.decide(acc_txt, (REPO, 17, HEAD_1)).action, fix.decide(acc_txt, (REPO, 17, HEAD_1)).reason), ("give-up", "repo_access_blocked"))
        transient = [
            _finding(REPO, 18, HEAD_1, "major", "permission denied after timeout 503", path="", line=None),
            _fail_verdict(REPO, 18, HEAD_1),
        ]
        self.assertEqual(fix.decide(transient, (REPO, 18, HEAD_1)).action, "send-fix")

    def test_unknown_event_shapes_unhashable_fields_and_head_protection(self) -> None:
        bad_stream = [
            "not-a-dict",
            None,
            {"event": 123},
            {"event": "fix", "data": "not-a-dict"},
            {"event": "fix_mystery_v9", "repo": REPO, "pr": 19, "head": HEAD_1, "data": {}},
            {"event": "gate_finding", "repo": REPO, "pr": 19, "head": HEAD_1, "data": {"severity": ["major"]}},
            {"event": "fix_sent", "repo": REPO, "pr": 19, "head": HEAD_1, "item": [1, 2], "data": {}},
            {"event": "round_cap", "repo": REPO, "pr": 19, "head": HEAD_1, "data": {"reviews": "three"}},
            {"event": "fix_sent", "repo": REPO, "pr": True, "head": HEAD_1, "data": {}},
            # Valid FAIL on HEAD_1
            _finding(REPO, 19, HEAD_1, "major", "real bug", "app.py", 7),
            _fail_verdict(REPO, 19, HEAD_1),
            # Unrecognized future event naming HEAD_2 must be reported in unknown and MUST NOT change selected head
            {"event": "future_unrecognized_event", "repo": REPO, "pr": 19, "head": HEAD_2, "data": {}},
        ]
        dec = fix.decide(iter(bad_stream), (REPO, 19))
        self.assertEqual((dec.action, dec.reason, dec.head), ("send-fix", "failed_gate", HEAD_1))
        self.assertEqual(len(dec.unknown), 10)
        self.assertEqual(
            [u["reason"] for u in dec.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data",
             "unknown_fix_event", "bad_finding_severity", "bad_item",
             "bad_round_cap_payload", "bad_fix_target", "unknown_event"],
        )
        for bad_state in (None, "events", 42, {"other": []}):
            d = fix.decide(bad_state, (REPO, 19, HEAD_1))
            self.assertEqual((d.action, d.reason), ("wait", "invalid_state"))
        for bad_pr in ("", "no-slash#1", (REPO, True), (REPO, 0), {"repo": REPO, "pr": -1}, None):
            d = fix.decide([], bad_pr)
            self.assertEqual((d.action, d.reason), ("wait", "invalid_pr"))

    def test_multi_value_interleaved_prs_heads_and_repos(self) -> None:
        stream = [
            _finding(REPO, 20, HEAD_1, "major", "bug A", "a.py", 1), _fail_verdict(REPO, 20, HEAD_1),
            _finding(REPO, 21, HEAD_1, "minor", "nit B", "b.py", 2), _fail_verdict(REPO, 21, HEAD_1),
            _finding(REPO_B, 20, HEAD_1, "major", "bug 1"), _fail_verdict(REPO_B, 20, HEAD_1),
            _finding(REPO_B, 20, HEAD_2, "major", "bug 2"), _fail_verdict(REPO_B, 20, HEAD_2),
            _finding(REPO_B, 20, HEAD_3, "major", "bug 3"), _fail_verdict(REPO_B, 20, HEAD_3),
        ]
        d1 = fix.decide(stream, f"{REPO}#20@{HEAD_1}")
        d2 = fix.decide(stream, f"{REPO}#21@{HEAD_1}")
        d3 = fix.decide(stream, f"{REPO_B}#20@{HEAD_3}")
        self.assertEqual((d1.action, d1.reason, d1.rounds), ("send-fix", "failed_gate", 1))
        self.assertEqual((d2.action, d2.reason, d2.rounds), ("wait", "minor_only", 0))
        self.assertEqual((d3.action, d3.reason, d3.rounds), ("give-up", "round_cap", 3))


@unittest.skipUnless(os.environ.get("V2_LIVE_JOURNAL") == "1", "reads the live journal, which gains new event kinds; run with V2_LIVE_JOURNAL=1")
class V2FixReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_non_circular_agreement_and_lifecycle(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")

        # Strictly non-circular replay: cuts at gate_verdict and strips all round_cap + fix_skipped_owned receipts
        configured = replay_day(journal_path, "2026-12-05", build_here_repos=frozenset({REPO_B}), strip_receipts=True)
        self.assertGreater(configured["real_total"], 0, "zero-witness replay is invalid")
        self.assertEqual(configured["max_unknown"], 0)
        # 48/49 (97.96%) completely independent agreement; the 1 diff is alpha-agent#731@2fc16dac where gate_cap_waived was logged after gate_verdict
        self.assertGreaterEqual(configured["agree"] / configured["real_total"], 0.97)
        self.assertEqual(configured["auto_agree"], configured["auto_total"] - 1)
        self.assertEqual(len(configured["mismatches"]), 1)
        self.assertEqual(configured["mismatches"][0]["class"], "waiver_logged_after_verdict")
        self.assertGreaterEqual(configured["briefs_checked"], 7)

        # Pure journal replay without repo build="here" config (still strictly non-circular, zero round_cap receipts)
        pure = replay_day(journal_path, "2026-12-05", strip_receipts=False)
        self.assertEqual(pure["max_unknown"], 0)
        for m in pure["mismatches"]:
            self.assertIn(m["class"], {"build_here_without_pre_receipt", "waiver_logged_after_verdict"}, f"unexpected mismatch: {m}")

        # Real mid-wait dropped-retry lifecycle witness on alpha-agent#761@c59a9687
        all_rows = configured["all_rows"]
        pr761 = [r for r in all_rows[:configured["d_end"] + 1] if r.get("repo") == REPO and r.get("pr") == 761]
        head761 = next(r["head"] for r in pr761 if str(r.get("head") or "").startswith("c59a9687"))
        idx_verdict = next(i for i, r in enumerate(pr761) if r.get("event") == "gate_verdict" and r.get("head") == head761)
        idx_fix1 = next(i for i, r in enumerate(pr761) if r.get("event") == "fix_sent" and r.get("head") == head761)
        idx_drop = next(i for i, r in enumerate(pr761) if r.get("event") == "dropped" and r.get("item") == pr761[idx_fix1]["item"])
        idx_fix2 = next(i for i, r in enumerate(pr761[idx_drop + 1:], idx_drop + 1) if r.get("event") == "fix_sent" and r.get("head") == head761)
        self.assertEqual(fix.decide(pr761[:idx_verdict + 1], (REPO, 761, head761)).action, "send-fix")
        self.assertEqual((fix.decide(pr761[:idx_fix1 + 1], (REPO, 761, head761)).action, fix.decide(pr761[:idx_fix1 + 1], (REPO, 761, head761)).reason), ("wait", "fix_in_flight"))
        self.assertEqual((fix.decide(pr761[:idx_drop + 1], (REPO, 761, head761)).action, fix.decide(pr761[:idx_drop + 1], (REPO, 761, head761)).reason), ("send-fix", "dropped_retry"))
        self.assertEqual((fix.decide(pr761[:idx_fix2 + 1], (REPO, 761, head761)).action, fix.decide(pr761[:idx_fix2 + 1], (REPO, 761, head761)).reason), ("wait", "fix_in_flight"))


if __name__ == "__main__":
    unittest.main()
