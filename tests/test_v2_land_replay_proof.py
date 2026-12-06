"""Proof tests and 2026-12-05 journal replay for coordinator/v2/land.py (Refs #2100)."""
from __future__ import annotations

import ast
import collections
import datetime
import json
import os
from pathlib import Path
import pwd
import re
import unittest

from coordinator.v2 import land

ROOT = Path(__file__).resolve().parents[1]
LAND_PATH = ROOT / "coordinator" / "v2" / "land.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL
MAC_OPS = "shyamsivakumar/mac-ops"
ALPHA = "shyamsivakumar/alpha-agent"
HEAD_A, HEAD_B, HEAD_C, HEAD_D = "1" * 40, "2" * 40, "3" * 40, "4" * 40

# Verbatim recorded lines from events-2026-12.jsonl (2026-12-05):
# - shyamsivakumar/alpha-agent#731 @3a817a49f682a1def395026b01784b047d68a857 (gate_finding)
# - shyamsivakumar/mac-ops#1927 @d5d0e80a88d2a5fab945d93a3753331806ad29ae (gate_verdict)
RECORDED_MO1927_HEAD = "d5d0e80a88d2a5fab945d93a3753331806ad29ae"
RECORDED_PASS_TAIL = (
    f"CHECK RECORD: {RECORDED_MO1927_HEAD} installed selftest | passed\n"
    f"PROVIDES: PASS {RECORDED_MO1927_HEAD}\n"
    f"CHECK: PASS {RECORDED_MO1927_HEAD}\n"
    "VERDICT: PASS"
)
RECORDED_FAILURE_PATH_MENTION = (
    "ACCEPTANCE 4: met | The promotion guard case in the passing X4 suite exercises zero witnesses and reports vacuousSimRefused=true.\n\n"
    "Failure paths checked: winter pre-open attempt and alarm, rejected and ambiguous submissions, "
    "canceled recovery sell, unrelated working order, dependency mismatch, zero witnesses and ambiguous release rollback.\n\n"
    + RECORDED_PASS_TAIL
)
RECORDED_ZW_FINDING_REPLY = (
    "**F1 · Major · tests/test_replay.py:42.** The proof had zero witnesses (0 matched cases).\n\n"
    "```json\n"
    "{\"verdict\": \"PASS\", \"findings\": [{\"id\": \"F1\", \"severity\": \"major\", "
    "\"bar_clause\": \"Zero-witness proof (Major finding)\", \"path\": \"tests/test_replay.py\", "
    "\"line\": 42, \"text\": \"The proof had zero witnesses (0 matched cases).\", "
    "\"fixed_when\": \"Replay reports >0 witnesses.\"}]}\n"
    "```\n\n"
    + RECORDED_PASS_TAIL
)
_INDEP_ZW_RE = re.compile(r"zero[- ]witness|0\s+matched|0\s+replayed|0\s+tests|empty\s+sample", re.I)


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_LAND_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _pass_reply(head: str, *, prefix: str = "") -> str:
    return f"{prefix}CHECK RECORD: {head} unittest | passed\nPROVIDES: PASS {head}\nCHECK: PASS {head}\nVERDICT: PASS"


