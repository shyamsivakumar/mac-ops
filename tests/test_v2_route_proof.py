"""Proof tests and non-circular real journal replay for coordinator/v2/route.py (Refs #2116)."""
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


def _oracle_apply_refusal(oracle: dict[str, float], row: dict) -> None:
    """Independent raw-journal refusal oracle (never reads route.py state)."""
    ev = row.get("event")
    d = row.get("data") if isinstance(row.get("data"), dict) else {}
    ts = row.get("ts")
    now = float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else 0.0
    prov = d.get("provider") or row.get("provider")
    if not isinstance(prov, str) or not prov or prov.startswith("pi:morph-") or prov.startswith("morph:"):
        return
    if ev == "provider_unblocked":
        oracle.pop(prov, None)
    elif ev == "provider_probe_failed":
        oracle[prov] = math.inf
    elif ev == "provider_exhausted":
        reset = d.get("reset_at", d.get("expires_at"))
        until = float(reset) if isinstance(reset, (int, float)) and not isinstance(reset, bool) else math.inf
        oracle[prov] = max(oracle.get(prov, 0.0), until)
    elif ev == "provider_blocked":
        exp = d.get("expires_at", d.get("reset_at"))
        secs = d.get("seconds")
        until = float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else (
            now + float(secs) if isinstance(secs, (int, float)) and not isinstance(secs, bool) and secs > 0 else math.inf
        )
        oracle[prov] = max(oracle.get(prov, 0.0), until)
    elif ev == "provider_rate_limited":
        secs = d.get("seconds")
        delay = float(secs) if isinstance(secs, (int, float)) and not isinstance(secs, bool) and secs > 0 else 180.0
        oracle[prov] = max(oracle.get(prov, 0.0), now + delay)


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    models_json = json.loads(MODELS_PATH.read_text(encoding="utf-8"))
    catalog_ids = {ln: {route.identity(e["selection"]) for e in models_json[ln]} for ln in route.LISTS}
    rows = _load_journal(path)
    pre = [r for r in rows if (d := _utc_day(r)) and d < day]
    target = [r for r in rows if _utc_day(r) == day]

    # Independent census of all model-bearing attempt_started rows on target day
    census_attempts = [r.get("attempt") for r in target if r.get("event") == "attempt_started" and r.get("model")]

    # Independent raw-journal refusal oracle folded over pre-day rows
    oracle: dict[str, float] = {}
    for r in pre:
        _oracle_apply_refusal(oracle, r)

    state = route.fold(pre, models=models_json)
    full_end = route.fold(pre + target, models=models_json)

    head_builders: dict[tuple[str, int, str], set[str]] = collections.defaultdict(set)
    for r in pre:
        if r.get("event") in ("launched", "attempt_started") and r.get("kind") == "build":
            if r.get("repo") and r.get("pr") and r.get("head") and r.get("model"):
                head_builders[(r["repo"], r["pr"], r["head"])].add(r["model"])

    replayed_attempts: list = []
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
            # Non-circular refusal set from independent raw-journal oracle
            expected_refusing = {k for k, until in oracle.items() if until > ts}
            refusing_seen.update(expected_refusing)
            task: dict = {"kind": kind, "task_type": task_type, "now": ts}
            if task_type == "review" and r.get("repo") and r.get("pr") and r.get("head"):
                bms = head_builders.get((r["repo"], r["pr"], r["head"]))
                if bms:
                    task["builder_models"] = sorted(bms)
            dec = route.pick(state, task)
            replayed_attempts.append(r.get("attempt"))
            if dec.identity in catalog_ids[dec.list_name]:
                in_catalog += 1
            if dec.fallback:
                fallbacks += 1
            if dec.identity in expected_refusing or dec.selection.get("instanceId") in expected_refusing:
                routed_to_refusing += 1
                refusing_hits.append({"ts": ts, "picked": dec.identity, "refusing": sorted(expected_refusing)})
            if dec.identity == old_ident:
                exact_identity_agree += 1
            if dec.vendor == route.vendor_of(old_mod, models_json):
                vendor_agree += 1
        if ev in ("launched", "attempt_started") and r.get("kind") == "build":
            if r.get("repo") and r.get("pr") and r.get("head") and r.get("model"):
                head_builders[(r["repo"], r["pr"], r["head"])].add(r["model"])
        _oracle_apply_refusal(oracle, r)
        state = route.fold([r], base=state)

    return {
        "day": day,
        "pre_rows": len(pre),
        "day_rows": len(target),
        "census_count": len(census_attempts),
        "census_attempts": census_attempts,
        "replayed_attempts": replayed_attempts,
        "routed": len(replayed_attempts),
        "in_catalog": in_catalog,
        "routed_to_refusing": routed_to_refusing,
        "refusing_hits": refusing_hits,
        "refusing_seen": sorted(refusing_seen),
        "fallbacks": fallbacks,
        "exact_identity_agree": exact_identity_agree,
        "vendor_agree": vendor_agree,
        "unknown_shapes": len(state.unknown),
        "capacity": dict(state.capacity),
        "homomorphic": state == full_end,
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

        st_no_neon = route.fold([{"ts": 100, "event": "provider_blocked", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 3600}}])
        dec_hard = route.pick(st_no_neon, {"task_type": "rca", "now": 110})
        self.assertEqual(dec_hard.entry_id, "sol")
        self.assertEqual(dec_hard.reason, "rerouted_past_limit")
        self.assertFalse(dec_hard.fallback)

        self.assertEqual(route.pick(empty, {"task_type": "standard", "preferred": "sonnet"}).entry_id, "sonnet")
        self.assertEqual(route.pick(st_no_neon, {"task_type": "standard", "preferred": "neon", "now": 110}).entry_id, "cursor")

    def test_hard_exclusions_reviewer_independence_allow_and_no_openai_api_builders(self) -> None:
        evs = [
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "openai-api:gpt-6.2-astra", "error": "run failed"}},
            {"ts": 101, "event": "provider_probe_failed", "data": {"provider": "anthropic-api:claude-opus-5-5", "error": "run failed"}},
        ]
        st = route.fold(evs)
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_model": "gemini-4-neon", "now": 200}).entry_id, "astra-sub")
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_model": "gpt-6.2-sol", "now": 200}).entry_id, "opus-sub")
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_models": ["gpt-6.2-sol", "claude-sonnet-5-5"], "now": 200}).entry_id, "neon")
        # Soft exclude_vendors relaxes when needed, keeping builder vendor independence
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_vendor": "google", "exclude_vendors": ["openai"], "now": 200}).entry_id, "opus-sub")
        self.assertEqual(route.pick(st, {"task_type": "review", "builder_vendor": "google", "exclude_vendors": ["openai", "anthropic"], "now": 200}).entry_id, "astra-sub")

        # Hard exclusion 1: builder spans ALL review vendors -> MUST NOT violate independence, returns queued pending decision
        dec_all_v = route.pick(st, {"task_type": "review", "builder_models": ["gpt-6.2-sol", "claude-opus-5-5", "gemini-4-neon"], "now": 200})
        self.assertEqual(dec_all_v.entry_id, "")
        self.assertEqual(dec_all_v.reason, "no_permitted_model")
        self.assertTrue(dec_all_v.fallback)
        self.assertTrue(dec_all_v.why["queued"])
        self.assertEqual(dec_all_v.why["excluded_by"], "builder_vendor_independence")

        # Hard exclusion 2: allow predicate rejects all entries -> MUST NOT silently return neon
        dec_no_allow = route.pick(st, {"task_type": "standard", "allow": lambda _e: False, "now": 200})
        self.assertEqual(dec_no_allow.entry_id, "")
        self.assertEqual(dec_no_allow.reason, "no_permitted_model")
        self.assertTrue(dec_no_allow.fallback)
        self.assertEqual(dec_no_allow.why["excluded_by"], "allow_predicate")

        # Never OpenAI API as builder, never retired Morph
        custom = {
            "build": [
                {"id": "bad-api", "selection": {"instanceId": "openai-api", "model": "openai/gpt-6.2-sol"}, "vendor": "openai"},
                {"id": "bad-morph", "selection": {"instanceId": "pi", "model": "morph/morph-dsv41flash"}, "vendor": "morph"},
                {"id": "good-sub", "selection": {"instanceId": "codex", "model": "gpt-6.2-sol"}, "vendor": "openai"},
            ],
        }
        self.assertEqual(route.pick({"events": [], "models": custom}, "standard").entry_id, "good-sub")

    def test_route_result_and_below_saturation_load_ranking_change_winner(self) -> None:
        # 1. route_result evidence favors sonnet over neon on standard builds -> sonnet wins
        st_res = route.fold([
            {"ts": 100, "event": "route_result", "model": "gemini-4-neon", "kind": "build",
             "data": {"provider": "antigravity", "taskType": "standard", "verified": False, "outcome": "failed", "cost_usd": 1.0, "seconds": 200.0}},
            {"ts": 101, "event": "route_result", "model": "claude-sonnet-5-5", "kind": "build",
             "data": {"provider": "claudeAgent", "taskType": "standard", "verified": True, "outcome": "completed", "cost_usd": 0.5, "seconds": 90.0}},
        ])
        dec_res = route.pick(st_res, "standard")
        self.assertEqual(dec_res.entry_id, "sonnet")
        self.assertEqual(dec_res.why["verified"], 1)
        self.assertEqual(dec_res.why["observations"], 1)

        # 2. Below saturation, load/pressure shifts winner from loaded neon (1/4) to idle cursor (0/4)
        st_cap = route.fold([
            route.observe_event({"instanceId": "antigravity", "model": "gemini-4-neon"}, demand=4, success=True, ts=100),
            route.observe_event({"instanceId": "cursor", "model": "default"}, demand=4, success=True, ts=101),
        ])
        dec_load = route.pick(st_cap, {"task_type": "standard", "active_counts": {"antigravity:gemini-4-neon": 1}})
        self.assertEqual(dec_load.entry_id, "cursor")
        self.assertAlmostEqual(dec_load.why["provider_pressure"], 0.0)

        # 3. Capacity-only limit_learned sets capacity WITHOUT blocking provider
        st_lcap = route.fold([{"ts": 100, "event": "limit_learned", "data": {"provider": "codex", "capacity": 2}}])
        self.assertEqual(st_lcap.capacity["codex"], 2.0)
        self.assertNotIn("codex", st_lcap.limits)
        self.assertEqual(st_lcap.unknown, ())
        self.assertEqual(route.pick(st_lcap, {"task_type": "review", "preferred": "astra-sub", "now": 110}).entry_id, "astra-sub")

    def test_no_hard_caps_and_fallback_orders_finite_expiry_ahead_of_indefinite(self) -> None:
        # All providers above learned capacity -> balances by lowest pressure without dropping
        st_caps = route.fold([
            route.observe_event({"instanceId": "antigravity", "model": "gemini-4-neon"}, demand=2, success=True, ts=100),
            route.observe_event({"instanceId": "cursor", "model": "default"}, demand=2, success=True, ts=101),
            route.observe_event({"instanceId": "codex", "model": "gpt-6.1-terra"}, demand=4, success=True, ts=102),
            route.observe_event({"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"}, demand=5, success=True, ts=103),
        ])
        sat_counts = {"antigravity:gemini-4-neon": 6, "cursor:default": 4, "codex:gpt-6.1-terra": 5, "claudeAgent:claude-sonnet-5-5": 5}
        dec_sat = route.pick(st_caps, {"task_type": "standard", "active_counts": sat_counts})
        self.assertEqual(dec_sat.entry_id, "sonnet")
        self.assertFalse(dec_sat.fallback)

        # Fallback sorts finite expiry ahead of indefinite block even if per-task refused
        all_blocked = [
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "antigravity:gemini-4-neon", "error": "down"}},
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "cursor:default", "error": "down"}},
            {"ts": 100, "event": "provider_rate_limited", "data": {"provider": "codex:gpt-6.1-terra", "seconds": 180}},
            {"ts": 100, "event": "provider_exhausted", "data": {"provider": "claudeAgent:claude-sonnet-5-5", "reset_at": 1000}},
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "antigravity:gemini-4-carbon", "error": "down"}},
        ]
        dec_fb = route.pick(all_blocked, {"task_type": "standard", "refused": ["codex:gpt-6.1-terra"], "now": 150})
        self.assertTrue(dec_fb.fallback)
        self.assertEqual(dec_fb.entry_id, "terra")  # expires at 280 (finite), beats indefinite neon/cursor/carbon
        self.assertEqual(dec_fb.reason, "all_blocked_earliest_expiry")
        self.assertEqual(dec_fb.why["retry_after"], 130.0)
        self.assertTrue(dec_fb.why["refused_retry"])

        # All indefinitely blocked -> explicit all_blocked_indefinite with retry_after=None
        all_inf = [
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": route.identity(e["selection"]), "error": "down"}}
            for e in route.DEFAULT_MODELS["panel"]
        ]
        dec_inf = route.pick(all_inf, {"task_type": "panel", "now": 150})
        self.assertTrue(dec_inf.fallback)
        self.assertEqual(dec_inf.reason, "all_blocked_indefinite")
        self.assertIsNone(dec_inf.why["retry_after"])

    def test_learn_refusal_and_observe_event_validation(self) -> None:
        sel = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        ev_429 = route.learn_refusal(sel, json.dumps({"status": 429, "headers": {"Retry-After": "600"}}), now=1000.0)
        assert ev_429 is not None and ev_429["data"]["reset_at"] == 1600.0
        ev_date = route.learn_refusal(sel, {"status": 429, "headers": {"Retry-After": "Sun, 06 Dec 2026 15:00:00 GMT"}}, now=1796565600.0)
        assert ev_date is not None and ev_date["data"]["kind"] == "exhausted"
        ev_delay = route.learn_refusal(sel, "Server requested 63718s retry delay", now=1000.0)
        assert ev_delay is not None and ev_delay["data"]["reset_at"] == 64718.0
        ev_utc = route.learn_refusal(sel, "Daily limit reached. It resets at 00:00 UTC.", now=1796428800.0 + 3600.0)
        assert ev_utc is not None and ev_utc["data"]["reset_at"] == 1796428800.0 + 86400.0
        # Invalid hour/minute in resets at 99:99 UTC MUST NOT produce a bogus exhaustion deadline
        self.assertIsNone(route.learn_refusal(sel, "It resets at 99:99 UTC.", now=1000.0))
        ev_q = route.learn_refusal(sel, "Your credit balance is too low", now=1000.0)
        assert ev_q is not None and ev_q["data"]["kind"] == "blocked"
        ev_r = route.learn_refusal(sel, "service_overloaded", now=1000.0, prev_strikes=2)
        assert ev_r is not None and ev_r["data"]["seconds"] == 720.0
        self.assertIsNone(route.learn_refusal(sel, {"status": 400, "error": "rate limit"}, now=1000.0))
        self.assertIsNone(route.learn_refusal(sel, {"thread": {"latestRunId": "r1"}, "recentRuns": [{"runId": "r1", "status": "completed"}]}, now=1000.0))
        self.assertIsNone(route.learn_refusal({"instanceId": "pi", "model": "morph/morph-dsv41flash"}, "credit balance", now=1000.0))
        # Strict validation on observe_event
        with self.assertRaises(ValueError):
            route.observe_event(sel, demand=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            route.observe_event(sel, demand=0)
        with self.assertRaises(ValueError):
            route.observe_event(sel, success="false")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            route.observe_event(sel, ts=float("nan"))
        with self.assertRaises(ValueError):
            route.observe_event(sel, ts=float("inf"))
        with self.assertRaises(ValueError):
            route.observe_event({}, demand=1, success=True)

    def test_audit_fixes_identity_vendor_limit_kind_and_refusal_edge_cases(self) -> None:
        from types import MappingProxyType

        # 1. vendor_of handles provider:model identities (including cursor:grok-4.7 -> xai)
        self.assertEqual(route.vendor_of("codex:gpt-6.2-sol"), "openai")
        self.assertEqual(route.vendor_of("antigravity:gemini-4-neon"), "google")
        self.assertEqual(route.vendor_of("openai-api:openai/gpt-6.2-astra"), "openai")
        self.assertEqual(route.vendor_of("cursor:grok-4.7"), "xai")
        self.assertEqual(route.vendor_of("cursor:default"), "cursor")
        self.assertEqual(route.vendor_of("codex:gpt-9.9-future"), "openai")
        self.assertEqual(route.vendor_of("qwen-32b:latest"), "qwen")
        # Reviewer independence holds when caller passes builder RouteDecision.identity
        dec_rev = route.pick(route.fold([]), {"task_type": "review", "builder_model": "codex:gpt-6.2-sol"})
        self.assertNotEqual(dec_rev.vendor, "openai")
        self.assertEqual(dec_rev.entry_id, "opus-api")

        # 2. Shorter rate_limit during active finite exhaustion keeps exhausted kind and deadline
        st_lim = route.fold([
            {"ts": 1000.0, "event": "provider_exhausted", "data": {"provider": "codex:gpt-6.2-sol", "reset_at": 5000.0}},
            {"ts": 1100.0, "event": "provider_rate_limited", "data": {"provider": "codex:gpt-6.2-sol", "seconds": 180}},
        ])
        lim = st_lim.limits["codex:gpt-6.2-sol"]
        self.assertEqual(lim.until, 5000.0)
        self.assertEqual(lim.kind, "exhausted")

        # 3. learn_refusal accepts MappingProxyType / non-JSON values and out-of-range now without crashing
        sel = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        ev_mp = route.learn_refusal(sel, MappingProxyType({"error": "credit balance", "meta": {1, 2}}), now=1000.0)
        assert ev_mp is not None and ev_mp["data"]["kind"] == "blocked"
        self.assertIsNone(route.learn_refusal(sel, "Daily limit resets at 00:00 UTC.", now=1e20))

        # 4. Malformed custom catalog entries with None only/leads do not crash pick()
        custom = {"build": [{"id": "c1", "selection": {"instanceId": "codex", "model": "gpt-6.2-sol"}, "vendor": "openai", "only": None, "leads": None}]}
        dec_c = route.pick({"events": [], "models": custom}, "standard")
        self.assertEqual(dec_c.entry_id, "c1")

    def test_self_review_fixes_unhashable_kind_int_attempt_soft_exclude_and_immutable_catalog(self) -> None:
        # 1. Unhashable kind in limit_learned records bad_limit_learned without raising TypeError
        st_unh = route.fold([
            {"ts": 100, "event": "limit_learned", "data": {"provider": "codex", "kind": []}},
            {"ts": 101, "event": "limit_learned", "data": {"provider": "codex", "kind": {"a": 1}}},
            {"ts": 102, "event": "provider_blocked", "data": {"provider": "cursor:default", "seconds": 300}},
        ])
        self.assertEqual([u["reason"] for u in st_unh.unknown], ["bad_limit_learned", "bad_limit_learned"])
        self.assertIn("cursor:default", st_unh.limits)

        # 2. Integer attempt IDs are authoritative on start and end (stale int attempt cannot close newer run)
        st_int = route.fold([
            {"ts": 100, "event": "attempt_started", "attempt": 7, "item": 10, "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"ts": 101, "event": "attempt_ended", "attempt": 7, "item": 10},
            {"ts": 102, "event": "attempt_started", "attempt": 8, "item": 10, "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"ts": 103, "event": "attempt_ended", "attempt": 7, "item": 10},
        ])
        self.assertIn("8", st_int.open_runs)
        self.assertNotIn("7", st_int.open_runs)
        self.assertEqual(st_int.active_counts["antigravity:gemini-4-neon"], 1)

        # 3. Soft exclude_vendors relaxes after availability check so healthy OpenAI beats blocked Anthropic
        st_anth_blk = route.fold([
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "anthropic-api:claude-opus-5-5", "error": "down"}},
            {"ts": 100, "event": "provider_probe_failed", "data": {"provider": "claudeAgent:claude-opus-5-5", "error": "down"}},
        ])
        dec_soft = route.pick(st_anth_blk, {"task_type": "review", "builder_vendor": "google", "exclude_vendors": ["openai"], "now": 200})
        self.assertFalse(dec_soft.fallback)
        self.assertEqual(dec_soft.vendor, "openai")
        self.assertNotEqual(dec_soft.vendor, "google")

        # 4. Folded catalog deeply snapshots and freezes caller-owned dicts and default entries (while keeping options)
        caller_models = {
            "build": [{
                "id": "custom-sol",
                "selection": {"instanceId": "codex", "model": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "value": "max"}]},
                "vendor": "openai",
                "leads": ["rca"],
            }],
        }
        st_snap = route.fold([], models=caller_models)
        caller_models["build"][0]["selection"]["model"] = "mutated-model"
        caller_models["build"][0]["selection"]["options"][0]["value"] = "low"
        caller_models["build"][0]["leads"].clear()
        dec_snap = route.pick(st_snap, "rca")
        self.assertEqual(dec_snap.selection["model"], "gpt-6.2-sol")
        self.assertEqual(dec_snap.selection["options"], [{"id": "reasoningEffort", "value": "max"}])
        with self.assertRaises(TypeError):
            st_snap.models["build"][0]["selection"]["model"] = "nope"  # type: ignore[index]
        st_def = route.fold([])
        with self.assertRaises(TypeError):
            st_def.models["build"][0]["selection"]["model"] = "nope"  # type: ignore[index]
        # Default sol keeps options through freezing
        st_no_neon = route.fold([{"ts": 100, "event": "provider_blocked", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 3600}}])
        dec_sol = route.pick(st_no_neon, {"task_type": "rca", "now": 110})
        self.assertEqual(dec_sol.entry_id, "sol")
        self.assertEqual(dec_sol.selection["options"], [{"id": "reasoningEffort", "value": "max"}])

        # 5. Winning longer limit preserves its reason against a shorter rate_limit
        st_reason = route.fold([
            {"ts": 1000.0, "event": "provider_exhausted", "data": {"provider": "codex:gpt-6.2-sol", "reset_at": 5000.0, "reason": "reported_reset"}},
            {"ts": 1100.0, "event": "provider_rate_limited", "data": {"provider": "codex:gpt-6.2-sol", "seconds": 180, "reason": "service_overloaded"}},
        ])
        lim_r = st_reason.limits["codex:gpt-6.2-sol"]
        self.assertEqual((lim_r.kind, lim_r.until, lim_r.reason), ("exhausted", 5000.0, "reported_reset"))

        # 6. Short positive reported retry delay (<= 180s) is honored instead of default 180s cooldown
        sel = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        ev_30 = route.learn_refusal(sel, "Server requested 30s retry delay", now=1000.0)
        assert ev_30 is not None and ev_30["data"]["kind"] == "rate_limit" and ev_30["data"]["seconds"] == 30.0
        ev_0 = route.learn_refusal(sel, "Server requested 0s retry delay", now=1000.0)
        assert ev_0 is not None and ev_0["data"]["kind"] == "rate_limit" and ev_0["data"]["seconds"] == 180.0


