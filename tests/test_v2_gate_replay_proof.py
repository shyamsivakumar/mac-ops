"""Proof tests and non-circular 2026-12-05 journal replay for coordinator/v2/gate.py (Refs #2099)."""
from __future__ import annotations

import ast
import collections
import datetime
import json
import os
from pathlib import Path
import pwd
import unittest

from coordinator.v2 import gate

ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "coordinator" / "v2" / "gate.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL
REPO = "shyamsivakumar/mac-ops"
HEAD_A = "1" * 40
HEAD_B = "2" * 40
BASE_SHA_A = "a" * 40
BASE_SHA_B = "b" * 40
LEAK_TS_MIN, LEAK_TS_MAX = 1796447925.0, 1796447950.0


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_GATE_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _pass_reply(head: str, *, extra: str = "") -> str:
    return f"{extra}CHECK RECORD: {head} unittest | passed\nPROVIDES: PASS {head}\nCHECK: PASS {head}\nVERDICT: PASS"


def _is_leaked_selftest_row(row: dict) -> bool:
    head = row.get("head")
    ts = row.get("ts")
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    return (row.get("thread") == "gate"
            and isinstance(head, str) and len(head) == 40 and len(set(head)) == 1
            and isinstance(ts, (int, float)) and LEAK_TS_MIN <= ts <= LEAK_TS_MAX
            and data.get("reviewer_model") is None and data.get("base_sha") is None)


def _load_day(path: Path, day: str) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            ts = row.get("ts")
            if isinstance(ts, (int, float)):
                if datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d") == day:
                    rows.append(row)
    return rows


def independent_evidence_stream(rows: list[dict]) -> list[dict]:
    """Strip recorded verdict labels so replay cannot echo old gate_verdict outcomes.

    - All `gate_verdict` rows without reply lines (every old FAIL row) are dropped entirely;
      v2 must derive FAIL from independent `gate_finding` + lifecycle events.
    - Rows carrying reply `lines` are passed with `data["verdict"]` removed as `event="gate"`,
      so v2 must parse CHECK/PROVIDES/VERDICT from the reply text and verify base & independence.
    """
    out: list[dict] = []
    for r in rows:
        if r.get("event") != "gate_verdict":
            out.append(r)
            continue
        data = r.get("data") if isinstance(r.get("data"), dict) else {}
        if isinstance(data.get("lines"), str) and data["lines"]:
            stripped = {k: v for k, v in data.items() if k != "verdict"}
            out.append({**r, "event": "gate", "data": stripped})
    return out


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    rows = _load_day(path, day)
    indep = independent_evidence_stream(rows)
    assert all(r.get("event") != "gate_verdict" for r in indep)
    assert all(
        "verdict" not in (r.get("data") or {})
        for r in indep if r.get("event") == "gate" and isinstance(r.get("data"), dict)
    )

    real_by_key: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    raw_by_key: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    for r in rows:
        if r.get("event") == "gate_verdict":
            key = (r["repo"], r["pr"], r["head"])
            raw_by_key[key].append(r)
            if not _is_leaked_selftest_row(r):
                real_by_key[key].append(r)

    real_agree = 0
    real_mismatches = []
    base_agree = 0
    base_pinned_total = 0
    mid_running_ok = 0
    mid_running_total = 0
    max_unknown = 0
    for (repo, pr, head), gvs in sorted(real_by_key.items()):
        expected = gvs[-1]["data"]["verdict"]
        dec = gate.decide(indep, repo, pr, head)
        max_unknown = max(max_unknown, len(dec.unknown))
        if dec.verdict == expected:
            real_agree += 1
        else:
            real_mismatches.append({
                "repo": repo, "pr": pr, "head": head,
                "old": expected, "v2": dec.verdict, "class": "new_bug", "rejected": list(dec.rejected),
            })
        recorded_base = gvs[-1]["data"].get("base")
        if recorded_base:
            base_pinned_total += 1
            if gate.verdict(indep, repo, pr, head, base=recorded_base) == expected:
                base_agree += 1
        launch_idx = next(
            (i for i, r in enumerate(indep)
             if r.get("event") == "launched" and r.get("kind") == "gate"
             and (r.get("repo"), r.get("pr"), r.get("head")) == (repo, pr, head)),
            None,
        )
        if launch_idx is not None:
            mid_running_total += 1
            if gate.verdict(indep[:launch_idx + 1], repo, pr, head) == "running":
                mid_running_ok += 1

    raw_agree = 0
    raw_mismatches = []
    for (repo, pr, head), gvs in sorted(raw_by_key.items()):
        expected = gvs[-1]["data"]["verdict"]
        dec = gate.decide(indep, repo, pr, head)
        if dec.verdict == expected:
            raw_agree += 1
        else:
            cls = "leaked_selftest_fixture" if all(_is_leaked_selftest_row(g) for g in gvs) else "mismatch"
            raw_mismatches.append({
                "repo": repo, "pr": pr, "head": head, "old": expected, "v2": dec.verdict,
                "class": cls, "threads": [g.get("thread") for g in gvs],
                "old_verdicts": [g["data"].get("verdict") for g in gvs],
            })
    return {
        "day": day, "total_rows": len(rows), "independent_rows": len(indep), "unknown_shapes": max_unknown,
        "real_total": len(real_by_key), "real_agree": real_agree, "real_mismatches": real_mismatches,
        "base_pinned_total": base_pinned_total, "base_agree": base_agree,
        "mid_running_ok": mid_running_ok, "mid_running_total": mid_running_total,
        "raw_total": len(raw_by_key), "raw_agree": raw_agree, "raw_mismatches": raw_mismatches,
    }


