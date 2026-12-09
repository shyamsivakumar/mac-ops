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
import sqlite3
import unittest

from coordinator.v2 import land

ROOT = Path(__file__).resolve().parents[1]
LAND_PATH = ROOT / "coordinator" / "v2" / "land.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL
STATEV2_REL = Path(".t3") / "userdata" / "statev2.sqlite"
ORB_REL = Path("Code") / "coordinator" / "queue" / "orb-projects.json"
ORB_CACHE_REL = Path("Code") / "coordinator" / "queue" / "orb-read-cache.json"
MAC_OPS = "shyamsivakumar/mac-ops"
ALPHA = "shyamsivakumar/alpha-agent"
HEAD_A, HEAD_B, HEAD_C, HEAD_D = "1" * 40, "2" * 40, "3" * 40, "4" * 40

# Verbatim recorded gate replies from T3 statev2.sqlite (2026-12-05):
# - MO-1919 (zero-witness finding): thread mcp:launch:fb5b51d70c6eec1c079bc9171209c682bb6aabc00872f8c6ac7929ade6d437b8
#   item turn-item:provider:codex:native-item:msg_0bee540538a07932016b14775d867887d2bff19de7f0c6cf2c @ 2026-12-05T20:43:33.008Z
# - AT-731 (Failure paths checked mention): thread mcp:launch:c38bdd76f06b8691c2d03d92e4679b89d594b0ae85289a677ead8933e62a2063
#   item turn-item:provider:codex:native-item:msg_07b7ae14ee416d70016b137f919fc887d2aee66ab476294a85 @ 2026-12-05T03:06:10.573Z
# - MO-1907 (PASS reply mentioning not a zero-witness proof): thread mcp:launch:435b14790cbcd5ee39f365b14ad74f7af49cb6687764735db9eac77b67870117
#   item turn-item:provider:claudeAgent:native-item:msg_011ChiD43taiCD5PGq82hp1L%3Atext%3A0 @ 2026-12-05T07:47:16.416Z
RECORDED_MO1919_THREAD = "mcp:launch:fb5b51d70c6eec1c079bc9171209c682bb6aabc00872f8c6ac7929ade6d437b8"
RECORDED_MO1919_HEAD = "e4ea3fcfcc1e319cebfa655f83772884bde2f6ce"
RECORDED_ZW_FINDING_REPLY = 'Applied the mac-ops empirical proof bar because MO-1911 requires the December 4 replay to turn each enforceable lesson into one ticket.\n\n**F1 · Major — The replay has zero ticket witnesses.** The replay calls `daily_lessons` and `morning_report` directly. Its [committed report, line 12](https://github.com/shyamsivakumar/mac-ops/blob/e4ea3fcfcc1e319cebfa655f83772884bde2f6ce/evidence/MO-1911/morning-report-2026-12-04-v2.md#L12) says `Tickets filed: none`. The integration test injects an opener that appends titles to a list. Consequently, the scheduled job could fail on every real `ticket open` invocation while both proofs stay green. The ingestion and report-writing parts of prior gate F2 are resolved. Its ticket-filing claim remains unverified.  \nFailing test: `tests/test_daily_filing_receipt.py` — `python3 -m unittest tests.test_daily_filing_receipt`\n\n**Left for later**\n\n- **F2 · Minor — Ordinary mac-ops merges count as enforcement.** Every merge in this repository qualifies by repository name alone. The earlier self-review finding about enforcement attribution remains open. [learner.py:535](https://github.com/shyamsivakumar/mac-ops/blob/e4ea3fcfcc1e319cebfa655f83772884bde2f6ce/coordinator/bin/learner.py#L535)\n- **F3 · Minor — Even-sized samples report the upper middle duration.** The five-sample replay is unaffected. On a day with two resolved incidents, the reported median is the slower incident’s duration. [learner.py:579](https://github.com/shyamsivakumar/mac-ops/blob/e4ea3fcfcc1e319cebfa655f83772884bde2f6ce/coordinator/bin/learner.py#L579)\n\nPrior gate F1 is resolved. The correction-only regression records zero incidents. The supplied head run executed four tests successfully and the revert-to-red run identified the learner test module.\n\nDeleted test lines, using base numbering in `tests/test_daily_trace_learner.py`, were 1, 5, 9–12, 15, 17, 19, 22 and 26–34. These covered imports, the old fixture and replay setup, assertions, and the earlier failure-path test. The replacement uses the v2 fixture and causal cases. No fixture or selftest lines were deleted.\n\nFailure paths checked: correction-only input, duplicate filing, transient opener failure, missing trace source, replay bypass of the real opener, ordinary merges and even-sized timing samples.\n\nACCEPTANCE 1: unmet | The 49,830-row replay produced all six named lessons and four trend numbers. It recorded zero tickets for the enforceable lessons.\n\nThe GitHub head and exact PR-body builder line matched `e4ea3fcfcc1e319cebfa655f83772884bde2f6ce`. The `mac-ops/size` status succeeded. All 12 receipt rows passed on clean ancestor `e2dda1274840f18ac60f5d14a71f867d655d4853`. The only subsequent change was the receipt itself.\n\nCHECK RECORD: e4ea3fcfcc1e319cebfa655f83772884bde2f6ce installed selftest | passed  \nPROVIDES: FAIL e4ea3fcfcc1e319cebfa655f83772884bde2f6ce\n\n```json\n{"verdict":"FAIL","findings":[{"id":"F1","severity":"major","bar_clause":"Zero-witness proof","path":"evidence/MO-1911/morning-report-2026-12-04-v2.md","line":12,"text":"The acceptance replay records zero filed tickets and the integration test substitutes an in-memory opener.","fixed_when":"A replay receipt maps every enforceable lesson to one ticket through the actual filing entry point and a retry creates no duplicates.","failing_test":{"path":"tests/test_daily_filing_receipt.py","content":"from pathlib import Path\\nimport unittest\\n\\nclass FilingReceipt(unittest.TestCase):\\n    def test_replay_witnesses_filing(self):\\n        root = Path(__file__).resolve().parents[1]\\n        report = (root / \'evidence/MO-1911/morning-report-2026-12-04-v2.md\').read_text()\\n        row = next(line for line in report.splitlines() if line.startswith(\'- Tickets filed:\'))\\n        self.assertNotIn(row.partition(\':\')[2].strip().lower(), (\'\', \'none\'))\\n","command":"python3 -m unittest tests.test_daily_filing_receipt"}},{"id":"F2","severity":"minor","bar_clause":"The diff is correct","path":"coordinator/bin/learner.py","line":535,"text":"All mac-ops merges count as enforcement.","fixed_when":"An ordinary mac-ops merge is excluded and an enforcement merge is included."},{"id":"F3","severity":"minor","bar_clause":"The diff is correct","path":"coordinator/bin/learner.py","line":579,"text":"An even-sized sample reports its upper middle value as the median.","fixed_when":"Durations of 10 and 30 minutes yield 20 minutes."}]}\n```\n\nThe repository check passed. The missing filing witness blocks the merge.\n\nCHECK: PASS e4ea3fcfcc1e319cebfa655f83772884bde2f6ce\nVERDICT: FAIL'