class V2RouteFailurePathsTests(unittest.TestCase):
    def test_mid_wait_state_changes_attempt_authority_and_chunked_homomorphism(self) -> None:
        # 1. Rate-limit mid-wait -> re-route -> expiry recovery
        st1 = route.fold([{"ts": 1000.0, "event": "provider_rate_limited", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 180}}])
        self.assertEqual(route.pick(st1, {"task_type": "standard", "now": 1050.0}).entry_id, "cursor")
        self.assertEqual(route.pick(st1, {"task_type": "standard", "now": 1181.0}).entry_id, "neon")

        # 2. Persistent probe failure -> provider_unblocked
        st2 = route.fold([{"ts": 1000.0, "event": "provider_probe_failed", "data": {"provider": "antigravity:gemini-4-neon", "error": "run failed"}}])
        self.assertEqual(route.pick(st2, {"task_type": "standard", "now": 1000.0 + 86400 * 30}).entry_id, "cursor")
        st2_unb = route.fold([{"ts": 2000.0, "event": "provider_unblocked", "data": {"provider": "antigravity:gemini-4-neon"}}], base=st2)
        self.assertEqual(route.pick(st2_unb, {"task_type": "standard", "now": 2001.0}).entry_id, "neon")

        # 3. Longer block never weakened by shorter late refusal
        st3 = route.fold([
            {"ts": 1000.0, "event": "provider_exhausted", "data": {"provider": "antigravity:gemini-4-neon", "reset_at": 5000.0}},
            {"ts": 1100.0, "event": "provider_rate_limited", "data": {"provider": "antigravity:gemini-4-neon", "seconds": 180}},
        ])
        self.assertEqual(st3.limits["antigravity:gemini-4-neon"].until, 5000.0)

        # 4. Explicit attempt ID authoritative (late end of A does NOT close retry B on same item),
        #    superseded thread alias removed on reassignment, AND full-state homomorphism holds across splits
        stream = [
            {"ts": 100, "event": "attempt_started", "attempt": "A", "item": 10, "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"ts": 101, "event": "attempt_ended", "attempt": "A", "item": 10},
            {"ts": 102, "event": "attempt_started", "attempt": "B", "item": 10, "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"ts": 103, "event": "launched", "attempt": "B", "item": 10, "thread": "T-old"},
            {"ts": 104, "event": "launched", "attempt": "B", "item": 10, "thread": "T-new"},
            {"ts": 105, "event": "attempt_ended", "attempt": "A", "item": 10},  # late end for finished A -> must NOT close B!
            {"ts": 106, "event": "attempt_ended", "thread": "T-old"},  # superseded thread -> must NOT close B!
            "bad-row-to-check-index-offset",
        ]
        full = route.fold(stream)
        self.assertIn("B", full.open_runs)
        self.assertEqual(full.active_counts["antigravity:gemini-4-neon"], 1)
        self.assertEqual(full.unknown, ({"index": 7, "event": None, "reason": "not_a_mapping"},))
        # Every split point must yield 100% identical RouteState (including open_runs, unknown indices, events_seen)
        for split in range(len(stream) + 1):
            chunked = route.fold(stream[split:], base=route.fold(stream[:split]))
            self.assertEqual(chunked, full, f"homomorphism broke at split={split}")
        # Closing T-new closes B cleanly
        done = route.fold([{"ts": 120, "event": "attempt_ended", "thread": "T-new"}], base=full)
        self.assertEqual(done.open_runs, {})
        self.assertEqual(done.active_counts, {})

    def test_bad_input_unknown_shapes_unhashable_ids_and_malformed_caller_args(self) -> None:
        bad_stream = [
            "not-a-dict",
            None,
            {"event": "route_observed", "ts": True, "data": {"provider": "codex", "success": True}},
            {"event": "route_observed", "ts": float("nan"), "data": {"provider": "codex", "success": True}},
            {"event": 123},
            {"event": "route_observed", "data": "not-a-mapping"},
            {"event": "attempt_started", "attempt": "a1", "item": [], "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"event": "attempt_started", "attempt": {}, "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
            {"event": "launched", "thread": 123},
            {"event": "provider_mystery_future_event", "data": {"provider": "codex"}},
            {"event": "provider_blocked", "data": {}},
            {"event": "provider_rate_limited", "data": {"provider": "codex", "seconds": -5}},
            {"event": "route_observed", "data": {"provider": "codex", "success": "yes"}},
            {"event": "route_observed", "data": {"provider": "codex", "success": True, "demand": 0}},
            {"event": "limit_learned", "data": {"provider": "codex"}},  # underspecified -> unknown, must NOT block!
            {"event": "limit_learned", "data": {"provider": "codex", "capacity": float("inf")}},
            {"event": "route_result", "data": {"verified": "nope"}},
            {"event": "job_ended", "data": {"outcome": "refused", "kind": "rate_limit", "provider": "codex", "reset": True}},
            # Valid row after unhashable item must still fold cleanly
            {"ts": 500, "event": "provider_blocked", "data": {"provider": "cursor:default", "seconds": 600}},
        ]
        st = route.fold(iter(bad_stream))
        self.assertEqual(len(st.unknown), 18)
        self.assertNotIn("codex", st.limits)
        self.assertIn("cursor:default", st.limits)
        self.assertEqual(
            [u["reason"] for u in st.unknown],
            [
                "not_a_mapping", "not_a_mapping", "bad_ts", "bad_ts", "missing_event",
                "bad_data", "bad_item", "bad_attempt", "bad_thread", "unknown_route_event",
                "bad_provider_event", "bad_limit_value", "bad_route_observed", "bad_route_observed",
                "bad_limit_learned", "bad_limit_learned", "bad_route_result", "bad_limit_value",
            ],
        )
        dec_bad_state = route.pick(12345, None)
        self.assertEqual(dec_bad_state.entry_id, "neon")
        self.assertEqual([u["reason"] for u in dec_bad_state.unknown], ["bad_state"])
        dec_bad_ev = route.pick({"events": "not-a-list"}, "")
        self.assertEqual(dec_bad_ev.entry_id, "neon")
        self.assertEqual([u["reason"] for u in dec_bad_ev.unknown], ["bad_events"])

    def test_partial_failure_and_multi_value_inputs(self) -> None:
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
        dec = route.pick(st, {"task_type": "standard", "refused": ["claudeAgent:claude-sonnet-5-5"], "now": 200.0})
        self.assertEqual(dec.entry_id, "carbon")
        self.assertFalse(dec.fallback)
        self.assertEqual(dec.why["blocked_skipped"], 4)
        self.assertEqual(route.pick(st, {"task_type": "fix", "now": 200.0}).entry_id, "sol-max")
        self.assertEqual(route.pick(st, {"task_type": "review", "now": 200.0}).entry_id, "astra-api")
        self.assertEqual(route.pick(st, {"task_type": "panel", "now": 200.0}).entry_id, "fable")


class V2RouteReplayTests(unittest.TestCase):
    def test_replay_2026_12_05_routes_every_task_and_skips_refusing_providers(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        summary = replay_day(journal_path, "2026-12-05")
        self.assertEqual(summary["census_count"], 217, "expected full 2026-12-05 census of 217 model-bearing starts")
        self.assertEqual(summary["replayed_attempts"], summary["census_attempts"])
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
            during = route.pick(st, {"task_type": "rca", "preferred": "sol", "now": ts + 10.0})
            self.assertNotEqual(during.identity, prov)
            self.assertFalse(during.fallback)
            after = route.pick(st, {"task_type": "rca", "preferred": "sol", "now": ts + secs + 1.0})
            self.assertEqual(after.identity, prov)
            self.assertEqual(after.reason, "preferred")
            self.assertTrue(math.isfinite(st.limits[prov].until))


if __name__ == "__main__":
    unittest.main()
