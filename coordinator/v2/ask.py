"""Pure board decision cards from journal state alone (Harness v2 FR8)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
import math
import re
from types import MappingProxyType
from typing import Any

DEFAULT_REPOS: Mapping[str, str] = MappingProxyType(dict(p.split("=") for p in (
    "shyamsivakumar/mac-ops=MO shyamsivakumar/alpha-agent=AT shyamsivakumar/strategy-replay-workbench=SRW shyamsivakumar/tunerise=TNR shyamsivakumar/sams-llm-wiki=LMW shyamsivakumar/scrapers=SCR shyamsivakumar/scripture-scroll=STS shyamsivakumar/CineJar=JAR shyamsivakumar/fantasy-football-toolkit=FFBT shyamsivakumar/openscan=OPN shyamsivakumar/recoup=RCP shyamsivakumar/catalouge=CTL digitized/Concerning=NING").split()))
OWNER_REPO, OWNER_SESSION = "shyamsivakumar/mac-ops", "t1j"
_OWNER_ID_RE = re.compile(r"factory-zero-merge|factory-overnight-stall|factory-watchdog|harness-install-mismatch|partial-mac-ops-\d+-\d+|lane-gate-rounds-shyamsivakumar-mac-ops-\d+|close-check-mac-ops-\d+-\d+|.+-MO-\d+|overnight-selftest|learner-fast-speed|lane-fix-idle-.+|lane-repo-access-.+")
_OP_ALARM_RE = re.compile(r"^(?:factory-overnight-stall|factory-zero-merge|factory-watchdog|tick-dead|harness-watchdog-stale|harness-install-mismatch|overnight-selftest|learner-fast-speed|herdr-build-.+|proof-.+|recut-.+|dead-run-.+|judge-canary-.+|dirty-primary-.+|lane-fix-idle-.+|merge-pass-stuck-.+|lane-repo-access-.+|promoted-.+)$")
_MERGE_HOLD_ID_RE = re.compile(r"^(prompt-merge|manual-merge|closed-not-planned|lane-gate-split|base-moved)-([A-Za-z0-9]+)-(\d+)$")
_MERGE_HOLD_SUBJ_RE = re.compile(r"^merge_hold:([^#:\s]+)#(\d+)$")
_ROUND_CAP_ID_RE = re.compile(r"^(?:lane-gate-rounds|design-note)-(.+)-(\d+)$")
_SHORT_TK_RE = re.compile(r"^(partial|close-check)-([A-Za-z0-9_.-]+)-(\d+)-(\d+)$")
_LANE_PR_RE = re.compile(r"^lane-(close-failed|merged-unreviewed)-([A-Za-z0-9]+)-(\d+)$")
_PROMOTE_CLICK_RE, _AUTOCONTINUE_RE, _REPO_RE = re.compile(r"^promote-click-(.+)$"), re.compile(r"^autocontinue-stuck:(.+)$"), re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_IRREVERSIBLE_CATS = frozenset("merge_hold round_cap partial_ticket close_failed promote_click spend permissions delete_data merge_authority deny_rules force_push ascend approval action".split())
_CAT_ALIASES = {"merge_holds": "merge_hold", "deleting_data": "delete_data", "permission": "permissions", "deny_rule": "deny_rules"}
_MERGED_EVS, _TICKET_CLOSED_EVS, _VERDICT_EVS = frozenset(("merged", "merged_outside_lane", "partial_merged")), frozenset(("ticket_closed", "issue_already_closed", "ticket_abandoned")), frozenset(("gate_verdict", "gate", "review"))
_HEAD_TRACK_EVS = frozenset(("pr_opened", "pr_updated", "gate_queued", "gate_verdict", "gate", "review", "merge_held", "merge_hold", "round_cap"))
_CARD_DEFAULTS = {"merge_hold": {"default": "hold", "options": ("merge", "hold", "close")}, "round_cap": {"default": "hold", "options": ("waive cap", "re-cut", "close")}, "partial_ticket": {"default": "keep open", "options": ("cut remaining ticket", "close ticket")}}
_KNOWN_EVENTS = frozenset((
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned attempt_ended attempt_started auto_release_blocked auto_release_config_error auto_release_preflight_failed auto_release_reconciled auto_release_reported auto_release_rollback_started auto_release_skipped auto_release_started auto_release_verified auto_revert background_wake_resend backstop_catch board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned claim_released close_failed conflict_sent dead_run_reported decision decision_answered decision_cleared decision_expired decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_raised decision_shown dispatch_overrun dropped enqueued experiment_needs_click experiment_promoted experiment_promotion_refused experiment_undone fix fix_idle fix_resent fix_sent fix_skipped_owned floor_topup gap gate gate_cap_waived gate_finding gate_finding_label gate_queued gate_score_dropped gate_skipped gate_verdict inbox_run_failed inbox_would_wake "
    "incident_filed incident_invalid incident_open_failed incident_oversize incident_poll_failed incident_reconcile_failed incident_reconciled incident_start_failed incident_started incident_state_unreadable install_verified issue_already_closed job_ended launch_deferred launch_failed launched learner_tick limit_learned main_refresh_fetch_timeout merge_health_needs_review merge_health_probe merge_health_unreadable merge_held merge_hold merge_intent merged merged_outside_lane older_heads owner_grace_expired partial_merged placement pr_closed pr_opened pr_updated prereview_findings prereview_queued prereview_skipped proof_fetch_failed proof_rescoped proof_run provider_blocked provider_exhausted provider_probe_failed provider_rate_limited provider_unblocked queue_fallback recut refused regate relaunch resend resend_no_thread review reviewer_token_missing round_cap round_cap_extended route_observed rule_proposed run_early_end run_reaped scope_checked scope_read_failed scope_to_builder slots stack_base_unreadable stack_prepared start_deferred start_refused thread_archived thread_ended ticket_abandoned ticket_closed ticket_opened ticket_stage ticket_started verdict_block_missing verify_fix_result wait_cycle_broken wait_source_unreadable worker_timeout").split())


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)): return None
    try: return f if math.isfinite(f := float(val)) else None
    except OverflowError: return None

def _nonempty(val: Any) -> str | None:
    return s if isinstance(val, str) and (s := val.strip()) and "\x00" not in s else None

def _pos_int(val: Any, allow_digits: bool = False) -> tuple[int | None, bool]:
    if val is None: return None, True
    if not isinstance(val, bool) and isinstance(val, int) and 0 < val <= 10**18: return val, True
    if allow_digits and isinstance(val, str) and len(val) <= 18 and val.isascii() and val.isdigit() and (n := int(val)) > 0: return n, True
    return None, False

def _norm_cat(raw: Any) -> str | None:
    return _CAT_ALIASES.get(n := re.sub(r"[\s-]+", "_", txt.lower()), n) if (txt := _nonempty(raw)) is not None else None

def _safe_cat(raw: Any, fallback: str = "action") -> str:
    return cat if (cat := _norm_cat(raw)) in _IRREVERSIBLE_CATS else fallback

def _norm_options(raw: Any) -> tuple[tuple[str, ...] | None, bool]:
    if raw is None: return (), True
    if not isinstance(raw, (list, tuple)): return None, False
    out = [_nonempty(e) if isinstance(e, str) else (_nonempty(e.get("label")) if isinstance(e, Mapping) else None) for e in raw]
    return (None, False) if any(x is None for x in out) else (tuple(out), True)  # type: ignore[arg-type]

def _bad_card_fields(d: Mapping[str, Any]) -> bool:
    return ("deadline" in d and d["deadline"] is not None and ((f := _finite(d["deadline"])) is None or f <= 0)) or ("options" in d and not _norm_options(d["options"])[1])

def _card_kw(d: Mapping[str, Any]) -> dict[str, Any]:
    return {**{k: _nonempty(d.get(k)) for k in ("title", "why", "group", "default", "owner")}, "deadline": _finite(d.get("deadline")), "options": _norm_options(d.get("options"))[0] or ()}

def _is_eligible_subject(raw_id: str) -> bool:
    return bool(raw_id) and _OP_ALARM_RE.fullmatch(raw_id) is None

def _board_and_owner(cid: str, repo: str | None, explicit_owner: str | None = None, legacy_id: str | None = None) -> tuple[str, str]:
    if explicit_owner and (low := explicit_owner.strip().lower()):
        if low != "shyam": return "owner", low
        if repo != OWNER_REPO: return "decisions", "shyam"
    return ("owner", OWNER_SESSION) if repo == OWNER_REPO or _OWNER_ID_RE.fullmatch(cid) or (legacy_id and _OWNER_ID_RE.fullmatch(legacy_id)) else ("decisions", "shyam")


@dataclass(frozen=True)
class Card(Mapping[str, Any]):
    id: str; category: str; board: str; owner: str; title: str; why: str; group: str = "Coordinator"; kind: str = "action"
    repo: str | None = None; ticket: int | None = None; pr: int | None = None; prs: tuple[int, ...] = (); head: str | None = None
    default: str | None = None; deadline: float | None = None; options: tuple[str, ...] = (); legacy_ids: tuple[str, ...] = (); since_ts: float = 0.0
    _KEYS = ("id", "category", "board", "owner", "group", "kind", "title", "why", "repo", "ticket", "pr", "prs", "head", "default", "deadline", "options", "legacy_ids", "since_ts")
    def __getitem__(self, key: str) -> Any:
        if key in self._KEYS: return getattr(self, key)
        raise KeyError(key)
    def __iter__(self) -> Iterator[str]: return iter(self._KEYS)
    def __len__(self) -> int: return len(self._KEYS)
    def to_board_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {k: getattr(self, k) for k in ("id", "group", "kind", "title", "why")}
        if self.board == "owner": out["owner"] = self.owner
        out.update({k: getattr(self, k) for k in ("default", "deadline") if getattr(self, k) is not None})
        if self.options: out["options"] = [{"label": o} for o in self.options]
        return out

@dataclass(frozen=True)
class Withdrawal:
    id: str; reason: str; ts: float = 0.0; answer: str | None = None; by: str | None = None

@dataclass(frozen=True)
class AskState:
    cards: tuple[Card, ...]; by_board: Mapping[str, tuple[Card, ...]]; withdrawn: tuple[Withdrawal, ...]
    deduped: tuple[dict[str, Any], ...]; events: tuple[dict[str, Any], ...]; unknown: tuple[dict[str, Any], ...]

class CardList(tuple):
    def __new__(cls, r: AskState) -> CardList:
        obj = super().__new__(cls, r.cards)
        obj.by_board, obj.withdrawn, obj.deduped, obj.events, obj.unknown = r.by_board, r.withdrawn, r.deduped, r.events, r.unknown
        return obj


class _RepoIndex:
    def __init__(self, extra: Mapping[str, Any] | None = None) -> None:
        r2k = dict(DEFAULT_REPOS)
        if isinstance(extra, Mapping):
            for r, v in extra.items():
                k = v if isinstance(v, str) else (v.get("key") if isinstance(v, Mapping) else None)
                if isinstance(r, str) and _REPO_RE.fullmatch(r) and isinstance(k, str) and k.strip(): r2k[r] = k.strip()
        self.k, self.d = {k.upper(): r for r, k in r2k.items()}, {r.replace("/", "-").lower(): r for r in r2k}
        self.s = {**self.d, **{r.split("/", 1)[1].lower(): r for r in r2k}}


def _canonical_subject(raw_id: str, repos: _RepoIndex, pr_to_ticket: Mapping[tuple[str, int], int]) -> tuple[str, dict[str, Any]]:
    if m := _MERGE_HOLD_SUBJ_RE.fullmatch(raw_id): return f"merge-hold:{m.group(1)}#{int(m.group(2))}", {"category": "merge_hold", "repo": m.group(1), "pr": int(m.group(2)), "default": "hold"}
    if m := _MERGE_HOLD_ID_RE.fullmatch(raw_id):
        repo, pr = repos.k.get(m.group(2).upper()), int(m.group(3))
        return (f"merge-hold:{repo}#{pr}" if repo else raw_id), {"category": "merge_hold", **({"repo": repo} if repo else {}), "pr": pr, "reason": m.group(1), "default": "hold"}
    if m := _ROUND_CAP_ID_RE.fullmatch(raw_id):
        repo, pr = repos.d.get(m.group(1).lower()), int(m.group(2))
        return (f"round-cap:{repo}#{pr}" if repo else raw_id), {"category": "round_cap", **({"repo": repo} if repo else {}), "pr": pr, "default": "hold"}
    if m := _SHORT_TK_RE.fullmatch(raw_id):
        pfx, cat = ("partial", "partial_ticket") if m.group(1) == "partial" else ("close-failed", "close_failed")
        repo, tk, pr = repos.s.get(m.group(2).lower()), int(m.group(3)), int(m.group(4))
        return (f"{pfx}:{repo}#{tk}" if repo else raw_id), {"category": cat, **({"repo": repo} if repo else {}), "ticket": tk, "pr": pr, "default": "keep open"}
    if m := _LANE_PR_RE.fullmatch(raw_id):
        kind, repo, pr = m.group(1), repos.k.get(m.group(2).upper()), int(m.group(3))
        cat, extra = ("close_failed", {}) if kind == "close-failed" else ("merge_hold", {"unreviewed": True})
        if repo is None: return raw_id, {"category": cat, "pr": pr, "default": "keep open", **extra}
        tk = pr_to_ticket.get((repo, pr))
        return (f"{kind}:{repo}#{tk}" if tk is not None else f"{kind}:{repo}#pr-{pr}"), {"category": cat, "repo": repo, "ticket": tk, "pr": pr, "default": "keep open", **extra}
    if m := _PROMOTE_CLICK_RE.fullmatch(raw_id): return f"promote-click:{m.group(1)}", {"category": "promote_click", "experiment": m.group(1)}
    if m := _AUTOCONTINUE_RE.fullmatch(raw_id):
        parts = [p.strip() for p in m.group(1).split(",") if p.strip().startswith("waiting=")]
        return ("autocontinue-stuck:" + ",".join(parts)) if parts else "autocontinue-stuck", {"category": "merge_hold", "default": "hold"}
    return raw_id, {}


def _parse_event(raw: Any) -> tuple[str | None, Mapping[str, Any], tuple[Any, ...], str | None]:
    if not isinstance(raw, Mapping): return None, {}, (), "not_a_mapping"
    if (ev := _nonempty(raw.get("event"))) is None: return None, {}, (), "missing_event"
    if (ts := 0.0 if raw.get("ts") is None else _finite(raw.get("ts"))) is None or ts < 0: return ev, {}, (), "bad_ts"
    if (raw_data := raw.get("data")) is not None and not isinstance(raw_data, Mapping): return ev, {}, (), "bad_data"
    d: Mapping[str, Any] = raw_data or {}
    if ev not in _KNOWN_EVENTS: return ev, d, (), "unknown_event"
    item, repo, head, actor = raw.get("item"), raw.get("repo"), raw.get("head"), raw.get("actor")
    if isinstance(item, bool) or (item is not None and not isinstance(item, (int, str))): return ev, d, (), "bad_item"
    if repo is not None and not isinstance(repo, str): return ev, d, (), "bad_repo"
    if head is not None and not isinstance(head, str): return ev, d, (), "bad_head"
    (pr, pr_ok), (tk, tk_ok) = _pos_int(raw.get("pr")), _pos_int(raw.get("ticket"), True)
    if not pr_ok or not tk_ok: return ev, d, (), "bad_target_id"
    repo, head, kind, item_s, subj = repo or None, head or None, (raw.get("kind") if isinstance(raw.get("kind"), str) else None), (item if isinstance(item, str) else None), None
    if (ev in ("merge_held", "merge_hold", "round_cap", "gate_cap_waived", "round_cap_extended") and (not repo or pr is None)) or (ev in ("partial_merged", "close_failed") and (not repo or tk is None)): return ev, d, (), "missing_required_fields"
    if ev in ("alarm_raised", "alarm_withdrawn") and (subj := _nonempty(d.get("alarm"))) is None: return ev, d, (), "missing_alarm_id"
    if ev in ("approval_wait_started", "approval_wait_ended") and (subj := _nonempty(d.get("wait_id") or item_s)) is None: return ev, d, (), "missing_wait_id"
    if ev == "board_cli":
        cd, verb = d.get("card"), d.get("verb")
        if not isinstance(verb, str) or verb not in ("raise", "remove", "patch") or (subj := _nonempty(d.get("id"))) is None or (cd is not None and not isinstance(cd, Mapping)) or (isinstance(cd, Mapping) and _bad_card_fields(cd)): return ev, d, (), "bad_board_cli"
    elif ev == "decision" and ((subj := _nonempty(d.get("subject"))) is None or _nonempty(d.get("answer")) is None): return ev, d, (), "bad_decision_payload"
    elif ev in ("decision_answered", "decision_cleared", "decision_expired", "decision_queue_cleared", "decision_queued", "decision_raised"):
        if (subj := _nonempty(d.get("subject") or item_s)) is None: return ev, d, (), "missing_subject"
        if (ev == "decision_answered" and _nonempty(d.get("answer")) is None and not (d.get("answer") is None and actor == "coordq")) or (ev in ("decision_queued", "decision_raised") and (_bad_card_fields(d) or any(d.get(k) is not None and not isinstance(d.get(k), str) for k in ("title", "default")) or (ev == "decision_raised" and d.get("category") is not None and _norm_cat(d["category"]) not in _IRREVERSIBLE_CATS))): return ev, d, (), "bad_decision_payload"
    return ev, d, (ts, repo, pr, tk, head, kind, subj), None


def _default_copy(cid: str, cat: str, repo: str | None, tk: int | None, pr: int | None, prs: tuple[int, ...], head: str | None, reason: str | None) -> tuple[str, str]:
    short, pr_list = (head or "")[:8] or "unknown", ", ".join(f"#{n}" for n in prs) if prs else (f"#{pr}" if pr is not None else "")
    if cat == "merge_hold":
        if cid.startswith("merged-unreviewed:") and repo: return f"{f'{repo}#{tk}' if tk is not None else f'{repo} {pr_list}'} merged without a recorded gate PASS ({pr_list}): verify and close or follow up.", "Ticket stays open until a reviewed merge or explicit decision closes it."
        return f"Merge hold for {repo}#{pr} ({reason or 'held'}): merge, hold, or close.", f"Auto-merge stopped on head {short} because of {reason or 'held'}."
    if cat == "round_cap": return f"Gate round cap reached on {repo}#{pr}: bring a design note, waive cap, or re-cut.", f"Stopped automatic fix rounds on head {short} after hitting the convergence cap."
    if cat == "partial_ticket": return f"{repo}#{tk} merged partially in {pr_list}: cut the remaining work into its own ticket.", "Partial pull requests keep the parent ticket open until the remaining scope is cut or closed."
    if cat == "close_failed": return f"{f'{repo}#{tk}' if tk is not None else f'{repo}#{pr}'} close checklist failed after {pr_list or 'merge'}: review and close.", f"Close check failed{f' ({reason})' if reason else ''}; the ticket remains open."
    if cat == "promote_click": return f"Gate experiment {cid.split(':', 1)[-1]} won and awaits promotion approval.", "Gate-side experiments never auto-promote without an explicit click."
    return f"Decision required: {cid}", "Irreversible decision awaiting resolution."


class _Tracker:
    def __init__(self, repos: _RepoIndex) -> None:
        self.repos, self.open_cards, self.settled = repos, {}, {}
        self.recorded_raises, self.recorded_answers, self.withdrawn, self.deduped = set(), set(), [], []
        self.pr_to_ticket, self.head_verdict, self.pr_head, self.pr_heads_seen = {}, {}, {}, {}
        self.closed_tickets, self.settled_prs, self.partial_prs = set(), set(), set()

    def expire_due(self, at_ts: float) -> None:
        for dl, cid in sorted((float(r["deadline"]), k) for k, r in self.open_cards.items() if r.get("deadline") is not None and r.get("default") and at_ts >= float(r["deadline"])):
            if (rec := self.open_cards.get(cid)) is not None: self.withdraw(cid, "expired", dl, answer=rec["default"], by="default", remember_settled=True)

    def _merge_pr_fallback(self, prefix: str, repo: str, pr: int, tk: int) -> None:
        old_cid, new_cid = f"{prefix}:{repo}#pr-{pr}", f"{prefix}:{repo}#{tk}"
        if old_cid in self.settled and new_cid not in self.settled: self.settled[new_cid] = self.settled[old_cid]
        if old_cid in self.recorded_raises: self.recorded_raises.discard(old_cid); self.recorded_raises.add(new_cid)
        if old_cid in self.recorded_answers: self.recorded_answers.add(new_cid)
        if (old := self.open_cards.pop(old_cid, None)) is None: return
        if (repo, tk) in self.closed_tickets: self.withdrawn.append(Withdrawal(new_cid, "moot_ticket_closed", old["since_ts"])); return
        if new_cid in self.settled and self.settled[new_cid][0] in ("answered", "cleared", "expired"): self.deduped.append({"id": new_cid, "legacy_id": old_cid, "reason": f"already_{self.settled[new_cid][0]}"}); return
        if new_cid in self.open_cards: self._absorb(self.open_cards[new_cid], old, "duplicate_ticket_coalesce")
        else: old["id"], old["ticket"] = new_cid, tk; self.open_cards[new_cid] = old

    def _absorb(self, dst: dict[str, Any], src: Mapping[str, Any], why: str) -> None:
        self.deduped.append({"id": dst["id"], "legacy_id": src.get("legacy_id") or src.get("id"), "reason": why})
        dst["prs"].extend(n for n in [*src["prs"], *([src["pr"]] if src.get("pr") is not None else [])] if n not in dst["prs"])
        if src.get("head"): dst["head"] = src["head"]
        dst["legacy_ids"].extend(l for l in src["legacy_ids"] if l != dst["id"] and l not in dst["legacy_ids"])
        dst["alarm_contributors"].update(src["alarm_contributors"])
        for f in ("title", "why", "default", "deadline", "options", "reason"):
            if src.get(f) and (not dst.get(f) or (f in ("deadline", "options", "title", "why") and src.get("_explicit_copy"))): dst[f] = src[f]

    def open_or_dedup(self, cid: str, cat: str, ts: float, **kw: Any) -> None:
        repo, tk, pr, legacy_id = kw.get("repo"), kw.get("tk"), kw.get("pr"), kw.get("legacy_id")
        is_tk = cat in ("partial_ticket", "close_failed") or cid.startswith("merged-unreviewed:")
        if is_tk and repo and tk is not None and (repo, tk) in self.closed_tickets: self.deduped.append({"id": cid, "legacy_id": legacy_id, "reason": "already_moot_ticket_closed"}); return
        if not is_tk and cat in ("merge_hold", "round_cap") and repo and pr is not None and (repo, pr) in self.settled_prs: self.deduped.append({"id": cid, "legacy_id": legacy_id, "reason": "already_moot_pr_settled"}); return
        if cid in self.settled:
            if kw.get("reopen"): self.settled.pop(cid, None); self.recorded_raises.discard(cid); self.recorded_answers.discard(cid)
            elif (s_rsn := self.settled[cid][0]) in ("answered", "cleared", "expired"): self.deduped.append({"id": cid, "legacy_id": legacy_id, "reason": f"already_{s_rsn}"}); return
        if kw.get("recorded_raise"): self.recorded_raises.add(cid)
        fields = {**{k: kw.get(k) for k in ("pr", "head", "title", "why", "default", "deadline", "reason")}, "prs": [pr] if pr is not None else [], "options": kw.get("options") or (),
                  "legacy_ids": [legacy_id] if legacy_id and legacy_id != cid else [], "alarm_contributors": {kw["alarm_contributor"]} if kw.get("alarm_contributor") else set()}
        if cid in self.open_cards: self._absorb(self.open_cards[cid], {**fields, "legacy_id": legacy_id, "_explicit_copy": bool(fields["title"] or fields["why"])}, "duplicate_open"); return
        board, owner = _board_and_owner(cid, repo, kw.get("owner"), legacy_id)
        self.open_cards[cid] = {**fields, "id": cid, "category": _safe_cat(cat), "board": board, "owner": owner, "group": kw.get("group") or "Coordinator", "repo": repo, "ticket": tk, "since_ts": ts}

    def open_subject(self, subj: str, ts: float, *, cat_hint: Any = None, fallback_cat: str = "action", require_hint: bool = False, use_hint_reason: bool = False, **kw: Any) -> None:
        cid, h = _canonical_subject(subj, self.repos, self.pr_to_ticket)
        if require_hint and not h: return
        repo_v, tk_v, pr_v, def_v = kw.pop("repo", None), kw.pop("tk", None), kw.pop("pr", None), kw.pop("default", None)
        self.open_or_dedup(cid, h.get("category") or _safe_cat(cat_hint, fallback_cat), ts, repo=repo_v or h.get("repo"), tk=tk_v if tk_v is not None else h.get("ticket"), pr=pr_v if pr_v is not None else h.get("pr"), default=def_v or h.get("default"), reason=h.get("reason") if use_hint_reason else None, legacy_id=subj, **kw)

    def withdraw(self, cid: str, reason: str, ts: float, *, answer: str | None = None, by: str | None = None, remember_settled: bool = False, clear_settled: bool = False, recorded_answer: bool = False) -> None:
        if clear_settled: self.settled.pop(cid, None); self.recorded_raises.discard(cid); self.recorded_answers.discard(cid)
        already_expired = cid in self.settled and self.settled[cid][0] == "expired"
        if remember_settled and not already_expired: self.settled[cid] = (reason, ts)
        if recorded_answer and (not already_expired or by == "default"): self.recorded_answers.add(cid)
        if cid in self.open_cards: self.open_cards.pop(cid); self.recorded_raises.discard(cid); self.withdrawn.append(Withdrawal(cid, reason, ts, answer=answer, by=by))

    def withdraw_alarm(self, cid: str, aid: str, reason: str, ts: float, pr: int | None = None) -> None:
        if (rec := self.open_cards.get(cid)) is None: return
        if aid in rec["alarm_contributors"]:
            rec["alarm_contributors"].discard(aid)
            if aid in rec["legacy_ids"]: rec["legacy_ids"].remove(aid)
            if pr is not None and pr in rec["prs"] and len(rec["prs"]) > 1: rec["prs"] = [p for p in rec["prs"] if p != pr]
            if rec["alarm_contributors"]: return
        self.withdraw(cid, reason, ts)

    def withdraw_pr(self, repo: str, pr: int, reason: str, ts: float) -> None:
        for cid in (f"merge-hold:{repo}#{pr}", f"round-cap:{repo}#{pr}", *[c for c, r in list(self.open_cards.items()) if r.get("repo") == repo and r.get("pr") == pr and r.get("category") in ("merge_hold", "round_cap") and not c.startswith("merged-unreviewed:")]): self.withdraw(cid, reason, ts)

    def withdraw_ticket(self, repo: str, tk: int, reason: str, ts: float) -> None:
        for cid in (f"partial:{repo}#{tk}", f"close-failed:{repo}#{tk}", f"merged-unreviewed:{repo}#{tk}", *[c for c, r in list(self.open_cards.items()) if r.get("repo") == repo and r.get("ticket") == tk and (r.get("category") in ("partial_ticket", "close_failed") or c.startswith("merged-unreviewed:"))]): self.withdraw(cid, reason, ts)

    def finalize(self, now: float | None, board_filter: str | None, unk: list[dict[str, Any]]) -> AskState:
        if now is not None: self.expire_due(now)
        built: list[Card] = []; ev_out: list[dict[str, Any]] = []
        for cid in sorted(self.open_cards, key=lambda k: (self.open_cards[k]["since_ts"], k)):
            r = self.open_cards[cid]; prs = tuple(sorted(set(r["prs"])))
            d_title, d_why = _default_copy(cid, r["category"], r["repo"], r["ticket"], r["pr"], prs, r["head"], r.get("reason"))
            card = Card(cid, r["category"], r["board"], r["owner"], r["title"] or d_title, r["why"] or d_why, r["group"], "action", r["repo"], r["ticket"], r["pr"], prs, r["head"], r["default"], r["deadline"], tuple(r["options"] or ()), tuple(r["legacy_ids"]), r["since_ts"])
            if board_filter is None or card.board == board_filter:
                built.append(card)
                if cid not in self.recorded_raises: ev_out.append(raise_event(card, ts=r["since_ts"]))
        ev_out.extend(answer_event(w.id, w.answer, by=w.by or ("default" if w.reason == "expired" else "shyam"), source="ask", ts=w.ts) for w in self.withdrawn if w.reason in ("answered", "expired") and w.answer is not None and w.id not in self.recorded_answers)
        return AskState(tuple(built), MappingProxyType({"decisions": tuple(c for c in built if c.board == "decisions"), "owner": tuple(c for c in built if c.board == "owner")}), tuple(self.withdrawn), tuple(self.deduped), tuple(ev_out), tuple(unk))


def _apply_events(events: Iterable[Any], repos: _RepoIndex, now: float | None, board_filter: str | None, initial_unk: Iterable[dict[str, Any]] = ()) -> AskState:
    tr, unk = _Tracker(repos), list(initial_unk)
    for idx, raw in enumerate(events):
        ev, d, meta, err = _parse_event(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); continue
        ts, repo, pr, tk, head, kind, subj = meta
        if ts > 0: tr.expire_due(ts)
        if repo and pr is not None and tk is not None:
            tr.pr_to_ticket[(repo, pr)] = tk; tr._merge_pr_fallback("close-failed", repo, pr, tk); tr._merge_pr_fallback("merged-unreviewed", repo, pr, tk)
        if repo and pr is not None and head and ev in _HEAD_TRACK_EVS:
            seen, prev_h = tr.pr_heads_seen.setdefault((repo, pr), set()), tr.pr_head.get((repo, pr))
            if head not in seen or ev in ("pr_opened", "pr_updated"):
                if prev_h and prev_h != head:
                    mh_cid = f"merge-hold:{repo}#{pr}"
                    if mh_cid in tr.open_cards and tr.open_cards[mh_cid].get("head") == prev_h: tr.withdraw(mh_cid, "moot_head_changed", ts, clear_settled=True)
                    else: tr.settled.pop(mh_cid, None)
                tr.pr_head[(repo, pr)] = head; seen.add(head)
        if ev in _VERDICT_EVS and kind != "prereview" and repo and pr is not None:
            v, cur_h = (d["verdict"].upper() if isinstance(d.get("verdict"), str) else ""), tr.pr_head.get((repo, pr))
            if head and v: tr.head_verdict[(repo, pr, head)] = v
            if v == "PASS" and (rc := tr.open_cards.get(f"round-cap:{repo}#{pr}")) is not None and (not head or not rc.get("head") or rc["head"] == head or head == cur_h): tr.withdraw(f"round-cap:{repo}#{pr}", "moot_gate_pass", ts, clear_settled=True)
            elif v == "SPLIT" and (not head or not cur_h or head == cur_h): tr.open_or_dedup(f"merge-hold:{repo}#{pr}", "merge_hold", ts, repo=repo, tk=tk, pr=pr, head=head, reason="split", **_CARD_DEFAULTS["merge_hold"])
        elif ev in _MERGED_EVS and repo and pr is not None:
            tr.settled_prs.add((repo, pr)); tr.withdraw_pr(repo, pr, "moot_merged", ts)
            if ev == "partial_merged":
                tr.partial_prs.add((repo, pr))
                if tk is not None:
                    if (unrev := f"merged-unreviewed:{repo}#{tk}") in tr.open_cards and pr in tr.open_cards[unrev]["prs"]:
                        tr.open_cards[unrev]["prs"] = [p for p in tr.open_cards[unrev]["prs"] if p != pr]
                        if not tr.open_cards[unrev]["prs"]: tr.withdraw(unrev, "superseded", ts)
                    tr.open_or_dedup(f"partial:{repo}#{tk}", "partial_ticket", ts, repo=repo, tk=tk, pr=pr, head=head, **_CARD_DEFAULTS["partial_ticket"])
            elif tk is not None:
                v_ev = d["verdict"].upper() if isinstance(d.get("verdict"), str) else ""
                if v_ev != "PASS" and (tr.head_verdict.get((repo, pr, head), "") if head else "") != "PASS" and (repo, pr) not in tr.partial_prs:
                    tr.open_or_dedup(f"merged-unreviewed:{repo}#{tk}", "merge_hold", ts, repo=repo, tk=tk, pr=pr, head=head, default="keep open", reason=f"merged with verdict {v_ev or 'none'}")
        elif ev == "pr_closed" and repo and pr is not None: tr.settled_prs.add((repo, pr)); tr.withdraw_pr(repo, pr, "moot_closed", ts)
        elif ev in _TICKET_CLOSED_EVS and repo and tk is not None: tr.closed_tickets.add((repo, tk)); tr.withdraw_ticket(repo, tk, "moot_ticket_closed", ts)
        elif ev in ("merge_held", "merge_hold") and repo and pr is not None:
            if (rsn := _nonempty(d.get("reason")) or "held").lower() != "head moved": tr.open_or_dedup(f"merge-hold:{repo}#{pr}", "merge_hold", ts, repo=repo, tk=tk, pr=pr, head=head, reason=rsn, **_CARD_DEFAULTS["merge_hold"])
        elif ev == "round_cap" and repo and pr is not None: tr.open_or_dedup(f"round-cap:{repo}#{pr}", "round_cap", ts, repo=repo, tk=tk, pr=pr, head=head, **_CARD_DEFAULTS["round_cap"])
        elif ev in ("gate_cap_waived", "round_cap_extended", "recut") and repo and pr is not None: tr.withdraw(f"round-cap:{repo}#{pr}", "moot_recut" if ev == "recut" else "moot_waived", ts, clear_settled=True)
        elif ev == "close_failed" and repo and tk is not None: tr.open_or_dedup(f"close-failed:{repo}#{tk}", "close_failed", ts, repo=repo, tk=tk, pr=pr, head=head, default="keep open", reason=_nonempty(d.get("check")))
        elif ev == "experiment_needs_click" and (exp := _nonempty(d.get("experiment"))): tr.open_or_dedup(f"promote-click:{exp}", "promote_click", ts, default="leave")
        elif ev in ("experiment_promoted", "experiment_undone") and (exp := _nonempty(d.get("experiment"))): tr.withdraw(f"promote-click:{exp}", "moot_experiment_settled", ts)
        elif ev in ("decision_queued", "decision_raised") and _is_eligible_subject(subj): tr.open_subject(subj, ts, cat_hint=d.get("category") or kind, use_hint_reason=True, repo=repo, tk=tk, pr=pr, head=head, reopen=bool(d.get("reopen")), recorded_raise=(ev == "decision_raised"), **_card_kw(d))
        elif ev in ("decision", "decision_answered", "decision_cleared", "decision_expired", "decision_queue_cleared"): tr.withdraw(_canonical_subject(subj, repos, tr.pr_to_ticket)[0], "answered" if ev in ("decision", "decision_answered") else ("expired" if ev == "decision_expired" else "cleared"), ts, answer=_nonempty(d.get("answer")), by=_nonempty(d.get("by")), remember_settled=True, recorded_answer=(ev in ("decision", "decision_answered")))
        elif ev == "approval_wait_started" and _is_eligible_subject(subj): tr.open_subject(subj, ts, fallback_cat="approval", title=_nonempty(d.get("title")) or f"Approval needed: {subj}", why=_nonempty(d.get("why")) or "Waiting for explicit approval.", default="hold", options=("approve", "hold", "close"), owner=_nonempty(d.get("owner")) or "shyam")
        elif ev == "approval_wait_ended": tr.withdraw(_canonical_subject(subj, repos, tr.pr_to_ticket)[0], "answered", ts, remember_settled=True, recorded_answer=True)
        elif ev in ("alarm_raised", "alarm_withdrawn") and _is_eligible_subject(subj):
            if ev == "alarm_withdrawn": cid, h = _canonical_subject(subj, repos, tr.pr_to_ticket); tr.withdraw_alarm(cid, subj, _nonempty(d.get("reason")) or "healed", ts, h.get("pr"))
            else: tr.open_subject(subj, ts, require_hint=True, use_hint_reason=True, group=_nonempty(d.get("group")), alarm_contributor=subj)
        elif ev == "board_cli" and _is_eligible_subject(subj):
            verb, cd, cid = d["verb"], (d["card"] if isinstance(d.get("card"), Mapping) else {}), _canonical_subject(subj, repos, tr.pr_to_ticket)[0]
            if verb == "remove": tr.withdraw(cid, "cleared", ts, remember_settled=True)
            elif verb == "raise" and str(cd.get("kind") or "").lower() != "info": tr.open_subject(subj, ts, cat_hint=cd.get("category"), reopen=(cid in tr.settled and tr.settled[cid][0] == "cleared"), **_card_kw(cd))
            elif verb == "patch" and cid in tr.open_cards:
                if str(cd.get("kind") or "").lower() == "info": tr.withdraw(cid, "changed_to_info", ts); continue
                rec = tr.open_cards[cid]
                if "options" in cd: rec["options"] = _norm_options(cd.get("options"))[0] or ()
                if "deadline" in cd: rec["deadline"] = _finite(cd.get("deadline"))
                if (new_owner := _nonempty(cd.get("owner"))) is not None: rec["board"], rec["owner"] = _board_and_owner(cid, rec.get("repo"), new_owner, subj)
                rec.update({f: v for f in ("title", "why", "group", "default") if (v := _nonempty(cd.get(f))) is not None})
    return tr.finalize(now, board_filter, unk)


def _apply_journal_state(st: Any, repos: _RepoIndex, now: float | None, board_filter: str | None) -> AskState:
    tr, unk = _Tracker(repos), list(getattr(st, "unknown", ()))
    tr.closed_tickets.update(k for k, tv in (getattr(st, "tickets", {}) or {}).items() if getattr(tv, "stage", None) in ("closed", "abandoned"))
    tr.settled_prs.update((getattr(st, "closed_prs", {}) or {}).keys())
    for (repo, pr), pv in (getattr(st, "merged_prs", {}) or {}).items():
        tr.settled_prs.add((repo, pr))
        if (tk := getattr(pv, "ticket", None)) is not None:
            tr.pr_to_ticket[(repo, pr)], mts = tk, float(getattr(pv, "merged_ts", 0.0) or 0.0)
            if getattr(pv, "partial", False): tr.open_or_dedup(f"partial:{repo}#{tk}", "partial_ticket", mts, repo=repo, tk=tk, pr=pr, head=getattr(pv, "head", None), **_CARD_DEFAULTS["partial_ticket"])
            elif getattr(pv, "gate", None) != "PASS": tr.open_or_dedup(f"merged-unreviewed:{repo}#{tk}", "merge_hold", mts, repo=repo, tk=tk, pr=pr, head=getattr(pv, "head", None), default="keep open")
    for (repo, pr), pv in (getattr(st, "open_prs", {}) or {}).items():
        tk, head, ts = getattr(pv, "ticket", None), getattr(pv, "head", None), float(getattr(pv, "last_ts", 0.0) or 0.0)
        if tk is not None: tr.pr_to_ticket[(repo, pr)] = tk
        if (hr := _nonempty(getattr(pv, "held_reason", None))) and hr.lower() != "head moved": tr.open_or_dedup(f"merge-hold:{repo}#{pr}", "merge_hold", ts, repo=repo, tk=tk, pr=pr, head=head, reason=hr, **_CARD_DEFAULTS["merge_hold"])
        if getattr(pv, "round_cap", False): tr.open_or_dedup(f"round-cap:{repo}#{pr}", "round_cap", ts, repo=repo, tk=tk, pr=pr, head=head, **_CARD_DEFAULTS["round_cap"])
    for subj, dv in (getattr(st, "decisions", {}) or {}).items():
        if not isinstance(subj, str) or not _is_eligible_subject(subj.strip()): continue
        status = getattr(dv, "status", "pending")
        if status in ("answered", "cleared", "expired"): tr.withdraw(_canonical_subject(subj, repos, tr.pr_to_ticket)[0], status, float(getattr(dv, "resolved_ts", 0.0) or 0.0), answer=getattr(dv, "answer", None), by=getattr(dv, "by", None), remember_settled=True, recorded_answer=(status == "answered"))
        elif status == "pending": tr.open_subject(subj, float(getattr(dv, "since_ts", 0.0) or 0.0), title=getattr(dv, "title", None), default=getattr(dv, "default", None), deadline=getattr(dv, "deadline", None), owner=getattr(dv, "owner", None))
    return tr.finalize(now, board_filter, unk)


def raise_event(card: Card | Mapping[str, Any], *, actor: str = "ask", ts: float = 0.0) -> dict[str, Any]:
    cid, ts_num = (_nonempty(card["id"]) if isinstance(card, Mapping) else None), _finite(ts)
    if cid is None or ts_num is None or ts_num < 0: raise ValueError("valid card id and non-negative finite ts required")
    cat = _safe_cat(card.get("category"))
    data: dict[str, Any] = {"subject": cid, "category": cat, "board": card.get("board") or "decisions", "owner": card.get("owner") or "shyam", "title": card.get("title") or cid, "why": card.get("why") or "", **{f: card[f] for f in ("default", "deadline") if card.get(f) is not None}}
    if card.get("options"): data["options"] = list(card["options"])
    return {"v": 1, "ts": ts_num, "event": "decision_raised", "actor": actor, "repo": card.get("repo"), "ticket": card.get("ticket"), "pr": card.get("pr"), "head": card.get("head"), "item": cid, "kind": cat, "data": data}


def answer_event(subject: str, answer: str, *, by: str = "shyam", source: str = "board", actor: str = "ask", ts: float = 0.0) -> dict[str, Any]:
    subj, ans, who, src, ts_num = _nonempty(subject), _nonempty(answer), _nonempty(by), _nonempty(source), _finite(ts)
    if not subj or not ans or not who or not src or ts_num is None or ts_num < 0: raise ValueError("subject, answer, by, source must be non-empty and ts non-negative finite")
    return {"v": 1, "ts": ts_num, "event": "decision_answered", "actor": actor, "item": subj, "data": {"subject": subj, "answer": ans, "by": who, "source": src}}


def _empty_error(reason: str) -> AskState:
    return AskState((), MappingProxyType({"decisions": (), "owner": ()}), (), (), (), ({"index": None, "event": None, "reason": reason},))


def evaluate(state: Any, *, now: float | None = None, board: str | None = None) -> AskState:
    eff_now = _finite(now) if now is not None else None
    if now is not None and eff_now is None: return _empty_error("bad_now")
    if board is not None and board not in ("decisions", "owner"): return _empty_error("bad_board")
    if isinstance(state, (str, bytes)): return _empty_error("bad_state")
    if isinstance(state, Mapping):
        if "now" in state and eff_now is None and state["now"] is not None and (eff_now := _finite(state["now"])) is None: return _empty_error("bad_now")
        raw_evs, extra_r = (state.get("events") if "events" in state else state.get("rows")), (state["repos"] if isinstance(state.get("repos"), Mapping) else None)
    elif hasattr(state, "events"): raw_evs, extra_r = state.events, getattr(state, "repos", None)
    elif all(hasattr(state, a) for a in ("open_prs", "merged_prs", "tickets", "decisions")): return _apply_journal_state(state, _RepoIndex(getattr(state, "repos", None)), eff_now, board)
    elif isinstance(state, Iterable): raw_evs, extra_r = state, None
    else: return _empty_error("bad_state")
    if raw_evs is None or isinstance(raw_evs, (str, bytes, Mapping)) or not isinstance(raw_evs, Iterable): return _empty_error("bad_state")
    return _apply_events(raw_evs, _RepoIndex(extra_r), eff_now, board, getattr(raw_evs, "unknown", ()))


def cards(state: Any, *, now: float | None = None, board: str | None = None, unknown: list[dict[str, Any]] | None = None) -> CardList:
    res = evaluate(state, now=now, board=board)
    if unknown is not None: unknown.extend(res.unknown)
    return CardList(res)