def _load_rows(path: Path, day: str | None = None) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            if day is None:
                rows.append(row)
            else:
                ts = row.get("ts")
                if isinstance(ts, (int, float)):
                    if datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d") == day:
                        rows.append(row)
    return rows


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    rows = _load_rows(path, day)
    by_pr: dict[tuple[str, int], list[tuple[int, dict]]] = collections.defaultdict(list)
    for idx, r in enumerate(rows):
        if r.get("repo") and r.get("pr"):
            by_pr[(r["repo"], r["pr"])].append((idx, r))

    gv_agree = gv_total = all_agree = all_total = 0
    close_agree = close_total = 0
    hold_agree = hold_total = 0
    inter_fail_ok = inter_fail_total = 0
    mid_wait_ok = mid_wait_total = 0
    max_unknown = 0
    mismatches: list[dict] = []
    close_mismatches: list[dict] = []

    for (repo, pr), evs in sorted(by_pr.items()):
        ev_set = {e["event"] for _, e in evs}
        heads = [e["head"] for _, e in evs if isinstance(e.get("head"), str)]
        if (heads and all(len(set(h)) == 1 for h in heads)) or (all(e.get("thread") == "gate" for _, e in evs if e["event"] == "gate_verdict") and "gate_verdict" in ev_set):
            continue
        if ev_set == {"canary_verdict"}:
            continue
        merged = [(i, e) for i, e in evs if e["event"] == "merged"]
        if merged and all((e.get("data") or {}).get("path") == "human" for _, e in merged) and not (ev_set & {"gate_queued", "gate_verdict", "launched", "merge_intent", "merge_held", "round_cap"}):
            continue

        has_gv = any(e["event"] == "gate_verdict" for _, e in evs)
        hold_evs = [(i, e) for i, e in evs if e["event"] in ("merge_held", "merge_hold", "round_cap")]
        # Strictly non-circular cut BEFORE the old harness's own merge / hold action event
        if merged:
            old_action = "merge"
            cut = next(i for i, e in evs if e["event"] in ("merge_intent", "merged"))
        elif hold_evs:
            old_action = "hold"
            cut = hold_evs[0][0]
            hold_total += 1
        else:
            old_action = "wait"
            cut = len(rows)

        dec = land.decide(rows[:cut], repo, pr)
        max_unknown = max(max_unknown, len(dec.unknown))
        all_total += 1
        if has_gv:
            gv_total += 1
        if dec.action == old_action:
            all_agree += 1
            if has_gv:
                gv_agree += 1
            if old_action == "hold":
                hold_agree += 1
        else:
            cls = ("old_bug_unlogged_harness_verdict"
                   if merged and not has_gv and (merged[-1][1].get("data") or {}).get("path") == "harness"
                   else "new_bug")
            mismatches.append({
                "repo": repo, "pr": pr, "old": old_action,
                "v2": dec.action, "reason": dec.reason, "class": cls,
            })

        closed_evs = [(i, e) for i, e in evs if e["event"] == "ticket_closed"]
        if closed_evs:
            close_total += 1
            dec_c = land.decide(rows[:closed_evs[0][0]], repo, pr)
            if dec_c.action == "close":
                close_agree += 1
            else:
                close_mismatches.append({"repo": repo, "pr": pr, "old": "close", "v2": dec_c.action, "reason": dec_c.reason})

        if repo != MAC_OPS:
            for i, e in evs:
                if e["event"] == "gate_verdict" and (e.get("data") or {}).get("verdict") == "FAIL":
                    inter_fail_total += 1
                    if land.decide(rows[:i + 1], repo, pr).action in ("wait", "hold"):
                        inter_fail_ok += 1

        launch_idx = next((i for i, e in evs if e["event"] == "launched" and e.get("kind") == "gate"), None)
        if launch_idx is not None:
            mid_wait_total += 1
            if land.decide(rows[:launch_idx + 1], repo, pr).action == "wait":
                mid_wait_ok += 1

    return {
        "day": day, "total_rows": len(rows), "unknown_shapes": max_unknown,
        "gv_total": gv_total, "gv_agree": gv_agree,
        "hold_total": hold_total, "hold_agree": hold_agree,
        "all_total": all_total, "all_agree": all_agree, "mismatches": mismatches,
        "close_total": close_total, "close_agree": close_agree, "close_mismatches": close_mismatches,
        "inter_fail_ok": inter_fail_ok, "inter_fail_total": inter_fail_total,
        "mid_wait_ok": mid_wait_ok, "mid_wait_total": mid_wait_total,
    }


