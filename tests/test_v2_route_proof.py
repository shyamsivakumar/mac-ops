"""Proof tests and real journal replay for coordinator/v2/route.py (Refs #2116)."""
from __future__ import annotations

import ast
import collections
import datetime
import json
import math
import os
from pathlib import Path
import pwd
import unittest

from coordinator.v2 import route

ROOT = Path(__file__).resolve().parents[1]
ROUTE_PATH = ROOT / "coordinator" / "v2" / "route.py"
MODELS_PATH = ROOT / "coordinator" / "models.json"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_ROUTE_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _load_journal(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    return rows


def _utc_day(row: dict) -> str:
    ts = row.get("ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")
    return ""


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    models_json = json.loads(MODELS_PATH.read_text(encoding="utf-8"))
    catalog_ids = {
        ln: {route.identity(e["selection"]) for e in models_json[ln]}
        for ln in route.LISTS
    }
    rows = _load_journal(path)
    pre = [r for r in rows if (d := _utc_day(r)) and d < day]
    target = [r for r in rows if _utc_day(r) == day]

    state = route.fold(pre, models=models_json)
    full_end = route.fold(pre + target, models=models_json)

    pr_builders: dict[tuple[str, int], set[str]] = collections.defaultdict(set)
    for r in pre:
        if r.get("event") in ("launched", "attempt_started") and r.get("kind") in ("build", "fix", "continue"):
            if r.get("repo") and r.get("pr") and r.get("model"):
                pr_builders[(r["repo"], r["pr"])].add(r["model"])

    routed = 0
    in_catalog = 0
    routed_to_refusing = 0
    fallbacks = 0
    exact_identity_agree = 0
    vendor_agree = 0
    refusing_seen: set[str] = set()
    refusing_hits: list[dict] = []

    for r in target:
        ts = r.get("ts")
        ev = r.get("event")
        d = r.get("data") or {}
        if ev == "attempt_started" and r.get("model"):
            kind = r.get("kind") or "build"
            task_type = d.get("taskType") or kind
            old_prov = d.get("provider")
            old_mod = r.get("model")
            old_ident = f"{old_prov}:{old_mod.rsplit('/', 1)[-1]}" if old_prov else old_mod
            active_refusing = {k for k, lim in state.limits.items() if lim.until > ts}
            refusing_seen.update(active_refusing)
            task: dict = {"kind": kind, "task_type": task_type, "now": ts}
            if task_type == "review" and r.get("repo") and r.get("pr"):
                bms = pr_builders.get((r["repo"], r["pr"]))
                if bms:
                    task["builder_models"] = sorted(bms)
            dec = route.pick(state, task)
            routed += 1
            if dec.identity in catalog_ids[dec.list_name]:
                in_catalog += 1
            if dec.fallback:
                fallbacks += 1
            if dec.identity in active_refusing or dec.selection["instanceId"] in active_refusing:
                routed_to_refusing += 1
                refusing_hits.append({"ts": ts, "picked": dec.identity, "refusing": sorted(active_refusing)})
            if dec.identity == old_ident:
                exact_identity_agree += 1
            if dec.vendor == route.vendor_of(old_mod, models_json):
                vendor_agree += 1
        if ev in ("launched", "attempt_started") and r.get("kind") in ("build", "fix", "continue"):
            if r.get("repo") and r.get("pr") and r.get("model"):
                pr_builders[(r["repo"], r["pr"])].add(r["model"])
        state = route.fold([r], base=state)

    homomorphic = (
        state.limits == full_end.limits
        and state.capacity == full_end.capacity
        and state.active_counts == full_end.active_counts
        and state.unknown == full_end.unknown
    )
    return {
        "day": day,
        "pre_rows": len(pre),
        "day_rows": len(target),
        "routed": routed,
        "in_catalog": in_catalog,
        "routed_to_refusing": routed_to_refusing,
        "refusing_hits": refusing_hits,
        "refusing_seen": sorted(refusing_seen),
        "fallbacks": fallbacks,
        "exact_identity_agree": exact_identity_agree,
        "vendor_agree": vendor_agree,
        "unknown_shapes": len(state.unknown),
        "capacity": dict(state.capacity),
        "homomorphic": homomorphic,
    }


class V2RouteConstraintsTests(unittest.TestCase):
    def test_pure_stdlib_no_io_and_size(self) -> None:
        source = ROUTE_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 450, f"route.py has {len(lines)} lines")
        tree = ast.parse(source)
        allowed = {
            "__future__", "calendar", "collections", "collections.abc",
            "datetime", "email.utils", "json", "math", "re", "types", "typing",
        }
        imported: set[str] = set()
        forbidden_calls = {"open", "print", "eval", "exec", "__import__"}
        bad_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
                bad_calls.append(node.func.id)
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")
        self.assertEqual(bad_calls, [], f"disallowed I/O calls: {bad_calls}")

    def test_default_models_match_models_json(self) -> None:
        disk = json.loads(MODELS_PATH.read_text(encoding="utf-8"))
        for ln in route.LISTS:
            self.assertEqual([dict(e) for e in route.DEFAULT_MODELS[ln]], disk[ln], f"list {ln} drifted from models.json")


