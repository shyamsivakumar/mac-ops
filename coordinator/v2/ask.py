"""Pure board decision cards from journal state alone (Harness v2 FR8)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
import math
import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

DEFAULT_REPOS: Mapping[str, str] = MappingProxyType({
    "shyamsivakumar/mac-ops": "MO", "shyamsivakumar/alpha-agent": "AT",
    "shyamsivakumar/strategy-replay-workbench": "SRW", "shyamsivakumar/tunerise": "TNR",
    "shyamsivakumar/sams-llm-wiki": "LMW", "shyamsivakumar/scrapers": "SCR",
    "shyamsivakumar/scripture-scroll": "STS", "shyamsivakumar/CineJar": "JAR",
    "shyamsivakumar/fantasy-football-toolkit": "FFBT", "shyamsivakumar/openscan": "OPN",
    "shyamsivakumar/recoup": "RCP", "shyamsivakumar/catalouge": "CTL", "digitized/Concerning": "NING",
})
OWNER_REPO, OWNER_SESSION = "shyamsivakumar/mac-ops", "t1j"
_OWNER_ID_RE = re.compile(
    r"factory-zero-merge|factory-overnight-stall|factory-watchdog|harness-install-mismatch|partial-mac-ops-\d+-\d+"
    r"|lane-gate-rounds-shyamsivakumar-mac-ops-\d+|close-check-mac-ops-\d+-\d+|.+-MO-\d+|overnight-selftest"
    r"|learner-fast-speed|lane-fix-idle-.+|lane-repo-access-.+"
)
_OP_ALARM_RE = re.compile(
    r"^(?:factory-overnight-stall|factory-zero-merge|factory-watchdog|tick-dead|harness-watchdog-stale"
    r"|harness-install-mismatch|overnight-selftest|learner-fast-speed|herdr-build-.+|proof-.+|recut-.+"
    r"|dead-run-.+|judge-canary-.+|dirty-primary-.+|lane-fix-idle-.+|merge-pass-stuck-.+|lane-repo-access-.+|promoted-.+)$"
)
_MERGE_HOLD_ID_RE = re.compile(r"^(prompt-merge|manual-merge|closed-not-planned|lane-gate-split|base-moved)-([A-Za-z0-9]+)-(\d+)$")
_MERGE_HOLD_SUBJ_RE = re.compile(r"^merge_hold:([^#:\s]+)#(\d+)$")
_ROUND_CAP_ID_RE = re.compile(r"^(?:lane-gate-rounds|design-note)-(.+)-(\d+)$")
_PARTIAL_ID_RE = re.compile(r"^partial-([A-Za-z0-9_.-]+)-(\d+)-(\d+)$")
_CLOSE_CHECK_RE = re.compile(r"^close-check-([A-Za-z0-9_.-]+)-(\d+)-(\d+)$")
_CLOSE_FAILED_RE = re.compile(r"^lane-close-failed-([A-Za-z0-9]+)-(\d+)$")
_UNREVIEWED_RE = re.compile(r"^lane-merged-unreviewed-([A-Za-z0-9]+)-(\d+)$")
_PROMOTE_CLICK_RE = re.compile(r"^promote-click-(.+)$")
_AUTOCONTINUE_RE = re.compile(r"^autocontinue-stuck:(.+)$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_IRREVERSIBLE_CATS = frozenset(
    "merge_hold round_cap partial_ticket close_failed promote_click spend permissions delete_data "
    "merge_authority deny_rules force_push ascend approval action".split()
)
_CAT_ALIASES: Mapping[str, str] = MappingProxyType(
    {"merge_holds": "merge_hold", "deleting_data": "delete_data", "permission": "permissions", "deny_rule": "deny_rules"}
)
_MERGED_EVS = frozenset(("merged", "merged_outside_lane", "partial_merged"))
_TICKET_CLOSED_EVS = frozenset(("ticket_closed", "issue_already_closed", "ticket_abandoned"))
_VERDICT_EVS = frozenset(("gate_verdict", "gate", "review"))
_HEAD_AUTHORITATIVE_EVS = frozenset(("pr_opened", "pr_updated"))
_HEAD_TRACK_EVS = frozenset(("pr_opened", "pr_updated", "gate_queued", "gate_verdict", "gate", "review", "merge_held", "merge_hold", "round_cap"))
_KNOWN_EVENTS: frozenset[str] = frozenset((
    "launch_deferred resend_no_thread "  # old-harness kinds added 2026-12-07; recorded, never acted on
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned "
    "attempt_ended attempt_started auto_release_blocked auto_release_config_error auto_release_preflight_failed "
    "auto_release_reconciled auto_release_reported auto_release_rollback_started auto_release_skipped "
    "auto_release_started auto_release_verified auto_revert background_wake_resend backstop_catch "
    "board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned close_failed "
    "conflict_sent dead_run_reported decision decision_answered decision_cleared decision_expired "
    "decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_shown "
    "dispatch_overrun dropped enqueued experiment_needs_click experiment_promoted experiment_promotion_refused "
    "experiment_undone fix_idle fix_resent fix_sent fix_skipped_owned floor_topup gap gate_cap_waived gate_finding "
    "gate_finding_label gate_queued gate_score_dropped gate_skipped gate_verdict inbox_run_failed inbox_would_wake "
    "incident_filed incident_invalid incident_open_failed incident_oversize incident_poll_failed "
    "incident_reconcile_failed incident_reconciled incident_start_failed incident_started incident_state_unreadable "
    "install_verified issue_already_closed job_ended launch_failed launched learner_tick main_refresh_fetch_timeout "
    "merge_health_needs_review merge_health_probe merge_health_unreadable merge_held merge_intent merged "
    "merged_outside_lane older_heads partial_merged placement prereview_findings prereview_queued prereview_skipped "
    "proof_fetch_failed proof_rescoped proof_run provider_blocked provider_exhausted provider_probe_failed "
    "provider_rate_limited provider_unblocked queue_fallback recut refused resend reviewer_token_missing round_cap "
    "round_cap_extended route_observed rule_proposed run_early_end scope_checked scope_read_failed scope_to_builder "
    "slots stack_base_unreadable stack_prepared start_deferred thread_archived thread_ended ticket_abandoned "
    "ticket_closed ticket_opened ticket_started verdict_block_missing verify_fix_result wait_cycle_broken "
    "wait_source_unreadable worker_timeout claim_released gate review fix merge_hold pr_opened pr_updated pr_closed "
    "ticket_stage run_reaped decision_raised limit_learned start_refused"
).split())


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)): return None
    try: f = float(val)
    except OverflowError: return None
    return f if math.isfinite(f) else None

def _nonempty(val: Any) -> str | None:
    if not isinstance(val, str): return None
    s = val.strip()
    return s if s and "\x00" not in s else None

def _pos_int(val: Any, *, allow_digits: bool = False) -> tuple[int | None, bool]:
    if val is None: return None, True
    if isinstance(val, bool): return None, False
    if isinstance(val, int): return (val, True) if 0 < val <= 10**18 else (None, False)
    if allow_digits and isinstance(val, str) and len(val) <= 18 and val.isascii() and val.isdigit():
        num = int(val)
        return (num, True) if num > 0 else (None, False)
    return None, False

def _norm_cat(raw: Any) -> str | None:
    if (txt := _nonempty(raw)) is None: return None
    norm = re.sub(r"[\s-]+", "_", txt.lower())
    return _CAT_ALIASES.get(norm, norm)

def _safe_cat(raw: Any, fallback: str = "action") -> str:
    cat = _norm_cat(raw)
    return cat if cat in _IRREVERSIBLE_CATS else fallback

def _norm_options(raw: Any) -> tuple[tuple[str, ...] | None, bool]:
    if raw is None: return (), True
    if not isinstance(raw, (list, tuple)): return None, False
    out: list[str] = []
    for entry in raw:
        lbl = _nonempty(entry) if isinstance(entry, str) else (_nonempty(entry.get("label")) if isinstance(entry, Mapping) else None)
        if lbl is None: return None, False
        out.append(lbl)
    return tuple(out), True


@dataclass(frozen=True)
class Card(Mapping[str, Any]):
    """One open irreversible decision card that should exist on the board."""
    id: str; category: str; board: str; owner: str; title: str; why: str
    group: str = "Coordinator"; kind: str = "action"; repo: str | None = None
    ticket: int | None = None; pr: int | None = None; prs: tuple[int, ...] = ()
    head: str | None = None; default: str | None = None; deadline: float | None = None
    options: tuple[str, ...] = (); legacy_ids: tuple[str, ...] = (); since_ts: float = 0.0
    _KEYS = ("id", "category", "board", "owner", "group", "kind", "title", "why", "repo", "ticket", "pr", "prs", "head", "default", "deadline", "options", "legacy_ids", "since_ts")
    def __getitem__(self, key: str) -> Any:
        if key in self._KEYS: return getattr(self, key)
        raise KeyError(key)
    def __iter__(self) -> Iterator[str]: return iter(self._KEYS)
    def __len__(self) -> int: return len(self._KEYS)
    def to_board_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "group": self.group, "kind": self.kind, "title": self.title, "why": self.why}
        if self.board == "owner": out["owner"] = self.owner
        if self.default is not None: out["default"] = self.default
        if self.deadline is not None: out["deadline"] = self.deadline
        if self.options: out["options"] = [{"label": o} for o in self.options]
        return out

@dataclass(frozen=True)
class Withdrawal:
    id: str; reason: str; ts: float = 0.0; answer: str | None = None; by: str | None = None

@dataclass(frozen=True)
class AskState:
    cards: tuple[Card, ...]; by_board: Mapping[str, tuple[Card, ...]]; withdrawn: tuple[Withdrawal, ...]
    deduped: tuple[dict[str, Any], ...]; events: tuple[dict[str, Any], ...]; unknown: tuple[dict[str, Any], ...]

if TYPE_CHECKING:
    _CardTupleBase = tuple[Card, ...]
else:
    _CardTupleBase = tuple

class CardList(_CardTupleBase):
    """Tuple of open Cards carrying unknown/withdrawn/deduped/by_board metadata."""
    by_board: Mapping[str, tuple[Card, ...]]; withdrawn: tuple[Withdrawal, ...]
    deduped: tuple[dict[str, Any], ...]; events: tuple[dict[str, Any], ...]; unknown: tuple[dict[str, Any], ...]
    def __new__(cls, result: AskState) -> CardList:
        obj = super().__new__(cls, result.cards)
        obj.by_board, obj.withdrawn, obj.deduped, obj.events, obj.unknown = (
            result.by_board, result.withdrawn, result.deduped, result.events, result.unknown)
        return obj


class _RepoIndex:
    def __init__(self, extra: Mapping[str, Any] | None = None) -> None:
        r2k: dict[str, str] = dict(DEFAULT_REPOS)
        if isinstance(extra, Mapping):
            for repo, val in extra.items():
                if isinstance(repo, str) and _REPO_RE.fullmatch(repo):
                    k = val if isinstance(val, str) else (val.get("key") if isinstance(val, Mapping) else None)
                    if isinstance(k, str) and k.strip(): r2k[repo] = k.strip()
        self.key_to_repo = {k.upper(): r for r, k in r2k.items()}
        self.dashed_to_repo = {r.replace("/", "-").lower(): r for r in r2k}
        self.short_to_repo = {r.split("/", 1)[1].lower(): r for r in r2k}
    def by_key(self, key: str) -> str | None: return self.key_to_repo.get(key.upper())
    def by_dashed(self, dashed: str) -> str | None: return self.dashed_to_repo.get(dashed.lower())
    def by_short(self, short: str) -> str | None: return self.short_to_repo.get(short.lower()) or self.dashed_to_repo.get(short.lower())


def _board_and_owner(cid: str, repo: str | None, explicit_owner: str | None = None, legacy_id: str | None = None) -> tuple[str, str]:
    if explicit_owner:
        low = explicit_owner.strip().lower()
        if low and low != "shyam": return "owner", low
        if low == "shyam" and repo != OWNER_REPO: return "decisions", "shyam"
    if repo == OWNER_REPO or _OWNER_ID_RE.fullmatch(cid) or (legacy_id and _OWNER_ID_RE.fullmatch(legacy_id)):
        return "owner", OWNER_SESSION
    return "decisions", "shyam"


def _canonical_subject(raw_id: str, repos: _RepoIndex, pr_to_ticket: Mapping[tuple[str, int], int]) -> tuple[str, dict[str, Any]]:
    if m := _MERGE_HOLD_SUBJ_RE.fullmatch(raw_id):
        repo, pr = m.group(1), int(m.group(2))
        return f"merge-hold:{repo}#{pr}", {"category": "merge_hold", "repo": repo, "pr": pr, "default": "hold"}
    if m := _MERGE_HOLD_ID_RE.fullmatch(raw_id):
        prefix, key, pr = m.group(1), m.group(2), int(m.group(3))
        if (repo := repos.by_key(key)) is not None:
            return f"merge-hold:{repo}#{pr}", {"category": "merge_hold", "repo": repo, "pr": pr, "reason": prefix, "default": "hold"}
        return raw_id, {"category": "merge_hold", "pr": pr, "reason": prefix, "default": "hold"}
    if m := _ROUND_CAP_ID_RE.fullmatch(raw_id):
        repo, pr = repos.by_dashed(m.group(1)), int(m.group(2))
        return (f"round-cap:{repo}#{pr}" if repo else raw_id), {"category": "round_cap", **({"repo": repo} if repo else {}), "pr": pr, "default": "hold"}
    if m := _PARTIAL_ID_RE.fullmatch(raw_id):
        repo, tk_num, pr = repos.by_short(m.group(1)), int(m.group(2)), int(m.group(3))
        return (f"partial:{repo}#{tk_num}" if repo else raw_id), {"category": "partial_ticket", **({"repo": repo} if repo else {}), "ticket": tk_num, "pr": pr, "default": "keep open"}
    if m := _CLOSE_CHECK_RE.fullmatch(raw_id):
        repo, tk_num, pr = repos.by_short(m.group(1)), int(m.group(2)), int(m.group(3))
        return (f"close-failed:{repo}#{tk_num}" if repo else raw_id), {"category": "close_failed", **({"repo": repo} if repo else {}), "ticket": tk_num, "pr": pr, "default": "keep open"}
    if m := _CLOSE_FAILED_RE.fullmatch(raw_id):
        repo, pr = repos.by_key(m.group(1)), int(m.group(2))
        if repo is None: return raw_id, {"category": "close_failed", "pr": pr, "default": "keep open"}
        tk_opt = pr_to_ticket.get((repo, pr))
        return (f"close-failed:{repo}#{tk_opt}" if tk_opt is not None else f"close-failed:{repo}#pr-{pr}"), {"category": "close_failed", "repo": repo, "ticket": tk_opt, "pr": pr, "default": "keep open"}
    if m := _UNREVIEWED_RE.fullmatch(raw_id):
        repo, pr = repos.by_key(m.group(1)), int(m.group(2))
        if repo is None: return raw_id, {"category": "merge_hold", "pr": pr, "default": "keep open", "unreviewed": True}
        tk_opt = pr_to_ticket.get((repo, pr))
        return (f"merged-unreviewed:{repo}#{tk_opt}" if tk_opt is not None else f"merged-unreviewed:{repo}#pr-{pr}"), {"category": "merge_hold", "repo": repo, "ticket": tk_opt, "pr": pr, "default": "keep open", "unreviewed": True}
    if m := _PROMOTE_CLICK_RE.fullmatch(raw_id):
        return f"promote-click:{m.group(1)}", {"category": "promote_click", "experiment": m.group(1)}
    if m := _AUTOCONTINUE_RE.fullmatch(raw_id):
        parts = [p.strip() for p in m.group(1).split(",") if p.strip().startswith("waiting=")]
        return ("autocontinue-stuck:" + ",".join(parts)) if parts else "autocontinue-stuck", {"category": "merge_hold", "default": "hold"}
    return raw_id, {}


def _is_eligible_subject(raw_id: str) -> bool:
    return bool(raw_id) and _OP_ALARM_RE.fullmatch(raw_id) is None


def _valid_deadline(val: Any) -> tuple[float | None, bool]:
    if val is None: return None, True
    f = _finite(val)
    return (f, True) if f is not None and f > 0 else (None, False)


def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], dict[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, {}, "not_a_mapping"
    if (ev := _nonempty(raw.get("event"))) is None: return None, {}, {}, "missing_event"
    ts = 0.0 if raw.get("ts") is None else _finite(raw.get("ts"))
    if ts is None or ts < 0: return ev, {}, {}, "bad_ts"
    raw_data = raw.get("data")
    if raw_data is not None and not isinstance(raw_data, Mapping): return ev, {}, {}, "bad_data"
    d: Mapping[str, Any] = raw_data or {}
    if ev not in _KNOWN_EVENTS: return ev, d, {}, "unknown_event"
    item = raw.get("item")
    if isinstance(item, bool) or (item is not None and not isinstance(item, (int, str))): return ev, d, {}, "bad_item"
    repo, head, actor = raw.get("repo"), raw.get("head"), raw.get("actor")
    if repo is not None and not isinstance(repo, str): return ev, d, {}, "bad_repo"
    if head is not None and not isinstance(head, str): return ev, d, {}, "bad_head"
    pr, pr_ok = _pos_int(raw.get("pr"))
    tk, tk_ok = _pos_int(raw.get("ticket"), allow_digits=True)
    if not pr_ok or not tk_ok: return ev, d, {}, "bad_target_id"
    meta = {"ts": ts, "repo": repo or None, "pr": pr, "ticket": tk, "head": head or None,
            "item": item, "actor": actor if isinstance(actor, str) else None,
            "kind": raw.get("kind") if isinstance(raw.get("kind"), str) else None}
    if ev in ("merge_held", "merge_hold", "round_cap", "gate_cap_waived", "round_cap_extended") and (not meta["repo"] or pr is None):
        return ev, d, meta, "missing_required_fields"
    if ev in ("partial_merged", "close_failed") and (not meta["repo"] or tk is None): return ev, d, meta, "missing_required_fields"
    if ev in ("alarm_raised", "alarm_withdrawn") and _nonempty(d.get("alarm")) is None: return ev, d, meta, "missing_alarm_id"
    if ev == "board_cli":
        if not isinstance(d.get("verb"), str) or d["verb"] not in ("raise", "remove", "patch") or _nonempty(d.get("id")) is None:
            return ev, d, meta, "bad_board_cli"
        if "card" in d and d["card"] is not None and not isinstance(d["card"], Mapping): return ev, d, meta, "bad_board_cli"
        if isinstance(cd := d.get("card"), Mapping):
            if ("deadline" in cd and not _valid_deadline(cd["deadline"])[1]) or ("options" in cd and not _norm_options(cd["options"])[1]):
                return ev, d, meta, "bad_board_cli"
    if ev in ("approval_wait_started", "approval_wait_ended") and _nonempty(d.get("wait_id") or (item if isinstance(item, str) else None)) is None:
        return ev, d, meta, "missing_wait_id"
    if ev == "decision":
        if _nonempty(d.get("subject")) is None or _nonempty(d.get("answer")) is None: return ev, d, meta, "bad_decision_payload"
    elif ev == "decision_answered":
        if _nonempty(d.get("subject") or (item if isinstance(item, str) else None)) is None: return ev, d, meta, "missing_subject"
        raw_ans = d.get("answer")
        if raw_ans is not None:
            if _nonempty(raw_ans) is None: return ev, d, meta, "bad_decision_payload"
        elif meta["actor"] != "coordq":
            return ev, d, meta, "bad_decision_payload"
    elif ev in ("decision_cleared", "decision_expired", "decision_queue_cleared"):
        if _nonempty(d.get("subject") or (item if isinstance(item, str) else None)) is None: return ev, d, meta, "missing_subject"
    elif ev in ("decision_queued", "decision_raised"):
        if _nonempty(d.get("subject") or (item if isinstance(item, str) else None)) is None: return ev, d, meta, "missing_subject"
        if ("deadline" in d and not _valid_deadline(d["deadline"])[1]) or (
            "title" in d and d["title"] is not None and not isinstance(d["title"], str)
        ) or ("default" in d and d["default"] is not None and not isinstance(d["default"], str)) or (
            "options" in d and not _norm_options(d.get("options"))[1]
        ):
            return ev, d, meta, "bad_decision_payload"
        if ev == "decision_raised" and "category" in d and d["category"] is not None:
            if (cat := _norm_cat(d["category"])) is None or cat not in _IRREVERSIBLE_CATS: return ev, d, meta, "bad_decision_payload"
    return ev, d, meta, None


def _default_copy(cid: str, cat: str, repo: str | None, tk: int | None, pr: int | None,
                  prs: tuple[int, ...], head: str | None, reason: str | None) -> tuple[str, str]:
    short, pr_list = (head or "")[:8] or "unknown", ", ".join(f"#{n}" for n in prs) if prs else (f"#{pr}" if pr is not None else "")
    if cat == "merge_hold":
        if cid.startswith("merged-unreviewed:") and repo:
            tgt = f"{repo}#{tk}" if tk is not None else f"{repo} {pr_list}"
            return f"{tgt} merged without a recorded gate PASS ({pr_list}): verify and close or follow up.", "Ticket stays open until a reviewed merge or explicit decision closes it."
        rsn = reason or "held"
        return f"Merge hold for {repo}#{pr} ({rsn}): merge, hold, or close.", f"Auto-merge stopped on head {short} because of {rsn}."
    if cat == "round_cap":
        return f"Gate round cap reached on {repo}#{pr}: bring a design note, waive cap, or re-cut.", f"Stopped automatic fix rounds on head {short} after hitting the convergence cap."
    if cat == "partial_ticket":
        return f"{repo}#{tk} merged partially in {pr_list}: cut the remaining work into its own ticket.", "Partial pull requests keep the parent ticket open until the remaining scope is cut or closed."
    if cat == "close_failed":
        tgt = f"{repo}#{tk}" if tk is not None else f"{repo}#{pr}"
        return f"{tgt} close checklist failed after {pr_list or 'merge'}: review and close.", f"Close check failed{f' ({reason})' if reason else ''}; the ticket remains open."
    if cat == "promote_click":
        return f"Gate experiment {cid.split(':', 1)[-1]} won and awaits promotion approval.", "Gate-side experiments never auto-promote without an explicit click."
    return f"Decision required: {cid}", "Irreversible decision awaiting resolution."


class _Tracker:
    def __init__(self, repos: _RepoIndex) -> None:
        self.repos = repos
        self.open_cards: dict[str, dict[str, Any]] = {}
        self.settled: dict[str, tuple[str, float]] = {}
        self.recorded_raises: set[str] = set()
        self.recorded_answers: set[str] = set()
        self.withdrawn: list[Withdrawal] = []
        self.deduped: list[dict[str, Any]] = []
        self.pr_to_ticket: dict[tuple[str, int], int] = {}
        self.closed_tickets: set[tuple[str, int]] = set()
        self.settled_prs: set[tuple[str, int]] = set()
        self.pr_head: dict[tuple[str, int], str] = {}
        self.pr_heads_seen: dict[tuple[str, int], set[str]] = {}
        self.head_verdict: dict[tuple[str, int, str], str] = {}
        self.partial_prs: set[tuple[str, int]] = set()

    def expire_due(self, at_ts: float) -> None:
        """Expire any open card whose deadline <= at_ts in deadline order."""
        due = [
            (float(rec["deadline"]), cid)
            for cid, rec in self.open_cards.items()
            if rec.get("deadline") is not None and rec.get("default") and at_ts >= float(rec["deadline"])
        ]
        due.sort()
        for dl, cid in due:
            if (rec := self.open_cards.get(cid)) is not None:
                self.withdraw(cid, "expired", dl, answer=rec["default"], by="default", remember_settled=True)

    def _merge_pr_fallback(self, prefix: str, repo: str, pr: int, tk: int) -> None:
        old_cid, new_cid = f"{prefix}:{repo}#pr-{pr}", f"{prefix}:{repo}#{tk}"
        if old_cid in self.settled and new_cid not in self.settled:
            self.settled[new_cid] = self.settled[old_cid]
        if old_cid in self.recorded_raises:
            self.recorded_raises.discard(old_cid); self.recorded_raises.add(new_cid)
        if old_cid in self.recorded_answers:
            self.recorded_answers.add(new_cid)
        if old_cid not in self.open_cards: return
        old = self.open_cards.pop(old_cid)
        if (repo, tk) in self.closed_tickets:
            self.withdrawn.append(Withdrawal(new_cid, "moot_ticket_closed", old["since_ts"])); return
        if new_cid in self.settled and self.settled[new_cid][0] in ("answered", "cleared", "expired"):
            self.deduped.append({"id": new_cid, "legacy_id": old_cid, "reason": f"already_{self.settled[new_cid][0]}"}); return
        if new_cid in self.open_cards: self._absorb(self.open_cards[new_cid], old, "duplicate_ticket_coalesce")
        else: old["id"], old["ticket"] = new_cid, tk; self.open_cards[new_cid] = old

    def _absorb(self, dst: dict[str, Any], src: Mapping[str, Any], why: str) -> None:
        self.deduped.append({"id": dst["id"], "legacy_id": src.get("legacy_id") or src.get("id"), "reason": why})
        for n in list(src.get("prs") or ()) + ([src["pr"]] if src.get("pr") is not None else []):
            if n not in dst["prs"]: dst["prs"].append(n)
        if src.get("head"): dst["head"] = src["head"]
        for lid in list(src.get("legacy_ids") or ()) + ([src["legacy_id"]] if src.get("legacy_id") else []):
            if lid and lid != dst["id"] and lid not in dst["legacy_ids"]: dst["legacy_ids"].append(lid)
        if src.get("alarm_contributors"): dst["alarm_contributors"].update(src["alarm_contributors"])
        if src.get("alarm_contributor"): dst["alarm_contributors"].add(src["alarm_contributor"])
        for fld in ("title", "why", "default", "deadline", "options", "reason"):
            if src.get(fld) and (not dst.get(fld) or (fld in ("deadline", "options", "title", "why") and src.get("_explicit_copy"))):
                dst[fld] = src[fld]

    def open_or_dedup(self, cid: str, *, cat: str, ts: float, repo: str | None = None, tk: int | None = None,
                      pr: int | None = None, head: str | None = None, title: str | None = None, why: str | None = None,
                      group: str | None = None, default: str | None = None, deadline: float | None = None,
                      options: tuple[str, ...] = (), owner: str | None = None, legacy_id: str | None = None,
                      reason: str | None = None, reopen: bool = False, alarm_contributor: str | None = None,
                      recorded_raise: bool = False) -> None:
        is_tk = cat in ("partial_ticket", "close_failed") or cid.startswith("merged-unreviewed:")
        if is_tk and repo and tk is not None and (repo, tk) in self.closed_tickets:
            self.deduped.append({"id": cid, "legacy_id": legacy_id, "reason": "already_moot_ticket_closed"}); return
        if not is_tk and cat in ("merge_hold", "round_cap") and repo and pr is not None and (repo, pr) in self.settled_prs:
            self.deduped.append({"id": cid, "legacy_id": legacy_id, "reason": "already_moot_pr_settled"}); return
        if cid in self.settled:
            s_rsn = self.settled[cid][0]
            if reopen:
                self.settled.pop(cid, None); self.recorded_raises.discard(cid); self.recorded_answers.discard(cid)
            elif s_rsn in ("answered", "cleared", "expired"):
                self.deduped.append({"id": cid, "legacy_id": legacy_id, "reason": f"already_{s_rsn}"}); return
        if recorded_raise: self.recorded_raises.add(cid)
        if cid in self.open_cards:
            self._absorb(self.open_cards[cid], {
                "pr": pr, "prs": [pr] if pr is not None else [], "head": head, "legacy_id": legacy_id, "title": title,
                "why": why, "default": default, "deadline": deadline, "options": options, "reason": reason,
                "alarm_contributor": alarm_contributor, "_explicit_copy": bool(title or why),
            }, "duplicate_open")
            return
        board, resolved_owner = _board_and_owner(cid, repo, owner, legacy_id)
        self.open_cards[cid] = {
            "id": cid, "category": _safe_cat(cat), "board": board, "owner": resolved_owner, "group": group or "Coordinator",
            "repo": repo, "ticket": tk, "pr": pr, "prs": [pr] if pr is not None else [], "head": head,
            "title": title, "why": why, "default": default, "deadline": deadline, "options": options,
            "legacy_ids": [legacy_id] if legacy_id and legacy_id != cid else [],
            "alarm_contributors": {alarm_contributor} if alarm_contributor else set(),
            "reason": reason, "since_ts": ts,
        }

    def withdraw(self, cid: str, reason: str, ts: float, *, answer: str | None = None, by: str | None = None,
                 remember_settled: bool = False, clear_settled: bool = False, recorded_answer: bool = False) -> None:
        if clear_settled:
            self.settled.pop(cid, None); self.recorded_raises.discard(cid); self.recorded_answers.discard(cid)
        already_expired = cid in self.settled and self.settled[cid][0] == "expired"
        if remember_settled and not already_expired: self.settled[cid] = (reason, ts)
        if recorded_answer and (not already_expired or by == "default"): self.recorded_answers.add(cid)
        if cid in self.open_cards:
            self.open_cards.pop(cid); self.recorded_raises.discard(cid)
            self.withdrawn.append(Withdrawal(cid, reason, ts, answer=answer, by=by))

    def withdraw_alarm(self, cid: str, aid: str, reason: str, ts: float, *, pr: int | None = None) -> None:
        rec = self.open_cards.get(cid)
        if rec is None: return
        contribs: set[str] = rec["alarm_contributors"]
        if aid in contribs:
            contribs.discard(aid)
            if aid in rec["legacy_ids"]: rec["legacy_ids"].remove(aid)
            if pr is not None and pr in rec["prs"] and len(rec["prs"]) > 1:
                rec["prs"] = [p for p in rec["prs"] if p != pr]
            if contribs: return
        self.withdraw(cid, reason, ts)

    def withdraw_pr(self, repo: str, pr: int, reason: str, ts: float) -> None:
        for prefix in ("merge-hold", "round-cap"): self.withdraw(f"{prefix}:{repo}#{pr}", reason, ts)
        for cid, rec in list(self.open_cards.items()):
            if rec.get("repo") == repo and rec.get("pr") == pr and rec.get("category") in ("merge_hold", "round_cap") and not cid.startswith("merged-unreviewed:"):
                self.withdraw(cid, reason, ts)

    def withdraw_ticket(self, repo: str, tk: int, reason: str, ts: float) -> None:
        for prefix in ("partial", "close-failed", "merged-unreviewed"): self.withdraw(f"{prefix}:{repo}#{tk}", reason, ts)
        for cid, rec in list(self.open_cards.items()):
            if rec.get("repo") == repo and rec.get("ticket") == tk and (rec.get("category") in ("partial_ticket", "close_failed") or cid.startswith("merged-unreviewed:")):
                self.withdraw(cid, reason, ts)

    def finalize(self, now: float | None, board_filter: str | None, unk: list[dict[str, Any]]) -> AskState:
        if now is not None: self.expire_due(now)
        built: list[Card] = []; ev_out: list[dict[str, Any]] = []
        for cid in sorted(self.open_cards, key=lambda k: (self.open_cards[k]["since_ts"], k)):
            r = self.open_cards[cid]
            prs = tuple(sorted(set(r["prs"])))
            d_title, d_why = _default_copy(cid, r["category"], r["repo"], r["ticket"], r["pr"], prs, r["head"], r.get("reason"))
            card = Card(id=cid, category=r["category"], board=r["board"], owner=r["owner"], title=r["title"] or d_title,
                        why=r["why"] or d_why, group=r["group"], repo=r["repo"], ticket=r["ticket"], pr=r["pr"], prs=prs,
                        head=r["head"], default=r["default"], deadline=r["deadline"], options=tuple(r["options"] or ()),
                        legacy_ids=tuple(r["legacy_ids"]), since_ts=r["since_ts"])
            if board_filter is None or card.board == board_filter:
                built.append(card)
                if cid not in self.recorded_raises: ev_out.append(raise_event(card, ts=r["since_ts"]))
        for w in self.withdrawn:
            if w.reason in ("answered", "expired") and w.answer is not None and w.id not in self.recorded_answers:
                ev_out.append(answer_event(w.id, w.answer, by=w.by or ("default" if w.reason == "expired" else "shyam"), source="ask", ts=w.ts))
        by_b = MappingProxyType({"decisions": tuple(c for c in built if c.board == "decisions"), "owner": tuple(c for c in built if c.board == "owner")})
        return AskState(tuple(built), by_b, tuple(self.withdrawn), tuple(self.deduped), tuple(ev_out), tuple(unk))


def _apply_events(events: Iterable[Any], repos: _RepoIndex, now: float | None,
                  board_filter: str | None, initial_unk: Iterable[dict[str, Any]] = ()) -> AskState:
    tr, unk = _Tracker(repos), list(initial_unk)
    for idx, raw in enumerate(events):
        ev, d, m, err = _shape_error(raw)
        if err is not None or ev is None:
            unk.append({"index": idx, "event": ev, "reason": err}); continue
        ts, repo, pr, tk, head, item, kind = m["ts"], m["repo"], m["pr"], m["ticket"], m["head"], m["item"], m["kind"]
        if ts > 0: tr.expire_due(ts)
        if repo and pr is not None and tk is not None:
            tr.pr_to_ticket[(repo, pr)] = tk
            tr._merge_pr_fallback("close-failed", repo, pr, tk)
            tr._merge_pr_fallback("merged-unreviewed", repo, pr, tk)
        if repo and pr is not None and head and ev in _HEAD_TRACK_EVS:
            seen = tr.pr_heads_seen.setdefault((repo, pr), set())
            prev_h = tr.pr_head.get((repo, pr))
            if head not in seen or ev in _HEAD_AUTHORITATIVE_EVS:
                if prev_h and prev_h != head:
                    mh_cid = f"merge-hold:{repo}#{pr}"
                    if mh_cid in tr.open_cards and tr.open_cards[mh_cid].get("head") == prev_h:
                        tr.withdraw(mh_cid, "moot_head_changed", ts, clear_settled=True)
                    else: tr.settled.pop(mh_cid, None)
                tr.pr_head[(repo, pr)] = head; seen.add(head)
        if ev in _VERDICT_EVS and kind != "prereview" and repo and pr is not None:
            v = d["verdict"].upper() if isinstance(d.get("verdict"), str) else ""
            if head and v: tr.head_verdict[(repo, pr, head)] = v
            cur_h = tr.pr_head.get((repo, pr))
            if v == "PASS":
                rc_cid = f"round-cap:{repo}#{pr}"
                rc_card = tr.open_cards.get(rc_cid)
                if rc_card is not None and (not head or not rc_card.get("head") or rc_card["head"] == head or head == cur_h):
                    tr.withdraw(rc_cid, "moot_gate_pass", ts, clear_settled=True)
            elif v == "SPLIT" and (not head or not cur_h or head == cur_h):
                tr.open_or_dedup(f"merge-hold:{repo}#{pr}", cat="merge_hold", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                                 default="hold", options=("merge", "hold", "close"), reason="split")
        elif ev in _MERGED_EVS and repo and pr is not None:
            tr.settled_prs.add((repo, pr)); tr.withdraw_pr(repo, pr, "moot_merged", ts)
            if ev == "partial_merged":
                tr.partial_prs.add((repo, pr))
                if tk is not None:
                    unrev_cid = f"merged-unreviewed:{repo}#{tk}"
                    if unrev_cid in tr.open_cards and pr in tr.open_cards[unrev_cid]["prs"]:
                        tr.open_cards[unrev_cid]["prs"] = [p for p in tr.open_cards[unrev_cid]["prs"] if p != pr]
                        if not tr.open_cards[unrev_cid]["prs"]: tr.withdraw(unrev_cid, "superseded", ts)
                    tr.open_or_dedup(f"partial:{repo}#{tk}", cat="partial_ticket", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                                     default="keep open", options=("cut remaining ticket", "close ticket"))
            elif tk is not None:
                v_ev = d["verdict"].upper() if isinstance(d.get("verdict"), str) else ""
                v_known = tr.head_verdict.get((repo, pr, head), "") if head else ""
                if v_ev != "PASS" and v_known != "PASS" and (repo, pr) not in tr.partial_prs:
                    tr.open_or_dedup(f"merged-unreviewed:{repo}#{tk}", cat="merge_hold", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                                     default="keep open", reason=f"merged with verdict {v_ev or 'none'}")
        elif ev == "pr_closed" and repo and pr is not None:
            tr.settled_prs.add((repo, pr)); tr.withdraw_pr(repo, pr, "moot_closed", ts)
        elif ev in _TICKET_CLOSED_EVS and repo and tk is not None:
            tr.closed_tickets.add((repo, tk)); tr.withdraw_ticket(repo, tk, "moot_ticket_closed", ts)
        elif ev in ("merge_held", "merge_hold") and repo and pr is not None:
            if (rsn := _nonempty(d.get("reason")) or "held").lower() != "head moved":
                tr.open_or_dedup(f"merge-hold:{repo}#{pr}", cat="merge_hold", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                                 default="hold", options=("merge", "hold", "close"), reason=rsn)
        elif ev == "round_cap" and repo and pr is not None:
            tr.open_or_dedup(f"round-cap:{repo}#{pr}", cat="round_cap", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                             default="hold", options=("waive cap", "re-cut", "close"))
        elif ev in ("gate_cap_waived", "round_cap_extended", "recut") and repo and pr is not None:
            tr.withdraw(f"round-cap:{repo}#{pr}", "moot_recut" if ev == "recut" else "moot_waived", ts, clear_settled=True)
        elif ev == "close_failed" and repo and tk is not None:
            tr.open_or_dedup(f"close-failed:{repo}#{tk}", cat="close_failed", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                             default="keep open", reason=_nonempty(d.get("check")))
        elif ev == "experiment_needs_click" and (exp := _nonempty(d.get("experiment"))):
            tr.open_or_dedup(f"promote-click:{exp}", cat="promote_click", ts=ts, default="leave")
        elif ev in ("experiment_promoted", "experiment_undone") and (exp := _nonempty(d.get("experiment"))):
            tr.withdraw(f"promote-click:{exp}", "moot_experiment_settled", ts)
        elif ev in ("decision_queued", "decision_raised"):
            subj = _nonempty(d.get("subject") or (item if isinstance(item, str) else None)); assert subj is not None
            if not _is_eligible_subject(subj): continue
            cid, hint = _canonical_subject(subj, repos, tr.pr_to_ticket)
            opts, _ = _norm_options(d.get("options"))
            cat = hint.get("category") or _safe_cat(d.get("category") or kind)
            tr.open_or_dedup(cid, cat=cat, ts=ts, repo=repo or hint.get("repo"), tk=tk if tk is not None else hint.get("ticket"),
                             pr=pr if pr is not None else hint.get("pr"), head=head, title=_nonempty(d.get("title")), why=_nonempty(d.get("why")),
                             group=_nonempty(d.get("group")), default=_nonempty(d.get("default")) or hint.get("default"),
                             deadline=_finite(d.get("deadline")), options=opts or (), owner=_nonempty(d.get("owner")),
                             legacy_id=subj, reason=hint.get("reason"), reopen=bool(d.get("reopen")),
                             recorded_raise=(ev == "decision_raised"))
        elif ev in ("decision", "decision_answered", "decision_cleared", "decision_expired", "decision_queue_cleared"):
            subj = _nonempty(d.get("subject") or (item if isinstance(item, str) else None)); assert subj is not None
            cid, _ = _canonical_subject(subj, repos, tr.pr_to_ticket)
            rsn = "answered" if ev in ("decision", "decision_answered") else ("expired" if ev == "decision_expired" else "cleared")
            tr.withdraw(cid, rsn, ts, answer=_nonempty(d.get("answer")), by=_nonempty(d.get("by")),
                        remember_settled=True, recorded_answer=(ev in ("decision", "decision_answered")))
        elif ev == "approval_wait_started":
            wid = _nonempty(d.get("wait_id") or (item if isinstance(item, str) else None)); assert wid is not None
            if not _is_eligible_subject(wid): continue
            cid, hint = _canonical_subject(wid, repos, tr.pr_to_ticket)
            tr.open_or_dedup(cid, cat=hint.get("category") or "approval", ts=ts, repo=hint.get("repo"), tk=hint.get("ticket"),
                             pr=hint.get("pr"), title=_nonempty(d.get("title")) or f"Approval needed: {wid}",
                             why=_nonempty(d.get("why")) or "Waiting for explicit approval.", default="hold",
                             options=("approve", "hold", "close"), owner=_nonempty(d.get("owner")) or "shyam", legacy_id=wid)
        elif ev == "approval_wait_ended":
            wid = _nonempty(d.get("wait_id") or (item if isinstance(item, str) else None)); assert wid is not None
            tr.withdraw(_canonical_subject(wid, repos, tr.pr_to_ticket)[0], "answered", ts, remember_settled=True, recorded_answer=True)
        elif ev in ("alarm_raised", "alarm_withdrawn"):
            aid = _nonempty(d.get("alarm")); assert aid is not None
            if not _is_eligible_subject(aid): continue
            cid, hint = _canonical_subject(aid, repos, tr.pr_to_ticket)
            if ev == "alarm_withdrawn": tr.withdraw_alarm(cid, aid, _nonempty(d.get("reason")) or "healed", ts, pr=hint.get("pr"))
            elif hint:
                tr.open_or_dedup(cid, cat=hint["category"], ts=ts, repo=hint.get("repo"), tk=hint.get("ticket"), pr=hint.get("pr"),
                                 group=_nonempty(d.get("group")), default=hint.get("default"), legacy_id=aid, reason=hint.get("reason"),
                                 alarm_contributor=aid)
        elif ev == "board_cli":
            verb, aid = d["verb"], _nonempty(d.get("id")); assert aid is not None
            if not _is_eligible_subject(aid): continue
            card_d: Mapping[str, Any] = d["card"] if isinstance(d.get("card"), Mapping) else {}
            cid, hint = _canonical_subject(aid, repos, tr.pr_to_ticket)
            if verb == "remove": tr.withdraw(cid, "cleared", ts, remember_settled=True)
            elif verb == "raise" and str(card_d.get("kind") or "").lower() != "info":
                opts, _ = _norm_options(card_d.get("options"))
                dl, _ = _valid_deadline(card_d.get("deadline"))
                reopen_cli = cid in tr.settled and tr.settled[cid][0] == "cleared"
                tr.open_or_dedup(cid, cat=hint.get("category") or _safe_cat(card_d.get("category")), ts=ts,
                                 repo=hint.get("repo"), tk=hint.get("ticket"), pr=hint.get("pr"),
                                 title=_nonempty(card_d.get("title")), why=_nonempty(card_d.get("why")),
                                 group=_nonempty(card_d.get("group")), default=_nonempty(card_d.get("default")) or hint.get("default"),
                                 deadline=dl, options=opts or (), owner=_nonempty(card_d.get("owner")),
                                 legacy_id=aid, reopen=reopen_cli)
            elif verb == "patch" and cid in tr.open_cards:
                if str(card_d.get("kind") or "").lower() == "info":
                    tr.withdraw(cid, "changed_to_info", ts); continue
                rec = tr.open_cards[cid]
                if "options" in card_d: rec["options"] = _norm_options(card_d.get("options"))[0] or ()
                if "deadline" in card_d: rec["deadline"] = _valid_deadline(card_d.get("deadline"))[0]
                if (new_owner := _nonempty(card_d.get("owner"))) is not None:
                    rec["board"], rec["owner"] = _board_and_owner(cid, rec.get("repo"), new_owner, aid)
                for fld in ("title", "why", "group", "default"):
                    if (val := _nonempty(card_d.get(fld))) is not None: rec[fld] = val
    return tr.finalize(now, board_filter, unk)


def _apply_journal_state(st: Any, repos: _RepoIndex, now: float | None, board_filter: str | None) -> AskState:
    tr, unk = _Tracker(repos), list(getattr(st, "unknown", ()))
    for (repo, tk), tv in (getattr(st, "tickets", {}) or {}).items():
        if getattr(tv, "stage", None) in ("closed", "abandoned"): tr.closed_tickets.add((repo, tk))
    for (repo, pr), _ in (getattr(st, "closed_prs", {}) or {}).items(): tr.settled_prs.add((repo, pr))
    for (repo, pr), pv in (getattr(st, "merged_prs", {}) or {}).items():
        tr.settled_prs.add((repo, pr))
        tk, mts = getattr(pv, "ticket", None), float(getattr(pv, "merged_ts", 0.0) or 0.0)
        if tk is not None: tr.pr_to_ticket[(repo, pr)] = tk
        if getattr(pv, "partial", False) and tk is not None:
            tr.open_or_dedup(f"partial:{repo}#{tk}", cat="partial_ticket", ts=mts, repo=repo, tk=tk, pr=pr,
                             head=getattr(pv, "head", None), default="keep open", options=("cut remaining ticket", "close ticket"))
        elif tk is not None and getattr(pv, "gate", None) != "PASS":
            tr.open_or_dedup(f"merged-unreviewed:{repo}#{tk}", cat="merge_hold", ts=mts, repo=repo, tk=tk, pr=pr,
                             head=getattr(pv, "head", None), default="keep open")
    for (repo, pr), pv in (getattr(st, "open_prs", {}) or {}).items():
        tk, head, ts = getattr(pv, "ticket", None), getattr(pv, "head", None), float(getattr(pv, "last_ts", 0.0) or 0.0)
        if tk is not None: tr.pr_to_ticket[(repo, pr)] = tk
        if (hr := _nonempty(getattr(pv, "held_reason", None))) and hr.lower() != "head moved":
            tr.open_or_dedup(f"merge-hold:{repo}#{pr}", cat="merge_hold", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                             default="hold", options=("merge", "hold", "close"), reason=hr)
        if getattr(pv, "round_cap", False):
            tr.open_or_dedup(f"round-cap:{repo}#{pr}", cat="round_cap", ts=ts, repo=repo, tk=tk, pr=pr, head=head,
                             default="hold", options=("waive cap", "re-cut", "close"))
    for subj, dv in (getattr(st, "decisions", {}) or {}).items():
        if not isinstance(subj, str) or not _is_eligible_subject(subj.strip()): continue
        cid, hint = _canonical_subject(subj, repos, tr.pr_to_ticket)
        status = getattr(dv, "status", "pending")
        if status in ("answered", "cleared", "expired"):
            tr.withdraw(cid, status, float(getattr(dv, "resolved_ts", 0.0) or 0.0),
                        answer=getattr(dv, "answer", None), by=getattr(dv, "by", None),
                        remember_settled=True, recorded_answer=(status == "answered"))
        elif status == "pending":
            tr.open_or_dedup(cid, cat=hint.get("category") or "action", ts=float(getattr(dv, "since_ts", 0.0) or 0.0),
                             repo=hint.get("repo"), tk=hint.get("ticket"), pr=hint.get("pr"), title=getattr(dv, "title", None),
                             default=getattr(dv, "default", None) or hint.get("default"), deadline=getattr(dv, "deadline", None),
                             owner=getattr(dv, "owner", None), legacy_id=subj)
    return tr.finalize(now, board_filter, unk)


def raise_event(card: Card | Mapping[str, Any], *, actor: str = "ask", ts: float = 0.0) -> dict[str, Any]:
    """Build a pure FR8 `decision_raised` event dict (no I/O)."""
    cid, ts_num = (_nonempty(card["id"]) if isinstance(card, Mapping) else None), _finite(ts)
    if cid is None or ts_num is None or ts_num < 0: raise ValueError("valid card id and non-negative finite ts required")
    cat = _safe_cat(card.get("category"))
    data: dict[str, Any] = {"subject": cid, "category": cat, "board": card.get("board") or "decisions",
                            "owner": card.get("owner") or "shyam", "title": card.get("title") or cid, "why": card.get("why") or ""}
    for fld in ("default", "deadline"):
        if card.get(fld) is not None: data[fld] = card[fld]
    if card.get("options"): data["options"] = list(card["options"])
    return {"v": 1, "ts": ts_num, "event": "decision_raised", "actor": actor, "repo": card.get("repo"), "ticket": card.get("ticket"),
            "pr": card.get("pr"), "head": card.get("head"), "item": cid, "kind": cat, "data": data}


def answer_event(subject: str, answer: str, *, by: str = "shyam", source: str = "board", actor: str = "ask", ts: float = 0.0) -> dict[str, Any]:
    """Build a pure FR8 `decision_answered` event dict (no I/O)."""
    subj, ans, who, src, ts_num = _nonempty(subject), _nonempty(answer), _nonempty(by), _nonempty(source), _finite(ts)
    if not subj or not ans or not who or not src or ts_num is None or ts_num < 0:
        raise ValueError("subject, answer, by, source must be non-empty and ts non-negative finite")
    return {"v": 1, "ts": ts_num, "event": "decision_answered", "actor": actor, "item": subj,
            "data": {"subject": subj, "answer": ans, "by": who, "source": src}}


def _empty_error(reason: str) -> AskState:
    return AskState((), MappingProxyType({"decisions": (), "owner": ()}), (), (), (), ({"index": None, "event": None, "reason": reason},))


def evaluate(state: Any, *, now: float | None = None, board: str | None = None) -> AskState:
    """Compute open board cards, withdrawals, dedups, events, and unknown shapes from state alone."""
    eff_now = _finite(now) if now is not None else None
    if now is not None and eff_now is None: return _empty_error("bad_now")
    if board is not None and board not in ("decisions", "owner"): return _empty_error("bad_board")
    if isinstance(state, Mapping):
        if "now" in state and eff_now is None and state["now"] is not None:
            if (eff_now := _finite(state["now"])) is None: return _empty_error("bad_now")
        raw_evs = state.get("events") if "events" in state else state.get("rows")
        if raw_evs is None or isinstance(raw_evs, (str, bytes, Mapping)) or not isinstance(raw_evs, Iterable): return _empty_error("bad_state")
        extra_r = state["repos"] if isinstance(state.get("repos"), Mapping) else None
        return _apply_events(raw_evs, _RepoIndex(extra_r), eff_now, board, getattr(raw_evs, "unknown", ()))
    if hasattr(state, "events") and not isinstance(state, (str, bytes)):
        raw_evs = state.events
        if raw_evs is None or isinstance(raw_evs, (str, bytes, Mapping)) or not isinstance(raw_evs, Iterable): return _empty_error("bad_state")
        return _apply_events(raw_evs, _RepoIndex(getattr(state, "repos", None)), eff_now, board, getattr(raw_evs, "unknown", ()))
    if all(hasattr(state, a) for a in ("open_prs", "merged_prs", "tickets", "decisions")):
        return _apply_journal_state(state, _RepoIndex(getattr(state, "repos", None)), eff_now, board)
    if isinstance(state, Iterable) and not isinstance(state, (str, bytes)):
        return _apply_events(state, _RepoIndex(None), eff_now, board, getattr(state, "unknown", ()))
    return _empty_error("bad_state")


def cards(state: Any, *, now: float | None = None, board: str | None = None, unknown: list[dict[str, Any]] | None = None) -> CardList:
    """FR8: return the board cards that should exist from state alone."""
    res = evaluate(state, now=now, board=board)
    if unknown is not None: unknown.extend(res.unknown)
    return CardList(res)