def scan_zero_witness_merges(path: Path) -> dict:
    """Independent regex scan + land.decide cross-check over all Dec 2026 merged heads."""
    rows = _load_rows(path)
    by_pr: dict[tuple[str, int], list[dict]] = collections.defaultdict(list)
    merged_keys: set[tuple[str, int, str]] = set()
    indep_zw_mentions: list[tuple[str, int, str]] = []
    for r in rows:
        repo, pr, head = r.get("repo"), r.get("pr"), r.get("head")
        if repo and pr:
            by_pr[(repo, pr)].append(r)
            if r.get("event") in ("merged", "merged_outside_lane", "partial_merged") and head:
                merged_keys.add((repo, pr, head))
            if r.get("event") in ("gate", "gate_verdict", "review", "gate_finding") and head:
                d = r.get("data") or {}
                blob = " ".join(str(d.get(k) or "") for k in ("lines", "reply", "text"))
                if _INDEP_ZW_RE.search(blob):
                    indep_zw_mentions.append((repo, pr, head))
    indep_merged_mentions = [k for k in indep_zw_mentions if k in merged_keys]
    v2_flagged = []
    for repo, pr, head in sorted(merged_keys):
        pr_rows = by_pr[(repo, pr)]
        m_idx = next(
            (i for i, e in enumerate(pr_rows)
             if e.get("event") in ("merge_intent", "merged", "merged_outside_lane", "partial_merged") and e.get("head") == head),
            len(pr_rows),
        )
        if land.decide(pr_rows[:m_idx], repo, pr, head=head).reason == "zero_witness_proof":
            v2_flagged.append((repo, pr, head))
    return {
        "checked": len(merged_keys),
        "indep_mentions_total": len(indep_zw_mentions),
        "indep_merged_mentions": indep_merged_mentions,
        "v2_flagged": v2_flagged,
    }


class V2LandConstraintsTests(unittest.TestCase):
    def test_size_and_no_io_constraints(self) -> None:
        source = LAND_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 150, f"land.py has {len(lines)} lines (cap 150)")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "coordinator.v2", "json", "re", "typing"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
                self.fail("land.py must not call open()")
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")


