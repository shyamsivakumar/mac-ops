"""Proof tests and 2026-12-05 journal replay for coordinator/v2/fix.py (Refs #2113)."""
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


def replay_day(path: Path, day: str = "2026-12-05", *, build_here_repos: frozenset[str] = frozenset()) -> dict:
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

        v_ts = all_rows[v_idx]["ts"]
        cut_idx = v_idx
        for j in range(v_idx + 1, d_end + 1):
            rj = all_rows[j]
            if rj.get("repo") == repo and rj.get("pr") == pr and rj.get("head") == head:
                evj = rj.get("event")
                if evj in ("fix_sent", "fix_resent", "merged", "partial_merged") or (
                        evj in ("enqueued", "attempt_started", "launched") and rj.get("kind") == "fix"):
                    break
                if (evj in ("gate_cap_waived", "fix_skipped_owned", "round_cap", "gate_finding",
                            "repo_access_blocked", "recut")
                        and (rj.get("ts") or 0) - v_ts <= 5):
                    cut_idx = j

        pr_history = [r for r in all_rows[:cut_idx + 1] if r.get("repo") == repo and r.get("pr") == pr]
        pr_arg: dict = {"repo": repo, "pr": pr, "head": head}
        if repo in build_here_repos:
            pr_arg["build"] = "here"

        dec = fix.decide(pr_history, pr_arg)
        max_unknown = max(max_unknown, len(dec.unknown))
        if dec.action == "send-fix":
            assert dec.brief and head in dec.brief and f"{repo}#{pr}" in dec.brief
            briefs_checked += 1
        if repo != REPO_B:
            auto_total += 1
            if dec.action == old_action:
                auto_agree += 1
        if dec.action == old_action:
            agree += 1
        else:
            cls = "build_here_loose_merge" if (repo == REPO_B and old_merged and not old_owned) else "mismatch"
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
        self.assertLessEqual(len(lines), 360, f"fix.py has {len(lines)} lines")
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

    def test_minor_only_and_no_open_findings_rules(self) -> None:
        minor_events = [
            _finding(REPO, 11, HEAD_1, "minor", "Style nit", "a.py", 5),
            _fail_verdict(REPO, 11, HEAD_1),
        ]
        dec_minor = fix.decide(minor_events, (REPO, 11, HEAD_1))
        self.assertEqual((dec_minor.action, dec_minor.reason, dec_minor.brief), ("wait", "minor_only", None))
        self.assertEqual(dec_minor.rounds, 0)

        cls_minor = [_fail_verdict(REPO, 11, HEAD_1, cls="minor_only")]
        dec_cls = fix.decide(cls_minor, (REPO, 11, HEAD_1))
        self.assertEqual((dec_cls.action, dec_cls.reason), ("wait", "minor_only"))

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
            _finding(REPO, 11, HEAD_1, "minor", "nit"),
            _fail_verdict(REPO, 11, HEAD_1),
            _finding(REPO, 11, HEAD_2, "major", "bug 1"),
            _fail_verdict(REPO, 11, HEAD_2),
            _finding(REPO, 11, HEAD_3, "major", "bug 2"),
            _fail_verdict(REPO, 11, HEAD_3),
        ]
        dec_3 = fix.decide(stream, (REPO, 11, HEAD_3))
        self.assertEqual((dec_3.action, dec_3.rounds), ("send-fix", 2))

    def test_round_cap_waiver_and_extension(self) -> None:
        stream = [
            _finding(REPO, 12, HEAD_1, "major", "bug 1"), _fail_verdict(REPO, 12, HEAD_1),
            _finding(REPO, 12, HEAD_2, "major", "bug 2"), _fail_verdict(REPO, 12, HEAD_2),
            _finding(REPO, 12, HEAD_3, "major", "bug 3"), _fail_verdict(REPO, 12, HEAD_3),
        ]
        self.assertEqual(fix.decide(stream[:2], (REPO, 12, HEAD_1)).action, "send-fix")
        self.assertEqual(fix.decide(stream[:4], (REPO, 12, HEAD_2)).action, "send-fix")
        dec_cap = fix.decide(stream, (REPO, 12, HEAD_3))
        self.assertEqual((dec_cap.action, dec_cap.reason, dec_cap.rounds, dec_cap.brief), ("give-up", "round_cap", 3, None))

        # Waiver via gate_cap_waived event on HEAD_3
        waived_stream = stream + [{"event": "gate_cap_waived", "repo": REPO, "pr": 12, "head": HEAD_3, "data": {}}]
        dec_w = fix.decide(waived_stream, (REPO, 12, HEAD_3))
        self.assertEqual((dec_w.action, dec_w.reason), ("send-fix", "round_cap_waived"))

        # Waiver via PR label gate:keep-fixing
        dec_lbl = fix.decide(stream, {"repo": REPO, "pr": 12, "head": HEAD_3, "labels": [{"name": "gate:keep-fixing"}]})
        self.assertEqual((dec_lbl.action, dec_lbl.reason), ("send-fix", "round_cap_waived"))

        # Waiver on HEAD_3 does not automatically waive HEAD_4
        stream4 = waived_stream + [_finding(REPO, 12, HEAD_4, "major", "bug 4"), _fail_verdict(REPO, 12, HEAD_4)]
        dec_4 = fix.decide(stream4, (REPO, 12, HEAD_4))
        self.assertEqual((dec_4.action, dec_4.reason, dec_4.rounds), ("give-up", "round_cap", 4))

        # Single-round extension applies only at rounds == cap
        ext_stream = stream + [{"event": "round_cap_extended", "repo": REPO, "pr": 12, "head": HEAD_3, "data": {"base": "main"}}]
        dec_ext = fix.decide(ext_stream, (REPO, 12, HEAD_3))
        self.assertEqual((dec_ext.action, dec_ext.reason), ("send-fix", "round_cap_extended"))
        ext4 = ext_stream + [
            _finding(REPO, 12, HEAD_4, "major", "bug 4"), _fail_verdict(REPO, 12, HEAD_4),
            {"event": "round_cap_extended", "repo": REPO, "pr": 12, "head": HEAD_4, "data": {"base": "main"}},
        ]
        self.assertEqual(fix.decide(ext4, (REPO, 12, HEAD_4)).action, "give-up")

    def test_mid_wait_state_changes_full_lifecycle(self) -> None:
        att1 = f"fix:{REPO}#14:{HEAD_1}"
        att2 = f"continue:{REPO}#14:{HEAD_1}:resend"
        stream = [
            {"event": "gate_queued", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 1, "kind": "gate"},
            _finding(REPO, 14, HEAD_1, "major", "race condition", "worker.py", 91),
            _fail_verdict(REPO, 14, HEAD_1),
            {"event": "fix_sent", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 100, "kind": "fix"},
            {"event": "dropped", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 100, "kind": "fix"},
            {"event": "fix_sent", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 101, "attempt": att1, "kind": "fix"},
            {"event": "launched", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 101, "thread": "T-fix1", "attempt": att1, "kind": "fix"},
            {"event": "job_ended", "attempt": att1, "data": {"outcome": "finished"}},
            {"event": "fix_resent", "repo": REPO, "pr": 14, "head": HEAD_1, "item": 102, "attempt": att2, "kind": "continue", "data": {"suffix": "resend"}},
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

        # Next head passes and merges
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

        # Round cap takes precedence over owned_by_live_builder
        owned_at_cap = [
            _finding(REPO_B, 15, HEAD_1, "major", "bug 1"), _fail_verdict(REPO_B, 15, HEAD_1),
            _finding(REPO_B, 15, HEAD_2, "major", "bug 2"), _fail_verdict(REPO_B, 15, HEAD_2),
            {"event": "fix_skipped_owned", "repo": REPO_B, "pr": 15, "head": HEAD_3, "data": {"owner": "Shyam"}},
            _finding(REPO_B, 15, HEAD_3, "major", "bug 3"), _fail_verdict(REPO_B, 15, HEAD_3),
        ]
        dec_cap = fix.decide(owned_at_cap, (REPO_B, 15, HEAD_3))
        self.assertEqual((dec_cap.action, dec_cap.reason), ("give-up", "round_cap"))

        # Recut, SPLIT, repo_access_blocked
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
        # Transient timeout or finding with code location does NOT trigger repo_access_blocked
        transient = [
            _finding(REPO, 18, HEAD_1, "major", "permission denied after timeout 503", path="", line=None),
            _fail_verdict(REPO, 18, HEAD_1),
        ]
        self.assertEqual(fix.decide(transient, (REPO, 18, HEAD_1)).action, "send-fix")

    def test_unknown_event_shapes_bad_input_and_partial_failure(self) -> None:
        bad_stream = [
            "not-a-dict",
            None,
            {"event": 123},
            {"event": "fix", "data": "not-a-dict"},
            {"event": "fix_mystery_v9", "repo": REPO, "pr": 19, "head": HEAD_1, "data": {}},
            {"event": "gate_finding", "repo": REPO, "pr": 19, "head": HEAD_1, "data": {"severity": "blocker"}},
            {"event": "round_cap", "repo": REPO, "pr": 19, "head": HEAD_1, "data": {"reviews": "three"}},
            {"event": "fix_sent", "repo": REPO, "pr": True, "head": HEAD_1, "data": {}},
            # Partial failure: valid events after malformed rows still decide cleanly
            _finding(REPO, 19, HEAD_1, "major", "real bug", "app.py", 7),
            _fail_verdict(REPO, 19, HEAD_1),
        ]
        dec = fix.decide(iter(bad_stream), (REPO, 19, HEAD_1))
        self.assertEqual(dec.action, "send-fix")
        self.assertEqual(len(dec.unknown), 8)
        self.assertEqual(
            [u["reason"] for u in dec.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data",
             "unknown_fix_event", "bad_finding_severity", "bad_round_cap_payload", "bad_fix_target"],
        )
        # Bad caller inputs fail safe
        for bad_state in (None, "events", 42, {"other": []}):
            d = fix.decide(bad_state, (REPO, 19, HEAD_1))
            self.assertEqual((d.action, d.reason), ("wait", "invalid_state"))
        for bad_pr in ("", "no-slash#1", (REPO, True), (REPO, 0), {"repo": REPO, "pr": -1}, None):
            d = fix.decide([], bad_pr)
            self.assertEqual((d.action, d.reason), ("wait", "invalid_pr"))

    def test_multi_value_interleaved_prs_heads_and_repos(self) -> None:
        stream = [
            _finding(REPO, 20, HEAD_1, "major", "bug A", "a.py", 1),
            _fail_verdict(REPO, 20, HEAD_1),
            _finding(REPO, 21, HEAD_1, "minor", "nit B", "b.py", 2),
            _fail_verdict(REPO, 21, HEAD_1),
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


class V2FixReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_agreement_and_lifecycle(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")

        pure = replay_day(journal_path, "2026-12-05")
        self.assertGreater(pure["real_total"], 0, "zero-witness replay is invalid")
        self.assertEqual(pure["max_unknown"], 0)
        # Automated-fix repos: 100% exact agreement (13/13)
        self.assertGreater(pure["auto_total"], 0)
        self.assertEqual(pure["auto_agree"], pure["auto_total"], f"auto mismatches: {pure['mismatches']}")
        # Overall pure journal: >= 93% (46/49), only diffs are mac-ops build=here loose-merges
        self.assertGreaterEqual(pure["agree"] / pure["real_total"], 0.93)
        for m in pure["mismatches"]:
            self.assertEqual(m["class"], "build_here_loose_merge", f"unexpected mismatch: {m}")

        # With build="here" repo config for mac-ops: 100% agreement (49/49)
        configured = replay_day(journal_path, "2026-12-05", build_here_repos=frozenset({REPO_B}))
        self.assertEqual(configured["agree"], configured["real_total"], f"configured mismatches: {configured['mismatches']}")
        self.assertEqual(configured["briefs_checked"], 8)

        # Real mid-wait dropped-retry lifecycle witness on alpha-agent#761@c59a9687
        all_rows = pure["all_rows"]
        pr761 = [r for r in all_rows[:pure["d_end"] + 1] if r.get("repo") == REPO and r.get("pr") == 761]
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
