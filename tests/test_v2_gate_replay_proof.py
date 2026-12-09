"""Proof tests and 2026-12-05 journal replay for coordinator/v2/gate.py (Refs #2099)."""
from __future__ import annotations

import ast
import collections
from contextlib import closing
import datetime
import http.client
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock
import urllib.parse
import zlib

from coordinator.v2 import gate, place, replay, tick
from coordinator.tools import core_policy
from scripts import ui_evidence

ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "coordinator" / "v2" / "gate.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
STATE_DB_REL = Path(".t3") / "userdata" / "statev2.sqlite"
ORB_REGISTRY_REL = Path("Code") / "coordinator" / "queue" / "orb-projects.json"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL


def _resolve_home_file(rel: Path, env_var: str) -> Path:
    override = os.environ.get(env_var)
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / rel
        if candidate.is_file():
            return candidate
    return Path.home() / rel


def resolve_journal_path() -> Path:
    return _resolve_home_file(JOURNAL_REL, "V2_GATE_JOURNAL")


def resolve_state_db_path() -> Path:
    return _resolve_home_file(STATE_DB_REL, "V2_GATE_STATE_DB")


def resolve_orb_registry_path() -> Path:
    return _resolve_home_file(ORB_REGISTRY_REL, "V2_GATE_ORB_REGISTRY")
REPO = "shyamsivakumar/mac-ops"
HEAD_A = "1" * 40
HEAD_B = "2" * 40
BASE_SHA_A = "a" * 40
BASE_SHA_B = "b" * 40


def _pass_reply(head: str, *, extra: str = "") -> str:
    return f"{extra}CHECK RECORD: {head} unittest | passed\nPROVIDES: PASS {head}\nCHECK: PASS {head}\nVERDICT: PASS"


_DUMMY_HEAD_RE = re.compile(r"([0-9a-f])\1{39}")