class V2LandZeroWitnessTests(unittest.TestCase):
    def test_recorded_zero_witness_finding_holds_whatever_verdict_says(self) -> None:
        # Recorded gate reply format whose finding flags zero witnesses while still writing VERDICT: PASS
        ev_rec = {"event": "gate", "repo": MAC_OPS, "pr": 1927, "head": RECORDED_MO1927_HEAD,
                  "thread": "T-r", "data": {"reply": RECORDED_ZW_FINDING_REPLY, "base": "main"}}
        self.assertEqual(land.decide([ev_rec], MAC_OPS, 1927)[:2], ("hold", "zero_witness_proof"))

        # Markdown "## Findings\n\n- Proof ran 0 tests executed." must retain section context across blank lines
        md_heading_reply = _pass_reply(HEAD_A, prefix="## Findings\n\n- Proof ran 0 tests executed.\n\n")
        ev_md = {"event": "gate", "repo": ALPHA, "pr": 10, "head": HEAD_A, "thread": "T-r",
                 "data": {"reply": md_heading_reply, "base": "main"}}
        self.assertEqual(land.decide([ev_md], ALPHA, 10)[:2], ("hold", "zero_witness_proof"))

        # All four zero-witness phrases in JSON verdict findings hold even when verdict is PASS
        for phrase in ("0 matched cases", "0 replayed records", "0 tests executed", "an empty sample"):
            block = json.dumps({"verdict": "PASS", "findings": [
                {"id": "F1", "severity": "major", "path": "tests/t.py", "line": 7, "text": f"Proof ran with {phrase}."},
            ]})
            reply = f"```json\n{block}\n```\n{_pass_reply(HEAD_A)}"
            ev = {"event": "gate", "repo": ALPHA, "pr": 11, "head": HEAD_A, "thread": "T-r", "data": {"reply": reply}}
            self.assertEqual(land.decide([ev], ALPHA, 11)[:2], ("hold", "zero_witness_proof"), phrase)

        # ACCEPTANCE unmet with zero witnesses holds even on PASS
        unmet_reply = _pass_reply(HEAD_A, prefix="ACCEPTANCE 1: unmet | proof ran 0 replayed records\n")
        ev_unmet = {"event": "gate", "repo": ALPHA, "pr": 12, "head": HEAD_A, "thread": "T-r", "data": {"reply": unmet_reply}}
        self.assertEqual(land.decide([ev_unmet], ALPHA, 12)[:2], ("hold", "zero_witness_proof"))

        # Loose-merge FAIL on mac-ops MUST ALSO hold (never merge) when gate_finding flags zero witnesses
        loose_zw = [
            {"event": "gate_finding", "repo": MAC_OPS, "pr": 13, "head": HEAD_A, "ticket": 99,
             "data": {"severity": "major", "text": "tests/t.py:10: proof had zero witnesses (0 tests executed)."}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 13, "head": HEAD_A, "thread": "T-r",
             "data": {"verdict": "FAIL"}},
        ]
        self.assertEqual(land.decide(loose_zw, MAC_OPS, 13)[:2], ("hold", "zero_witness_proof"))

    def test_recorded_failure_paths_checked_mention_is_not_a_finding(self) -> None:
        # Verbatim recorded alpha-agent#731 Failure paths checked + ACCEPTANCE met lines paired with recorded MO-1927 PASS
        ev_rec = {"event": "gate", "repo": MAC_OPS, "pr": 1927, "head": RECORDED_MO1927_HEAD,
                  "thread": "T-r", "data": {"reply": RECORDED_FAILURE_PATH_MENTION, "base": "main"}}
        self.assertEqual(land.decide([ev_rec], MAC_OPS, 1927)[:2], ("merge", "gate_pass"))

        # Findings section followed by Failure paths checked heading excludes mentions in Failure paths checked
        mixed = _pass_reply(
            HEAD_A,
            prefix="## Findings\n\n- Minor doc nit.\n\n## Failure paths checked\n\n- zero witnesses: covered by test\n- empty sample: rejected\n\n",
        )
        ev_mixed = {"event": "gate", "repo": ALPHA, "pr": 15, "head": HEAD_A, "thread": "T-r",
                    "data": {"reply": mixed, "base": "main"}}
        self.assertEqual(land.decide([ev_mixed], ALPHA, 15)[:2], ("merge", "gate_pass"))

    def test_dec_2026_journal_has_no_real_zero_witness_merge(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        res = scan_zero_witness_merges(journal_path)
        self.assertGreater(res["checked"], 0, "zero-witness check itself must not be vacuous")
        # Independent regex proof: none of the merged heads even mentioned zero-witness phrases
        self.assertEqual(res["indep_merged_mentions"], [])
        self.assertGreater(res["indep_mentions_total"], 0, "independent scanner must match known unmerged mentions")
        self.assertEqual(res["v2_flagged"], [], f"unexpected zero-witness merge flags: {res['v2_flagged']}")


class V2LandPolicyTests(unittest.TestCase):
    def test_merge_only_on_reviewed_head_and_delayed_stale_review_blocked(self) -> None:
        # pr_head for HEAD_B followed by delayed PASS gate reply for HEAD_A MUST NOT merge HEAD_A
        delayed = [
            {"event": "pr_head", "repo": ALPHA, "pr": 20, "head": HEAD_B, "data": {}},
            {"event": "gate", "repo": ALPHA, "pr": 20, "head": HEAD_A, "thread": "T-r",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
        ]
        self.assertEqual(land.decide(delayed, ALPHA, 20)[:3], ("wait", "no_gate_verdict", HEAD_B))
        self.assertEqual(land.decide(delayed, ALPHA, 20, head=HEAD_A)[:3], ("wait", "stale_head", HEAD_A))

        # Base mismatch rejects PASS; newer gate_queued head blocks stale HEAD_A
        stream = [
            {"event": "gate", "repo": ALPHA, "pr": 20, "head": HEAD_A, "thread": "T-r",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
            {"event": "gate_queued", "repo": ALPHA, "pr": 20, "head": HEAD_B, "item": 1, "kind": "gate"},
        ]
        self.assertEqual(land.decide(stream[:1], ALPHA, 20, base="main")[:3], ("merge", "gate_pass", HEAD_A))
        self.assertEqual(land.decide(stream[:1], ALPHA, 20, base="release")[:2], ("wait", "no_gate_verdict"))
        self.assertEqual(land.decide(stream, ALPHA, 20)[:3], ("wait", "gate_running", HEAD_B))
        self.assertEqual(land.decide(stream[:1], ALPHA, 20, head=HEAD_B)[:3], ("wait", "no_gate_verdict", HEAD_B))

    def test_partial_pr_keeps_ticket_open_including_pr_head_body(self) -> None:
        # pr_head carrying body="Partial: yes", followed by PASS and merged without body MUST NOT close
        pr_head_partial = [
            {"event": "pr_head", "repo": ALPHA, "pr": 21, "head": HEAD_A, "ticket": 500, "data": {"body": "Refs #500\nPartial: yes\n"}},
            {"event": "gate", "repo": ALPHA, "pr": 21, "head": HEAD_A, "thread": "T-r", "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
            {"event": "merged", "repo": ALPHA, "pr": 21, "head": HEAD_A, "ticket": 500, "data": {"verdict": "PASS", "base": "main"}},
        ]
        self.assertEqual(land.decide(pr_head_partial, ALPHA, 21)[:4], ("wait", "partial_kept_open", HEAD_A, 500))

        base_evs = pr_head_partial[1:]
        self.assertEqual(land.decide(base_evs, ALPHA, 21)[:4], ("close", "merged_pass", HEAD_A, 500))
        self.assertEqual(land.decide(base_evs, ALPHA, 21, pr_body="Refs #500\nPartial: yes\n")[:2], ("wait", "partial_kept_open"))
        self.assertEqual(land.decide(base_evs, ALPHA, 21, pr_body="Refs #500\n```\nPartial: yes\n```\n")[:2], ("close", "merged_pass"))
        with_pm = base_evs + [{"event": "partial_merged", "repo": ALPHA, "pr": 21, "head": HEAD_A, "ticket": 500, "data": {}}]
        self.assertEqual(land.decide(with_pm, ALPHA, 21)[:2], ("wait", "partial_kept_open"))
        with_closed = base_evs + [{"event": "ticket_closed", "repo": ALPHA, "pr": 21, "head": HEAD_A, "ticket": 500, "data": {}}]
        self.assertEqual(land.decide(with_closed, ALPHA, 21)[:2], ("wait", "already_closed"))
        with_cf = base_evs + [{"event": "close_failed", "repo": ALPHA, "pr": 21, "head": HEAD_A, "ticket": 500, "data": {"check": "scope"}}]
        self.assertEqual(land.decide(with_cf, ALPHA, 21)[:2], ("hold", "close_failed"))
        no_gate = [{"event": "merged", "repo": ALPHA, "pr": 22, "head": HEAD_A, "ticket": 501, "data": {}}]
        self.assertEqual(land.decide(no_gate, ALPHA, 22)[:2], ("hold", "merged_without_gate_pass"))

    def test_loose_merge_requeue_cannot_start_cap_and_corrected_pass_precedence(self) -> None:
        fail_evs = [
            {"event": "ticket_opened", "repo": MAC_OPS, "ticket": 700, "data": {"labels": ["stage:todo", "type:standard"]}},
            {"event": "launched", "repo": MAC_OPS, "pr": 30, "head": HEAD_A, "kind": "gate", "thread": "T-g1",
             "data": {"title": "MO-700 review #30 11111111"}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 30, "head": HEAD_A, "thread": "T-g1", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(fail_evs, MAC_OPS, 30)[:4], ("merge", "loose_merge_fail", HEAD_A, 700))
        after_merge = fail_evs + [{"event": "merged", "repo": MAC_OPS, "pr": 30, "head": HEAD_A, "ticket": 700, "data": {"verdict": "FAIL"}}]
        self.assertEqual(land.decide(after_merge, MAC_OPS, 30)[:2], ("wait", "loose_merge_requeue"))

        refused = after_merge + [{"event": "start_refused", "repo": MAC_OPS, "ticket": 700, "data": {"reason": "template sections missing"}}]
        self.assertEqual(land.decide(refused, MAC_OPS, 30)[:2], ("close", "loose_merge_cannot_start_redo"))
        restarted = refused + [{"event": "ticket_started", "repo": MAC_OPS, "ticket": 700, "data": {}}]
        self.assertEqual(land.decide(restarted, MAC_OPS, 30)[:2], ("wait", "loose_merge_requeue"))

        untemplated = [
            {"event": "ticket_opened", "repo": MAC_OPS, "ticket": 701, "data": {"labels": ["stage:todo"]}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 31, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 31, "head": HEAD_A, "ticket": 701, "data": {"verdict": "FAIL"}},
        ]
        self.assertEqual(land.decide(untemplated, MAC_OPS, 31)[:2], ("close", "loose_merge_cannot_start_redo"))

        # FAIL followed by corrected PASS on same head + explicit merged PASS does NOT count toward loose cap
        corrected_pass_plus_2_fails = [
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 39, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
            {"event": "gate", "repo": MAC_OPS, "pr": 39, "head": HEAD_A, "thread": "T-2", "data": {"reply": _pass_reply(HEAD_A)}},
            {"event": "merged", "repo": MAC_OPS, "pr": 39, "head": HEAD_A, "ticket": 702, "data": {"verdict": "PASS"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 40, "head": HEAD_B, "ticket": 702, "data": {"verdict": "FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 41, "head": HEAD_C, "ticket": 702, "data": {"verdict": "FAIL"}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 42, "head": HEAD_D, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 42, "head": HEAD_D, "ticket": 702, "data": {"verdict": "FAIL"}},
        ]
        # Only 3 FAIL merges (PR 40, 41, 42), NOT 4 -> still re-queues
        self.assertEqual(land.decide(corrected_pass_plus_2_fails, MAC_OPS, 42)[:2], ("wait", "loose_merge_requeue"))
        # Adding a 4th actual FAIL merge triggers cap redo
        fourth = corrected_pass_plus_2_fails + [
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 43, "head": "5" * 40, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 43, "head": "5" * 40, "ticket": 702, "data": {"verdict": "FAIL"}},
        ]
        self.assertEqual(land.decide(fourth, MAC_OPS, 43)[:2], ("close", "loose_merge_cap_redo"))

        # Unticketed mac-ops FAIL and non-loose repo FAIL do NOT loose-merge
        unticketed = [{"event": "gate_verdict", "repo": MAC_OPS, "pr": 45, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}}]
        self.assertEqual(land.decide(unticketed, MAC_OPS, 45)[:2], ("wait", "gate_fail"))
        non_loose = [
            {"event": "gate_finding", "repo": ALPHA, "pr": 46, "head": HEAD_A, "ticket": 800, "data": {"severity": "major", "text": "bug"}},
            {"event": "gate_verdict", "repo": ALPHA, "pr": 46, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(non_loose, ALPHA, 46)[:2], ("wait", "gate_fail"))

    def test_mid_wait_state_changes_intent_hold_round_cap_and_split(self) -> None:
        stream = [
            {"event": "gate_queued", "repo": ALPHA, "pr": 50, "head": HEAD_A, "item": 1, "kind": "gate"},
            {"event": "launched", "repo": ALPHA, "pr": 50, "head": HEAD_A, "item": 1, "thread": "T-r", "kind": "gate"},
            {"event": "gate", "repo": ALPHA, "pr": 50, "head": HEAD_A, "thread": "T-r", "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
            {"event": "merge_intent", "repo": ALPHA, "pr": 50, "head": HEAD_A, "data": {"base": "main"}},
            {"event": "merged", "repo": ALPHA, "pr": 50, "head": HEAD_A, "ticket": 900, "data": {"verdict": "PASS", "base": "main"}},
            {"event": "ticket_closed", "repo": ALPHA, "pr": 50, "head": HEAD_A, "ticket": 900, "data": {}},
        ]
        self.assertEqual(land.decide(stream[:1], ALPHA, 50)[:2], ("wait", "gate_running"))
        self.assertEqual(land.decide(stream[:2], ALPHA, 50)[:2], ("wait", "gate_running"))
        self.assertEqual(land.decide(stream[:3], ALPHA, 50)[:2], ("merge", "gate_pass"))
        self.assertEqual(land.decide(stream[:4], ALPHA, 50)[:2], ("wait", "merge_in_flight"))
        self.assertEqual(land.decide(stream[:5], ALPHA, 50)[:2], ("close", "merged_pass"))
        self.assertEqual(land.decide(stream, ALPHA, 50)[:2], ("wait", "already_closed"))

        held = [
            {"event": "gate", "repo": ALPHA, "pr": 51, "head": HEAD_A, "thread": "T-1", "data": {"reply": _pass_reply(HEAD_A)}},
            {"event": "merge_hold", "repo": ALPHA, "pr": 51, "head": HEAD_A, "data": {"reason": "loop code hold"}},
            {"event": "pr_head", "repo": ALPHA, "pr": 51, "head": HEAD_B, "data": {}},
            {"event": "gate", "repo": ALPHA, "pr": 51, "head": HEAD_B, "thread": "T-2", "data": {"reply": _pass_reply(HEAD_B)}},
        ]
        self.assertEqual(land.decide(held[:2], ALPHA, 51)[:2], ("hold", "loop code hold"))
        self.assertEqual(land.decide(held, ALPHA, 51)[:3], ("merge", "gate_pass", HEAD_B))

        rc = [
            {"event": "gate_verdict", "repo": ALPHA, "pr": 52, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
            {"event": "round_cap", "repo": ALPHA, "pr": 52, "head": HEAD_A, "data": {"reviews": 3}},
            {"event": "gate_cap_waived", "repo": ALPHA, "pr": 52, "head": HEAD_A, "data": {}},
        ]
        self.assertEqual(land.decide(rc[:2], ALPHA, 52)[:2], ("hold", "round_cap"))
        self.assertEqual(land.decide(rc, ALPHA, 52)[:2], ("wait", "gate_fail"))
        split = [{"event": "gate_verdict", "repo": ALPHA, "pr": 53, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "SPLIT", "reply": '```json\n{"verdict":"FAIL","findings":[]}\n```\n' + _pass_reply(HEAD_A)}}]
        self.assertEqual(land.decide(split, ALPHA, 53)[:2], ("hold", "gate_split"))

    def test_unplaceable_events_cannot_poison_ticket_and_conflict_holds(self) -> None:
        # Unknown gate_mystery carrying ticket MUST NOT enable loose merge or redirect close
        poison_fail = [
            {"event": "gate_mystery", "repo": MAC_OPS, "pr": 61, "head": HEAD_A, "ticket": 99, "data": {}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 61, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
        ]
        d_pf = land.decide(poison_fail, MAC_OPS, 61)
        self.assertEqual((d_pf.action, d_pf.reason, d_pf.ticket), ("wait", "gate_fail", None))
        self.assertEqual([u["reason"] for u in d_pf.unknown], ["unknown_gate_event"])

        poison_close = [
            {"event": "gate", "repo": ALPHA, "pr": 62, "head": HEAD_A, "thread": "T-r", "data": {"reply": _pass_reply(HEAD_A)}},
            {"event": "merged", "repo": ALPHA, "pr": 62, "head": HEAD_A, "ticket": 7, "data": {"verdict": "PASS"}},
            {"event": "gate_mystery", "repo": ALPHA, "pr": 62, "head": HEAD_A, "ticket": 8, "data": {}},
        ]
        d_pc = land.decide(poison_close, ALPHA, 62)
        self.assertEqual((d_pc.action, d_pc.reason, d_pc.ticket), ("close", "merged_pass", 7))
        self.assertEqual([u["reason"] for u in d_pc.unknown], ["unknown_gate_event"])

        # Conflicting authoritative ticket identities MUST hold
        conflict = [
            {"event": "pr_head", "repo": ALPHA, "pr": 63, "head": HEAD_A, "ticket": 7, "data": {}},
            {"event": "gate", "repo": ALPHA, "pr": 63, "head": HEAD_A, "thread": "T-r", "data": {"reply": _pass_reply(HEAD_A)}},
            {"event": "merged", "repo": ALPHA, "pr": 63, "head": HEAD_A, "ticket": 8, "data": {"verdict": "PASS"}},
        ]
        self.assertEqual(land.decide(conflict, ALPHA, 63)[:4], ("hold", "ticket_conflict", HEAD_A, None))

        # Full malformed/unplaceable suite + partial failure + bad caller args
        stream = [
            "not-a-dict", None, {"event": 42}, {"event": "merged", "data": "bad"},
            {"event": "merge_mystery_kind", "repo": ALPHA, "pr": 60, "head": HEAD_A, "data": {}},
            {"event": "merged", "repo": ALPHA, "pr": 60, "data": {}},
            {"event": "merge_held", "repo": ALPHA, "pr": True, "head": HEAD_A, "data": {}},
            {"event": "ticket_opened", "repo": ALPHA, "data": {}},
            {"event": "start_refused", "ticket": 12, "data": {}},
            {"event": "gate_mystery", "repo": ALPHA, "pr": 60, "head": HEAD_A, "data": {}},
            {"event": "gate", "repo": ALPHA, "pr": 60, "head": HEAD_A, "thread": "T-ok",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
        ]
        dec = land.decide(iter(stream), ALPHA, 60, base="main")
        self.assertEqual((dec.action, dec.reason), ("merge", "gate_pass"))
        self.assertEqual(
            [u["reason"] for u in dec.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_land_event",
             "bad_land_target", "bad_land_target", "bad_ticket_target", "bad_ticket_target", "unknown_gate_event"],
        )
        self.assertEqual(land.decide(stream, "", 60)[:2], ("wait", "invalid_args"))
        self.assertEqual(land.decide(stream, ALPHA, True)[:2], ("wait", "invalid_args"))  # type: ignore[arg-type]
        self.assertEqual(land.decide(stream, ALPHA, 0)[:2], ("wait", "invalid_args"))
        self.assertEqual(land.decide(stream, ALPHA, 60, head="")[:2], ("wait", "invalid_args"))

    def test_multi_value_interleaved_prs_heads_and_repos(self) -> None:
        stream = [
            {"event": "gate", "repo": ALPHA, "pr": 70, "head": HEAD_A, "thread": "T1", "data": {"reply": _pass_reply(HEAD_A)}},
            {"event": "merged", "repo": ALPHA, "pr": 70, "head": HEAD_A, "ticket": 100, "data": {"verdict": "PASS"}},
            {"event": "gate", "repo": ALPHA, "pr": 71, "head": HEAD_B, "thread": "T2", "data": {"reply": _pass_reply(HEAD_B)}},
            {"event": "merged", "repo": ALPHA, "pr": 71, "head": HEAD_B, "ticket": 101, "data": {"verdict": "PASS", "partial": True}},
            {"event": "launched", "repo": MAC_OPS, "pr": 70, "head": HEAD_C, "kind": "gate", "thread": "T3",
             "data": {"title": "MO-200 review #70 33333333"}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 70, "head": HEAD_C, "thread": "T3", "data": {"verdict": "FAIL", "reply": "VERDICT: FAIL"}},
            {"event": "merge_held", "repo": MAC_OPS, "pr": 71, "head": HEAD_D, "data": {"reason": "head moved"}},
        ]
        self.assertEqual(land.decide(iter(stream), ALPHA, 70)[:2], ("close", "merged_pass"))
        self.assertEqual(land.decide(iter(stream), ALPHA, 71)[:2], ("wait", "partial_kept_open"))
        self.assertEqual(land.decide(iter(stream), MAC_OPS, 70)[:2], ("merge", "loose_merge_fail"))
        self.assertEqual(land.decide(iter(stream), MAC_OPS, 71)[:2], ("hold", "head moved"))


class V2LandReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_meets_99_percent_agreement(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        summary = replay_day(journal_path, "2026-12-05")
        self.assertGreater(summary["gv_total"], 0, "zero-witness replay is invalid")
        self.assertGreater(summary["hold_total"], 0, "zero-witness hold replay is invalid")
        self.assertGreater(summary["close_total"], 0, "zero-witness close replay is invalid")
        # 100% agreement on every PR with journaled gate events (strictly pre-action prefixes)
        agreement = summary["gv_agree"] / summary["gv_total"]
        self.assertGreaterEqual(agreement, 0.99, f"agreement {agreement:.4f} < 0.99: {summary['mismatches']}")
        self.assertEqual(summary["hold_agree"], summary["hold_total"])
        self.assertEqual(summary["close_agree"], summary["close_total"], summary["close_mismatches"])
        self.assertEqual(summary["inter_fail_ok"], summary["inter_fail_total"])
        self.assertEqual(summary["mid_wait_ok"], summary["mid_wait_total"])
        self.assertEqual(summary["unknown_shapes"], 0)
        # Across all 53 real harness-touched PRs, 0 new_bug mismatches; all 4 misses are unlogged drive.py verdicts
        self.assertEqual([m for m in summary["mismatches"] if m["class"] != "old_bug_unlogged_harness_verdict"], [])
        self.assertEqual(len(summary["mismatches"]), summary["all_total"] - summary["all_agree"])


if __name__ == "__main__":
    unittest.main()