RECORDED_AT731_THREAD = "mcp:launch:c38bdd76f06b8691c2d03d92e4679b89d594b0ae85289a677ead8933e62a2063"
RECORDED_AT731_HEAD = "3a817a49f682a1def395026b01784b047d68a857"
RECORDED_AT731_MENTION_REPLY = 'Bar applied: full execution-proof bar because the canary submits and closes paper orders. The declared partial identifies the missing production run, but the ticket contains no waiver for it.\n\nMajor — bot1/canary.cjs:60. The UTC alarm timing is fixed, but the successful winter canary remains unresolved. Every enabled winter weekday, the 14:00 attempt, 14:05 retry and 14:15 alarm check precede the 14:30 options open. A healthy release therefore cannot produce the required morning fill and close by the deadline. The PR acknowledges this conflict. The release path’s pre-open Provides claim remains unproved.\n\nEarlier findings: resolved for definitive versus ambiguous OPEN/CLOSE rejection, retry after a terminal recovery sell, fixed UTC alarm scheduling, candidate dependency-version mismatch and direct-mode broker rejection coverage. The PR reports `X4_PROOF: PASS checks=16` on the pinned head.\n\nLeft for later — minor: bot1/railway.learner.json:22 still adds idle wakes. The golden-runner descendant guard and nonspecific negative assertion remain open at staging/replay.cjs:236 and evidence/X4/prove.cjs:952. The simulated witness count at evidence/X4/prove.cjs:1066 remains a promotion-plumbing check. The PR supplies an M1 golden replay receipt on an earlier head.\n\nDeleted test, selftest or fixture lines: none.\n\nProof file: this PR carries none at evidence/AT-726/check-proof.md.\n\nConfirmed PR head and exact PR-body line:\nBuilder check: PASS 3a817a49f682a1def395026b01784b047d68a857\n\nACCEPTANCE 1: met | Recorded M1 replay failed on three named Pattas posts at 71dd2aaa and passed with seven witnesses at 15a8c05f after #719.\nACCEPTANCE 2: unmet | Offline order, close, DM and alarm cases passed. The declared partial lacks a production-paper order and close receipt, and the winter schedule ends before trading opens.\nACCEPTANCE 3: met | The exclusion case in the passing X4 suite exercises the provider gate and daily report. Reported outputs include gateProviders=0 and dailyClosedTrades=0.\nACCEPTANCE 4: met | The promotion guard case in the passing X4 suite exercises zero witnesses and reports vacuousSimRefused=true.\n\nFailure paths checked: winter pre-open attempt and alarm, rejected and ambiguous submissions, canceled recovery sell, unrelated working order, dependency mismatch, zero witnesses and ambiguous release rollback. A failed canary can block promotion or leave its own exposure unresolved. Its recovery is scoped to the canary claim and dedicated account.\n\nPROVIDES: FAIL 3a817a49f682a1def395026b01784b047d68a857\nCHECK: FAIL 3a817a49f682a1def395026b01784b047d68a857\nVERDICT: FAIL'