def _iso_epoch(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _is_leaked_selftest_fixture(head: str, gvs: list[dict]) -> bool:
    return bool(gvs) and all(g.get("thread") == "gate" for g in gvs) and bool(_DUMMY_HEAD_RE.fullmatch(head))


def _load_through_day(path: Path, day: str) -> tuple[list[dict], list[dict]]:
    prior_rows: list[dict] = []
    day_rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            ts = row.get("ts")
            if isinstance(ts, (int, float)):
                rday = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")
                if rday < day:
                    prior_rows.append(row)
                elif rday == day:
                    day_rows.append(row)
    return prior_rows, day_rows


def _load_transcripts(
    pairs: set[tuple[str, str]], state_db_path: Path, orb_path: Path,
) -> tuple[dict[tuple[str, str], tuple[str, str | None, str | None, float | None]], int]:
    """Bind each (thread, head) to a unique verdict-bearing assistant message; ambiguous matches count as missing."""
    out: dict[tuple[str, str], tuple[str, str | None, str | None, float | None]] = {}
    ambiguous = 0
    by_thread: dict[str, set[str]] = collections.defaultdict(set)
    for thr, head in pairs:
        by_thread[thr].add(head)

    if state_db_path.is_file():
        with closing(sqlite3.connect(state_db_path.as_uri() + "?mode=ro", uri=True, timeout=2.0)) as db:
            for thr, heads in sorted(by_thread.items()):
                msgs = db.execute(
                    """
                    SELECT json_extract(i.payload_json, '$.text'),
                           i.updated_at,
                           json_extract(p.payload_json, '$.model'),
                           (SELECT json_extract(initial.payload_json, '$.workspacePreparation.baseRef')
                            FROM orchestration_v2_projection_runs initial
                            WHERE initial.thread_id = r.thread_id AND initial.ordinal <= r.ordinal
                              AND json_extract(initial.payload_json, '$.workspacePreparation.type') = 'worktree'
                            ORDER BY initial.ordinal DESC LIMIT 1)
                    FROM orchestration_v2_projection_turn_items i
                    JOIN orchestration_v2_projection_runs r ON r.run_id = i.run_id AND r.thread_id = i.thread_id
                    LEFT JOIN orchestration_v2_projection_provider_turns p
                         ON p.provider_turn_id = i.provider_turn_id AND p.thread_id = i.thread_id
                    WHERE i.thread_id = ? AND i.type = 'assistant_message'
                    ORDER BY r.ordinal ASC, i.ordinal ASC
                    """,
                    (thr,),
                ).fetchall()
                for head in sorted(heads):
                    hits = [
                        m for m in msgs
                        if isinstance(m[0], str) and head in m[0] and gate.parse_reply(m[0], head) is not None
                    ]
                    if len(hits) == 1:
                        text, updated_at, model, base_sha = hits[0]
                        out[(thr, head)] = (
                            text,
                            model if isinstance(model, str) else None,
                            base_sha if isinstance(base_sha, str) else None,
                            _iso_epoch(updated_at),
                        )
                    elif len(hits) > 1:
                        ambiguous += 1

    missing = pairs - out.keys()
    if missing and orb_path.is_file():
        orb = json.loads(orb_path.read_text(encoding="utf-8"))
        for thr, head in sorted(missing):
            rec = orb.get(thr)
            rep = rec.get("gateReport") if isinstance(rec, dict) else None
            if isinstance(rep, str) and head in rep and gate.parse_reply(rep, head) is not None:
                out[(thr, head)] = (
                    rep,
                    rec.get("model") if isinstance(rec.get("model"), str) else None,
                    None,
                    _iso_epoch(rec.get("completedAt") or rec.get("updatedAt")),
                )
    return out, ambiguous


def replay_independent_day(
    journal_path: Path, state_db_path: Path, orb_path: Path, day: str = "2026-12-05",
) -> dict:
    """Replay launched production gate outcomes from run-bound raw transcripts at completion time."""
    prior_rows, rows = _load_through_day(journal_path, day)
    all_launches = [
        r for r in (*prior_rows, *rows)
        if r.get("event") == "launched" and r.get("kind") == "gate" and r.get("repo") and r.get("pr") and r.get("head")
    ]
    launched_keys = {(r["repo"], r["pr"], r["head"]) for r in all_launches}

    truth_by_key: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    unlaunched_keys: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    for r in rows:
        if r.get("event") == "gate_verdict":
            key = (r["repo"], r["pr"], r["head"])
            if key in launched_keys:
                truth_by_key[key].append(r)
            else:
                unlaunched_keys[key].append(r)

    unexplained_unlaunched = [
        {"repo": repo, "pr": pr, "head": head, "threads": [g.get("thread") for g in gvs]}
        for (repo, pr, head), gvs in sorted(unlaunched_keys.items())
        if not _is_leaked_selftest_fixture(head, gvs)
    ]

    relevant_launches = [r for r in all_launches if (r["repo"], r["pr"], r["head"]) in truth_by_key or r in rows]
    pairs = {
        (r["thread"], r["head"])
        for r in relevant_launches
        if isinstance(r.get("thread"), str) and r["thread"]
    }
    transcripts, ambiguous = _load_transcripts(pairs, state_db_path, orb_path)

    # Include prior-day launches for cross-day verdicts on `day`, strip ALL gate_verdict and gate_finding rows,
    # and insert each uniquely bound transcript at its actual completion timestamp.
    carry_in = [
        r for r in prior_rows
        if r.get("event") not in ("gate_verdict", "gate_finding")
        and (r.get("repo"), r.get("pr"), r.get("head")) in truth_by_key
    ]
    base_stream = [r for r in (*carry_in, *rows) if r.get("event") not in ("gate_verdict", "gate_finding")]
    stamped: list[tuple[float, int, dict]] = [
        (float(r["ts"]) if isinstance(r.get("ts"), (int, float)) else 0.0, idx, r)
        for idx, r in enumerate(base_stream)
    ]
    emitted_pairs: set[tuple[str, str]] = set()
    seq = len(stamped)
    for r in relevant_launches:
        thr, head = r.get("thread"), r.get("head")
        if not isinstance(thr, str) or not thr or (thr, head) in emitted_pairs or (thr, head) not in transcripts:
            continue
        emitted_pairs.add((thr, head))
        reply, model, base_sha, done_ts = transcripts[(thr, head)]
        launch_ts = float(r["ts"]) if isinstance(r.get("ts"), (int, float)) else 0.0
        event_ts = done_ts if done_ts is not None and done_ts >= launch_ts else launch_ts + 1e-3
        data: dict[str, str] = {"reply": reply}
        if base_sha:
            data["base_sha"] = base_sha
        stamped.append((event_ts, seq, {
            "ts": event_ts, "event": "gate", "repo": r.get("repo"),
            "pr": r.get("pr"), "head": head, "thread": thr,
            "kind": "gate", "model": model or r.get("model"), "data": data,
        }))
        seq += 1
    stamped.sort(key=lambda item: (item[0], item[1]))
    independent = [ev for _, _, ev in stamped]

    agree = 0
    mismatches = []
    base_sha_agree = 0
    base_sha_total = 0
    mid_running_ok = 0
    mid_running_total = 0
    max_unknown = 0
    transcripts_found = 0
    for (repo, pr, head), gvs in sorted(truth_by_key.items()):
        expected = gvs[-1]["data"]["verdict"]
        if any((g.get("thread"), head) in transcripts for g in gvs):
            transcripts_found += 1
        dec = gate.decide(independent, repo, pr, head)
        max_unknown = max(max_unknown, len(dec.unknown))
        if dec.verdict == expected:
            agree += 1
        else:
            mismatches.append({
                "repo": repo, "pr": pr, "head": head,
                "old": expected, "v2": dec.verdict, "rejected": list(dec.rejected), "class": "new_bug",
            })
        bsha = gvs[-1]["data"].get("base_sha")
        if bsha:
            base_sha_total += 1
            if gate.verdict(independent, repo, pr, head, base=bsha) == expected:
                base_sha_agree += 1
        launch_idx = next(
            (i for i, r in enumerate(independent)
             if r.get("event") == "launched" and r.get("kind") == "gate"
             and (r.get("repo"), r.get("pr"), r.get("head")) == (repo, pr, head)),
            None,
        )
        if launch_idx is not None:
            mid_running_total += 1
            if gate.verdict(independent[:launch_idx + 1], repo, pr, head) == "running":
                mid_running_ok += 1

    return {
        "day": day, "total_rows": len(rows), "unknown_shapes": max_unknown,
        "input_verdict_rows": sum(1 for e in independent if e.get("event") == "gate_verdict"),
        "input_finding_rows": sum(1 for e in independent if e.get("event") == "gate_finding"),
        "total": len(truth_by_key), "transcripts_found": transcripts_found,
        "ambiguous_transcripts": ambiguous,
        "agree": agree, "mismatches": mismatches,
        "base_sha_agree": base_sha_agree, "base_sha_total": base_sha_total,
        "mid_running_ok": mid_running_ok, "mid_running_total": mid_running_total,
        "unlaunched_keys": len(unlaunched_keys),
        "unexplained_unlaunched": unexplained_unlaunched,
    }


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    """Journal-only replay with every recorded data['verdict'] label stripped (no circular outcome supply)."""
    prior_rows, rows = _load_through_day(path, day)
    launched_keys = {
        (r["repo"], r["pr"], r["head"])
        for r in (*prior_rows, *rows)
        if r.get("event") == "launched" and r.get("kind") == "gate" and r.get("repo") and r.get("pr") and r.get("head")
    }
    real_by_key: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    raw_by_key: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    unlaunched_keys: dict[tuple[str, int, str], list[dict]] = collections.defaultdict(list)
    for r in rows:
        if r.get("event") == "gate_verdict":
            key = (r["repo"], r["pr"], r["head"])
            raw_by_key[key].append(r)
            if key in launched_keys:
                real_by_key[key].append(r)
            else:
                unlaunched_keys[key].append(r)
    unexplained_unlaunched = [
        {"repo": repo, "pr": pr, "head": head, "threads": [g.get("thread") for g in gvs]}
        for (repo, pr, head), gvs in sorted(unlaunched_keys.items())
        if not _is_leaked_selftest_fixture(head, gvs)
    ]

    carry_in = [
        r for r in prior_rows
        if r.get("event") not in ("gate_verdict", "gate_finding")
        and (r.get("repo"), r.get("pr"), r.get("head")) in real_by_key
    ]
    stripped_rows: list[dict] = list(carry_in)
    for r in rows:
        if r.get("event") == "gate_verdict":
            data = r.get("data") or {}
            if any(isinstance(data.get(f), str) for f in ("reply", "text", "lines")):
                clean_data = {k: v for k, v in data.items() if k != "verdict"}
                stripped_rows.append({**r, "data": clean_data})
            continue
        stripped_rows.append(r)

    real_agree = 0
    real_mismatches = []
    base_agree = 0
    max_unknown = 0
    for (repo, pr, head), gvs in sorted(real_by_key.items()):
        expected = gvs[-1]["data"]["verdict"]
        dec = gate.decide(stripped_rows, repo, pr, head)
        max_unknown = max(max_unknown, len(dec.unknown))
        if dec.verdict == expected:
            real_agree += 1
        else:
            real_mismatches.append({
                "repo": repo, "pr": pr, "head": head,
                "old": expected, "v2": dec.verdict, "class": "new_bug",
            })
        if gate.verdict(stripped_rows, repo, pr, head, base=gvs[-1]["data"].get("base")) == expected:
            base_agree += 1

    raw_agree = 0
    raw_mismatches = []
    for (repo, pr, head), gvs in sorted(raw_by_key.items()):
        expected = gvs[-1]["data"]["verdict"]
        dec = gate.decide(stripped_rows, repo, pr, head)
        if dec.verdict == expected:
            raw_agree += 1
        else:
            cls = "leaked_selftest_fixture" if (repo, pr, head) not in launched_keys and _is_leaked_selftest_fixture(head, gvs) else "mismatch"
            raw_mismatches.append({
                "repo": repo, "pr": pr, "head": head, "old": expected, "v2": dec.verdict,
                "class": cls, "threads": [g.get("thread") for g in gvs],
                "old_verdicts": [g["data"].get("verdict") for g in gvs],
            })
    return {
        "day": day, "total_rows": len(rows), "unknown_shapes": max_unknown,
        "stripped_verdict_labels": sum(1 for e in stripped_rows if e.get("event") == "gate_verdict" and "verdict" in (e.get("data") or {})),
        "real_total": len(real_by_key), "real_agree": real_agree, "real_mismatches": real_mismatches,
        "base_agree": base_agree,
        "raw_total": len(raw_by_key), "raw_agree": raw_agree, "raw_mismatches": raw_mismatches,
        "unexplained_unlaunched": unexplained_unlaunched,
    }


class V2GateConstraintsTests(unittest.TestCase):
    def test_size_and_stdlib_only_constraints(self) -> None:
        source = GATE_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 150, f"gate.py has {len(lines)} lines (cap 150)")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "coordinator.v2", "json", "re", "typing"}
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
                    "data": {"reply": spoofed}}
        self.assertEqual(gate.verdict([ev_spoof], REPO, 10, HEAD_A), "none")

    def test_minor_only_pass_and_conflict_split(self) -> None:
        minor_json = json.dumps({
            "verdict": "FAIL",
            "findings": [{"severity": "minor", "path": "a.py", "line": 3, "text": "nit"}],
        })
        minor_reply = f"```json\n{minor_json}\n```\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: FAIL"
        ev = {"event": "gate", "repo": REPO, "pr": 11, "head": HEAD_A, "thread": "T1",
              "data": {"reply": minor_reply, "base": "main"}}
        self.assertEqual(gate.verdict([ev], REPO, 11, HEAD_A, base="main"), "PASS")
        conflict_json = json.dumps({"verdict": "PASS", "findings": []})
        conflict_reply = f"```json\n{conflict_json}\n```\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: FAIL"
        ev_c = {"event": "gate", "repo": REPO, "pr": 11, "head": HEAD_A, "thread": "T2",
                "data": {"reply": conflict_reply}}
        self.assertEqual(gate.verdict([ev_c], REPO, 11, HEAD_A), "SPLIT")

    def test_base_pinning_branch_and_sha(self) -> None:
        ev = {"event": "gate", "repo": REPO, "pr": 12, "head": HEAD_A, "thread": "T1",
              "data": {"reply": _pass_reply(HEAD_A), "base": "main", "base_sha": BASE_SHA_A}}
        self.assertEqual(gate.verdict([ev], REPO, 12, HEAD_A, base="main"), "PASS")
        self.assertEqual(gate.verdict([ev], REPO, 12, HEAD_A, base=BASE_SHA_A), "PASS")
        dec_branch = gate.decide([ev], REPO, 12, HEAD_A, base="release")
        self.assertEqual((dec_branch.verdict, dec_branch.rejected), ("none", ("base_mismatch",)))
        dec_sha = gate.decide([ev], REPO, 12, HEAD_A, base=BASE_SHA_B)
        self.assertEqual((dec_sha.verdict, dec_sha.rejected), ("none", ("base_mismatch",)))

    def test_reviewer_independence_by_thread_and_vendor(self) -> None:
        ev_same_thread = [
            {"event": "launched", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-b", "kind": "build", "model": "gemini-4-neon"},
            {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-b", "model": "gpt-6.2-astra",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
        ]
        dec_t = gate.decide(ev_same_thread, REPO, 13, HEAD_A, base="main")
        self.assertEqual((dec_t.verdict, dec_t.rejected), ("none", ("same_thread",)))

        ev_same_vendor = [
            {"event": "launched", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-b", "kind": "build", "model": "openai/gpt-6.2-sol"},
            {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-r", "model": "gpt-6.2-astra",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
        ]
        dec_v = gate.decide(ev_same_vendor, REPO, 13, HEAD_A, base="main")
        self.assertEqual((dec_v.verdict, dec_v.rejected), ("none", ("same_vendor",)))

        ev_multi_builder = {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-r",
                            "data": {"reply": _pass_reply(HEAD_A), "base": "main", "reviewer_model": "claude-opus-5-5"}}
        self.assertEqual(gate.verdict([ev_multi_builder], REPO, 13, HEAD_A, base="main",
                                      builder_models=["gemini-4-neon", "claude-sonnet-5-5"]), "none")
        ev_cross = {"event": "gate", "repo": REPO, "pr": 13, "head": HEAD_A, "thread": "T-r2",
                    "data": {"reply": _pass_reply(HEAD_A), "base": "main", "reviewer_model": "gpt-6.2-astra"}}
        self.assertEqual(gate.verdict([ev_cross], REPO, 13, HEAD_A, base="main",
                                      builder_models=["gemini-4-neon", "claude-sonnet-5-5"]), "PASS")

    def test_mid_wait_state_changes_and_split(self) -> None:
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
        # Job ended via job_ended (attempt-only, no item/thread) clears running -> none
        ended = stream[:3] + [{"event": "job_ended", "attempt": att1, "data": {"outcome": "finished"}}]
        self.assertEqual(gate.verdict(ended, REPO, 14, HEAD_A), "none")

    def test_unknown_event_shapes_bad_input_and_partial_failure(self) -> None:
        bad_events = [
            "not-a-dict",
            None,
            {"event": 123},
            {"event": "gate", "data": "not-a-dict"},
            {"event": "gate_mystery_shape", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {}},
            {"event": "gate_finding", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {"severity": "blocker"}},
            {"event": "prereview_findings", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {"findings": 42}},
            {"event": "gate", "repo": REPO, "pr": True, "head": HEAD_A, "data": {"verdict": "PASS"}},
            {"event": "gate", "repo": REPO, "pr": 15, "head": HEAD_A, "data": {"verdict": "MAYBE"}},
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
        self.assertEqual(len(sink), 10)
        self.assertEqual(
            [u["reason"] for u in sink],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_gate_event",
             "bad_finding_severity", "bad_prereview_findings", "bad_verdict_target",
             "bad_verdict_payload", "bad_verdict_payload"],
        )
        # Bad caller args fail safe to "none"
        self.assertEqual(gate.verdict(bad_events, "", 15, HEAD_A), "none")
        self.assertEqual(gate.verdict(bad_events, REPO, True, HEAD_A), "none")  # type: ignore[arg-type]
        self.assertEqual(gate.verdict(bad_events, REPO, 15, ""), "none")

    def test_multi_value_interleaved_heads_and_repos(self) -> None:
        stream = [
            {"event": "gate", "repo": REPO, "pr": 20, "head": HEAD_A, "thread": "T1",
             "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
            {"event": "gate", "repo": REPO, "pr": 20, "head": HEAD_B, "thread": "T2",
             "data": {"reply": "Bug found.\nVERDICT: FAIL"}},
            {"event": "gate_queued", "repo": "shyamsivakumar/alpha-agent", "pr": 20, "head": HEAD_A, "item": 7, "kind": "gate"},
            {"event": "prereview_findings", "repo": REPO, "pr": 20, "head": HEAD_A, "data": {"findings": "P3 nit"}},
        ]
        self.assertEqual(gate.verdict(iter(stream), REPO, 20, HEAD_A, base="main"), "PASS")
        self.assertEqual(gate.verdict(iter(stream), REPO, 20, HEAD_B), "FAIL")
        self.assertEqual(gate.verdict(iter(stream), "shyamsivakumar/alpha-agent", 20, HEAD_A), "running")
        self.assertEqual(gate.verdict(iter(stream), "shyamsivakumar/alpha-agent", 20, HEAD_B), "none")

    def test_fix_and_continue_author_vendor_independence(self) -> None:
        head = "a" * 40
        target = {"repo": "org/repo", "pr": 1, "head": head}
        fix_same_vendor = [
            dict(target, event="launched", kind="fix", thread="author", model="gpt-6.2-sol"),
            dict(target, event="gate", thread="reviewer", model="gpt-6.2-astra", data={"reply": _pass_reply(head)}),
        ]
        dec_fix = gate.decide(fix_same_vendor, **target)
        self.assertEqual((dec_fix.verdict, dec_fix.rejected), ("none", ("same_vendor",)))

        cont_same_vendor = [
            dict(target, event="launched", kind="continue", thread="author", model="claude-sonnet-5-5"),
            dict(target, event="gate", thread="reviewer", model="claude-opus-5-5", data={"reply": _pass_reply(head)}),
        ]
        dec_cont = gate.decide(cont_same_vendor, **target)
        self.assertEqual((dec_cont.verdict, dec_cont.rejected), ("none", ("same_vendor",)))

        fix_cross_vendor = [
            dict(target, event="launched", kind="fix", thread="author", model="gpt-6.2-sol"),
            dict(target, event="gate", thread="reviewer", model="claude-opus-5-5", data={"reply": _pass_reply(head)}),
        ]
        dec_cross = gate.decide(fix_cross_vendor, **target)
        self.assertEqual((dec_cross.verdict, dec_cross.rejected), ("PASS", ()))

        # A fixer launched AFTER a gate FAIL on a head does not retroactively invalidate that earlier verdict.
        post_fail_fix = [
            dict(target, event="gate", thread="reviewer", model="gpt-6.2-astra", data={"reply": "Bug.\nVERDICT: FAIL"}),
            dict(target, event="launched", kind="fix", thread="fixer", model="gpt-6.2-sol"),
        ]
        dec_post = gate.decide(post_fail_fix, **target)
        self.assertEqual((dec_post.verdict, dec_post.rejected), ("FAIL", ()))

        # Launch identity cannot be bypassed by a different data.reviewer_model on the verdict.
        spoofed_override = [
            dict(target, event="launched", kind="fix", thread="author", model="gpt-6.2-sol"),
            dict(target, event="launched", kind="gate", thread="reviewer", model="gpt-6.2-astra"),
            dict(target, event="gate", thread="reviewer", data={"reviewer_model": "claude-opus-5-5", "reply": _pass_reply(head)}),
        ]
        dec_spoof = gate.decide(spoofed_override, **target)
        self.assertEqual((dec_spoof.verdict, dec_spoof.rejected), ("running", ("same_vendor",)))
        dec_spoof_ended = gate.decide([*spoofed_override, {"event": "attempt_ended", "thread": "reviewer"}], **target)
        self.assertEqual((dec_spoof_ended.verdict, dec_spoof_ended.rejected), ("none", ("same_vendor",)))

        # Missing or unrecognized reviewer vendor cannot bypass vendor independence to PASS when author vendor is known.
        for bad_rev in (None, "mystery-llm-v1"):
            missing_rev = [
                dict(target, event="launched", kind="fix", thread="author", model="gpt-6.2-sol"),
                dict(target, event="gate", thread="reviewer", model=bad_rev, data={"reply": _pass_reply(head)}),
            ]
            dec_unk = gate.decide(missing_rev, **target)
            self.assertEqual((dec_unk.verdict, dec_unk.rejected), ("none", ("unknown_reviewer_vendor",)))

    def test_bare_verdict_not_echoed_and_gate_finding_evidence(self) -> None:
        target = {"repo": REPO, "pr": 25, "head": HEAD_A}
        self.assertEqual(gate.verdict([dict(target, event="gate_verdict", thread="T-r", data={"verdict": "FAIL"})], **target), "none")
        self.assertEqual(gate.verdict([dict(target, event="gate_verdict", thread="T-r", data={"verdict": "PASS"})], **target), "none")

        major_finding = [
            dict(target, event="launched", kind="gate", thread="T-r", model="gpt-6.2-astra"),
            dict(target, event="gate_finding", thread="T-r", data={"severity": "major", "text": "race condition"}),
        ]
        self.assertEqual(gate.verdict(major_finding, **target), "FAIL")

        same_vendor_finding = [
            dict(target, event="launched", kind="fix", thread="T-b", model="gpt-6.2-sol"),
            dict(target, event="launched", kind="gate", thread="T-r", model="gpt-6.2-astra"),
            dict(target, event="gate_finding", thread="T-r", data={"severity": "major", "text": "race condition"}),
        ]
        dec_sv = gate.decide(same_vendor_finding, **target)
        self.assertEqual((dec_sv.verdict, dec_sv.rejected), ("running", ("same_vendor",)))

        minor_only_finding = [dict(target, event="gate_finding", thread="T-r", data={"severity": "minor", "text": "nit"})]
        self.assertEqual(gate.verdict(minor_only_finding, **target), "none")

        unparsed_fail = [dict(target, event="gate_finding", thread="T-r", data={"severity": None, "text": f"CHECK: FAIL {HEAD_A}\nVERDICT: FAIL"})]
        self.assertEqual(gate.verdict(unparsed_fail, **target), "FAIL")
        unparsed_conflict = [dict(target, event="gate_finding", thread="T-r", data={"severity": None, "text": f"CHECK: PASS {HEAD_A}\nCHECK: FAIL {HEAD_A}\nVERDICT: FAIL"})]
        self.assertEqual(gate.verdict(unparsed_conflict, **target), "SPLIT")

        # Prereview gate_finding (both major and parseable PASS text) and non-prereview PASS text in gate_finding never decide the gate.
        self.assertEqual(gate.verdict([dict(target, event="gate_finding", kind="prereview", thread="T-p", data={"severity": "major", "text": "pre"})], **target), "none")
        self.assertEqual(gate.verdict([dict(target, event="gate_finding", kind="prereview", thread="T-p", data={"severity": None, "text": _pass_reply(HEAD_A)})], **target), "none")
        self.assertEqual(gate.verdict([dict(target, event="gate_finding", thread="T-r", data={"severity": None, "text": _pass_reply(HEAD_A)})], **target), "none")

        # Two-reviewer prefix: non-qualifying events from T2 (minor finding, bare verdict, wrong-base finding) keep running.
        two_rev_base = [
            dict(target, event="launched", kind="gate", thread="T1", model="gpt-6.2-astra"),
            dict(target, event="launched", kind="gate", thread="T2", model="claude-opus-5-5"),
            dict(target, event="gate", thread="T1", data={"reply": _pass_reply(HEAD_A), "base": "main"}),
        ]
        for non_terminal in (
            dict(target, event="gate_finding", thread="T2", data={"severity": "minor", "text": "nit"}),
            dict(target, event="gate_verdict", thread="T2", data={"verdict": "FAIL"}),
            dict(target, event="gate_finding", thread="T2", data={"severity": "major", "text": "bug", "base": "other"}),
        ):
            self.assertEqual(gate.verdict([*two_rev_base, non_terminal], **target, base="main"), "running")


class V2GateReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_meets_99_percent_agreement(self) -> None:
        journal_path = resolve_journal_path()
        state_db_path = resolve_state_db_path()
        orb_path = resolve_orb_registry_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        self.assertTrue(state_db_path.is_file(), f"T3 state DB missing: {state_db_path}")
        self.assertTrue(orb_path.is_file(), f"orb registry missing: {orb_path}")

        indep = replay_independent_day(journal_path, state_db_path, orb_path, "2026-12-05")
        self.assertEqual(indep["total"], 81, f"expected 81 launched production keys on 2026-12-05, got {indep['total']}")
        self.assertEqual(indep["unexplained_unlaunched"], [], f"unexplained unlaunched keys: {indep['unexplained_unlaunched']}")
        self.assertEqual(indep["input_verdict_rows"], 0, "gate_verdict rows must not enter independent replay")
        self.assertEqual(indep["input_finding_rows"], 0, "gate_finding rows must not enter independent replay")
        self.assertEqual(indep["ambiguous_transcripts"], 0)
        self.assertEqual(indep["transcripts_found"], indep["total"])
        self.assertGreaterEqual(indep["agree"] / indep["total"], 0.99, f"independent agreement < 0.99: {indep['mismatches']}")
        self.assertEqual(indep["mismatches"], [])
        self.assertGreater(indep["base_sha_total"], 0)
        self.assertEqual(indep["base_sha_agree"], indep["base_sha_total"])
        self.assertEqual(indep["mid_running_ok"], indep["mid_running_total"])
        self.assertEqual(indep["unknown_shapes"], 0)

        summary = replay_day(journal_path, "2026-12-05")
        self.assertEqual(summary["stripped_verdict_labels"], 0)
        self.assertEqual(summary["real_total"], 81)
        self.assertEqual(summary["unexplained_unlaunched"], [])
        self.assertGreaterEqual(summary["real_agree"] / summary["real_total"], 0.99, f"journal agreement < 0.99: {summary['real_mismatches']}")
        self.assertEqual(summary["real_mismatches"], [])
        self.assertEqual(summary["base_agree"], summary["real_total"])
        self.assertEqual(summary["unknown_shapes"], 0)
        for m in summary["raw_mismatches"]:
            self.assertEqual(m["class"], "leaked_selftest_fixture", f"unexpected raw mismatch: {m}")


def _minimal_png() -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00\xff")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class V2UiVisualGateTests(unittest.TestCase):
    def test_parse_reply_ui_visual_pinning(self) -> None:
        base = f"CHECK RECORD: {HEAD_A} unittest | passed\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\n"
        self.assertEqual(gate.parse_reply(f"{base}UI_VISUAL: PASS {HEAD_A}\nVERDICT: PASS", HEAD_A, ui_visual=True), "PASS")
        self.assertIsNone(gate.parse_reply(_pass_reply(HEAD_A), HEAD_A, ui_visual=True))
        self.assertIsNone(gate.parse_reply(f"{base}UI_VISUAL: PASS {HEAD_B}\nVERDICT: PASS", HEAD_A, ui_visual=True))
        spoofed = f"{base}```text\nUI_VISUAL: PASS {HEAD_A}\n```\nVERDICT: PASS"
        self.assertIsNone(gate.parse_reply(spoofed, HEAD_A, ui_visual=True))
        minor_json = json.dumps({"verdict": "FAIL", "findings": [{"severity": "minor", "path": "a.tsx", "line": 1, "text": "nit"}]})
        minor_head = f"```json\n{minor_json}\n```\n{base}"
        self.assertEqual(gate.parse_reply(f"{minor_head}UI_VISUAL: PASS {HEAD_A}\nVERDICT: FAIL", HEAD_A, ui_visual=True), "PASS")
        self.assertEqual(gate.parse_reply(f"{minor_head}VERDICT: FAIL", HEAD_A, ui_visual=True), "FAIL")
        self.assertEqual(gate.parse_reply(f"{base}UI_VISUAL: FAIL {HEAD_A}\nVERDICT: PASS", HEAD_A, ui_visual=False), "CONFLICT")
        self.assertEqual(gate.parse_reply(f"{base}UI_VISUAL: FAIL {HEAD_A}\nVERDICT: FAIL", HEAD_A, ui_visual=True), "FAIL")

    def test_decide_ui_visual_opt_in_and_fail(self) -> None:
        ev_plain = {"event": "gate", "repo": REPO, "pr": 30, "head": HEAD_A, "thread": "T-r",
                    "data": {"reply": _pass_reply(HEAD_A), "base": "main"}}
        self.assertEqual(gate.decide([ev_plain], REPO, 30, HEAD_A, base="main").verdict, "PASS")
        self.assertEqual(gate.decide([ev_plain], REPO, 30, HEAD_A, base="main", ui_visual=True).verdict, "none")
        ev_uiv = {"event": "gate", "repo": REPO, "pr": 30, "head": HEAD_A, "thread": "T-r",
                  "data": {"reply": f"UI_VISUAL: PASS {HEAD_A}\n{_pass_reply(HEAD_A)}", "base": "main"}}
        self.assertEqual(gate.decide([ev_uiv], REPO, 30, HEAD_A, base="main", ui_visual=True).verdict, "PASS")
        ev_fail = {"event": "gate", "repo": REPO, "pr": 30, "head": HEAD_A, "thread": "T-r",
                   "data": {"reply": f"UI_VISUAL: FAIL {HEAD_A}\n{_pass_reply(HEAD_A)}", "base": "main"}}
        self.assertEqual(gate.decide([ev_fail], REPO, 30, HEAD_A, base="main", ui_visual=False).verdict, "SPLIT")
        self.assertEqual(gate.decide([ev_fail], REPO, 30, HEAD_A, base="main", ui_visual=True).verdict, "SPLIT")

    def test_ui_evidence_record_verify_and_tamper_guards(self) -> None:
        png = _minimal_png()
        self.assertTrue(ui_evidence.is_valid_image_bytes(png))
        self.assertTrue(ui_evidence.is_valid_image_bytes(b"\xff\xd8\xff\xe0jpeg"))
        self.assertTrue(ui_evidence.is_valid_image_bytes(b"RIFF\x00\x00\x00\x00WEBP"))
        self.assertFalse(ui_evidence.is_valid_image_bytes(b""))
        self.assertFalse(ui_evidence.is_valid_image_bytes(b"not-an-image"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = root / "ui"
            ui_dir.mkdir()
            shot = ui_dir / "home.png"
            shot.write_bytes(png)
            outside = root / "escape.png"
            outside.write_bytes(png)
            bad = ui_dir / "bad.png"
            bad.write_bytes(b"plain text")
            link = ui_dir / "link.png"
            link.symlink_to(outside)

            with self.assertRaises(ValueError):
                ui_evidence.record_manifest(ui_dir, repo=REPO, head=HEAD_A, entries=[("bad.png", "1280x800", "/")])
            with self.assertRaises(ValueError):
                ui_evidence.record_manifest(ui_dir, repo=REPO, head=HEAD_A, entries=[("../escape.png", "1280x800", "/")])
            with self.assertRaises(ValueError):
                ui_evidence.record_manifest(ui_dir, repo=REPO, head=HEAD_A, entries=[("link.png", "1280x800", "/")])

            manifest = ui_evidence.record_manifest(ui_dir, repo=REPO, head=HEAD_A, entries=[("home.png", "1280x800", "/")])
            self.assertEqual(manifest["head"], HEAD_A)
            self.assertEqual(ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A, expected_repo=REPO), (True, []))

            ok_head, errs_head = ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_B)
            self.assertFalse(ok_head)
            self.assertTrue(any("head mismatch" in e for e in errs_head))

            ok_repo, errs_repo = ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A, expected_repo="other/repo")
            self.assertFalse(ok_repo)
            self.assertTrue(any("repo mismatch" in e for e in errs_repo))

            shot.write_bytes(png[:-1] + bytes([png[-1] ^ 0x01]))
            ok_tamper, errs_tamper = ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A)
            self.assertFalse(ok_tamper)
            self.assertTrue(any("sha256 mismatch" in e for e in errs_tamper))

            shot.write_bytes(b"not-image")
            ok_hdr, errs_hdr = ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A)
            self.assertFalse(ok_hdr)
            self.assertTrue(any("invalid image header" in e for e in errs_hdr))

            shot.write_bytes(png)
            mpath = ui_dir / "manifest.json"
            saved = json.loads(mpath.read_text(encoding="utf-8"))
            for bad_rel in ("../escape.png", "link.png"):
                tampered = dict(saved, screenshots=[{**saved["screenshots"][0], "path": bad_rel}])
                mpath.write_text(json.dumps(tampered), encoding="utf-8")
                ok_esc, errs_esc = ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A)
                self.assertFalse(ok_esc)
                self.assertTrue(any("path escapes ui_dir" in e for e in errs_esc))

            cli = [sys.executable, str(ROOT / "scripts" / "ui_evidence.py")]
            rec = subprocess.run([*cli, "record", "--dir", str(ui_dir), "--repo", REPO, "--head", HEAD_A, "--shot", "home.png:1280x800:/"],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(rec.returncode, 0, rec.stderr)
            ver_ok = subprocess.run([*cli, "verify", "--dir", str(ui_dir), "--repo", REPO, "--head", HEAD_A],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(ver_ok.returncode, 0, ver_ok.stderr)
            self.assertIn(f"UI_EVIDENCE: PASS {HEAD_A} (1 screenshots)", ver_ok.stdout)
            shot.write_bytes(png[:-1] + bytes([png[-1] ^ 0x01]))
            ver_fail = subprocess.run([*cli, "verify", "--dir", str(ui_dir), "--head", HEAD_A],
                                      capture_output=True, text=True, check=False)
            self.assertEqual(ver_fail.returncode, 1)
            self.assertIn("UI_EVIDENCE: FAIL", ver_fail.stderr)

    def test_ui_visual_gate_enabled_for_ui_repos_and_tick(self) -> None:
        cfg = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text(encoding="utf-8"))
        ui_repos = (
            "shyamsivakumar/strategy-replay-workbench",
            "shyamsivakumar/scripture-scroll",
            "shyamsivakumar/CineJar",
            "shyamsivakumar/openscan",
            "shyamsivakumar/recoup",
            "shyamsivakumar/catalouge",
            "shyamsivakumar/tunerise",
        )
        for repo in ui_repos:
            self.assertTrue(cfg["repos"][repo].get("uiVisualGate"), f"expected uiVisualGate on {repo}")
        self.assertFalse(cfg["repos"]["shyamsivakumar/mac-ops"].get("uiVisualGate"))

        srw = "shyamsivakumar/strategy-replay-workbench"
        srw_cfg = cfg["repos"][srw]
        self.assertTrue(core_policy.ui_visual_required(srw_cfg, labels=["type:ui"]))
        self.assertFalse(core_policy.ui_visual_required(srw_cfg, labels=["type:standard"]))
        self.assertFalse(core_policy.ui_visual_required(cfg["repos"]["shyamsivakumar/mac-ops"], labels=["type:ui"]))
        brief = core_policy.build_gate_brief(srw_cfg, srw, 42, 99, HEAD_A, True, ui_visual=True)
        self.assertIn("scripts/ui_evidence.py verify", brief)
        self.assertIn(f"UI_VISUAL: PASS {HEAD_A}", brief)

        def run_with_events(rows: list[dict]) -> tick.TickResult:
            with tempfile.TemporaryDirectory() as tmp:
                jfile = Path(tmp) / "events.jsonl"
                jfile.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
                return tick.run_tick(jfile, dry_run=True, now=200.0, config=cfg, fetch_current=False)

        base_ui = [
            {"ts": 100.0, "event": "ticket_opened", "repo": srw, "ticket": 10, "data": {"labels": ["type:ui"]}},
            {"ts": 105.0, "event": "pr_opened", "repo": srw, "pr": 20, "head": HEAD_A, "ticket": 10, "data": {"base": "main"}},
        ]
        no_uiv = run_with_events([*base_ui, {"ts": 110.0, "event": "gate_verdict", "repo": srw, "pr": 20, "head": HEAD_A, "thread": "T-g1", "data": {"reply": _pass_reply(HEAD_A), "base": "main"}}])
        self.assertFalse(any(a.kind == "gh_merge" for a in no_uiv.actions))
        self.assertTrue(any(a.kind == "t3_launch" and f"UI_VISUAL: PASS {HEAD_A}" in a.payload["req"].brief for a in no_uiv.actions))

        with_uiv = run_with_events([*base_ui, {"ts": 110.0, "event": "gate_verdict", "repo": srw, "pr": 20, "head": HEAD_A, "thread": "T-g1", "data": {"reply": f"UI_VISUAL: PASS {HEAD_A}\n{_pass_reply(HEAD_A)}", "base": "main"}}])
        self.assertTrue(any(a.kind == "gh_merge" and a.target == f"{srw}#20" for a in with_uiv.actions))

        std_ok = run_with_events([
            {"ts": 100.0, "event": "ticket_opened", "repo": srw, "ticket": 11, "data": {"labels": ["type:standard"]}},
            {"ts": 105.0, "event": "pr_opened", "repo": srw, "pr": 21, "head": HEAD_A, "ticket": 11, "data": {"base": "main"}},
            {"ts": 110.0, "event": "gate_verdict", "repo": srw, "pr": 21, "head": HEAD_A, "thread": "T-g2", "data": {"reply": _pass_reply(HEAD_A), "base": "main"}},
        ])
        self.assertTrue(any(a.kind == "gh_merge" and a.target == f"{srw}#21" for a in std_ok.actions))


    def test_ui_evidence_capture_contract_and_cli(self) -> None:
        tree = ast.parse((ROOT / "scripts" / "ui_evidence.py").read_text(encoding="utf-8"))
        top_imports = {
            a.name.split(".")[0]
            for node in tree.body
            if isinstance(node, ast.Import)
            for a in node.names
        } | {
            node.module.split(".")[0]
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module
        }
        self.assertNotIn("playwright", top_imports)

        with tempfile.TemporaryDirectory() as tmp:
            ui_dir = Path(tmp) / "ui"
            for bad_kwargs in (
                {"url": "ftp://127.0.0.1/", "repo": REPO, "head": HEAD_A},
                {"url": "http://127.0.0.1/", "repo": REPO, "head": "bad"},
                {"url": "http://127.0.0.1/", "repo": REPO, "head": HEAD_A, "viewports": ("0x800",)},
                {"url": "http://127.0.0.1/", "repo": REPO, "head": HEAD_A, "wait_ms": -1},
            ):
                with self.assertRaises(ValueError):
                    ui_evidence.capture_screenshots(ui_dir, **bad_kwargs)

            err_buf = io.StringIO()
            with mock.patch("sys.stderr", err_buf):
                rc = ui_evidence.main(["capture", "--url", "ftp://bad", "--dir", str(ui_dir), "--repo", REPO, "--head", HEAD_A])
            self.assertEqual(rc, 1)
            self.assertTrue(err_buf.getvalue().startswith("UI_EVIDENCE: FAIL "))

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    self.send_response(500 if self.path == "/err" else 200)
                    self.end_headers()
                    self.wfile.write(b"ok")

                def log_message(self, format: str, *args: object) -> None:
                    return

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            port = server.server_address[1]
            try:
                class FakeError(Exception):
                    pass

                class FakePage:
                    def __init__(self) -> None:
                        self._handlers: dict[str, list] = {"console": [], "pageerror": []}

                    def on(self, event: str, fn) -> None:
                        self._handlers.setdefault(event, []).append(fn)

                    def goto(self, target_url: str, wait_until: str = "load"):
                        parsed = urllib.parse.urlsplit(target_url)
                        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=2)
                        conn.request("GET", parsed.path or "/")
                        status = conn.getresponse().status
                        conn.close()
                        for fn in self._handlers["console"]:
                            fn(types.SimpleNamespace(type="error", text="boom-console"))
                            fn(types.SimpleNamespace(type="info", text="ignored"))
                        for fn in self._handlers["pageerror"]:
                            fn(RuntimeError("boom-page"))
                        return types.SimpleNamespace(status=status)

                    def wait_for_timeout(self, ms: int) -> None:
                        return None

                    def screenshot(self, *, path: str, full_page: bool, type: str) -> None:
                        Path(path).write_bytes(_minimal_png())

                class FakeBrowser:
                    def new_context(self, viewport: dict):
                        return types.SimpleNamespace(new_page=FakePage, close=lambda: None)

                    def close(self) -> None:
                        return None

                class FakeCM:
                    def __enter__(self):
                        return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=lambda headless=True: FakeBrowser()))

                    def __exit__(self, *args) -> None:
                        return None

                fake_pw = types.ModuleType("playwright")
                fake_sync = types.ModuleType("playwright.sync_api")
                fake_sync.Error = FakeError
                fake_sync.sync_playwright = lambda: FakeCM()
                with mock.patch.dict(sys.modules, {"playwright": fake_pw, "playwright.sync_api": fake_sync}):
                    out_buf = io.StringIO()
                    with mock.patch("sys.stdout", out_buf):
                        rc_ok = ui_evidence.main([
                            "capture", "--url", f"http://127.0.0.1:{port}/", "--dir", str(ui_dir), "--repo", REPO, "--head", HEAD_A,
                        ])
                    self.assertEqual(rc_ok, 0)
                    self.assertIn(f"UI_EVIDENCE: CAPTURED {HEAD_A} (2 screenshots, console_errors=2, page_errors=2)", out_buf.getvalue())
                    self.assertEqual(ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A, expected_repo=REPO), (True, []))
                    with self.assertRaises(RuntimeError):
                        ui_evidence.capture_screenshots(ui_dir, url=f"http://127.0.0.1:{port}/err", repo=REPO, head=HEAD_A)
            finally:
                server.shutdown()
                server.server_close()

    def test_ui_evidence_playwright_capture_e2e(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/err":
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"server error")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<!doctype html><html><body><h1>UI Gate</h1></body></html>")

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ui_dir = Path(tmp) / "ui"
                try:
                    manifest = ui_evidence.capture_screenshots(
                        ui_dir, url=f"http://127.0.0.1:{port}/", repo=REPO, head=HEAD_A,
                    )
                except RuntimeError as exc:
                    if "playwright unavailable" in str(exc) or "chromium launch unavailable" in str(exc):
                        self.skipTest(str(exc))
                    raise
                self.assertEqual(manifest["console_errors"], [])
                self.assertEqual(manifest["page_errors"], [])
                self.assertEqual(ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A, expected_repo=REPO), (True, []))
                for vp in ("1280x800", "390x844"):
                    self.assertTrue((ui_dir / f"viewport-{vp}.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(gate.parse_reply(f"UI_VISUAL: PASS {HEAD_A}\n{_pass_reply(HEAD_A)}", HEAD_A, ui_visual=True), "PASS")
                shot_path = ui_dir / "viewport-1280x800.png"
                orig = shot_path.read_bytes()
                shot_path.write_bytes(orig[:-1] + bytes([orig[-1] ^ 0x01]))
                ok, errs = ui_evidence.verify_manifest(ui_dir, expected_head=HEAD_A, expected_repo=REPO)
                self.assertFalse(ok)
                self.assertTrue(any("sha256 mismatch" in e for e in errs))
                with self.assertRaises(RuntimeError):
                    ui_evidence.capture_screenshots(ui_dir, url=f"http://127.0.0.1:{port}/err", repo=REPO, head=HEAD_A)
        finally:
            server.shutdown()
            server.server_close()


class V2LoadTimeoutAndPlaceTests(unittest.TestCase):
    def test_load_timeout_receipt_non_terminal_and_rerun_decides(self) -> None:
        target = {"repo": REPO, "pr": 2251, "head": HEAD_A}
        att1 = f"gate:{REPO}#2251:{HEAD_A}:a1"
        att2 = f"gate:{REPO}#2251:{HEAD_A}:a2"

        # 1. Explicit load_timeout on verdict / finding / activity_ended never causes FAIL, SPLIT, or unknown
        timeout_only = [
            dict(target, event="attempt_started", kind="gate", attempt=att1, item=1, thread="T-1"),
            dict(target, event="gate_verdict", attempt=att1, thread="T-1", model="claude-opus-5-5",
                 data={"outcome": "load_timeout", "verdict": "FAIL", "reply": "Timed out.\nVERDICT: FAIL"}),
            dict(target, event="gate_verdict", attempt=att1, thread="T-1", data={"outcome": "load_timeout"}),
            dict(target, event="gate_verdict", attempt=att1, thread="T-1", data={"verdict": "load_timeout"}),
            dict(target, event="gate_finding", attempt=att1, thread="T-1", data={"outcome": "load_timeout", "severity": "major", "text": "overload"}),
        ]
        dec_pre = gate.decide(timeout_only, **target, base="main")
        self.assertEqual((dec_pre.verdict, dec_pre.unknown, dec_pre.rejected), ("none", (), ()))

        # 2. Timeout under host overload (runner_health over admission line) is treated as load_timeout
        overload_timeout = [
            {"event": "runner_health", "ts": 100.0, "data": {"runner": "m4", "load": 313.0, "cpus": 14, "admission_load": 28.0}},
            dict(target, event="attempt_started", kind="gate", attempt=att1, item=2, thread="T-1"),
            dict(target, event="gate_verdict", attempt=att1, thread="T-1", model="claude-opus-5-5",
                 data={"runner": "m4", "status": "timed_out", "verdict": "FAIL", "reply": "Timed out.\nVERDICT: FAIL"}),
        ]
        self.assertEqual(gate.decide(overload_timeout, **target).verdict, "none")

        # 3. Clean rerun after load_timeout produces PASS
        rerun_pass = [
            *timeout_only,
            dict(target, event="attempt_started", kind="gate", attempt=att2, item=3, thread="T-2", model="claude-opus-5-5"),
            dict(target, event="gate_verdict", attempt=att2, thread="T-2", model="claude-opus-5-5",
                 data={"base": "main", "verdict": "PASS", "reply": _pass_reply(HEAD_A)}),
        ]
        dec_pass = gate.decide(rerun_pass, **target, base="main")
        self.assertEqual((dec_pass.verdict, dec_pass.unknown, dec_pass.rejected), ("PASS", (), ()))

        # 4. Replay scenario load-313 passes replay.check_scenario
        sc_res = replay.check_scenario(ROOT / "coordinator" / "replay" / "scenarios" / "load-313")
        self.assertTrue(sc_res["ok"], sc_res)

    def test_place_pure_capabilities_staleness_admission_and_load_313(self) -> None:
        place_path = ROOT / "coordinator" / "v2" / "place.py"
        tree = ast.parse(place_path.read_text(encoding="utf-8"))
        allowed = {"__future__", "collections.abc", "dataclasses", "math", "types", "typing"}
        imported: set[str] = set()
        bad_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"open", "exec", "eval", "__import__", "compile"}:
                bad_calls.append(node.func.id)
        self.assertLessEqual(imported, allowed)
        self.assertEqual(bad_calls, [])

        runners = json.loads((ROOT / "coordinator" / "config" / "runners.json").read_text(encoding="utf-8"))
        self.assertEqual(set(runners["runners"]), {"m4", "m1", "cloud"})
        self.assertFalse({"ios_sim", "xcode", "signing"} & set(runners["runners"]["m4"]["capabilities"]))
        self.assertTrue({"ios_sim", "xcode", "signing"} <= set(runners["runners"]["m1"]["capabilities"]))

        healthy_stream = [
            {"ts": 1000.0, "event": "runner_health", "data": {"runner": "m4", "load": 4.0, "cpus": 14, "heavy_slots": {"live": 1, "cap": 4}}},
            {"ts": 1000.0, "event": "runner_health", "data": {"runner": "m1", "load": 2.0, "cpus": 8, "heavy_slots": {"live": 0, "cap": 2}}},
            {"ts": 1000.0, "event": "runner_health", "data": {"runner": "cloud", "load": 1.0, "cpus": 8, "heavy_slots": {"live": 0, "cap": 8}}},
        ]
        # iOS job NEVER lands on m4; lands on m1
        ios_job = {"repo": "shyamsivakumar/scripture-scroll", "kind": "build", "signing": True}
        self.assertEqual(place.place(healthy_stream, ios_job, runners, now=1030.0).runner, "m1")

        # Silent > 90 s gets no work; exactly 90.0 s is still fresh
        self.assertEqual(place.place(healthy_stream, ios_job, runners, now=1090.0).runner, "m1")
        stale_ios = place.place(healthy_stream, ios_job, runners, now=1090.1)
        self.assertEqual((stale_ios.status, stale_ios.runner, stale_ios.reason), ("wait", None, "runner_stale"))

        # load-313 scenario: m4 is at load 313, cloud capacity is 0, m1 is healthy
        sc_rows = [
            json.loads(ln)
            for ln in (ROOT / "coordinator" / "replay" / "scenarios" / "load-313" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        p_ios = place.place(sc_rows, {"repo": "shyamsivakumar/scripture-scroll", "kind": "build"}, runners, now=1765240050.0)
        self.assertEqual(p_ios.runner, "m1")
        p_proof = place.place(sc_rows, {"repo": REPO, "kind": "proof"}, runners, now=1765240050.0)
        self.assertEqual((p_proof.runner, p_proof.rejected.get("m4")), ("m1", "over_admission_line"))

        # With cloud capacity 0 and m1 heavy slots full (and m4 at load 313), returns wait(...) and never raises
        busy_rows = [*sc_rows, {"ts": 1765240045.0, "event": "runner_health", "data": {"runner": "m1", "load": 4.5, "cpus": 8, "heavy_slots": {"live": 2, "cap": 2}}}]
        w_busy = place.place(busy_rows, {"repo": REPO, "kind": "proof"}, runners, now=1765240050.0)
        self.assertTrue(w_busy.is_wait)
        self.assertIsNone(w_busy.runner)
        self.assertEqual(w_busy.rejected["m4"], "over_admission_line")
        self.assertEqual(w_busy.rejected["m1"], "heavy_slots_full")
        self.assertEqual(place.place(None, None, None).status, "wait")


if __name__ == "__main__":
    unittest.main()