class V2RoutePolicyTests(unittest.TestCase):
    def test_task_types_leads_only_and_preferred(self) -> None:
        empty = route.fold([])
        self.assertEqual(route.pick(empty, "standard").entry_id, "neon")
        self.assertEqual(route.pick(empty, "rca").entry_id, "neon")
        self.assertEqual(route.pick(empty, "fix").entry_id, "neon")
        self.assertEqual(route.pick(empty, "review").entry_id, "astra-api")
        self.assertEqual(route.pick(empty, "panel").entry_id, "fable")

        # Hard task skips light-only models (terra/sonnet/carbon) when neon is blocked
        st_no_neon = route.fold([{"ts": 100, "event": "provider_blocked", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 3600}}])
        dec_hard = route.pick(st_no_neon, {"task_type": "rca", "now": 110})
        self.assertEqual(dec_hard.entry_id, "sol")
        self.assertEqual(dec_hard.reason, "rerouted_past_limit")
        self.assertFalse(dec_hard.fallback)

        # Standard task skips hard-only models (sol/opus); preferred tries that entry first if unblocked
        self.assertEqual(route.pick(empty, {"task_type": "standard", "preferred": "sonnet"}).entry_id, "sonnet")
        self.assertEqual(route.pick(st_no_neon, {"task_type": "standard", "preferred": "neon", "now": 110}).entry_id, "cursor")

    def test_reviewer_vendor_independence_and_no_openai_api_builders(self) -> None:
        # Reviewer skips builder's vendor and blocked API providers
        evs = [
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "openai-api:gpt-6.2-astra", "error": "run failed"}},
            {"ts": 101, "event": "provider_probe_failed", "data": {"provider": "anthropic-api:claude-opus-5-5", "error": "run failed"}},
        ]
        st = route.fold(evs)
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_model": "gemini-4-neon", "now": 200}).entry_id, "astra-sub")
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_model": "gpt-6.2-sol", "now": 200}).entry_id, "opus-sub")
        # Multi-vendor builders exclude both openai and anthropic -> picks google neon
        dec_multi = route.pick(st, {"task_type": "review", "builder_models": ["gpt-6.2-sol", "claude-sonnet-5-5"], "now": 200})
        self.assertEqual(dec_multi.entry_id, "neon")
        # exclude_vendors respected when possible, relaxed if it would exclude everything
        dec_ex = route.pick(st, {"task_type": "review", "builder_vendor": "google", "exclude_vendors": ["openai"], "now": 200})
        self.assertEqual(dec_ex.entry_id, "opus-sub")
        dec_ex_fb = route.pick(st, {"task_type": "review", "builder_vendor": "google", "exclude_vendors": ["openai", "anthropic"], "now": 200})
        self.assertEqual(dec_ex_fb.entry_id, "astra-sub")

        # Never OpenAI API as builder, never retired Morph
        custom = {
            "build": [
                {"id": "bad-api", "selection": {"instanceId": "openai-api", "model": "openai/gpt-6.2-sol"}, "vendor": "openai"},
                {"id": "bad-morph", "selection": {"instanceId": "pi", "model": "morph/morph-dsv41flash"}, "vendor": "morph"},
                {"id": "good-sub", "selection": {"instanceId": "codex", "model": "gpt-6.2-sol"}, "vendor": "openai"},
            ],
        }
        self.assertEqual(route.pick({"events": [], "models": custom}, "standard").entry_id, "good-sub")

    def test_learned_capacity_pressure_no_hard_caps_and_never_drops(self) -> None:
        # route_observed learns capacity=2 for antigravity (demand 2 ok, demand 3 fail -> cap=2)
        evs = [
            route.observe_event({"instanceId": "antigravity", "model": "gemini-4-neon"}, demand=2, success=True, ts=100),
            route.observe_event({"instanceId": "antigravity", "model": "gemini-4-neon"}, demand=3, success=False, ts=101),
            route.observe_event({"instanceId": "cursor", "model": "default"}, demand=2, success=True, ts=102),
        ]
        st = route.fold(evs)
        self.assertEqual(st.capacity["antigravity"], 2.0)
        # Under capacity (load=1 < cap=2): keeps neon
        self.assertEqual(route.pick(st, {"task_type": "standard", "active_counts": {"antigravity:gemini-4-neon": 1}}).entry_id, "neon")
        # At learned capacity (load=2 >= cap=2): routes past saturated antigravity to cursor
        self.assertEqual(route.pick(st, {"task_type": "standard", "active_counts": {"antigravity:gemini-4-neon": 2}}).entry_id, "cursor")
        # Even when EVERY provider is above learned capacity (no hard caps!): picks lowest pressure, never drops
        sat_counts = {
            "antigravity:gemini-4-neon": 6, "cursor:default": 4,
            "codex:gpt-6.1-terra": 5, "claudeAgent:claude-sonnet-5-5": 5,
        }
        st_caps = route.fold([
            route.observe_event({"instanceId": "antigravity", "model": "gemini-4-neon"}, demand=2, success=True, ts=100),
            route.observe_event({"instanceId": "cursor", "model": "default"}, demand=2, success=True, ts=101),
            route.observe_event({"instanceId": "codex", "model": "gpt-6.1-terra"}, demand=4, success=True, ts=102),
            route.observe_event({"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"}, demand=5, success=True, ts=103),
        ])
        dec_sat = route.pick(st_caps, {"task_type": "standard", "active_counts": sat_counts})
        self.assertEqual(dec_sat.entry_id, "sonnet")  # pressure 5/5=1.0 < 5/4=1.25 < 4/2=2.0 < 6/2=3.0
        self.assertFalse(dec_sat.fallback)

        # When ALL eligible models are blocked: never drops — picks earliest-expiring limit with fallback=True
        all_blocked = [
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "antigravity:gemini-4-neon", "error": "down"}},
            {"ts": 100, "event": "provider_blocked", "data": {"provider": "cursor:default", "seconds": 3600}},
            {"ts": 100, "event": "provider_rate_limited", "data": {"provider": "codex:gpt-6.1-terra", "seconds": 180}},
            {"ts": 100, "event": "provider_exhausted", "data": {"provider": "claudeAgent:claude-sonnet-5-5", "reset_at": 1000}},
            {"ts": 100, "event": "provider_blocked", "data": {"provider": "antigravity:gemini-4-carbon", "seconds": 1800}},
        ]
        dec_fb = route.pick(all_blocked, {"task_type": "standard", "now": 150})
        self.assertTrue(dec_fb.fallback)
        self.assertEqual(dec_fb.entry_id, "terra")  # expires at 280, earliest of all
        self.assertEqual(dec_fb.reason, "all_blocked_earliest_expiry")

    def test_learn_refusal_parses_headers_resets_quota_and_roundtrips(self) -> None:
        sel = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        # HTTP 429 with Retry-After seconds
        ev_429 = route.learn_refusal(sel, json.dumps({"status": 429, "headers": {"Retry-After": "600"}}), now=1000.0)
        assert ev_429 is not None
        self.assertEqual(ev_429["event"], "limit_learned")
        self.assertEqual(ev_429["data"]["kind"], "exhausted")
        self.assertEqual(ev_429["data"]["reset_at"], 1600.0)
        # HTTP 429 with HTTP-date Retry-After
        ev_date = route.learn_refusal(sel, {"status": 429, "headers": {"Retry-After": "Sun, 06 Dec 2026 15:00:00 GMT"}}, now=1796565600.0)
        assert ev_date is not None
        self.assertEqual(ev_date["data"]["kind"], "exhausted")
        # Reported daily retry delay & resets at UTC
        ev_delay = route.learn_refusal(sel, "Server requested 63718s retry delay", now=1000.0)
        assert ev_delay is not None and ev_delay["data"]["reset_at"] == 64718.0
        ev_utc = route.learn_refusal(sel, "Daily limit reached. It resets at 00:00 UTC.", now=1796428800.0 + 3600.0)
        assert ev_utc is not None and ev_utc["data"]["reset_at"] == 1796428800.0 + 86400.0
        # Quota refusal
        ev_q = route.learn_refusal(sel, "Your credit balance is too low", now=1000.0)
        assert ev_q is not None and ev_q["data"]["kind"] == "blocked"
        # Rate-limit text escalates backoff
        ev_r = route.learn_refusal(sel, "service_overloaded", now=1000.0, prev_strikes=2)
        assert ev_r is not None and ev_r["data"]["seconds"] == 720.0
        # HTTP 400 / 422 / non-failed T3 thread / retired Morph return None
        self.assertIsNone(route.learn_refusal(sel, {"status": 400, "error": "rate limit"}, now=1000.0))
        self.assertIsNone(route.learn_refusal(sel, {"thread": {"latestRunId": "r1"}, "recentRuns": [{"runId": "r1", "status": "completed"}]}, now=1000.0))
        self.assertIsNone(route.learn_refusal({"instanceId": "pi", "model": "morph/morph-dsv41flash"}, "credit balance", now=1000.0))
        # Round-trip: feeding learned refusal event into fold re-routes review past codex:gpt-6.2-astra
        st = route.fold([
            {"ts": 900, "event": "provider_probe_failed", "data": {"provider": "openai-api:gpt-6.2-astra", "error": "fail"}},
            {"ts": 900, "event": "provider_probe_failed", "data": {"provider": "anthropic-api:claude-opus-5-5", "error": "fail"}},
            ev_429,
        ])
        self.assertEqual(route.pick(st, {"task_type": "review", "now": 1100.0}).entry_id, "opus-sub")