class V2GateConstraintsTests(unittest.TestCase):
    def test_size_and_stdlib_only_constraints(self) -> None:
        source = GATE_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 150, f"gate.py has {len(lines)} lines (cap 150)")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "json", "re", "typing"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")


class V2GatePolicyTests(unittest.TestCase):
    def test_full_reply_no_truncation_and_fenced_spoof_rejected(self) -> None:
        long_pad = ("x" * 200 + "\n") * 300  # > 60,000 chars, past 12KB/20KB limits
        ev_pass = {"event": "gate", "repo": REPO, "pr": 10, "head": HEAD_A, "thread": "T-rev",
                   "model": "gpt-6.2-astra", "data": {"reply": _pass_reply(HEAD_A, extra=long_pad), "base": "main"}}
        self.assertEqual(gate.verdict([ev_pass], REPO, 10, HEAD_A, base="main"), "PASS")
        ev_fail = {"event": "gate", "repo": REPO, "pr": 10, "head": HEAD_A, "thread": "T-rev",
                   "data": {"reply": long_pad + "VERDICT: FAIL"}}
        self.assertEqual(gate.verdict([ev_fail], REPO, 10, HEAD_A), "FAIL")
        spoofed = f"```text\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\n```\nVERDICT: PASS"
        ev_spoof = {"event": "gate", "repo": REPO, "pr": 10, "head": HEAD_A, "thread": "T-rev",
                    "model": "gpt-6.2-astra", "data": {"reply": spoofed, "base": "main"}}
        self.assertEqual(gate.verdict([ev_spoof], REPO, 10, HEAD_A), "none")

    def test_minor_only_pass_gate_finding_and_conflict_split(self) -> None:
        minor_json = json.dumps({
            "verdict": "FAIL",
            "findings": [{"severity": "minor", "path": "a.py", "line": 3, "text": "nit"}],
        })
        minor_reply = f"```json\n{minor_json}\n```\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: FAIL"
        ev = {"event": "gate", "repo": REPO, "pr": 11, "head": HEAD_A, "thread": "T1",
              "model": "gpt-6.2-astra", "data": {"reply": minor_reply, "base": "main"}}
        self.assertEqual(gate.verdict([ev], REPO, 11, HEAD_A, base="main"), "PASS")
        # gate_finding severity rules: minor alone does not fail; major/critical/None fails
        gf_minor = {"event": "gate_finding", "repo": REPO, "pr": 11, "head": HEAD_A, "thread": "T1",
                    "data": {"severity": "minor", "text": "nit"}}
        gf_major = {"event": "gate_finding", "repo": REPO, "pr": 11, "head": HEAD_A, "thread": "T1",
                    "data": {"severity": "major", "text": "real bug"}}
        self.assertEqual(gate.verdict([gf_minor], REPO, 11, HEAD_A), "none")
        self.assertEqual(gate.verdict([gf_major], REPO, 11, HEAD_A), "FAIL")
        conflict_json = json.dumps({"verdict": "PASS", "findings": []})
        conflict_reply = f"```json\n{conflict_json}\n```\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: FAIL"
        ev_c = {"event": "gate", "repo": REPO, "pr": 11, "head": HEAD_A, "thread": "T2",
                "model": "gpt-6.2-astra", "data": {"reply": conflict_reply}}
        self.assertEqual(gate.verdict([ev_c], REPO, 11, HEAD_A), "SPLIT")

    def test_base_pinning_branch_sha_and_four_arg_retarget(self) -> None:
        ev = {"event": "gate", "repo": REPO, "pr": 12, "head": HEAD_A, "thread": "T1",
              "model": "gpt-6.2-astra", "data": {"reply": _pass_reply(HEAD_A), "base": "main", "base_sha": BASE_SHA_A}}
        self.assertEqual(gate.verdict([ev], REPO, 12, HEAD_A, base="main"), "PASS")
        self.assertEqual(gate.verdict([ev], REPO, 12, HEAD_A, base=BASE_SHA_A), "PASS")
        dec_branch = gate.decide([ev], REPO, 12, HEAD_A, base="release")
        self.assertEqual((dec_branch.verdict, dec_branch.rejected), ("none", ("base_mismatch",)))
        dec_sha = gate.decide([ev], REPO, 12, HEAD_A, base=BASE_SHA_B)
        self.assertEqual((dec_sha.verdict, dec_sha.rejected), ("none", ("base_mismatch",)))
        # 4-arg call rejects unpinned PASS and obsolete PASS after PR retargeting
        unpinned = {"event": "gate", "repo": REPO, "pr": 12, "head": HEAD_A, "thread": "T1",
                    "model": "gpt-6.2-astra", "data": {"reply": _pass_reply(HEAD_A)}}
        dec_unp = gate.decide([unpinned], REPO, 12, HEAD_A)
        self.assertEqual((dec_unp.verdict, dec_unp.rejected), ("none", ("base_unpinned",)))
        retargeted = [
            {"event": "gate", "repo": REPO, "pr": 12, "head": HEAD_A, "thread": "T1",
             "model": "gpt-6.2-astra", "data": {"reply": _pass_reply(HEAD_A), "base": "release"}},
            {"event": "gate_queued", "repo": REPO, "pr": 12, "head": HEAD_B, "item": 99, "kind": "gate", "data": {"base": "main"}},
        ]
        dec_ret = gate.decide(retargeted, REPO, 12, HEAD_A)
        self.assertEqual((dec_ret.verdict, dec_ret.rejected), ("none", ("base_mismatch",)))
        # Launch carrying branch base="main" + base_sha matches when queried by SHA
        sha_launch = [{"event": "launched", "repo": REPO, "pr": 12, "head": HEAD_A, "item": 5, "thread": "T-sha",
                       "kind": "gate", "model": "gpt-6.2-astra", "data": {"base": "main", "base_sha": BASE_SHA_A}}]
        self.assertEqual(gate.verdict(sha_launch, REPO, 12, HEAD_A, base=BASE_SHA_A), "running")

    def test_reviewer_independence_identity_and_fix_vendor(self) -> None:
        # Missing reviewer thread or model cannot PASS
        no_id = {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A,
                 "data": {"reply": _pass_reply(HEAD_A), "base": "main"}}
        dec_noid = gate.decide([no_id], REPO, 13, HEAD_A)
        self.assertEqual((dec_noid.verdict, dec_noid.rejected), ("none", ("missing_reviewer_identity",)))

        ev_same_thread = [
            {"event": "launched", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-b", "kind": "build", "model": "gemini-4-neon"},
            {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-b", "model": "gpt-6.2-astra",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
        ]
        dec_t = gate.decide(ev_same_thread, REPO, 13, HEAD_A, base="main")
        self.assertEqual((dec_t.verdict, dec_t.rejected), ("none", ("same_thread",)))

        # Exact F2 regression: fix/continue launch metadata alone blocks same-vendor reviewer (even without base)
        target = {"repo": "org/repo", "pr": 1, "head": BASE_SHA_A}
        ev_fix_vendor = [
            dict(target, event="launched", kind="fix", thread="author", model="gpt-6.2-sol"),
            dict(target, event="gate", thread="reviewer", model="gpt-6.2-astra",
                 data={"reply": f"CHECK: PASS {BASE_SHA_A}\nPROVIDES: PASS {BASE_SHA_A}\nVERDICT: PASS"}),
        ]
        dec_v = gate.decide(ev_fix_vendor, **target)
        self.assertEqual((dec_v.verdict, dec_v.rejected), ("none", ("same_vendor",)))

        ev_multi_builder = {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-r",
                            "data": {"reply": _pass_reply(HEAD_A), "base": "main", "reviewer_model": "claude-opus-5-5"}}
        self.assertEqual(gate.verdict([ev_multi_builder], REPO, 13, HEAD_A, base="main",
                                      builder_models=["gemini-4-neon", "claude-sonnet-5-5"]), "none")
        ev_cross = {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-r2",
                    "data": {"reply": _pass_reply(HEAD_A), "base": "main", "reviewer_model": "gpt-6.2-astra"}}
        self.assertEqual(gate.verdict([ev_cross], REPO, 13, HEAD_A, base="main",
                                      builder_models=["gemini-4-neon", "claude-sonnet-5-5"]), "PASS")

    def test_mid_wait_state_changes_malformed_and_stale_end(self) -> None:
        att1 = f"gate:{REPO}#14:{HEAD_A}"
        att2 = f"gate:{REPO}#14:{HEAD_A}:2"
        stream = [
            {"event": "gate_queued", "repo": REPO, "pr": 14, "head": HEAD_A, "item": 1, "kind": "gate"},
            {"event": "attempt_started", "repo": REPO, "pr": 14, "head": HEAD_A, "item": 1, "attempt": att1, "kind": "gate"},
            {"event": "launched", "repo": REPO, "pr": 14, "head": HEAD_A, "item": 1, "thread": "T1", "kind": "gate", "model": "gpt-6.2-astra"},
            {"event": "launched", "repo": REPO, "pr": 14, "head": HEAD_A, "item": 2, "thread": "T2", "attempt": att2, "kind": "gate", "model": "claude-opus-5-5"},
            {"event": "gate", "repo": REPO, "pr": 14, "head": HEAD_A, "thread": "T1", "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
            {"event": "gate", "repo": REPO, "pr": 14, "head": HEAD_A, "thread": "T2", "data": {"reply": "Major bug.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(gate.verdict(stream[:1], REPO, 14, HEAD_A), "running")
        self.assertEqual(gate.verdict(stream[:3], REPO, 14, HEAD_A), "running")
        self.assertEqual(gate.verdict(stream[:5], REPO, 14, HEAD_A, base="main"), "running")
        self.assertEqual(gate.verdict(stream, REPO, 14, HEAD_A, base="main"), "SPLIT")
        # Malformed verdict on active T2 must NOT clear T2 and expose T1's PASS prematurely
        malformed_t2 = stream[:5] + [{"event": "gate", "repo": REPO, "pr": 14, "head": HEAD_A, "thread": "T2", "data": {}}]
        self.assertEqual(gate.verdict(malformed_t2, REPO, 14, HEAD_A, base="main"), "running")
        # Delayed attempt_ended for earlier attempt sharing item must NOT clear newer active gate
        reused_item = [
            {"event": "launched", "repo": REPO, "pr": 14, "head": HEAD_A, "item": 1, "attempt": att2, "thread": "T2", "kind": "gate", "model": "gpt-6.2-astra"},
            {"event": "attempt_ended", "item": 1, "attempt": att1, "thread": "T1", "data": {"outcome": "failed"}},
        ]
        self.assertEqual(gate.verdict(reused_item, REPO, 14, HEAD_A), "running")
        # Job ended via job_ended (attempt-only, matching att1) clears running -> none
        ended = stream[:3] + [{"event": "job_ended", "attempt": att1, "data": {"outcome": "finished"}}]
        self.assertEqual(gate.verdict(ended, REPO, 14, HEAD_A), "none")

    def test_unknown_event_shapes_unhashable_and_partial_failure(self) -> None:
        bad_events = [
            "not-a-dict",
            None,
            {"event": 123},
            {"event": "gate", "data": "not-a-dict"},
            {"event": "approval_recorded", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {}},
            {"event": "gate_finding", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {"severity": []}},
            {"event": "gate_queued", "repo": REPO, "pr": 15, "head": HEAD_A, "item": [], "kind": "gate"},
            {"event": "prereview_findings", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {"findings": 42}},
            {"event": "gate", "repo": REPO, "pr": True, "head": HEAD_A, "data": {"verdict": "PASS"}},
            {"event": "gate", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {"verdict": ["PASS"]}},
            {"event": "gate", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {}},
            # Partial failure: one failed attempt + one same-vendor PASS + one valid cross-vendor PASS
            {"event": "attempt_started", "repo": REPO, "pr": 15, "head": HEAD_A, "item": 9, "kind": "gate"},
            {"event": "attempt_ended", "item": 9, "data": {"outcome": "failed"}},
            {"event": "gate", "repo": REPO, "pr": 15, "head": HEAD_A, "thread": "T-badv",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main", "reviewer_model": "gemini-4-carbon", "builder_model": "gemini-4-neon"}},
            {"event": "gate", "repo": REPO, "pr": 15, "head": HEAD_A, "thread": "T-ok",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main", "reviewer_model": "gpt-6.2-astra", "builder_model": "gemini-4-neon"}},
        ]
        sink: list[dict] = []
        v = gate.verdict(iter(bad_events), REPO, 15, HEAD_A, base="main", unknown=sink)
        self.assertEqual(v, "PASS")
        self.assertEqual(len(sink), 11)
        self.assertEqual(
            [u["reason"] for u in sink],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_event",
             "bad_finding_severity", "bad_item", "bad_prereview_findings", "bad_verdict_target",
             "bad_verdict_payload", "bad_verdict_payload"],
        )
        # Bad caller args fail safe to "none"
        self.assertEqual(gate.verdict(bad_events, "", 15, HEAD_A), "none")
        self.assertEqual(gate.verdict(bad_events, REPO, True, HEAD_A), "none")  # type: ignore[arg-type]
        self.assertEqual(gate.verdict(bad_events, REPO, 15, ""), "none")

    def test_multi_value_interleaved_heads_and_repos(self) -> None:
        stream = [
            {"event": "gate", "repo": REPO, "pr": 20, "head": HEAD_A, "thread": "T1",
             "model": "gpt-6.2-astra", "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
            {"event": "gate", "repo": REPO, "pr": 20, "head": HEAD_B, "thread": "T2",
             "model": "gpt-6.2-astra", "data": {"reply": "Bug found.\nVERDICT: FAIL"}},
            {"event": "gate_queued", "repo": "shyamsivakumar/alpha-agent", "pr": 20, "head": HEAD_A, "item": 7, "kind": "gate"},
            {"event": "prereview_findings", "repo": REPO, "pr": 20, "head": HEAD_A, "data": {"findings": "P3 nit"}},
        ]
        self.assertEqual(gate.verdict(iter(stream), REPO, 20, HEAD_A, base="main"), "PASS")
        self.assertEqual(gate.verdict(iter(stream), REPO, 20, HEAD_B), "FAIL")
        self.assertEqual(gate.verdict(iter(stream), "shyamsivakumar/alpha-agent", 20, HEAD_A), "running")
        self.assertEqual(gate.verdict(iter(stream), "shyamsivakumar/alpha-agent", 20, HEAD_B), "none")

    def test_leak_classifier_never_excludes_real_thread_named_gate(self) -> None:
        genuine = {"thread": "gate", "head": "e751eedd7f02c571d2627e476c28811f2cc3d0b6", "ts": 1796428946.0,
                   "data": {"reviewer_model": "gpt-6.2-astra", "base_sha": BASE_SHA_A}}
        self.assertFalse(_is_leaked_selftest_row(genuine))


class V2GateReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_meets_99_percent_agreement(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        summary = replay_day(journal_path, "2026-12-05")
        self.assertGreater(summary["real_total"], 0, "zero-witness replay is invalid")
        agreement = summary["real_agree"] / summary["real_total"]
        self.assertGreaterEqual(agreement, 0.99, f"agreement {agreement:.4f} < 0.99: {summary['real_mismatches']}")
        self.assertEqual(summary["real_mismatches"], [])
        self.assertGreater(summary["base_pinned_total"], 0, "zero base-pinned witnesses")
        self.assertEqual(summary["base_agree"], summary["base_pinned_total"])
        self.assertGreater(summary["mid_running_total"], 0, "zero mid-flight running witnesses")
        self.assertEqual(summary["mid_running_ok"], summary["mid_running_total"])
        self.assertEqual(summary["unknown_shapes"], 0)
        for m in summary["raw_mismatches"]:
            self.assertEqual(m["class"], "leaked_selftest_fixture", f"unexpected raw mismatch: {m}")


if __name__ == "__main__":
    unittest.main()
