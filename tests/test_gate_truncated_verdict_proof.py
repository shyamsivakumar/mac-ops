import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _part in ("bin", "overnight"):
    _path = str(ROOT / "coordinator" / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import core_policy
import lane_driver as lane
import lane_verdict
from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/mac-ops"
REVIEWER_REPO = "shyamsivakumar/mo2094-fixture"
HEAD_2085 = "0cafb572d37d874d9fc6b9ad394ed6524ee43ee4"
ASTRA_THREAD = "mcp:launch:bb7c0b11189dd51bc89216f7ebe0213842c4ee764ee887feb5bd9d015795872a"
OPUS_THREAD = "mcp:launch:c9d983004634b46aeadc20934f247d7938e026e1f8b1cd10e6849f44cd422210"
ASTRA_ITEM_ID = "turn-item:provider:codex:native-item:msg_0bb14c520d82300a016b152d0926bc87d2b6d7a29ff43bf11d"
OPUS_ITEM_ID = "turn-item:provider:claudeAgent:native-item:msg_011ChkFexCVKEWnWvLJkSm7D%3Atext%3A0"

ASTRA_2085_REPLY = (
    "Applied the standard mac-ops merge bar because this refactor changes coordinator inbox polling. "
    "Its 90 counted runtime lines across two code files are within the strict cap.\n\n"
    "No findings. Confirmed the exact PR-body line `Builder check: PASS "
    f"{HEAD_2085}` and the successful `mac-ops/size` status on that head. "
    "All 11 receipt rows passed on clean ancestor `fda1aa2a64b1ee44d0a10b3363bc44653870d7f4`.\n\n"
    '```json\n{"verdict":"PASS","findings":[]}\n```\n\n'
    "PR #2085 passes the review gate.\n\n"
    f"CHECK RECORD: {HEAD_2085} installed selftest | passed\n"
    f"PROVIDES: PASS {HEAD_2085}\n"
    f"CHECK: PASS {HEAD_2085}\n"
    "VERDICT: PASS"
)

OPUS_2085_REPLY = (
    "Diff review (`coordinator/bin/inbox.py` +116, `coordinator/bin/inbox_poll.py` -126 net).\n"
    "Only minor findings remain.\n\n"
    f"CHECK RECORD: {HEAD_2085} test isolation: unittest + overnight selftest, no live gh call or log row | passed\n\n"
    '```json\n{"verdict": "PASS", "findings": ['
    '{"id": "F1", "severity": "minor", "bar_clause": "receipt commit", '
    '"path": "evidence/MO-2080/check-proof.md", "line": 5, '
    '"text": "Receipt names sibling commit.", "fixed_when": "receipt checks head"}'
    "]}\n```\n\n"
    "PASS: the refactor gives the same behavior as before, stays in scope and under the caps.\n\n"
    f"PROVIDES: PASS {HEAD_2085}\n"
    f"CHECK: PASS {HEAD_2085}\n"
    "VERDICT: PASS"
)


def make_long_reply(tail: str, min_prefix: int = 20500) -> str:
    prefix = ("Review analysis line covering scope, diff, and failure paths.\n" * ((min_prefix // 58) + 2))[:min_prefix]
    return prefix + "\n" + tail


def make_paged_reply(
    thread_id: str,
    run_id: str,
    item_id: str,
    full_text: str,
    chunk_size: int,
    *,
    offset: int = 0,
    position: int = 9,
) -> dict:
    end = offset + chunk_size
    truncated = end < len(full_text)
    return {
        "thread": {
            "threadId": thread_id,
            "status": "completed",
            "latestRunId": run_id,
            "activeRunId": None,
            "pendingRequestCount": 0,
        },
        "items": [
            {
                "type": "assistant_message",
                "itemId": item_id,
                "runId": run_id,
                "position": position,
                "text": full_text[offset:end],
                "textTruncated": truncated,
                "nextTextOffset": end if truncated else None,
            }
        ],
    }


class GateTruncatedVerdictProof(unittest.TestCase):
    def setUp(self):
        self.q = load_coordq()

    def test_single_shared_pager_lives_in_core_policy(self):
        self.assertTrue(hasattr(core_policy, "page_reply_text"))
        self.assertEqual(core_policy.GATE_VERDICT_MAX_PAGES, 12)
        self.assertEqual(core_policy.GATE_VERDICT_PAGING_ENV, "COORD_GATE_VERDICT_PAGING")
        lv_source = (ROOT / "coordinator/overnight/lane_verdict.py").read_text(encoding="utf-8")
        cq_source = (ROOT / "coordinator/bin/coordq").read_text(encoding="utf-8")
        self.assertIn("page_reply_text", lv_source)
        self.assertIn("page_reply_text", cq_source)
        self.assertNotIn("nextTextOffset", lv_source)
        self.assertNotIn('get("nextTextOffset")', cq_source)

    def test_replay_2085_reviewer_replies_truncated_at_500_and_20000_read_as_pass(self):
        scenarios = (
            ("astra-500", ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, ASTRA_2085_REPLY, 500),
            ("opus-500", OPUS_THREAD, "run-opus", OPUS_ITEM_ID, OPUS_2085_REPLY, 500),
            ("astra-20000", ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, make_long_reply(ASTRA_2085_REPLY), 20000),
            ("opus-20000", OPUS_THREAD, "run-opus", OPUS_ITEM_ID, make_long_reply(OPUS_2085_REPLY), 20000),
        )
        key = f"gate:{REPO}#2085:{HEAD_2085}"
        for label, tid, run_id, item_id, full_text, cut in scenarios:
            with self.subTest(label=label):
                offsets = []

                def fake_read(
                    handle=None,
                    _tid=tid,
                    _run_id=run_id,
                    _item_id=item_id,
                    _full_text=full_text,
                    _cut=cut,
                    _offsets=offsets,
                    **opts,
                ):
                    self.assertEqual(handle, _tid)
                    offset = opts.get("textOffset", 0)
                    if offset:
                        self.assertEqual(opts.get("itemId"), _item_id)
                        self.assertEqual(opts.get("limit"), 1)
                    _offsets.append(offset)
                    payload = make_paged_reply(_tid, _run_id, _item_id, _full_text, _cut, offset=offset)
                    return 0, json.dumps(payload)

                runner = type("FakeRunner", (), {"read": staticmethod(fake_read)})()
                check_names = {
                    "installed selftest",
                    "test isolation: unittest + overnight selftest, no live gh call or log row",
                }
                with patch.object(self.q, "LiveRunner", return_value=runner), \
                     patch.object(self.q.orb_bridge, "is_amp_thread", return_value=False), \
                     patch.object(self.q, "retry_receipt_names", return_value=check_names):
                    got = self.q.read_gate_thread(tid, key)
                    self.assertIsNotNone(got)
                    self.assertEqual(got[0], tid)
                    report = self.q.gate_report(got[1])
                    self.assertEqual(report, full_text.rstrip())
                    self.assertEqual(self.q.verdict(report), "PASS")
                    self.assertTrue(self.q.complete_pass(report, HEAD_2085))
                    self.assertGreater(len(offsets), 1)
                    self.assertTrue(self.q.gate_retry_decided(report, REPO, 2085, HEAD_2085, "main", {}, {key: tid}))

    def test_untruncated_reply_is_unchanged_with_zero_extra_reads(self):
        key = f"gate:{REPO}#2085:{HEAD_2085}"
        calls = []

        def fake_read(handle=None, **opts):
            calls.append((handle, opts))
            payload = make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, ASTRA_2085_REPLY, 20000)
            return 0, json.dumps(payload)

        runner = type("FakeRunner", (), {"read": staticmethod(fake_read)})()
        with patch.object(self.q, "LiveRunner", return_value=runner), \
             patch.object(self.q.orb_bridge, "is_amp_thread", return_value=False):
            got = self.q.read_gate_thread(ASTRA_THREAD, key)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.q.gate_report(got[1]), ASTRA_2085_REPLY.rstrip())
        self.assertEqual(self.q.verdict(self.q.gate_report(got[1])), "PASS")

    def test_launcher_merge_pages_truncated_20000_reply_with_positional_t3_call(self):
        long_pass = make_long_reply(ASTRA_2085_REPLY, min_prefix=20500)
        key = f"gate:{REVIEWER_REPO}#7:{HEAD_2085}"
        receipts = {key: ASTRA_THREAD, f"base:{ASTRA_THREAD}": "main", f"brief:{ASTRA_THREAD}": "launcher-merges"}
        pr_summary = {
            "state": "OPEN",
            "isDraft": False,
            "headRefOid": HEAD_2085,
            "baseRefName": "main",
            "author": {"login": "builder"},
            "labels": [],
            "body": "",
            "statusCheckRollup": [{"state": "SUCCESS"}],
        }
        seen_offsets = []

        def positional_t3_call(tool, args):
            self.assertEqual(tool, "t3_thread_read")
            offset = args.get("textOffset", 0)
            seen_offsets.append(offset)
            payload = make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_pass, 20000, offset=offset)
            return 0, json.dumps(payload)

        with patch.multiple(
            self.q,
            load_receipts=lambda: receipts,
            kill_switch_on=lambda: False,
            dispatch_stopped=lambda: False,
            t3_call=positional_t3_call,
        ), patch.object(self.q.gh_gateway, "read_json", return_value=pr_summary), \
           patch.object(
               self.q.gh_gateway,
               "run",
               return_value=subprocess.CompletedProcess([], 0, json.dumps({"merged": True, "sha": "m" * 40}), ""),
           ) as merge_call:
            res = self.q.launcher_merge(REVIEWER_REPO, 7, HEAD_2085)
        self.assertEqual(res, f"merged {'m' * 40}")
        self.assertEqual(seen_offsets, [0, 20000])
        merge_call.assert_called_once()

    def test_read_runner_canary_pages_truncated_20000_reply_and_fails_safe_on_stall(self):
        long_pass = make_long_reply(OPUS_2085_REPLY, min_prefix=20500)
        canary_key = f"canary:2026-12-06:PASS:{'b' * 64}"
        offsets = []

        def fake_read(handle=None, **opts):
            offset = opts.get("textOffset", 0)
            offsets.append(offset)
            payload = make_paged_reply(OPUS_THREAD, "run-opus", OPUS_ITEM_ID, long_pass, 20000, offset=offset)
            return 0, json.dumps(payload)

        runner = type("FakeRunner", (), {"read": staticmethod(fake_read)})()
        with patch.object(self.q, "LiveRunner", return_value=runner), \
             patch.object(self.q, "record_runner_completion", return_value=True) as recorded:
            result = self.q.read_runner_canary(
                {"job_id": canary_key, "head": HEAD_2085, "handle": OPUS_THREAD, "run": "run-opus"}
            )
        self.assertEqual((result["state"], result["final"]), ("ended", "PASS"))
        self.assertEqual(offsets, [0, 20000])
        self.assertEqual(recorded.call_args.kwargs["final"], "PASS")

        # Stalled offset with fake PASS in slice 1 must return final=None, never PASS.
        def stalled_read(handle=None, **opts):
            offset = opts.get("textOffset", 0)
            payload = {
                "thread": {
                    "threadId": OPUS_THREAD,
                    "status": "completed",
                    "latestRunId": "run-opus",
                    "activeRunId": None,
                    "pendingRequestCount": 0,
                },
                "items": [
                    {
                        "type": "assistant_message",
                        "itemId": OPUS_ITEM_ID,
                        "runId": "run-opus",
                        "position": 9,
                        "text": "VERDICT: PASS" if offset == 0 else "more",
                        "textTruncated": True,
                        "nextTextOffset": 20000,
                    }
                ],
            }
            return 0, json.dumps(payload)

        stalled_runner = type("FakeRunner", (), {"read": staticmethod(stalled_read)})()
        with patch.object(self.q, "LiveRunner", return_value=stalled_runner), \
             patch.object(self.q, "record_runner_completion", return_value=True) as recorded:
            res_stalled = self.q.read_runner_canary(
                {"job_id": canary_key, "head": HEAD_2085, "handle": OPUS_THREAD, "run": "run-opus"}
            )
        self.assertEqual((res_stalled["state"], res_stalled["final"]), ("ended", None))
        self.assertIsNone(recorded.call_args.kwargs["final"])

    def test_lane_verdict_pages_even_when_gate_writes_tests_is_off(self):
        long_pass = make_long_reply(ASTRA_2085_REPLY, min_prefix=20500)
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(
                json.dumps({f"gate:{REPO}#2085:{HEAD_2085}": ASTRA_THREAD, f"base:{ASTRA_THREAD}": "main"})
            )
            offsets = []

            def fake_read_thread(params, fallback):
                if params.get("view") != "messages":
                    return {"thread": {"status": "completed"}}
                offset = params.get("textOffset", 0)
                offsets.append(offset)
                return make_paged_reply(
                    ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_pass, params["maxCharsPerItem"], offset=offset
                )

            with patch.object(lane, "RECEIPTS", str(receipts)), \
                 patch.object(lane, "CFG", {REPO: {"gateWritesTests": "off"}}), \
                 patch.object(lane, "read_thread", side_effect=fake_read_thread), \
                 patch.object(lane, "gate_receipt_names", return_value={"installed selftest"}), \
                 patch.object(lane, "gate_score_on", return_value=False):
                outcome, gate, reply = lane.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
        self.assertEqual(outcome, "PASS")
        self.assertEqual(gate, {"threadId": ASTRA_THREAD})
        self.assertEqual(reply, long_pass.rstrip())
        self.assertEqual(offsets, [0, 12000])

    def test_off_switch_disables_paging_without_returning_partial_verdict(self):
        long_pass = make_long_reply(ASTRA_2085_REPLY, min_prefix=20500)
        partial_with_verdict = f"CHECK: PASS {HEAD_2085}\nPROVIDES: PASS {HEAD_2085}\nVERDICT: PASS"
        for off_value in ("0", "false", "off", "no"):
            with self.subTest(off_value=off_value), patch.dict(os.environ, {"COORD_GATE_VERDICT_PAGING": off_value}):
                self.assertFalse(core_policy.gate_verdict_paging_enabled(os.environ))
                fetches = []
                item = {
                    "type": "assistant_message",
                    "itemId": ASTRA_ITEM_ID,
                    "text": partial_with_verdict,
                    "textTruncated": True,
                    "nextTextOffset": len(partial_with_verdict),
                }
                self.assertIsNone(
                    core_policy.page_reply_text(item, lambda i, o, _f=fetches: _f.append((i, o)), env=os.environ)
                )
                self.assertEqual(fetches, [])
                # Untruncated reply still succeeds when off switch is set.
                untruncated = {**item, "textTruncated": False, "nextTextOffset": None}
                self.assertEqual(
                    core_policy.page_reply_text(untruncated, lambda i, o, _f=fetches: _f.append((i, o)), env=os.environ),
                    partial_with_verdict,
                )
                self.assertEqual(fetches, [])

        # In coordq.read_gate_thread + gate_report + gate_retry_decided, flag off yields no verdict -> retry runs.
        calls = []

        def fake_read(handle=None, **opts):
            calls.append(opts)
            payload = make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_pass, 20000)
            return 0, json.dumps(payload)

        runner = type("FakeRunner", (), {"read": staticmethod(fake_read)})()
        key = f"gate:{REPO}#2085:{HEAD_2085}"
        with patch.dict(os.environ, {"COORD_GATE_VERDICT_PAGING": "0"}), \
             patch.object(self.q, "LiveRunner", return_value=runner), \
             patch.object(self.q.orb_bridge, "is_amp_thread", return_value=False):
            got = self.q.read_gate_thread(ASTRA_THREAD, key)
            report = self.q.gate_report(got[1])
            decided = self.q.gate_retry_decided(report, REPO, 2085, HEAD_2085, "main", {}, {key: ASTRA_THREAD})
        self.assertEqual(len(calls), 1)
        self.assertEqual(report, "")
        self.assertFalse(decided)

        # In lane_verdict, flag off disables paging and returns "none" (no partial PASS).
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(
                json.dumps({f"gate:{REPO}#2085:{HEAD_2085}": ASTRA_THREAD, f"base:{ASTRA_THREAD}": "main"})
            )
            lane_offsets = []

            def fake_lane_read(params, fallback):
                if params.get("view") != "messages":
                    return {"thread": {"status": "completed"}}
                lane_offsets.append(params.get("textOffset", 0))
                return make_paged_reply(
                    ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_pass, params["maxCharsPerItem"], offset=0
                )

            with patch.dict(os.environ, {"COORD_GATE_VERDICT_PAGING": "0"}), \
                 patch.object(lane, "RECEIPTS", str(receipts)), \
                 patch.object(lane, "CFG", {REPO: {"gateWritesTests": "off"}}), \
                 patch.object(lane, "read_thread", side_effect=fake_lane_read), \
                 patch.object(lane, "gate_receipt_names", return_value={"installed selftest"}), \
                 patch.object(lane, "gate_score_on", return_value=False):
                outcome, _, reply = lane.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
        self.assertEqual(lane_offsets, [0])
        self.assertEqual((outcome, reply), ("none", ""))

    def test_page_limit_allows_12_slices_and_stops_at_12_when_still_truncated(self):
        # Exactly 12 pages (initial + 11 follow-ups) succeeds.
        chunks = [f"chunk-{i}\n" for i in range(11)] + ["VERDICT: PASS"]
        full = "".join(chunks)
        offsets_ok = []

        def read_12(item_id, offset):
            offsets_ok.append(offset)
            idx = len(offsets_ok)
            return [
                {
                    "itemId": item_id,
                    "text": chunks[idx],
                    "textTruncated": idx < 11,
                    "nextTextOffset": offset + len(chunks[idx]) if idx < 11 else None,
                }
            ]

        first = {"itemId": "id-12", "text": chunks[0], "textTruncated": True, "nextTextOffset": len(chunks[0])}
        result_ok = core_policy.page_reply_text(first, read_12)
        self.assertEqual(result_ok, full)
        self.assertEqual(len(offsets_ok), 11)

        # Still truncated on page 12 stops immediately (no 13th slice) and returns None.
        offsets_over = []

        def read_infinite(item_id, offset):
            offsets_over.append(offset)
            return [{"itemId": item_id, "text": "x", "textTruncated": True, "nextTextOffset": offset + 1}]

        first_over = {"itemId": "id-inf", "text": "VERDICT: PASS\n", "textTruncated": True, "nextTextOffset": 14}
        self.assertIsNone(core_policy.page_reply_text(first_over, read_infinite))
        self.assertEqual(len(offsets_over), 11)

    def test_failure_paths_stalled_bad_input_partial_failure_and_mid_paging_state_change(self):
        # 1. Stalled / regressing / non-int offsets return None, never partial verdict.
        for bad_next in (None, 0, -5, True, "20000"):
            with self.subTest(bad_next=bad_next):
                item = {"itemId": "i1", "text": "VERDICT: PASS", "textTruncated": True, "nextTextOffset": bad_next}
                self.assertIsNone(core_policy.page_reply_text(item, lambda *_: self.fail("must not fetch")))

        # Page 2 stalls at same offset -> returns None.
        item = {"itemId": "i1", "text": "VERDICT: PASS", "textTruncated": True, "nextTextOffset": 100}
        self.assertIsNone(
            core_policy.page_reply_text(
                item, lambda i, o: [{"itemId": i, "text": "more", "textTruncated": True, "nextTextOffset": o}]
            )
        )

        # 2. Bad inputs: non-mapping item, non-string text, missing itemId, invalid max_pages.
        for bad_item in (None, 42, "VERDICT: PASS", {}, {"text": 42}, {"itemId": "", "text": "a", "textTruncated": True, "nextTextOffset": 1}):
            with self.subTest(bad_item=bad_item):
                self.assertIsNone(core_policy.page_reply_text(bad_item, lambda *_: []))
        for bad_max in (0, -1, True):
            with self.subTest(bad_max=bad_max):
                self.assertIsNone(core_policy.page_reply_text({"text": "VERDICT: PASS"}, lambda *_: [], max_pages=bad_max))

        # 3. Mid-paging state change: empty items (deleted thread), changed itemId, changed runId.
        base = {"itemId": "i1", "runId": "r1", "text": "head", "textTruncated": True, "nextTextOffset": 4}
        for page_reply in (
            None,
            [],
            "not-a-list",
            [None],
            [{"itemId": "i2", "runId": "r1", "text": "VERDICT: PASS", "textTruncated": False}],
            [{"itemId": "i1", "runId": "r2", "text": "VERDICT: PASS", "textTruncated": False}],
            [{"itemId": "i1", "runId": "r1", "text": None, "textTruncated": False}],
        ):
            with self.subTest(page_reply=page_reply):
                self.assertIsNone(core_policy.page_reply_text(base, lambda _i, _o, r=page_reply: r))

        # 4. Partial failure on page 2 (transport error / timeout / bad JSON) returns no verdict so retry runs.
        for page2 in (
            (1, "t3 call timed out"),
            (0, "{bad json"),
            OSError("connection reset"),
            subprocess.TimeoutExpired(["t3mcp"], 10),
        ):
            with self.subTest(page2=page2):
                calls = [0]

                def flaky_read(handle=None, _calls=calls, _page2=page2, **opts):
                    _calls[0] += 1
                    if _calls[0] == 1:
                        return 0, json.dumps(
                            {
                                "thread": {"status": "completed"},
                                "items": [
                                    {
                                        "type": "assistant_message",
                                        "itemId": ASTRA_ITEM_ID,
                                        "text": "VERDICT: PASS",
                                        "textTruncated": True,
                                        "nextTextOffset": 13,
                                    }
                                ],
                            }
                        )
                    if isinstance(_page2, BaseException):
                        raise _page2
                    return _page2

                runner = type("FakeRunner", (), {"read": staticmethod(flaky_read)})()
                key = f"gate:{REPO}#2085:{HEAD_2085}"
                with patch.object(self.q, "LiveRunner", return_value=runner), \
                     patch.object(self.q.orb_bridge, "is_amp_thread", return_value=False):
                    got = self.q.read_gate_thread(ASTRA_THREAD, key)
                    report = self.q.gate_report(got[1])
                    decided = self.q.gate_retry_decided(report, REPO, 2085, HEAD_2085, "main", {}, {key: ASTRA_THREAD})
                self.assertEqual(report, "")
                self.assertFalse(decided)

        # 5. gate_report called directly on a truncated payload never parses a partial verdict.
        raw_truncated = {"items": [{"type": "assistant_message", "text": "VERDICT: PASS", "textTruncated": True}]}
        self.assertEqual(self.q.gate_report(raw_truncated), "")

    def test_multiple_inputs_alternate_and_voted_truncated_replies_in_gate_retry_decided(self):
        long_pass = make_long_reply(ASTRA_2085_REPLY, min_prefix=20500)
        key = f"gate:{REPO}#2085:{HEAD_2085}"
        receipts = {
            key: ASTRA_THREAD,
            f"{key}:alt": OPUS_THREAD,
            f"base:{ASTRA_THREAD}": "main",
            f"base:{OPUS_THREAD}": "main",
        }
        seen = []

        def fake_read(handle=None, **opts):
            offset = opts.get("textOffset", 0)
            seen.append((handle, offset))
            payload = make_paged_reply(handle, "run-opus", OPUS_ITEM_ID, long_pass, 20000, offset=offset)
            return 0, json.dumps(payload)

        runner = type("FakeRunner", (), {"read": staticmethod(fake_read)})()
        with patch.object(self.q, "LiveRunner", return_value=runner), \
             patch.object(self.q.orb_bridge, "is_amp_thread", return_value=False), \
             patch.object(self.q, "retry_receipt_names", return_value={"installed selftest"}):
            # Primary reply was empty, alternate truncated reply pages to complete PASS with check record -> decided=True.
            decided = self.q.gate_retry_decided("", REPO, 2085, HEAD_2085, "main", {}, receipts)
        self.assertTrue(decided)
        self.assertEqual(seen, [(OPUS_THREAD, 0), (OPUS_THREAD, 20000)])


    def test_lane_verdict_injected_real_last_reply_pages_20000_char_pass_and_blocks_partial(self):
        long_pass = make_long_reply(ASTRA_2085_REPLY, min_prefix=20500)

        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(
                json.dumps({f"gate:{REPO}#2085:{HEAD_2085}": ASTRA_THREAD, f"base:{ASTRA_THREAD}": "main"})
            )
            for label, cut in (("12000-slice", 12000), ("20000-slice", 20000)):
                with self.subTest(label=label):
                    offsets = []

                    def fake_read_thread(params, fallback, _cut=cut, _offsets=offsets):
                        if params.get("view") != "messages":
                            return {"thread": {"status": "completed"}}
                        offset = params.get("textOffset", 0)
                        _offsets.append(offset)
                        return make_paged_reply(
                            ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_pass, _cut, offset=offset
                        )

                    injected = {
                        name: getattr(lane, name)
                        for name in (
                            "CFG", "COORDQ", "DRY", "_PASS_CFG", "RECEIPTS", "complete_pass",
                            "gate_in_flight", "gate_policy", "gate_receipt_names", "gate_score",
                            "gate_score_on", "gate_vote", "json", "last_reply", "os", "read_verdict",
                            "reply_updated_at", "run", "subprocess", "thread_gone", "thread_missing",
                            "time",
                        )
                    }
                    injected.update({
                        "RECEIPTS": str(receipts),
                        "CFG": {REPO: {"gateWritesTests": "off"}},
                        "read_thread": fake_read_thread,
                        "gate_receipt_names": lambda *a, **kw: {"installed selftest"},
                        "gate_score_on": lambda *a, **kw: False,
                    })
                    with patch.dict(lane_verdict.__dict__, injected),                          patch.object(lane, "read_thread", side_effect=fake_read_thread),                          patch.object(core_policy, "page_reply_text", wraps=core_policy.page_reply_text) as pager_spy:
                        outcome, gate, reply = lane_verdict.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
                    self.assertEqual(outcome, "PASS")
                    self.assertEqual(gate, {"threadId": ASTRA_THREAD})
                    self.assertEqual(reply, long_pass.rstrip())
                    self.assertEqual(offsets, [0, cut])
                    self.assertGreaterEqual(pager_spy.call_count, 1)

            # Truncated slice 1 with fake PASS and stalled page 2 must return "none", never PASS.
            def stalled_read_thread(params, fallback):
                if params.get("view") != "messages":
                    return {"thread": {"status": "completed"}}
                return {
                    "thread": {"threadId": ASTRA_THREAD, "status": "completed"},
                    "items": [{
                        "type": "assistant_message",
                        "itemId": ASTRA_ITEM_ID,
                        "runId": "run-astra",
                        "text": ASTRA_2085_REPLY,
                        "textTruncated": True,
                        "nextTextOffset": 12000,
                    }],
                }

            stalled_injected = {
                name: getattr(lane, name)
                for name in (
                    "CFG", "COORDQ", "DRY", "_PASS_CFG", "RECEIPTS", "complete_pass",
                    "gate_in_flight", "gate_policy", "gate_receipt_names", "gate_score",
                    "gate_score_on", "gate_vote", "json", "last_reply", "os", "read_verdict",
                    "reply_updated_at", "run", "subprocess", "thread_gone", "thread_missing",
                    "time",
                )
            }
            stalled_injected.update({
                "RECEIPTS": str(receipts),
                "CFG": {REPO: {"gateWritesTests": "off"}},
                "read_thread": stalled_read_thread,
                "gate_receipt_names": lambda *a, **kw: {"installed selftest"},
                "gate_score_on": lambda *a, **kw: False,
            })
            with patch.dict(lane_verdict.__dict__, stalled_injected),                  patch.object(lane, "read_thread", side_effect=stalled_read_thread):
                outcome_stalled, _, reply_stalled = lane_verdict.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
            self.assertEqual((outcome_stalled, reply_stalled), ("none", ""))

            # Bound lane.gate_verdict with real last_reply (spied via wraps) never calls last_reply.
            for switch in ("off", "on"):
                with self.subTest(gateWritesTests=switch):
                    bound_offsets = []

                    def fake_bound_read(params, fallback, _offsets=bound_offsets):
                        if params.get("view") != "messages":
                            return {"thread": {"status": "completed"}}
                        offset = params.get("textOffset", 0)
                        _offsets.append(offset)
                        return make_paged_reply(
                            ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_pass, params["maxCharsPerItem"], offset=offset
                        )

                    with patch.object(lane, "RECEIPTS", str(receipts)),                          patch.object(lane, "CFG", {REPO: {"gateWritesTests": switch}}),                          patch.object(lane, "read_thread", side_effect=fake_bound_read),                          patch.object(lane, "last_reply", wraps=lane.last_reply) as last_reply_spy,                          patch.object(lane, "gate_receipt_names", return_value={"installed selftest"}),                          patch.object(lane, "gate_score_on", return_value=False):
                        outcome, _, reply = lane.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
                    self.assertEqual(outcome, "PASS")
                    self.assertEqual(reply, long_pass.rstrip())
                    self.assertEqual(bound_offsets, [0, 12000])
                    last_reply_spy.assert_not_called()

        lv_source = (ROOT / "coordinator/overnight/lane_verdict.py").read_text(encoding="utf-8")
        self.assertNotIn("__module__", lv_source, "lane_verdict.py must not use __module__ heuristic")

    def test_lane_verdict_failure_paths_and_voted_truncated_ballots(self):
        long_astra = make_long_reply(ASTRA_2085_REPLY, min_prefix=20500)
        long_opus = make_long_reply(OPUS_2085_REPLY, min_prefix=20500)
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(
                json.dumps({f"gate:{REPO}#2085:{HEAD_2085}": ASTRA_THREAD, f"base:{ASTRA_THREAD}": "main"})
            )

            # Malformed read_thread payloads and page-2 transport/state-change failures return "none".
            for label, page_fn in (
                ("none-payload", lambda _p, _f: None),
                ("bad-items", lambda _p, _f: {"items": "not-a-list"}),
                ("page2-oserror", lambda p, _f: (_ for _ in ()).throw(OSError("reset")) if p.get("textOffset") else
                 make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_astra, 12000, offset=0)),
                ("page2-timeout", lambda p, _f: (_ for _ in ()).throw(subprocess.TimeoutExpired(["t3mcp"], 10))
                 if p.get("textOffset") else
                 make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_astra, 12000, offset=0)),
                ("page2-item-changed", lambda p, _f: {"items": [{"itemId": "other-item", "runId": "run-astra", "text": ASTRA_2085_REPLY, "textTruncated": False}]}
                 if p.get("textOffset") else
                 make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_astra, 12000, offset=0)),
                ("page2-run-changed", lambda p, _f: {"items": [{"itemId": ASTRA_ITEM_ID, "runId": "run-other", "text": ASTRA_2085_REPLY, "textTruncated": False}]}
                 if p.get("textOffset") else
                 make_paged_reply(ASTRA_THREAD, "run-astra", ASTRA_ITEM_ID, long_astra, 12000, offset=0)),
            ):
                with self.subTest(label=label):
                    def fake_read(params, fallback, _fn=page_fn):
                        if params.get("view") != "messages":
                            return {"thread": {"status": "completed"}}
                        return _fn(params, fallback)

                    with patch.object(lane, "RECEIPTS", str(receipts)),                          patch.object(lane, "CFG", {REPO: {"gateWritesTests": "off"}}),                          patch.object(lane, "read_thread", side_effect=fake_read),                          patch.object(lane, "gate_receipt_names", return_value={"installed selftest"}),                          patch.object(lane, "gate_score_on", return_value=False):
                        outcome, _, reply = lane.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
                    self.assertEqual((outcome, reply), ("none", ""))

            # Multiple inputs: 2 voted ballots both truncated >20000 chars page and merge to PASS.
            receipts.write_text(json.dumps({
                f"gate:{REPO}#2085:{HEAD_2085}": ASTRA_THREAD,
                f"vote:{REPO}#2085:{HEAD_2085}:2": OPUS_THREAD,
                f"voters:{ASTRA_THREAD}": 2,
                f"base:{ASTRA_THREAD}": "main",
                f"base:{OPUS_THREAD}": "main",
            }))
            seen = []

            def multi_read(params, fallback):
                if params.get("view") != "messages":
                    return {"thread": {"status": "completed"}}
                tid = params["threadId"]
                offset = params.get("textOffset", 0)
                seen.append((tid, offset))
                if tid == ASTRA_THREAD:
                    return make_paged_reply(tid, "run-astra", ASTRA_ITEM_ID, long_astra, 12000, offset=offset)
                return make_paged_reply(tid, "run-opus", OPUS_ITEM_ID, long_opus, 12000, offset=offset)

            with patch.object(lane, "RECEIPTS", str(receipts)),                  patch.object(lane, "CFG", {REPO: {"gateWritesTests": "off"}}),                  patch.object(lane, "read_thread", side_effect=multi_read),                  patch.object(lane, "gate_receipt_names", return_value={
                     "installed selftest",
                     "test isolation: unittest + overnight selftest, no live gh call or log row",
                 }),                  patch.object(lane, "gate_score_on", return_value=False):
                outcome, _, reply = lane.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
            self.assertEqual(outcome, "PASS")
            self.assertIn((ASTRA_THREAD, 12000), seen)
            self.assertIn((OPUS_THREAD, 12000), seen)

    def test_lane_verdict_mock_last_reply_compat_routes_through_core_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(
                json.dumps({f"gate:{REPO}#2085:{HEAD_2085}": ASTRA_THREAD, f"base:{ASTRA_THREAD}": "main"})
            )
            with patch.object(lane, "RECEIPTS", str(receipts)),                  patch.object(lane, "gate_in_flight", return_value=False),                  patch.object(lane, "last_reply", return_value=ASTRA_2085_REPLY),                  patch.object(lane, "gate_receipt_names", return_value={"installed selftest"}),                  patch.object(lane, "gate_score_on", return_value=False),                  patch.object(core_policy, "page_reply_text", wraps=core_policy.page_reply_text) as pager_spy:
                outcome, _, reply = lane.gate_verdict(REPO, 2085, HEAD_2085, "main", {})
        self.assertEqual(outcome, "PASS")
        self.assertEqual(reply, ASTRA_2085_REPLY.rstrip())
        pager_spy.assert_called_once()

if __name__ == "__main__":
    unittest.main()