class V2RouteFailurePathsTests(unittest.TestCase):
    def test_mid_wait_state_changes_expiry_unblock_and_no_early_weaken(self) -> None:
        # 1. Rate-limit arrives mid-wait, expires, then recovers
        ev1 = {"ts": 1000.0, "event": "provider_rate_limited", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 180}}
        st1 = route.fold([ev1])
        self.assertEqual(route.pick(st1, {"task_type": "standard", "now": 1050.0}).entry_id, "cursor")
        self.assertEqual(route.pick(st1, {"task_type": "standard", "now": 1181.0}).entry_id, "neon")

        # 2. Persistent probe failure never expires by time alone, clears on provider_unblocked
        ev2 = {"ts": 1000.0, "event": "provider_probe_failed", "data": {"provider": "antigravity:gemini-4-neon", "error": "run failed"}}
        st2 = route.fold([ev2])
        self.assertEqual(route.pick(st2, {"task_type": "standard", "now": 1000.0 + 86400 * 30}).entry_id, "cursor")
        st2_unb = route.fold([{"ts": 2000.0, "event": "provider_unblocked", "data": {"provider": "antigravity:gemini-4-neon"}}], base=st2)
        self.assertEqual(route.pick(st2_unb, {"task_type": "standard", "now": 2001.0}).entry_id, "neon")

        # 3. Longer block is never weakened by a shorter late refusal
        st3 = route.fold([
            {"ts": 1000.0, "event": "provider_exhausted", "data": {"provider": "antigravity:gemini-4-neon", "reset_at": 5000.0}},
            {"ts": 1100.0, "event": "provider_rate_limited", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 180}},
        ])
        self.assertEqual(st3.limits["antigravity:gemini-4-neon"].until, 5000.0)
        self.assertEqual(route.pick(st3, {"task_type": "standard", "now": 2000.0}).entry_id, "cursor")

        # 4. Active run counts update cleanly through attempt_started -> launched -> attempt_ended
        s_run = route.fold([
            route.observe_event({"instanceId": "antigravity", "model": "gemini-4-neon"}, demand=1, success=True, ts=100),
            {"ts": 101, "event": "attempt_started", "attempt": "a1", "item": 10, "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"ts": 102, "event": "launched", "item": 10, "thread": "T1"},
        ])
        self.assertEqual(route.pick(s_run, "standard").entry_id, "cursor")  # load=1 >= cap=1
        s_done = route.fold([{"ts": 150, "event": "attempt_ended", "thread": "T1"}], base=s_run)
        self.assertEqual(route.pick(s_done, "standard").entry_id, "neon")

    def test_bad_input_unknown_shapes_and_malformed_caller_args(self) -> None:
        bad_stream = [
            "not-a-dict",
            None,
            {"event": "route_observed", "ts": True, "data": {"provider": "codex", "success": True}},
            {"event": "route_observed", "ts": float("nan"), "data": {"provider": "codex", "success": True}},
            {"event": 123},
            {"event": "route_observed", "data": "not-a-mapping"},
            {"event": "provider_mystery_future_event", "data": {"provider": "codex"}},
            {"event": "provider_blocked", "data": {}},
            {"event": "provider_rate_limited", "data": {"provider": "codex", "seconds": -5}},
            {"event": "route_observed", "data": {"provider": "codex", "success": "yes"}},
            {"event": "route_observed", "data": {"provider": "codex", "success": True, "demand": 0}},
            {"event": "limit_learned", "data": {"provider": "codex", "capacity": float("inf")}},
            {"event": "route_result", "data": {"verified": "nope"}},
            {"event": "job_ended", "data": {"outcome": "refused", "kind": "rate_limit", "provider": "codex", "reset": True}},
        ]
        st = route.fold(iter(bad_stream))
        self.assertEqual(len(st.unknown), 14)
        self.assertEqual(
            [u["reason"] for u in st.unknown],
            [
                "not_a_mapping", "not_a_mapping", "bad_ts", "bad_ts", "missing_event",
                "bad_data", "unknown_route_event", "bad_provider_event", "bad_limit_value",
                "bad_route_observed", "bad_route_observed", "bad_limit_learned",
                "bad_route_result", "bad_limit_value",
            ],
        )
        # Malformed state & malformed task fail safe, report unknown, and never crash or drop
        dec_bad_state = route.pick(12345, None)
        self.assertEqual(dec_bad_state.entry_id, "neon")
        self.assertEqual([u["reason"] for u in dec_bad_state.unknown], ["bad_state"])
        dec_bad_ev = route.pick({"events": "not-a-list"}, "")
        self.assertEqual(dec_bad_ev.entry_id, "neon")
        self.assertEqual([u["reason"] for u in dec_bad_ev.unknown], ["bad_events"])

    def test_partial_failure_and_multi_value_inputs(self) -> None:
        # Partial failure: mix of malformed rows, retired Morph failures, job_ended refusal, and valid blocks
        mixed = [
            "corrupt-line",
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "pi:morph-dsv41flash", "error": "retired"}},
            {"ts": 101, "event": "job_ended", "data": {"outcome": "refused", "kind": "quota_or_billing", "provider": "antigravity:gemini-4-neon"}},
            {"ts": 102, "event": "provider_mystery_shape", "data": {}},
            {"kind": "reset", "provider": "cursor", "at": 500.0},
        ]
        st = route.fold(mixed, blocked={"blocked": {"codex:gpt-6.1-terra": {"expires_at": 600.0, "blocked_at": 100.0}}})
        self.assertEqual(len(st.unknown), 2)
        self.assertNotIn("pi:morph-dsv41flash", st.limits)
        # Multi-value: neon (job_ended), cursor (quota reset), terra (seed blocked), sonnet (per-task refused) -> picks carbon!
        dec = route.pick(st, {"task_type": "standard", "refused": ["claudeAgent:claude-sonnet-5-5"], "now": 200.0})
        self.assertEqual(dec.entry_id, "carbon")
        self.assertFalse(dec.fallback)
        self.assertEqual(dec.why["blocked_skipped"], 4)
        # Interleaved multi-list routing on the same folded state
        self.assertEqual(route.pick(st, {"task_type": "fix", "now": 200.0}).entry_id, "sol-max")
        self.assertEqual(route.pick(st, {"task_type": "review", "now": 200.0}).entry_id, "astra-api")
        self.assertEqual(route.pick(st, {"task_type": "panel", "now": 200.0}).entry_id, "fable")