RECORDED_MO1907_THREAD = "mcp:launch:435b14790cbcd5ee39f365b14ad74f7af49cb6687764735db9eac77b67870117"
RECORDED_MO1907_HEAD = "c5f756bb7842d0a13c6ad77f7a7a30966c001530"
RECORDED_MO1907_PASS_MENTION_REPLY = 'Bar applied: the standard merge bar (Shyam, 2026-11-16) plus the mac-ops strict cap. The diff changes coordinator queue and claim logic and orb launch error classification, and it does not touch stops, exits or trade execution, so the full proof bar does not apply. No ticket is linked, so there is no Empirical proof or Provides section, and proof gaps are minor.\n\n**Prior gate findings:** this thread has no earlier gate round for #1907, so no finding carries over.\n\n**Head and receipt**\n- `gh pr view` reports headRefOid `c5f756bb7842d0a13c6ad77f7a7a30966c001530`, which is the expected head.\n- The rollup has one check, `mac-ops/size`, with state SUCCESS.\n- The PR body has the exact line `Builder check: PASS c5f756bb7842d0a13c6ad77f7a7a30966c001530`.\n- The proof file checked commit `60840f4731e2…`. `git merge-base --is-ancestor` confirms it is an ancestor of the head, and `git diff --name-only` between the two lists only `evidence/check-proof.md`.\n- The receipt says "Run result: passed" and "working tree clean: yes". All 12 rows are `passed`. The unittest row ran 200 tests, so it is not a zero-witness proof.\n- Size is 50 runtime lines in 3 code files, inside the caps of 300 lines and 3 files. There is no workflow file and no secret.\n\n**Deleted test lines:** none. `tests/case_coordq_runner_reads.py` and `tests/case_orb_dispatch.py` only gain lines. The only deletions are the refreshed rows in `evidence/check-proof.md`.\n\n**Diff review**\n- `orb_dispatch.py:76-85`: the new launch refusal type applies only to `--executor` launches that exit with a code above 0, print no thread URL and are not iOS `runner:` launches. Since `LaunchRefused` subclasses `OrbError`, callers that catch `OrbError` still catch it. The thread URL guard prevents a retry after a thread was already created, so a duplicate launch is unlikely.\n- `claims.py:207-227`: `renew` keeps the old handover row shape for a live claim. It re-acquires only when the claim\'s most recent row is its own `lease_expired` release and no other ticket in the same repo holds an overlapping file. Otherwise it raises `NoLiveClaim`.\n- `coordq:321-330`: a live re-acquired claim gets its new id. `NoLiveClaim` clears the claim and logs one warning. Any other `Refused` error keeps the record as it was.\n- `coordq:369`: `NoLiveClaim` replaces the old error-message string match, with the same behavior.\n\n**Left for later (minor)**\n- m1 `coordinator/bin/orb_dispatch.py:78`: a rate-limit exit now needs a return code above 0. Before, a launch killed by a signal with rate-limit stderr was `RateLimited`; now it is plain `OrbError`. This is a rare path.\n- m2 `coordinator/bin/claims.py:224`: re-acquiring writes a fresh `acquire` row with only a file-overlap check, so it skips the budget and cost checks that `claim()` applies. The claim was held a moment earlier, so the risk is low.\n- m3 `coordinator/bin/orb_dispatch.py:28-35`: `\\bunauthorized\\b` and `credit balance` are broad patterns. The no-thread-URL guard limits the harm to a retry that would not have helped anyway.\n- m4 `coordinator/bin/coordq:321`: if the active-thread snapshot briefly misses a thread whose item is no longer waiting, the expired claim is cleared instead of re-acquired. Before this PR the claim was already gone and the loop logged errors, so this is no worse.\n- m5 (proof): the run against real `amp` stderr is described in prose only, and there is no run showing the bug on origin/main. The ticket has no Empirical proof section, so this does not block.\n\nFailure paths checked: definite refusal with no thread URL, refusal after a thread URL printed, negative exit code, iOS `runner:m1` launch, unknown stderr, expired claim still live with no conflict, expired claim taken by another ticket, explicitly released claim, transient claims store refusal, terminal release when no live claim exists, and the receipt ancestor and scope check.\n\nCHECK RECORD: c5f756bb7842d0a13c6ad77f7a7a30966c001530 test isolation: unittest + overnight selftest, no live gh call or log row | passed\n\n```json\n{"verdict": "PASS", "findings": [{"id": "m1", "severity": "minor", "bar_clause": "Left for later: needs an unlikely sequence of events", "path": "coordinator/bin/orb_dispatch.py", "line": 78, "text": "RateLimited now needs a return code above 0, so a signal-killed launch with rate-limit stderr becomes plain OrbError.", "fixed_when": "A launch with a negative return code and rate-limit stderr is classified as intended, decided explicitly."}, {"id": "m2", "severity": "minor", "bar_clause": "Left for later: needs an unlikely sequence of events", "path": "coordinator/bin/claims.py", "line": 224, "text": "renew(reacquire=True) writes a fresh acquire row with only a file-overlap check and skips claim() budget and cost checks.", "fixed_when": "Reacquire runs through the same checks as claim(), or the skip is documented."}, {"id": "m3", "severity": "minor", "bar_clause": "Left for later: input our tools rarely produce", "path": "coordinator/bin/orb_dispatch.py", "line": 28, "text": "The DEFINITE_LAUNCH_REFUSAL patterns \'unauthorized\' and \'credit balance\' are broad; the thread-URL guard limits the effect.", "fixed_when": "The patterns are narrowed to live amp stderr samples."}, {"id": "m4", "severity": "minor", "bar_clause": "Left for later: needs an unlikely sequence of events", "path": "coordinator/bin/coordq", "line": 321, "text": "If the active-thread snapshot briefly misses a live thread, the expired claim is cleared instead of re-acquired.", "fixed_when": "is_live also counts non-terminal status, or the transient miss is shown to be harmless."}, {"id": "m5", "severity": "minor", "bar_clause": "For a ticket without an Empirical proof section, list the gaps as minor under Left for later", "path": "n/a", "line": null, "text": "No committed run against real amp refusal stderr and no run showing the bug on origin/main.", "fixed_when": "An evidence file shows the wedged \'starting\' state on origin/main and \'retryable\' on this head."}]}\n```\n\nThe PR passes: the head and receipt match, every receipt row passed, the diff is scoped and correct, and all five findings are minor.\n\nPROVIDES: PASS c5f756bb7842d0a13c6ad77f7a7a30966c001530\nCHECK: PASS c5f756bb7842d0a13c6ad77f7a7a30966c001530\nVERDICT: PASS'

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
_INDEP_ZW_RE = re.compile(r"zero[- ](?:\w+\s+)?witness|0\s+matched|0\s+replayed|0\s+tests|empty\s+sample", re.I)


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


def resolve_statev2_path() -> Path | None:
    override = os.environ.get("V2_LAND_STATEV2")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / STATEV2_REL
        if candidate.is_file():
            return candidate
    return None


def resolve_orb_path() -> Path | None:
    override = os.environ.get("V2_LAND_ORB")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / ORB_REL
        if candidate.is_file():
            return candidate
    return None


def resolve_orb_cache_path() -> Path | None:
    override = os.environ.get("V2_LAND_ORB_CACHE")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / ORB_CACHE_REL
        if candidate.is_file():
            return candidate
    return None


def _parse_iso_ts(val: object) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, str) and val:
        try:
            return datetime.datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _load_recorded_transcripts(
    thread_ids: set[str],
    db_path: Path | None,
    orb_path: Path | None,
    *,
    orb_cache_path: Path | None = None,
    ended_ts: dict[str, float] | None = None,
) -> dict[str, tuple[float | None, str]]:
    out: dict[str, tuple[float | None, str]] = {}
    mcp_ids = sorted(t for t in thread_ids if t.startswith("mcp:"))
    if db_path is not None and db_path.is_file() and mcp_ids:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            for i in range(0, len(mcp_ids), 200):
                batch = mcp_ids[i:i + 200]
                placeholders = ",".join("?" * len(batch))
                q = (
                    "SELECT thread_id, updated_at, payload_json "
                    "FROM orchestration_v2_projection_turn_items "
                    f"WHERE thread_id IN ({placeholders}) "
                    "AND type='assistant_message' ORDER BY ordinal ASC"
                )
                for tid, upd, pj in con.execute(q, batch):
                    try:
                        txt = json.loads(pj).get("text") or ""
                    except ValueError:
                        continue
                    if "VERDICT:" in txt:
                        out[tid] = (_parse_iso_ts(upd), txt)
        finally:
            con.close()
    orb_cache: dict = {}
    if orb_cache_path is not None and orb_cache_path.is_file():
        orb_cache = json.loads(orb_cache_path.read_text(encoding="utf-8"))
    if orb_path is not None and orb_path.is_file():
        orb = json.loads(orb_path.read_text(encoding="utf-8"))
        for tid in thread_ids:
            rec = orb.get(tid)
            if isinstance(rec, dict) and isinstance(rec.get("gateReport"), str) and "VERDICT:" in rec["gateReport"]:
                ts = _parse_iso_ts(rec.get("updatedAt") or rec.get("finishedAt") or rec.get("completedAt"))
                if ts is None:
                    cached = orb_cache.get(tid)
                    if isinstance(cached, dict) and cached.get("status") == "completed" and "VERDICT:" in (cached.get("text") or ""):
                        ts = _parse_iso_ts(cached.get("at"))
                if ts is None and ended_ts and tid in ended_ts:
                    ts = ended_ts[tid]
                out[tid] = (ts, rec["gateReport"])
    return out


