"""Pure journal replay and regression gate checks (Harness v2 S2)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from pathlib import Path
from typing import Any

from coordinator.v2 import fix, gate, journal, land

SUPPORTED_MUTATIONS = frozenset({"gate-pass-flip"})


def _normalize_events(rows: Iterable[Any]) -> journal.EventStream:
    items = list(rows)
    if all(isinstance(r, (str, bytes)) for r in items):
        return journal.parse(items)
    lines: list[str] = []
    for r in items:
        if isinstance(r, (str, bytes)):
            lines.append(r.decode("utf-8") if isinstance(r, bytes) else r)
        elif isinstance(r, Mapping):
            lines.append(journal.serialize(r))
        else:
            lines.append(json.dumps(r))
    return journal.parse(lines)


def _collect_targets(jstate: journal.JournalState, stream: journal.EventStream) -> dict[tuple[str, int, str], str | None]:
    targets: dict[tuple[str, int, str], str | None] = {}
    pr_bases: dict[tuple[str, int], str | None] = {}
    for pr_map in (jstate.open_prs, jstate.merged_prs, jstate.closed_prs):
        for (repo, pr), pv in sorted(pr_map.items()):
            pr_bases[(repo, pr)] = pv.base
            heads = list(pv.heads)
            if pv.head and pv.head not in heads:
                heads.append(pv.head)
            for head in heads:
                targets[(repo, pr, head)] = pv.base
    for ev in stream:
        if ev.repo and ev.pr is not None and ev.head:
            key = (ev.repo, ev.pr, ev.head)
            if key not in targets:
                targets[key] = pr_bases.get((ev.repo, ev.pr))
    return targets


def replay_events(rows: Iterable[Any], *, mutate: str | None = None) -> dict[str, Any]:
    """Fold journal rows and evaluate gate, fix, and land decisions per (repo, pr, head)."""
    if mutate is not None and mutate not in SUPPORTED_MUTATIONS:
        raise ValueError(f"unknown mutate mode: {mutate!r}")

    stream = _normalize_events(rows)
    jstate = journal.state(stream)
    targets = _collect_targets(jstate, stream)

    pr_decisions: dict[str, dict[str, Any]] = {}
    sorted_targets = sorted(targets.items(), key=lambda kv: f"{kv[0][0]}#{kv[0][1]}@{kv[0][2]}")
    for (repo, pr, head), base in sorted_targets:
        gate_dec = gate.decide(stream, repo, pr, head, base=base)
        fix_dec = fix.decide(stream, {"repo": repo, "pr": pr, "head": head, "base": base})
        land_dec = land.decide(stream, repo, pr, head=head, base=base)
        gate_verdict = "FAIL" if (mutate == "gate-pass-flip" and gate_dec.verdict == "PASS") else gate_dec.verdict
        key = f"{repo}#{pr}@{head}"
        pr_decisions[key] = {
            "gate": gate_verdict,
            "fix": fix_dec.action,
            "land": land_dec.action,
            "land_reason": land_dec.reason,
        }

    return {
        "pr_decisions": pr_decisions,
        "open_prs": sorted(f"{repo}#{pr}" for repo, pr in jstate.open_prs),
        "merged_prs": sorted(f"{repo}#{pr}" for repo, pr in jstate.merged_prs),
        "closed_prs": sorted(f"{repo}#{pr}" for repo, pr in jstate.closed_prs),
        "unknown_count": jstate.unknown_count,
        "unreadable": jstate.unreadable,
        "mutate": mutate,
    }


def _is_allowed_diff(diff: Mapping[str, Any], allowed: Iterable[Any]) -> bool:
    for entry in allowed:
        if isinstance(entry, str):
            if entry in (f"{diff['pr']}.{diff['field']}", f"{diff['pr']}:{diff['field']}", diff["pr"]):
                return True
        elif isinstance(entry, Mapping):
            if entry.get("pr") == diff["pr"] and ("field" not in entry or entry["field"] == diff["field"]):
                if ("expected" not in entry or entry["expected"] == diff["expected"]) and (
                    "actual" not in entry or entry["actual"] == diff["actual"]
                ):
                    return True
    return False


def _check_must_not(must_not: Any, pr_decisions: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    if isinstance(must_not, Mapping):
        for pr_key, rules in sorted(must_not.items()):
            actual = pr_decisions.get(pr_key)
            if actual is None or not isinstance(rules, Mapping):
                continue
            for field, forbidden in sorted(rules.items()):
                act_val = actual.get(field)
                bad = act_val in forbidden if isinstance(forbidden, list) else act_val == forbidden
                if bad:
                    hits.append({"pr": pr_key, "field": field, "forbidden": forbidden, "actual": act_val})
    elif isinstance(must_not, list):
        for rule in must_not:
            if not isinstance(rule, Mapping):
                continue
            pr_key = rule.get("pr")
            targets = [(pr_key, pr_decisions[pr_key])] if isinstance(pr_key, str) and pr_key in pr_decisions else sorted(pr_decisions.items())
            if isinstance(rule.get("field"), str) and "value" in rule:
                fld, forbidden = rule["field"], rule["value"]
                for pk, actual in targets:
                    if actual.get(fld) == forbidden:
                        hits.append({"pr": pk, "field": fld, "forbidden": forbidden, "actual": actual.get(fld)})
    return hits


def check_scenario(scenario_dir: Path, *, mutate: str | None = None) -> dict[str, Any]:
    """Replay scenario_dir/journal.jsonl and check expectations in expect.json."""
    sc_dir = Path(scenario_dir)
    lines = (sc_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    expect = json.loads((sc_dir / "expect.json").read_text(encoding="utf-8"))
    replayed = replay_events(lines, mutate=mutate)
    actual_decisions: dict[str, dict[str, Any]] = replayed["pr_decisions"]

    expected_decisions = expect.get("expected_decisions") or {}
    allowed_diffs = expect.get("allowed_diffs") or []
    must_not = expect.get("must_not")

    raw_diffs: list[dict[str, Any]] = []
    for pr_key, want in sorted(expected_decisions.items()):
        actual = actual_decisions.get(pr_key)
        if actual is None:
            raw_diffs.append({"pr": pr_key, "field": "*", "expected": want, "actual": None, "reason": "missing_pr"})
            continue
        for field, want_val in sorted(want.items()):
            act_val = actual.get(field)
            if act_val != want_val:
                raw_diffs.append({"pr": pr_key, "field": field, "expected": want_val, "actual": act_val})

    unlisted_diffs = [d for d in raw_diffs if not _is_allowed_diff(d, allowed_diffs)]
    must_not_hits = _check_must_not(must_not, actual_decisions)
    ok = not unlisted_diffs and not must_not_hits
    return {
        "scenario": sc_dir.name,
        "ok": ok,
        "diffs": unlisted_diffs,
        "must_not_hits": must_not_hits,
        "pr_decisions": actual_decisions,
    }


def check_repeatability(rows: Iterable[Any]) -> bool:
    """Verify replay_events produces byte-identical JSON output across repeated runs."""
    row_list = list(rows)
    first = json.dumps(replay_events(row_list), sort_keys=True)
    second = json.dumps(replay_events(row_list), sort_keys=True)
    return first == second