class V2RouteReplayTests(unittest.TestCase):
    def test_replay_2026_12_05_routes_every_task_and_skips_refusing_providers(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        summary = replay_day(journal_path, "2026-12-05")
        self.assertGreater(summary["routed"], 0, "zero-witness replay is invalid")
        self.assertEqual(summary["in_catalog"], summary["routed"])
        self.assertEqual(summary["routed_to_refusing"], 0, f"routed to refusing providers: {summary['refusing_hits']}")
        self.assertEqual(summary["fallbacks"], 0)
        self.assertEqual(summary["unknown_shapes"], 0)
        self.assertTrue(summary["homomorphic"], "incremental fold diverged from full fold")
        self.assertIn("openai-api:gpt-6.2-astra", summary["refusing_seen"])
        self.assertIn("anthropic-api:claude-opus-5-5", summary["refusing_seen"])

    def test_replay_2026_12_01_rate_limit_windows_reroute_and_recover(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        rows = [r for r in _load_journal(journal_path) if _utc_day(r) == "2026-12-01"]
        rl_indices = [i for i, r in enumerate(rows) if r.get("event") == "provider_rate_limited"]
        self.assertGreater(len(rl_indices), 0, "expected real provider_rate_limited events on 2026-12-01")
        for idx in rl_indices:
            ev = rows[idx]
            ts = float(ev["ts"])
            secs = float(ev["data"]["seconds"])
            prov = ev["data"]["provider"]
            st = route.fold(rows[: idx + 1])
            self.assertIn(prov, st.limits)
            self.assertEqual(st.limits[prov].until, ts + secs)
            # During cooldown window: requesting preferred="sol" re-routes past codex:gpt-6.2-sol
            during = route.pick(st, {"task_type": "rca", "preferred": "sol", "now": ts + 10.0})
            self.assertNotEqual(during.identity, prov)
            self.assertFalse(during.fallback)
            # After cooldown expires: preferred="sol" is eligible again
            after = route.pick(st, {"task_type": "rca", "preferred": "sol", "now": ts + secs + 1.0})
            self.assertEqual(after.identity, prov)
            self.assertEqual(after.reason, "preferred")
            self.assertTrue(math.isfinite(st.limits[prov].until))


if __name__ == "__main__":
    unittest.main()