def replay_day_with_transcripts(
    journal_path: Path,
    day: str = "2026-12-05",
    *,
    db_path: Path | None = None,
    orb_path: Path | None = None,
    orb_cache_path: Path | None = None,
) -> dict:
    """Full non-circular v2 replay: strips old gate_verdict rows and injects recorded gate transcripts."""
    all_rows = _load_rows(journal_path)
    day_start_ts = datetime.datetime.fromisoformat(f"{day}T00:00:00+00:00").timestamp()
    day_end_ts = datetime.datetime.fromisoformat(f"{day}T23:59:59.999999+00:00").timestamp()
    gate_launches: dict[str, dict] = {}
    ambiguous_launches: list[str] = []
    ended_ts: dict[str, float] = {}
    for r in all_rows:
        ts = r.get("ts")
        if not isinstance(ts, (int, float)) or ts > day_end_ts:
            continue
        thr = r.get("thread")
        if r.get("event") == "launched" and r.get("kind") == "gate" and isinstance(thr, str) and thr:
            prev = gate_launches.get(thr)
            if prev is None:
                gate_launches[thr] = r
            elif (prev.get("repo"), prev.get("pr"), prev.get("head")) != (r.get("repo"), r.get("pr"), r.get("head")):
                ambiguous_launches.append(thr)
        elif r.get("event") == "attempt_ended" and isinstance(thr, str) and thr and (r.get("data") or {}).get("outcome") == "completed":
            ended_ts.setdefault(thr, float(ts))

    day_rows = [
        r for r in all_rows
        if isinstance(r.get("ts"), (int, float))
        and datetime.datetime.fromtimestamp(r["ts"], datetime.timezone.utc).strftime("%Y-%m-%d") == day
    ]
    day_prs = {(r["repo"], r["pr"]) for r in day_rows if r.get("repo") and r.get("pr")}
    # Discover gate threads strictly from launches for PRs active on day (never consulting gate_verdict)
    day_threads = {
        thr for thr, launch in gate_launches.items()
        if (launch.get("repo"), launch.get("pr")) in day_prs
    }
    transcripts = _load_recorded_transcripts(
        day_threads, db_path, orb_path, orb_cache_path=orb_cache_path, ended_ts=ended_ts,
    )
    gate_events: list[dict] = []
    unresolved_transcripts: list[str] = []
    for tid, (ts, txt) in sorted(transcripts.items()):
        launch = gate_launches.get(tid)
        if not launch:
            continue
        launched_on_day = day_start_ts <= float(launch.get("ts") or 0.0) <= day_end_ts
        if ts is None:
            if launched_on_day:
                unresolved_transcripts.append(tid)
            continue
        if not launched_on_day and not (day_start_ts <= ts <= day_end_ts):
            continue
        gate_events.append({
            "ts": ts,
            "event": "gate",
            "repo": launch["repo"],
            "pr": launch["pr"],
            "head": launch["head"],
            "thread": tid,
            "model": launch.get("model"),
            "data": {"reply": txt},
        })
    base_rows = [r for r in day_rows if r.get("event") != "gate_verdict"]
    rows = sorted(base_rows + gate_events, key=lambda r: float(r.get("ts") or 0.0))

    by_pr: dict[tuple[str, int], list[tuple[int, dict]]] = collections.defaultdict(list)
    for idx, r in enumerate(rows):
        if r.get("repo") and r.get("pr"):
            by_pr[(r["repo"], r["pr"])].append((idx, r))

    all_agree = all_total = close_agree = close_total = hold_agree = hold_total = mid_wait_ok = mid_wait_total = max_unknown = 0
    mismatches: list[dict] = []
    close_mismatches: list[dict] = []
    for (repo, pr), evs in sorted(by_pr.items()):
        ev_set = {e["event"] for _, e in evs}
        heads = [e["head"] for _, e in evs if isinstance(e.get("head"), str)]
        if heads and all(len(set(h)) == 1 for h in heads):
            continue
        if ev_set == {"canary_verdict"}:
            continue
        merged = [(i, e) for i, e in evs if e["event"] == "merged"]
        if merged and all((e.get("data") or {}).get("path") == "human" for _, e in merged) and not (ev_set & {"gate_queued", "gate", "launched", "merge_intent", "merge_held", "round_cap"}):
            continue
        hold_evs = [(i, e) for i, e in evs if e["event"] in ("merge_held", "merge_hold", "round_cap")]
        if merged:
            old_action = "merge"
            cut_idx = next(i for i, e in evs if e["event"] in ("merge_intent", "merged"))
            cut_candidates = [float(rows[cut_idx].get("ts") or 0.0)]
            for _, me in merged:
                if isinstance(me.get("ts"), (int, float)):
                    cut_candidates.append(float(me["ts"]))
                mat = _parse_iso_ts((me.get("data") or {}).get("merged_at"))
                if mat is not None:
                    cut_candidates.append(mat)
            cut_ts = min(cut_candidates)
            prefix = [r for i, r in enumerate(rows[:cut_idx]) if float(r.get("ts") or 0.0) < cut_ts]
        elif hold_evs:
            old_action = "hold"
            prefix = rows[:hold_evs[0][0]]
            hold_total += 1
        else:
            old_action = "wait"
            prefix = rows

        dec = land.decide(prefix, repo, pr)
        max_unknown = max(max_unknown, len(dec.unknown))
        all_total += 1
        if dec.action == old_action:
            all_agree += 1
            if old_action == "hold":
                hold_agree += 1
        else:
            if old_action == "merge" and dec.action == "hold" and dec.reason == "zero_witness_proof":
                cls = "old_bug_vacuous_loose_merge"
            elif old_action == "wait" and dec.action == "hold" and dec.reason == "round_cap":
                cls = "old_bug_missed_intermediate_fail_round"
            else:
                cls = "new_bug"
            mismatches.append({
                "repo": repo, "pr": pr, "head": dec.head, "old": old_action,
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

        launch_idx = next((i for i, e in evs if e["event"] == "launched" and e.get("kind") == "gate"), None)
        if launch_idx is not None:
            mid_wait_total += 1
            if land.decide(rows[:launch_idx + 1], repo, pr).action == "wait":
                mid_wait_ok += 1

    return {
        "day": day, "transcripts_loaded": len(gate_events), "unknown_shapes": max_unknown,
        "unresolved_transcripts": unresolved_transcripts, "ambiguous_launches": ambiguous_launches,
        "all_total": all_total, "all_agree": all_agree, "mismatches": mismatches,
        "hold_total": hold_total, "hold_agree": hold_agree,
        "close_total": close_total, "close_agree": close_agree, "close_mismatches": close_mismatches,
        "mid_wait_ok": mid_wait_ok, "mid_wait_total": mid_wait_total,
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
        # Verbatim recorded gate reply from MO-1911 review #1919 (mcp:launch:fb5b51d70...):
        # paired with its recorded launched event (ticket #1911), mac-ops FAIL would otherwise loose-merge,
        # but the zero-witness finding MUST hold.
        launch_1919 = {"event": "launched", "repo": MAC_OPS, "pr": 1919, "head": RECORDED_MO1919_HEAD,
                       "kind": "gate", "thread": RECORDED_MO1919_THREAD,
                       "data": {"title": "MO-1911 review #1919 e4ea3fcf"}}
        ev_rec = {"event": "gate", "repo": MAC_OPS, "pr": 1919, "head": RECORDED_MO1919_HEAD,
                  "thread": RECORDED_MO1919_THREAD, "data": {"reply": RECORDED_ZW_FINDING_REPLY, "base": "main"}}
        self.assertEqual(land.decide([launch_1919, ev_rec], MAC_OPS, 1919)[:4], ("hold", "zero_witness_proof", RECORDED_MO1919_HEAD, 1911))

        # Even without its JSON block (prose-only "**F1 · Major — The replay has zero ticket witnesses.**")
        # and even if the terminal verdict lines were PASS, the recorded finding MUST still hold (not loose-merge).
        prose_only = land._JSON_BLOCK.sub("", RECORDED_ZW_FINDING_REPLY)
        ev_prose = {"event": "gate", "repo": MAC_OPS, "pr": 1919, "head": RECORDED_MO1919_HEAD,
                    "thread": RECORDED_MO1919_THREAD, "data": {"reply": prose_only, "base": "main"}}
        self.assertEqual(land.decide([launch_1919, ev_prose], MAC_OPS, 1919)[:4], ("hold", "zero_witness_proof", RECORDED_MO1919_HEAD, 1911))

        forced_pass = prose_only.replace(f"PROVIDES: FAIL {RECORDED_MO1919_HEAD}", f"PROVIDES: PASS {RECORDED_MO1919_HEAD}").replace("VERDICT: FAIL", "VERDICT: PASS")
        ev_pass = {"event": "gate", "repo": MAC_OPS, "pr": 1919, "head": RECORDED_MO1919_HEAD,
                   "thread": RECORDED_MO1919_THREAD, "data": {"reply": forced_pass, "base": "main"}}
        self.assertEqual(land.decide([launch_1919, ev_pass], MAC_OPS, 1919)[:4], ("hold", "zero_witness_proof", RECORDED_MO1919_HEAD, 1911))

        # Verify byte-for-byte provenance against local statev2.sqlite when present
        db_path = resolve_statev2_path()
        if db_path is not None:
            tr = _load_recorded_transcripts({RECORDED_MO1919_THREAD, RECORDED_AT731_THREAD, RECORDED_MO1907_THREAD}, db_path, None)
            self.assertIn(RECORDED_MO1919_THREAD, tr)
            self.assertEqual(tr[RECORDED_MO1919_THREAD][1], RECORDED_ZW_FINDING_REPLY)
            self.assertIn(RECORDED_AT731_THREAD, tr)
            self.assertEqual(tr[RECORDED_AT731_THREAD][1], RECORDED_AT731_MENTION_REPLY)
            self.assertIn(RECORDED_MO1907_THREAD, tr)
            self.assertEqual(tr[RECORDED_MO1907_THREAD][1], RECORDED_MO1907_PASS_MENTION_REPLY)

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

        # Two-word positive qualifier ("zero real ticket witnesses") MUST hold, while negated qualifier
        # ("zero missing witnesses; all seven are present") MUST NOT false-positive on a valid PASS.
        two_word_reply = _pass_reply(HEAD_A, prefix="**F1 · Major** — replay has zero real ticket witnesses.\n\n")
        ev_2w = {"event": "gate", "repo": ALPHA, "pr": 14, "head": HEAD_A, "thread": "T-r", "data": {"reply": two_word_reply}}
        self.assertEqual(land.decide([ev_2w], ALPHA, 14)[:2], ("hold", "zero_witness_proof"))

        negated_reply = _pass_reply(HEAD_A, prefix="**F1 · Major** — zero missing witnesses; all seven are present.\n\n")
        ev_neg = {"event": "gate", "repo": ALPHA, "pr": 16, "head": HEAD_A, "thread": "T-r", "data": {"reply": negated_reply}}
        self.assertEqual(land.decide([ev_neg], ALPHA, 16)[:2], ("merge", "gate_pass"))

        # ACCEPTANCE unmet with zero witnesses holds even on PASS
        unmet_reply = _pass_reply(HEAD_A, prefix="ACCEPTANCE 1: unmet | proof ran 0 replayed records\n")
        ev_unmet = {"event": "gate", "repo": ALPHA, "pr": 12, "head": HEAD_A, "thread": "T-r", "data": {"reply": unmet_reply}}
        self.assertEqual(land.decide([ev_unmet], ALPHA, 12)[:2], ("hold", "zero_witness_proof"))

        # Loose-merge FAIL on mac-ops MUST ALSO hold (never merge) when gate_finding flags zero witnesses
        loose_zw = [
            {"event": "gate_finding", "repo": MAC_OPS, "pr": 13, "head": HEAD_A, "ticket": 99,
             "data": {"severity": "major", "text": "tests/t.py:10: proof had zero witnesses (0 tests executed)."}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 13, "head": HEAD_A, "thread": "T-r",
             "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(loose_zw, MAC_OPS, 13)[:2], ("hold", "zero_witness_proof"))

    def test_recorded_failure_paths_checked_mention_is_not_a_finding(self) -> None:
        # Verbatim recorded AT-726 #731 reply mentioning "zero witnesses" only under Failure paths checked / ACCEPTANCE met
        self.assertFalse(land._has_zero_witness(RECORDED_AT731_MENTION_REPLY))
        ev_731 = {"event": "gate", "repo": ALPHA, "pr": 731, "head": RECORDED_AT731_HEAD,
                  "thread": RECORDED_AT731_THREAD, "data": {"reply": RECORDED_AT731_MENTION_REPLY, "base": "main"}}
        self.assertEqual(land.decide([ev_731], ALPHA, 731)[:2], ("wait", "gate_fail"))

        # Verbatim recorded MO-PR #1907 PASS reply mentioning "not a zero-witness proof"
        ev_1907 = {"event": "gate", "repo": MAC_OPS, "pr": 1907, "head": RECORDED_MO1907_HEAD,
                   "thread": RECORDED_MO1907_THREAD, "data": {"reply": RECORDED_MO1907_PASS_MENTION_REPLY, "base": "main"}}
        self.assertEqual(land.decide([ev_1907], MAC_OPS, 1907)[:2], ("merge", "gate_pass"))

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
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 30, "head": HEAD_A, "thread": "T-g1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(fail_evs, MAC_OPS, 30)[:4], ("merge", "loose_merge_fail", HEAD_A, 700))
        after_merge = fail_evs + [{"event": "merged", "repo": MAC_OPS, "pr": 30, "head": HEAD_A, "ticket": 700, "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}}]
        self.assertEqual(land.decide(after_merge, MAC_OPS, 30)[:2], ("wait", "loose_merge_requeue"))

        refused = after_merge + [{"event": "start_refused", "repo": MAC_OPS, "ticket": 700, "data": {"reason": "template sections missing"}}]
        self.assertEqual(land.decide(refused, MAC_OPS, 30)[:2], ("close", "loose_merge_cannot_start_redo"))
        restarted = refused + [{"event": "ticket_started", "repo": MAC_OPS, "ticket": 700, "data": {}}]
        self.assertEqual(land.decide(restarted, MAC_OPS, 30)[:2], ("wait", "loose_merge_requeue"))

        untemplated = [
            {"event": "ticket_opened", "repo": MAC_OPS, "ticket": 701, "data": {"labels": ["stage:todo"]}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 31, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 31, "head": HEAD_A, "ticket": 701, "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(untemplated, MAC_OPS, 31)[:2], ("close", "loose_merge_cannot_start_redo"))

        # FAIL followed by corrected PASS on same head + explicit merged PASS does NOT count toward loose cap
        corrected_pass_plus_2_fails = [
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 39, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "gate", "repo": MAC_OPS, "pr": 39, "head": HEAD_A, "thread": "T-2", "data": {"reply": _pass_reply(HEAD_A)}},
            {"event": "merged", "repo": MAC_OPS, "pr": 39, "head": HEAD_A, "ticket": 702, "data": {"verdict": "PASS"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 40, "head": HEAD_B, "ticket": 702, "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 41, "head": HEAD_C, "ticket": 702, "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 42, "head": HEAD_D, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 42, "head": HEAD_D, "ticket": 702, "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        # Only 3 FAIL merges (PR 40, 41, 42), NOT 4 -> still re-queues
        self.assertEqual(land.decide(corrected_pass_plus_2_fails, MAC_OPS, 42)[:2], ("wait", "loose_merge_requeue"))
        # Adding a 4th actual FAIL merge triggers cap redo
        fourth = corrected_pass_plus_2_fails + [
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 43, "head": "5" * 40, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "merged", "repo": MAC_OPS, "pr": 43, "head": "5" * 40, "ticket": 702, "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(fourth, MAC_OPS, 43)[:2], ("close", "loose_merge_cap_redo"))

        # Unticketed mac-ops FAIL and non-loose repo FAIL do NOT loose-merge
        unticketed = [{"event": "gate_verdict", "repo": MAC_OPS, "pr": 45, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}}]
        self.assertEqual(land.decide(unticketed, MAC_OPS, 45)[:2], ("wait", "gate_fail"))
        non_loose = [
            {"event": "gate_finding", "repo": ALPHA, "pr": 46, "head": HEAD_A, "ticket": 800, "data": {"severity": "major", "text": "bug"}},
            {"event": "gate_verdict", "repo": ALPHA, "pr": 46, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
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
            {"event": "gate_verdict", "repo": ALPHA, "pr": 52, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "round_cap", "repo": ALPHA, "pr": 52, "head": HEAD_A, "data": {"reviews": 3}},
            {"event": "gate_cap_waived", "repo": ALPHA, "pr": 52, "head": HEAD_A, "data": {}},
        ]
        self.assertEqual(land.decide(rc[:2], ALPHA, 52)[:2], ("hold", "round_cap"))
        self.assertEqual(land.decide(rc, ALPHA, 52)[:2], ("wait", "gate_fail"))
        # Duplicate delivery of the exact same FAIL (head, thread) 3 times MUST NOT trigger round_cap
        dup_fail = [
            {"event": "gate_verdict", "repo": ALPHA, "pr": 54, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "gate_verdict", "repo": ALPHA, "pr": 54, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "gate_verdict", "repo": ALPHA, "pr": 54, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(dup_fail, ALPHA, 54)[:2], ("wait", "gate_fail"))
        distinct_fails = [
            {"event": "gate_verdict", "repo": ALPHA, "pr": 55, "head": HEAD_A, "thread": "T-1", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "gate_verdict", "repo": ALPHA, "pr": 55, "head": HEAD_B, "thread": "T-2", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
            {"event": "gate_verdict", "repo": ALPHA, "pr": 55, "head": HEAD_C, "thread": "T-3", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
        ]
        self.assertEqual(land.decide(distinct_fails, ALPHA, 55)[:2], ("hold", "round_cap"))

        split = [{"event": "gate_verdict", "repo": ALPHA, "pr": 53, "head": HEAD_A, "thread": "T-1", "data": {"reply": "```json\n{\"verdict\":\"PASS\",\"findings\":[]}\n```\nVERDICT: FAIL"}}]
        self.assertEqual(land.decide(split, ALPHA, 53)[:2], ("hold", "gate_split"))

    def test_unplaceable_events_cannot_poison_ticket_and_conflict_holds(self) -> None:
        # Unknown gate_mystery carrying ticket MUST NOT enable loose merge or redirect close
        poison_fail = [
            {"event": "gate_mystery", "repo": MAC_OPS, "pr": 61, "head": HEAD_A, "ticket": 99, "data": {}},
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 61, "head": HEAD_A, "thread": "T-g", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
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
            {"event": "gate_verdict", "repo": MAC_OPS, "pr": 70, "head": HEAD_C, "thread": "T3", "data": {"verdict": "FAIL", "reply": "Major — finding.\nVERDICT: FAIL"}},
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

    def test_full_transcript_replay_2026_12_05_recovers_harness_merges(self) -> None:
        journal_path = resolve_journal_path()
        db_path = resolve_statev2_path()
        orb_path = resolve_orb_path()
        if not journal_path.is_file() or db_path is None:
            self.skipTest("local journal/statev2 unavailable")
        orb_cache_path = resolve_orb_cache_path()
        res = replay_day_with_transcripts(
            journal_path, "2026-12-05", db_path=db_path, orb_path=orb_path, orb_cache_path=orb_cache_path,
        )
        self.assertEqual(res["all_total"], 53)
        self.assertGreater(res["transcripts_loaded"], 80)
        self.assertEqual(res["unresolved_transcripts"], [])
        self.assertEqual(res["ambiguous_launches"], [])
        self.assertEqual(res["unknown_shapes"], 0)
        # Verify #1894 has 3 distinct failing heads with independent completed FAIL transcripts
        tr_1894 = _load_recorded_transcripts({
            "mcp:launch:0ae46e96b01c16f07b05eac48979a6da97641fb960855e9c99acba24f498669f",
            "mcp:launch:a4ab9a65b0cbf8286f9cf982ea695568326dbef11da4fef951edb98859023d39",
            "mcp:launch:33f72299eb686b60238bcf50ea67cd0c77df7fe1ea4d32b8843a9c2978ba5134",
        }, db_path, None)
        self.assertEqual(len(tr_1894), 3)
        self.assertTrue(all("VERDICT: FAIL" in txt for _, txt in tr_1894.values()))
        self.assertEqual(res["hold_agree"], res["hold_total"])
        self.assertEqual(res["close_agree"], res["close_total"], res["close_mismatches"])
        self.assertEqual(res["mid_wait_ok"], res["mid_wait_total"])
        # Zero new_bug mismatches: all 4 drive.py unlogged merges (#1923, #1926, #1931, #1935) now agree!
        self.assertEqual([m for m in res["mismatches"] if m["class"] == "new_bug"], [])
        # Exact 2 old_bug differences across all 53 PRs:
        # 1) mac-ops#1919: real zero-witness loose-merge blocked by Acceptance 1 (zero_witness_proof)
        # 2) mac-ops#1894: 3 completed FAIL reviews (old lane missed polling intermediate head f9260949)
        self.assertEqual(
            {(m["repo"], m["pr"], m["class"]) for m in res["mismatches"]},
            {
                (MAC_OPS, 1919, "old_bug_vacuous_loose_merge"),
                (MAC_OPS, 1894, "old_bug_missed_intermediate_fail_round"),
            },
        )
        self.assertEqual(res["all_agree"], 51)


class V2LandS9AndReplayGateTests(unittest.TestCase):
    def test_main_checked_red_blocks_merge_and_single_lane_guard(self) -> None:
        pass_ev = {
            "event": "gate_verdict", "repo": MAC_OPS, "pr": 2302, "head": HEAD_B, "ticket": 2302,
            "thread": "T-g2302", "model": "gpt-6.2-astra",
            "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_B)},
        }
        red_ev = {
            "event": "main_checked", "repo": MAC_OPS, "pr": 2302, "head": HEAD_B,
            "data": {"base": "main", "state": "red", "ok": False},
        }
        green_ev = {
            "event": "main_checked", "repo": MAC_OPS, "pr": 2302, "head": HEAD_B,
            "data": {"base": "main", "state": "green", "ok": True},
        }
        self.assertEqual(land.decide([pass_ev], MAC_OPS, 2302)[:2], ("merge", "gate_pass"))
        self.assertEqual(land.decide([pass_ev, red_ev], MAC_OPS, 2302)[:2], ("hold", "merge_candidate_red"))
        self.assertEqual(land.decide([pass_ev, red_ev, green_ev], MAC_OPS, 2302)[:2], ("merge", "gate_pass"))

        # Loose-merge FAIL on mac-ops must ALSO be held if main_checked is red
        loose_fail = {
            "event": "gate_verdict", "repo": MAC_OPS, "pr": 2303, "head": HEAD_C, "ticket": 2303,
            "thread": "T-g2303", "data": {"verdict": "FAIL", "reply": "Major — bug.\nVERDICT: FAIL"},
        }
        red_2303 = {"event": "main_checked", "repo": MAC_OPS, "pr": 2303, "head": HEAD_C, "data": {"state": "red"}}
        self.assertEqual(land.decide([loose_fail, red_2303], MAC_OPS, 2303)[:2], ("hold", "merge_candidate_red"))

        # Single-lane guard when merge_candidate=True or main_checked is active and another PR has merge_intent
        other_intent = {"event": "merge_intent", "repo": MAC_OPS, "pr": 2301, "head": HEAD_A, "data": {"base": "main"}}
        other_merged = {"event": "merged", "repo": MAC_OPS, "pr": 2301, "head": HEAD_A, "ticket": 2301, "data": {"base": "main"}}
        self.assertEqual(land.decide([other_intent, pass_ev], MAC_OPS, 2302, merge_candidate=True)[:2], ("wait", "single_lane_in_flight"))
        self.assertEqual(land.decide([other_intent, pass_ev, green_ev], MAC_OPS, 2302)[:2], ("wait", "single_lane_in_flight"))
        self.assertEqual(land.decide([other_intent, other_merged, pass_ev, green_ev], MAC_OPS, 2302)[:2], ("merge", "gate_pass"))

    def test_merge_candidate_cli_and_worktree_cleanup(self) -> None:
        import importlib.machinery
        import importlib.util
        import subprocess
        import sys
        import tempfile

        mc_path = ROOT / "scripts" / "merge_candidate"
        self.assertTrue(os.access(mc_path, os.X_OK), "scripts/merge_candidate must be executable")
        loader = importlib.machinery.SourceFileLoader("merge_candidate_mod", str(mc_path))
        spec = importlib.util.spec_from_loader("merge_candidate_mod", loader)
        assert spec is not None
        mc_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mc_mod)

        # --dry-run JSON output
        dry_proc = subprocess.run(
            [sys.executable, str(mc_path), "--repo", MAC_OPS, "--pr", "10", "--head", HEAD_A, "--dry-run", "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(dry_proc.returncode, 0, dry_proc.stderr)
        dry_obj = json.loads(dry_proc.stdout)
        self.assertEqual((dry_obj["event"], dry_obj["state"], dry_obj["ok"], dry_obj["pr"]), ("main_checked", "green", True, 10))

        # Real temporary git repo: green merge, failing replay_cmd, and git merge conflict + worktree cleanup
        with tempfile.TemporaryDirectory() as td:
            repo_dir = Path(td) / "repo"
            repo_dir.mkdir()
            def git(*args: str) -> str:
                p = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True, check=True)
                return p.stdout.strip()

            git("init", "-b", "main")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@local")
            (repo_dir / "shared.txt").write_text("base\n", encoding="utf-8")
            git("add", "shared.txt")
            git("commit", "-m", "base")
            base_sha = git("rev-parse", "HEAD")

            # Clean branch adding new file
            git("checkout", "-b", "feat-clean", base_sha)
            (repo_dir / "clean.txt").write_text("clean\n", encoding="utf-8")
            git("add", "clean.txt")
            git("commit", "-m", "feat clean")
            clean_sha = git("rev-parse", "HEAD")

            # Conflicting branch modifying shared.txt
            git("checkout", "-b", "feat-conflict", base_sha)
            (repo_dir / "shared.txt").write_text("branch-change\n", encoding="utf-8")
            git("add", "shared.txt")
            git("commit", "-m", "branch conflict")
            conflict_sha = git("rev-parse", "HEAD")

            # Advance main on shared.txt so feat-conflict conflicts on merge
            git("checkout", "main")
            (repo_dir / "shared.txt").write_text("main-change\n", encoding="utf-8")
            git("add", "shared.txt")
            git("commit", "-m", "main advance")

            res_green = mc_mod.check_merge_candidate(
                repo_dir, MAC_OPS, 101, clean_sha, base="main",
                replay_cmd=[sys.executable, "-c", "import pathlib; assert pathlib.Path('clean.txt').is_file()"],
            )
            self.assertEqual((res_green["state"], res_green["ok"]), ("green", True))

            res_red_replay = mc_mod.check_merge_candidate(
                repo_dir, MAC_OPS, 102, clean_sha, base="main",
                replay_cmd=[sys.executable, "-c", "import sys; sys.exit(1)"],
            )
            self.assertEqual((res_red_replay["state"], res_red_replay["ok"]), ("red", False))

            res_conflict = mc_mod.check_merge_candidate(
                repo_dir, MAC_OPS, 103, conflict_sha, base="main",
                replay_cmd=[sys.executable, "-c", "print('should not run')"],
            )
            self.assertEqual((res_conflict["state"], res_conflict["ok"]), ("red", False))
            self.assertIn("merge_conflict", res_conflict["data"]["detail"])

            # Verify no leaked temporary worktrees remain
            wt_list = git("worktree", "list", "--porcelain")
            self.assertEqual([ln for ln in wt_list.splitlines() if ln.startswith("worktree ")], [f"worktree {repo_dir.resolve()}"])

    def test_replay_gate_props_and_decider_ts_comparison(self) -> None:
        import importlib.machinery
        import importlib.util
        import tempfile
        from unittest import mock
        from coordinator.v2 import replay

        rg_path = ROOT / "scripts" / "replay_gate"
        loader = importlib.machinery.SourceFileLoader("replay_gate_mod", str(rg_path))
        spec = importlib.util.spec_from_loader("replay_gate_mod", loader)
        assert spec is not None
        rg_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(rg_mod)

        # check_scenario(..., check_props=True) catches violation when props_ok=True
        with tempfile.TemporaryDirectory() as td:
            sc_dir = Path(td) / "prop-fail"
            sc_dir.mkdir()
            (sc_dir / "journal.jsonl").write_text(
                json.dumps({"v": 1, "ts": 100.0, "event": "ticket_opened", "actor": "start", "repo": ALPHA, "ticket": 1, "data": {"labels": ["stage:todo", "type:standard"]}}) + "\n",
                encoding="utf-8",
            )
            (sc_dir / "expect.json").write_text(json.dumps({"expected_decisions": {}, "must_not": {}, "props_ok": True}), encoding="utf-8")
            chk_fail = replay.check_scenario(sc_dir, check_props=True)
            self.assertFalse(chk_fail["ok"])
            self.assertFalse(chk_fail["props_ok"])

            # Matching expected_violation_counts passes
            (sc_dir / "expect.json").write_text(json.dumps({"expected_decisions": {}, "must_not": {}, "expected_violation_counts": {"L1": 1}}), encoding="utf-8")
            chk_ok = replay.check_scenario(sc_dir, check_props=True)
            self.assertTrue(chk_ok["ok"])
            self.assertTrue(chk_ok["props_ok"])

        # compare_decider_decisions catches unlisted diffs on gate, land, land_reason, fix
        py_decs = {f"{ALPHA}#1@{HEAD_A}": {"gate": "PASS", "fix": "wait", "land": "merge", "land_reason": "gate_pass"}}
        ts_match = {f"{ALPHA}#1@{HEAD_A}": {"gate": "PASS", "fix": "wait", "land": "merge", "land_reason": "gate_pass"}}
        ts_mismatch = {f"{ALPHA}#1@{HEAD_A}": {"gate": "PASS", "fix": "wait", "land": "hold", "land_reason": "wrong"}}
        self.assertEqual(replay.compare_decider_decisions(py_decs, ts_match, ("gate", "land")), [])
        diffs = replay.compare_decider_decisions(py_decs, ts_mismatch, ("gate", "land"))
        self.assertEqual([d["field"] for d in diffs], ["land", "land_reason"])
        self.assertEqual(replay.compare_decider_decisions(py_decs, ts_mismatch, ("gate",)), [])

        # replay_gate --decider ts:gate,land fails on mismatch and passes on match
        sc_gate = ROOT / "coordinator" / "replay" / "scenarios" / "gate-pass-flip"
        key = f"{MAC_OPS}#2196@{HEAD_A}".replace(HEAD_A, "a" * 40)
        with mock.patch.object(rg_mod, "run_ts_replay", return_value={"pr_decisions": {key: {"gate": "PASS", "fix": "wait", "land": "merge", "land_reason": "gate_pass"}}}):
            self.assertEqual(rg_mod.main(["--scenario", str(sc_gate), "--decider", "ts:gate,land"]), 0)
        with mock.patch.object(rg_mod, "run_ts_replay", return_value={"pr_decisions": {key: {"gate": "FAIL", "fix": "wait", "land": "merge", "land_reason": "gate_pass"}}}):
            self.assertEqual(rg_mod.main(["--scenario", str(sc_gate), "--decider", "ts:gate,land"]), 1)


if __name__ == "__main__":
    unittest.main()
