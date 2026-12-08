from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, MutableMapping, Sequence
from datetime import datetime, timezone
import fnmatch
import glob
import hashlib
import json
import math
import posixpath
import random
import re
import shlex
import time
from typing import Any, NamedTuple, Protocol

GATE_ROUND_CAP = 3
GATE_VERDICT_PAGING_ENV = "COORD_GATE_VERDICT_PAGING"
GATE_VERDICT_PAGING_OFF: frozenset[str] = frozenset({"0", "false", "no", "off"})
GATE_VERDICT_MAX_PAGES = 12

def gate_verdict_paging_enabled(env: Mapping[str, str] | None = None) -> bool:
    raw = env.get(GATE_VERDICT_PAGING_ENV, "1") if env is not None else "1"
    return str(raw).strip().lower() not in GATE_VERDICT_PAGING_OFF

def _reply_chunk(item: Mapping[str, Any], fallback_key: str | None) -> str | None:
    raw = item.get("text")
    if isinstance(raw, str) and (raw or fallback_key is None):
        return raw
    if fallback_key is not None:
        alt = item.get(fallback_key)
        if isinstance(alt, str):
            return alt
        if isinstance(raw, str):
            return raw
    return None

def page_reply_text(
    item: Any,
    read_page: Callable[[str, int], Any],
    *,
    max_pages: int = GATE_VERDICT_MAX_PAGES,
    fallback_key: str | None = None,
    env: Mapping[str, str] | None = None,
    allow_paging: bool | None = None,
) -> str | None:
    if not isinstance(item, Mapping) or type(max_pages) is not int or max_pages < 1:
        return None
    paging = gate_verdict_paging_enabled(env) if allow_paging is None else bool(allow_paging)
    item_id, run_id, offset = item.get("itemId"), item.get("runId"), 0
    pieces: list[str] = []
    cur: Mapping[str, Any] = item
    for page in range(max_pages):
        chunk = _reply_chunk(cur, fallback_key)
        if chunk is None:
            return None
        pieces.append(chunk)
        if not cur.get("textTruncated"):
            return "".join(pieces).rstrip()
        if not paging or page + 1 >= max_pages:
            return None
        next_offset = cur.get("nextTextOffset")
        if not isinstance(item_id, str) or not item_id or type(next_offset) is not int or next_offset <= offset:
            return None
        offset = next_offset
        try:
            pages = read_page(item_id, offset)
        except (OSError, ValueError, RuntimeError):
            return None
        if not isinstance(pages, Sequence) or isinstance(pages, (str, bytes)) or not pages:
            return None
        nxt = pages[0]
        if not isinstance(nxt, Mapping) or nxt.get("itemId") != item_id:
            return None
        if run_id is not None and nxt.get("runId") not in (None, run_id):
            return None
        cur = nxt
    return None
OPEN_FINDINGS_NONE = "Open critical or major findings: none"
_FENCED_BLOCK = re.compile(r"(?s)```.*?```")
EVIDENCE_STATUS = re.compile(r"(?m)^[ \t]*(CHECK|PROVIDES):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?")
JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)

class Reading(NamedTuple):
    verdict: str | None
    complete: bool
    findings: list[dict[str, Any]]
    only_minor: bool
    no_open_findings: bool

def _round_key(repo: str, number: int) -> str:
    return f"rounds:{repo}#{number}"

def _merge_fail_heads(repo: str, number: int, ledger: Mapping[str, Any]) -> set[str]:
    prefix = f"merge-pass:{repo}#{number}:"
    return {h for k, v in ledger.items() if v == "FAIL" and k.startswith(prefix) and (h := k[len(prefix):].split(":", 1)[0])}

def _tagged_heads(repo: str, number: int, ledger: Mapping[str, Any], *tags: str) -> set[str]:
    return {k[len(p):] for t in tags for p in (f"{t}:{repo}#{number}:",) for k in ledger if k.startswith(p) and k[len(p):]}

def _failed_heads(repo: str, number: int, ledger: Mapping[str, Any]) -> set[str]:
    return _tagged_heads(repo, number, ledger, "fix", "failed") | _merge_fail_heads(repo, number, ledger)

def failed_reviews(repo: str, number: int, ledger: Mapping[str, Any]) -> tuple[int | None, Any]:
    state = ledger.get(_round_key(repo, number), {"count": 0})
    count = state.get("count") if isinstance(state, dict) else None
    if not isinstance(count, int) or type(count) is not int or count < 0:
        return None, None
    return max(count, len(_failed_heads(repo, number, ledger))), state.get("head")

def rounds(repo: str, number: int, ledger: Mapping[str, Any]) -> int | None:
    return failed_reviews(repo, number, ledger)[0]

def used(repo: str, number: int, ledger: Mapping[str, Any], extra: int = 0, *, cap: int = GATE_ROUND_CAP) -> bool:
    count = rounds(repo, number, ledger)
    return count is None or count >= cap + (extra if type(extra) is int and extra > 0 else 0)

def record_failed(repo: str, number: int, head: str, ledger: MutableMapping[str, Any],
                  *, cap: int = GATE_ROUND_CAP) -> tuple[int | None, bool]:
    state = ledger.get(_round_key(repo, number), {"count": 0})
    raw_count = state.get("count") if isinstance(state, dict) else None
    if not isinstance(raw_count, int) or type(raw_count) is not int or raw_count < 0:
        return None, False
    recorded, merge_fails = _tagged_heads(repo, number, ledger, "fix", "failed"), _merge_fail_heads(repo, number, ledger)
    seen = recorded | merge_fails
    before = max(raw_count, len(seen))
    if state.get("head") == head or head in recorded:
        return before, False
    recorded_count = max(raw_count, len(recorded)) + 1
    if merge_fails:
        ledger[f"failed:{repo}#{number}:{head}"] = True
    ledger[_round_key(repo, number)] = {"count": recorded_count, "head": head}
    after = max(recorded_count, len(seen | {head}))
    return after, after > before or (raw_count == 0 and after >= cap)

def verdict(report: str) -> str | None:
    lines = [line for line in report.splitlines() if line.strip()]
    match = re.match(r"VERDICT:\s*(PASS|FAIL)\b", re.sub(r"[*`_]", "", lines[-1])) if lines else None
    return match.group(1) if match else None

def evidence_lines(reply: str | None) -> list[str]:
    return [line.rstrip() for line in _FENCED_BLOCK.sub("\n", reply or "").splitlines()]

def evidence_statuses(lines: Sequence[str], head: str | None = None) -> set[tuple[str, str]]:
    markers: list[tuple[str, str, str]] = EVIDENCE_STATUS.findall(re.sub(r"[*`_]", "", "\n".join(lines)))
    if head is None:
        passed_heads = {sha for _, outcome, sha in markers if outcome == "PASS" and sha}
        head = next(iter(passed_heads)) if len(passed_heads) == 1 else None
    return {(tag, outcome) for tag, outcome, sha in markers if not head or not sha or sha == head}

def valid_finding(entry: Any) -> bool:
    return (isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("severity", "path", "text"))
            and "line" in entry
            and (entry["line"] is None or (isinstance(entry["line"], int) and not isinstance(entry["line"], bool))))

def parse_verdict(report: str) -> dict[str, Any] | None:
    for block in reversed(JSON_BLOCK.findall(report)):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if (isinstance(data, dict) and data.get("verdict") in ("PASS", "FAIL")
                and isinstance(data.get("findings"), list) and all(valid_finding(f) for f in data["findings"])):
            return data
    return None

def _outcome_and_findings(report: str, outcome: str | None, data: dict[str, Any] | None,
                          statuses: set[tuple[str, str]]) -> tuple[str | None, list[dict[str, Any]]]:
    if data:
        verdict_val, findings = str(data["verdict"]), list(data["findings"])
        outcome = verdict_val if outcome in (None, verdict_val) else "CONFLICT"
    else:
        findings = [{"severity": s, "path": p, "line": int(line_no), "text": t.strip()}
                    for s, p, line_no, t in re.findall(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)", report)]
    if outcome in ("PASS", "FAIL"):
        if any(status == "FAIL" and (outcome == "PASS" or (tag, "PASS") in statuses) for tag, status in statuses):
            outcome = "CONFLICT"
    return outcome, findings

def read_verdict(report: str, head: str | None = None) -> tuple[str | None, list[dict[str, Any]]]:
    return _outcome_and_findings(report, verdict(report), parse_verdict(report),
                                 evidence_statuses(evidence_lines(report), head))

def read(reply: str, head: str | None, provides: bool = True,
         *, open_findings_none: str = OPEN_FINDINGS_NONE) -> Reading:
    final, data = verdict(reply), parse_verdict(reply)
    lines = evidence_lines(reply)
    statuses = evidence_statuses(lines, head or None)
    outcome, findings = _outcome_and_findings(reply, final, data, statuses)
    terminal = final if final == outcome else None
    if not head:
        return Reading(terminal, False, findings, False, False)
    check, proof = f"CHECK: PASS {head}", f"PROVIDES: PASS {head}"
    plain = [re.sub(r"[*`_]", "", line) for line in lines]
    only_minor = (terminal == "FAIL" and data is not None and bool(findings)
                  and all(f["severity"] == "minor" for f in findings)
                  and check in plain and (not provides or proof in plain)
                  and not any(status == "FAIL" for _, status in statuses))
    complete = only_minor or (terminal == "PASS" and check in lines and (not provides or proof in lines))
    raw = [line.rstrip() for line in reply.splitlines() if line.strip()]
    none_listed = (data["verdict"] == "FAIL" and not findings if data is not None
                   else raw[-2:] == [open_findings_none, "VERDICT: FAIL"])
    no_open = none_listed and check in raw and not any(line.startswith("CHECK: FAIL") for line in raw)
    decision = "PASS" if complete else "FAIL" if terminal == "FAIL" else None
    return Reading(decision, complete, findings, only_minor, no_open)

def minor_only_pass(reply: str, head: str | None, provides: bool = True) -> bool:
    return read(reply, head, provides).only_minor

def complete_pass(reply: str, head: str | None, provides: bool = True) -> bool:
    return read(reply, head, provides).complete

CHECK_RECORD = re.compile(r"CHECK RECORD: ([0-9a-f]{40}) (\S[^|]*?) \| (passed|failed|not run)")
VOTERS, AGREE, LINE_WINDOW, VOTER_WAIT_HOURS = 3, 2, 5, 2
BLOCKING: tuple[str, ...] = ("critical", "major")
JSON_VERDICT_ASK = (
    "Machine-readable verdict. Before the final CHECK and VERDICT lines, post exactly one fenced json block, and only one:\n\n```json\n"
    '{"verdict": "PASS", "findings": [{"id": "F1", "severity": "major", "bar_clause": "the bar line this finding breaks", "path": "file/that/changed.py", "line": 42, "text": "what is wrong, in one sentence", "fixed_when": "the check that proves it is fixed"}]}\n'
    '```\n\n- "verdict" is "PASS" or "FAIL" and must match the VERDICT line.\n'
    '- "findings" holds one entry per finding, in the order you list them in prose. Use an empty list when there are none.\n'
    '- Every entry carries all seven keys: id, severity, bar_clause, path, line, text, fixed_when. Use "n/a" for path and null for line when a finding has no file.\n'
    "- Follow the block with a one-line prose summary of the verdict.\n- The VERDICT line stays last, after the json block and the summary."
)

def check_record_count(report: str, head: str, names: Collection[str] | None = None) -> int:
    records: set[str] = set()
    for line in evidence_lines(report):
        if line.startswith("CHECK RECORD:"):
            row = CHECK_RECORD.fullmatch(line)
            if not row or row.group(1) != head or row.group(3) != "passed" or (names is not None and row.group(2) not in names):
                return 0
            records.add(row.group(2))
    return len(records)

def voter_args(args: Mapping[str, Any], key: str, paths: Sequence[str],
               *, voters: int = VOTERS, json_verdict_ask: str = JSON_VERDICT_ASK) -> list[dict[str, Any]]:
    ballots: list[dict[str, Any]] = []
    for number in range(1, voters + 1):
        order = random.Random(f"{key}:{number}").sample(paths, len(paths))
        ordered = "\nReview the changed files in this order: " + ", ".join(order) if order else ""
        ballot: dict[str, Any] = {**args, "message": args["message"] + ordered + "\n" + json_verdict_ask}
        if number > 1:
            ballot["clientRequestId"] = "vote:" + key.removeprefix("gate:") + f":{number}"
            ballot["title"] = f"{args['title']} vote {number}"
        ballots.append(ballot)
    return ballots

def replied_epoch(replied_at: str | None) -> float | None:
    return datetime.fromisoformat(replied_at.replace("Z", "+00:00")).timestamp() if replied_at else None

def overdue(since: float, *, now: float | None = None, wait_hours: float = VOTER_WAIT_HOURS) -> bool:
    return (time.time() if now is None else now) - since >= wait_hours * 3600

def vote_threads(receipts: Mapping[str, Any], key: str, *, base: str | None = None) -> list[Any]:
    prefix = "vote:" + key.removeprefix("gate:") + ":"
    voters = [thread for name, thread in sorted(receipts.items()) if name.startswith(prefix)]
    if base is not None:
        current = receipts.get(key)
        if any(name.startswith(key + ":") and ":retry:" in name and thread == current for name, thread in receipts.items()):
            return []
        voters = [thread for thread in dict.fromkeys(voters) if receipts.get(f"base:{thread}") == base]
    return voters

def same(a: Mapping[str, Any], b: Mapping[str, Any], *, line_window: int = LINE_WINDOW) -> bool:
    if a["severity"] != b["severity"] or a["path"] != b["path"]:
        return False
    return a["line"] is b["line"] if a["line"] is None or b["line"] is None else bool(abs(a["line"] - b["line"]) <= line_window)

def survivors(finding_lists: Sequence[Sequence[dict[str, Any]]], *, agree: int = AGREE,
              line_window: int = LINE_WINDOW) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for findings in finding_lists:
        for finding in findings:
            if (not any(same(finding, other, line_window=line_window) for other in kept)
                    and sum(any(same(finding, other, line_window=line_window) for other in theirs) for theirs in finding_lists) >= agree):
                kept.append(finding)
    return kept

def own_line(report: str, tag: str, head: str) -> str | None:
    match = re.search(rf"(?m)^{tag}: (PASS|FAIL) {head}\s*$", report)
    return match.group(1) if match else None

def counts(report: str, outcome: str | None, head: str) -> bool:
    return (parse_verdict(report) is not None and outcome in ("PASS", "FAIL")
            and None not in (own_line(report, "CHECK", head), own_line(report, "PROVIDES", head)))

def merge_reports(reports: Sequence[str], head: str, *, check_names: Collection[str] | None = None,
                  agree: int = AGREE, line_window: int = LINE_WINDOW,
                  blocking: Collection[str] = BLOCKING) -> str:
    counted = [(r, outcome, findings) for r in reports for outcome, findings in (read_verdict(r),) if counts(r, outcome, head)]
    if len(counted) < agree:
        return "" if check_names is not None else (
            f"Merged gate review of {len(reports)} reports on {head}: only {len(counted)} carried a JSON verdict block "
            "with its own CHECK and PROVIDES lines for this head.\nVERDICT: FAIL"
        )
    kept = survivors([findings for _, _, findings in counted], agree=agree, line_window=line_window)
    unparsed = sum(1 for _, outcome, findings in counted if outcome == "FAIL" and not findings)
    mechanical = {tag: "PASS" if sum(own_line(r, tag, head) == "PASS" for r, _, _ in counted) >= agree else "FAIL"
                  for tag in ("PROVIDES", "CHECK")}
    failed = unparsed >= agree or "FAIL" in mechanical.values() or any(f["severity"] in blocking for f in kept)
    lines = [f"Merged gate review of {len(counted)} reports on {head}: a finding stays when {agree} agree on file, line within {line_window} and severity."]
    for f in kept:
        where = f["path"] + (f":{f['line']}" if f["line"] is not None else "")
        lines.append(f"[{f['severity']}] {where} {f['text']}".rstrip())
    if unparsed >= agree:
        lines.append(f"{unparsed} reports ended FAIL without a finding line the merge could read.")
    if not failed and check_names is not None:
        cited = [ev for r, _, _ in counted for ev in (evidence_lines(r),)
                 if f"CHECK: PASS {head}" in ev and check_record_count(r, head, check_names)]
        if len(cited) < agree:
            return ""
        lines.extend(sorted({line for reply in cited for line in reply if line.startswith("CHECK RECORD:")}))
    lines += [f"{tag}: {mechanical[tag]} {head}" for tag in ("PROVIDES", "CHECK")]
    lines.append(f"VERDICT: {'FAIL' if failed else 'PASS'}")
    return "\n".join(lines)

FIXED, NOT_FIXED, TOO_EARLY = "fixed", "not fixed", "too early"
REPO_RE, EVENT_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"), re.compile(r"^[A-Za-z0-9_.:-]+$")
SIG_RE = re.compile(r"(?im)^\s*fault\s+signature\s*:\s*(.+?)\s*$")

def parse_ts(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"invalid timestamp: {value!r}")
    try:
        ts = float(value)
    except (TypeError, ValueError, OverflowError):
        p = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        ts = (p if p.tzinfo else p.replace(tzinfo=timezone.utc)).timestamp()
    if not math.isfinite(ts):
        raise ValueError(f"non-finite timestamp: {value!r}")
    return ts
def parse_ticket(value: Any) -> int | None:
    if value is not None and (isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and value.isdigit())) or int(value) <= 0):
        raise ValueError(f"invalid ticket number: {value!r}")
    return None if value is None else int(value)
def parse_signature(spec: str | None) -> tuple[str, list[tuple[str, str, str]]]:
    event: str | None = None
    fields: list[tuple[str, str, str]] = []
    for tok in shlex.split((spec or "").strip()):
        op = "~=" if "~=" in tok else ("=" if "=" in tok else None)
        if not op and event is None:
            event = tok
        elif op and (parts := tok.split(op, 1))[0]:
            if parts[0] == "event" and op == "=" and event is None:
                event = parts[1]
            else:
                fields.append((parts[0], op, parts[1]))
        else:
            raise ValueError(f"invalid signature token: {tok!r}")
    if not event or not EVENT_RE.match(event):
        raise ValueError(f"invalid event name in signature: {spec!r}")
    return event, fields
def extract_signature(body: str | None) -> tuple[str, list[tuple[str, str, str]]]:
    if not (m := SIG_RE.search(body or "")):
        raise ValueError("ticket body has no 'Fault signature:' line")
    return parse_signature(m.group(1))
def _lookup(row: Mapping[str, Any], key: str) -> Any:
    if "." not in key:
        return row[key] if row.get(key) is not None else (row["data"].get(key) if isinstance(row.get("data"), Mapping) else None)
    cur: Any = row
    for part in key.split("."):
        cur = cur.get(part) if isinstance(cur, Mapping) else None
    return cur
def matches(row: Mapping[str, Any], event: str, fields: Sequence[tuple[str, str, str]]) -> bool:
    return bool((row.get("event") or row.get("cls")) == event) and all(
        (a := _lookup(row, k)) is not None and (v in str(a) if op == "~=" else str(a) == str(v)) for k, op, v in fields)

class _PathLike(Protocol):
    def __fspath__(self) -> str: ...

def read_sources(sources: Sequence[str | _PathLike]) -> tuple[list[dict[str, Any]], int, list[str]]:
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    bad = 0
    for raw_src in sources:
        src = str(raw_src)
        norm = glob.escape(src.rstrip("/"))
        files = sorted(glob.glob(f"{norm}/events-*.jsonl")) if src and glob.glob(f"{norm}/") else ([src] if src and glob.glob(glob.escape(src)) else [])
        if not files:
            errors.append(f"unreadable or empty source: {src}")
        for path in files:
            try:
                with open(path, encoding="utf-8") as fh:
                    for raw in fh:
                        if raw.strip():
                            try:
                                obj = json.loads(raw)
                                if not isinstance(obj, dict) or isinstance(obj.get("ts"), bool) or not math.isfinite(ts := float(obj["ts"])):
                                    raise ValueError
                                rows.append({**obj, "ts": ts})
                            except (ValueError, KeyError, TypeError, OverflowError):
                                bad += 1
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{path}: {exc}")
    return rows, bad, errors

def verify_fix(event: str, fields: Sequence[tuple[str, str, str]], merged_at: Any, sources: Sequence[str | _PathLike] | None = None, now: Any = None, window_hours: float = 72.0,
               min_window_hours: float = 12.0, max_ratio: float = 0.25, loaded: tuple[Sequence[Mapping[str, Any]], int, Sequence[str]] | None = None) -> dict[str, Any]:
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (window_hours, min_window_hours, max_ratio)) or window_hours <= 0 or min_window_hours < 0 or window_hours < min_window_hours or not (0.0 <= max_ratio <= 1.0):
        raise ValueError("invalid window or ratio parameters")
    m_ts, now_ts = parse_ts(merged_at), (time.time() if now is None else parse_ts(now))
    rows, bad, errors = (loaded[0], loaded[1], list(loaded[2])) if loaded is not None else read_sources(sources or ())
    elapsed_h, win_s = (now_ts - m_ts) / 3600.0, window_hours * 3600.0
    after_end = min(now_ts, m_ts + win_s)
    after_h = max(0.0, (after_end - m_ts) / 3600.0)
    bc = sum(1 for r in rows if m_ts - win_s <= r["ts"] < m_ts and matches(r, event, fields))
    ac = sum(1 for r in rows if m_ts <= r["ts"] <= after_end and matches(r, event, fields))
    br, ar = round(bc / (window_hours / 24.0), 3), (round(ac / (after_h / 24.0), 3) if after_h > 0 else 0.0)
    verdict_val, reason = (
        (TOO_EARLY, f"read error: {errors[0]}") if errors else
        (TOO_EARLY, f"observed {after_h:.1f}h < min {min_window_hours:.1f}h") if after_h < min_window_hours else
        (TOO_EARLY, "no baseline events in before/after windows") if bc == 0 and ac == 0 else
        (NOT_FIXED, "fault rate did not drop") if bc == 0 or ac * window_hours > bc * after_h * max_ratio else (FIXED, "fault rate dropped"))
    return {"verdict": verdict_val, "reason": reason, "event": event, "fields": [f"{k}{op}{v}" for k, op, v in fields], "merged_at": m_ts, "elapsed_hours": round(elapsed_h, 2),
            "after_hours": round(after_h, 2), "window_hours": window_hours, "before_count": bc, "before_rate": br, "after_count": ac, "after_rate": ar, "bad_lines": bad, "read_errors": errors}

def format_reopen_comment(res: Mapping[str, Any]) -> str:
    if res.get("verdict") != NOT_FIXED:
        raise ValueError(f"refusing to reopen on verdict {res.get('verdict')!r}")
    if any(isinstance(res.get(k), bool) or not isinstance(res.get(k), (int, float)) for k in ("before_count", "before_rate", "after_count", "after_rate")):
        raise ValueError("cannot reopen without numeric before/after counts and rates")
    return (f"Post-merge fix verification: **{res['verdict']}** for `{' '.join([str(res['event']), *(str(f) for f in res.get('fields', ()))])}`.\n"
            f"- Before ({res['window_hours']:.1f}h): {res['before_count']} ({res['before_rate']:.2f}/d)\n- After ({res.get('after_hours', res['elapsed_hours']):.1f}h): {res['after_count']} ({res['after_rate']:.2f}/d)\n- Reason: {res['reason']} (unreadable lines skipped: {res['bad_lines']})")

MAC_OPS_REPO, DEFAULT_PROOF = "shyamsivakumar/mac-ops", "evidence/check-proof.md"
MAC_OPS_MODULE_REGISTRIES: frozenset[str] = frozenset({"coordinator/PARTS.md", "policy/fr_dp.json", "scripts/design_matrix.py"})
_NOT_IN_PATH, _FILE_END = r"(?<![A-Za-z0-9_.*~/\\-])", r"(?!\.[A-Za-z0-9])(?![A-Za-z0-9_/\\])"
FILE_TOKEN = re.compile(_NOT_IN_PATH + r"[A-Za-z0-9_.*-]+\.(?:py|js|mjs|cjs|json|md|sh|ts|tsx|jsx|yml|yaml|cfg|toml|txt|html|css|swift)" + _FILE_END)
DOCKERFILE_TOKEN = re.compile(_NOT_IN_PATH + r"Dockerfile(?:\.[A-Za-z0-9_-]+)?\b")
def token_matches_any(token: str, tokens: Iterable[str]) -> bool:
    t_norm = re.sub(r"^(?:\./)+", "", token)
    for other in tokens:
        o_norm = re.sub(r"^(?:\./)+", "", other)
        if t_norm == o_norm or (not ("/" in token and "/" in other) and t_norm.rsplit("/", 1)[-1] == o_norm.rsplit("/", 1)[-1]):
            return True
    return False
def evidence_dir(proof_path: str | None, *, default_proof: str = DEFAULT_PROOF) -> str:
    return "" if not proof_path or proof_path == default_proof else posixpath.dirname(proof_path.rstrip("/"))
def in_evidence(path: str, evidence: str | None = "") -> bool:
    directory = (evidence or "").rstrip("/")
    return directory.startswith("evidence/") and path.startswith(directory + "/")
def is_test_file(name: str) -> bool:
    return name.startswith("test_") and name.endswith(".py")
def named_sources(changed: Iterable[str], tokens: Any = None) -> list[str]:
    return [path for path in changed if not path.startswith(("evidence/", "tests/"))]
def token_matches(path: str, token: str, *, match_dir: bool = False) -> bool:
    qualified, target, base = "/" in token, token, posixpath.basename(path)
    while target.startswith("./"):
        target = target[2:]
    if path == target or (not qualified and base == target) or ((qualified or match_dir) and target and path.startswith(target.rstrip("/") + "/")):
        return True
    if "*" in target or "?" in target:
        pattern = target.replace("[", "[[]")
        return fnmatch.fnmatchcase(path, pattern) or (not qualified and fnmatch.fnmatchcase(base, pattern))
    return False
def in_scope(path: str, tokens: Iterable[str], changed: Iterable[str] = (), evidence: str | None = "") -> tuple[bool, str]:
    base = posixpath.basename(path)
    if in_evidence(path, evidence):
        return True, f"{path} is the ticket's evidence and travels with the change"
    for token in tokens:
        if token_matches(path, token):
            return True, f"{path} is named by {token}"
    if path.startswith("tests/") and is_test_file(base):
        stem = posixpath.splitext(base)[0].removeprefix("test_")
        for other in named_sources(changed, tokens):
            if stem == posixpath.splitext(posixpath.basename(other))[0]:
                return True, f"{path} tests {other}"
    return False, ""
def names_a_scope(tokens: Iterable[str]) -> bool:
    return any(any(c in t for c in "*?[/") or FILE_TOKEN.fullmatch(t.rsplit("/", 1)[-1]) is not None
               or DOCKERFILE_TOKEN.fullmatch(t.rsplit("/", 1)[-1]) is not None for t in tokens)
def _is_coordinator_bin_module(path: Any) -> bool:
    name = path[len("coordinator/tools/"):] if isinstance(path, str) and path.startswith("coordinator/tools/") else ""
    return bool(name) and "/" not in name and not name.startswith(".") and name.endswith(".py")
def evaluate_scope(files: Iterable[str], tokens: Collection[str], excluded: Collection[str] = (),
                   evidence: str | None = "", error: str = "", *, strict: bool = True,
                   added: Iterable[str] | None = (), repo: str | None = MAC_OPS_REPO) -> dict[str, Any]:
    if error:
        return {"item": "scope", "status": "fail", "required": True, "unknown": True,
                "detail": f"the files of the pull request were not read to the end, so the scope cannot be judged: {error}"}
    file_list = list(files)
    if blocked := [p for p in file_list if any(token_matches(p, t, match_dir=True) for t in excluded)]:
        return {"item": "scope", "status": "fail", "required": True, "detail": "the ticket excludes it: " + ", ".join(sorted(blocked))}
    if not tokens or not names_a_scope(tokens):
        return {"item": "scope", "status": "fail" if strict else "pass", "required": True,
                "detail": ("the ticket names no file in this repository, so the scope cannot be judged: the ticket has to name the files it changes"
                           if strict else "no excluded files changed (product repo scope reviewed by gate)")}
    scope_set = set(file_list)
    registry_allowed = (strict and (repo or "").lower() == MAC_OPS_REPO.lower()
                        and any(p in scope_set and _is_coordinator_bin_module(p) and in_scope(p, tokens, file_list, evidence)[0] for p in (added or ())))
    test_changed = ([p for p in file_list if p not in MAC_OPS_MODULE_REGISTRIES or any(token_matches(p, t) for t in tokens)]
                    if registry_allowed else file_list)
    if outside := [p for p in file_list if not in_scope(p, tokens, test_changed, evidence)[0] and not (registry_allowed and p in MAC_OPS_MODULE_REGISTRIES)]:
        return {"item": "scope", "status": "fail" if strict else "pass", "required": True,
                "detail": (("outside the ticket's stated scope: " if strict else "no excluded files changed (product repo scope reviewed by gate; additional files: ")
                           + ", ".join(sorted(outside)) + ("" if strict else ")"))}
    return {"item": "scope", "status": "pass", "required": True, "detail": "every changed file is inside the ticket's stated scope"}

SRW_REPO, SRW_CHECK_CONTEXT = "shyamsivakumar/strategy-replay-workbench", "srw/agent-check"
PASS, FAIL, SKIPPED = "pass", "fail", "skipped"
CHECKED_COMMIT = re.compile(r"(?m)^Checked commit: `([0-9a-f]{40})`$")
COST_REPORT = "evidence/MO-1068/cost-report.md"
COST_NOTE = re.compile(r"(?im)^[ \t>*-]*(cost|cost note|kosten)[ \t]*[:\-][ \t]*\S")
TICKET_KEY = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)\b")
ISSUE_REF = re.compile(r"(?:refs|fixes|closes|resolves)[ \t]+#(\d+)", re.IGNORECASE)
PIPE_SPLIT = re.compile(r"(?<!\\)\|")
PROOF_HEADERS: tuple[tuple[str, ...], ...] = (
    ("check", "command", "result"), ("check", "command", "result", "detail"), ("check", "command", "result", "detail", "seconds"))
REVERT_PROOF_HEADERS = PROOF_HEADERS
RESULT_LINE = re.compile(r"(?i)^(?:[-*+]\s+)?(?P<name>[^:]+?)\s*:\s*(?P<result>passed|failed|not run)\s*$")
_REVERT_RECEIPT_LINES: frozenset[str] = frozenset({
    "Command: `python3 scripts/mac_ops_fast_check.py`", "Working tree clean when the checks ran: yes", "Run result: passed"})
def changed_proof(files: Iterable[str], proof_path: str) -> bool:
    return proof_path in files
def item_proof(state: str, path: str, detail: str = "") -> dict[str, Any]:
    if state == "found":
        return {"item": "proof file", "status": PASS, "required": True, "detail": f"{path} is present"}
    if state == "missing":
        return {"item": "proof file", "status": FAIL, "required": True,
                "detail": detail or f"the pull request carries no proof file at {path}"}
    return {"item": "proof file", "status": FAIL, "required": True, "unknown": True,
            "detail": f"the proof file at {path} could not be read, so the checks are unproven"}
def latest_status(statuses: Iterable[Mapping[str, Any]], context: str) -> Mapping[str, Any] | None:
    return next((status for status in statuses if status.get("context") == context), None)
def item_agent_check(repo: str | None, head: str, pr_body: str | None,
                     statuses: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    if (repo or "").lower() == SRW_REPO.lower():
        status = latest_status(statuses, SRW_CHECK_CONTEXT)
        state = status.get("state") if status else "missing"
        return {"item": "proof file", "status": PASS if state == "success" else FAIL, "required": True,
                "detail": f"{SRW_CHECK_CONTEXT} is {state} on {head}"}
    line = f"Builder check: PASS {head}"
    found = any(row.strip() == line for row in (pr_body or "").splitlines())
    return {"item": "proof file", "status": PASS if found else FAIL, "required": True,
            "detail": f"the pull request body has {'the' if found else 'no'} line `{line}`"}
def item_checks_skipped(repo: str) -> dict[str, Any]:
    return {"item": "checks", "status": SKIPPED, "required": False,
            "detail": f"the proof table is read for {MAC_OPS_REPO} only; {repo} has no proof table"}
def split_cells(line: str) -> list[str]:
    inner = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip().replace("\\|", "|") for cell in PIPE_SPLIT.split(inner)]
def proof_rows(text: str | None, *, headers: Collection[tuple[str, ...]] = PROOF_HEADERS) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    header_seen = in_table = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            in_table = False
            continue
        if "|" not in line:
            if in_table:
                rows.append((line, ""))
            elif plain := RESULT_LINE.match(line):
                rows.append((plain.group("name").strip(), plain.group("result").lower()))
            continue
        cells = split_cells(line)
        if cells and all(cell and set(cell) <= set("-: ") for cell in cells):
            continue
        name = cells[0] if cells else ""
        if not header_seen and tuple(cell.lower() for cell in cells) in headers:
            header_seen = in_table = True
            continue
        in_table = True
        rows.append((name or "(unnamed row)", cells[2].lower() if len(cells) > 2 else ""))
    return rows
def item_checks(state: str, text: str | None, *, headers: Collection[tuple[str, ...]] = PROOF_HEADERS) -> dict[str, Any]:
    if state != "found":
        item: dict[str, Any] = {"item": "checks", "status": SKIPPED, "required": True, "detail": "there is no proof file to read"}
        if state != "missing":
            item["unknown"] = True
        return item
    rows = proof_rows(text, headers=headers)
    if not rows:
        return {"item": "checks", "status": FAIL, "required": True, "detail": "the proof file lists no check"}
    if failed := [f"{name} ({result or 'no result recorded'})" for name, result in rows if result != "passed"]:
        return {"item": "checks", "status": FAIL, "required": True,
                "detail": "the proof file lists a check that is not passed: " + ", ".join(failed)}
    return {"item": "checks", "status": PASS, "required": True,
            "detail": f"every one of the {len(rows)} checks the proof file lists passed"}
def item_cost(body: str | None, report_state: str, detail: str = "") -> dict[str, Any]:
    if report_state == "absent":
        return {"item": "cost note", "status": SKIPPED, "required": False,
                "detail": f"the MO-1068 cost report ({COST_REPORT}) does not exist yet"}
    if report_state == "unknown":
        return {"item": "cost note", "status": FAIL, "required": True, "unknown": True,
                "detail": f"the lookup of the cost report did not answer, so the cost note cannot be confirmed: {detail}"}
    if COST_NOTE.search(body or ""):
        return {"item": "cost note", "status": PASS, "required": True, "detail": "the pull request body carries a cost note"}
    return {"item": "cost note", "status": FAIL, "required": True,
            "detail": "the cost report exists, but the pull request body carries no cost note"}
def failures(items: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [item for item in items if item["status"] == FAIL]
def blocking(items: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [item for item in items if item["status"] == FAIL or (item["status"] == SKIPPED and item.get("required", True))]
def report(items: Iterable[Mapping[str, Any]], target: str = "") -> str:
    item_list = list(items)
    lines = [f"{item['item']}: {item['status']} - {item['detail']}" for item in item_list]
    lines.append(f"RESULT: {'FAIL' if blocking(item_list) else 'PASS'}{(' ' + target) if target else ''}")
    return "\n".join(lines)
def ticket_key(title: str | None) -> str | None:
    return match.group(1) if (match := TICKET_KEY.match(title or "")) else None
def issue_of(body: str | None) -> int | None:
    return int(match.group(1)) if (match := ISSUE_REF.search(body or "")) else None
def _revert_receipt(text: str | None) -> tuple[str | None, dict[str, Any] | None]:
    body = text or ""
    if not (checked := CHECKED_COMMIT.search(body)):
        return None, None
    table = body.partition("\n| Check | Command | Result | Detail | Seconds |\n")[2].partition("\n\n")[0]
    if _REVERT_RECEIPT_LINES <= set(body.splitlines()) and proof_rows(table):
        checks = item_checks("found", body)
        if checks["status"] == PASS:
            return checked[1], checks
    return checked[1], None

PARTIAL_LINE, PARTIAL_WORD = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial:\**[ \t]*yes[ \t]*\**[ \t]*\.?[ \t]*$"), re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial\.\**(?:[ \t]|$)")
PARTIAL_TITLE, NEXT_HEADING = re.compile(r"(?i)(?<![\w-])partial(?![\w-])"), re.compile(r"(?m)^#{1,2}[ \t]")
LEFT_HEADING, CLOSING_WORD = re.compile(r"(?im)^(#{2,3})[ \t]+Left for later[ \t]*:?[ \t]*$"), re.compile(r"(?i)\b(?:closes?|closed|fix(?:es|ed)?|resolves?|resolved)\b")
ACCEPTANCE_HEADING, ACCEPTANCE_ITEM = re.compile(r"(?im)^#{2,3}[ \t]+Acceptance\b[^\n]*$"), re.compile(r"(?m)^(?:[-*]|\d+[.)])[ \t]+(\S.*?)[ \t]*$")
CLOSING_URL = re.compile(r"^[ \t]*:?[ \t]*https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/(\d+)\b", re.IGNORECASE)
_PR_REF_NUMBER, _PR_REF_OPEN = re.compile(r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)"), re.compile(r"^[ \t]*:?[ \t]*$")
_PR_REF_SEPARATOR, _EMPTY_LEFT = re.compile(r"^[ \t]*(?:,[ \t]*(?:(?:and|&)[ \t]*)?|(?:and|&)[ \t]*)?$"), re.compile(r"(?i)^(?:[-*•]\s*)?(?:\(?none\)?|nothing|n/?a|no remaining(?: work)?|empty)\.?\s*$")
_TILDE_BLOCK, _UNCLOSED_TICK, _HTML_COMMENT = re.compile(r"(?ms)^~{3,}.*?(?:^~{3,}\s*$|\Z)"), re.compile(r"(?ms)^`{3,}.*\Z"), re.compile(r"(?s)<!--.*?-->")
SIZE_EXCLUDED_PREFIXES: tuple[str, ...] = ("evidence/", "docs/", "evals/harbor/tasks/")
STRICT_SIZE_REPOS: frozenset[str] = frozenset()  # Shyam 2026-12-06: the mac-ops size cap is lifted; size is guidance in every repo
RECUT_LINES, PARTIAL_MIN_LINES, DELETION_ONLY_UNWIRE_MAX = 300, 200, 150
def _heading_body(text: str, heading: re.Match[str]) -> str:
    return re.compile(rf"(?m)^#{{1,{len(heading.group(1))}}}[ \t]").split(text[heading.end():], 1)[0].strip()
def acceptance_items(body: str | None) -> list[str]:
    text = (body or "").replace("\r\n", "\n")
    return ACCEPTANCE_ITEM.findall(NEXT_HEADING.split(text[h.end():], 1)[0]) if (h := ACCEPTANCE_HEADING.search(text)) else []
def partial_claim(body: str | None, title: str | None = "") -> str | None:
    text = _FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n"))
    return (_heading_body(text, h) if (h := LEFT_HEADING.search(text)) else "") if (PARTIAL_LINE.search(text) or PARTIAL_WORD.search(text) or PARTIAL_TITLE.search(title or "")) else None
def _left_for_later_section(text: str) -> str:
    return next((s for h in LEFT_HEADING.finditer(text) for s in (_heading_body(text, h),) if (lines := [ln.strip() for ln in s.splitlines() if ln.strip()]) and not all(_EMPTY_LEFT.match(ln) for ln in lines)), "")
def _reference_numbers(line: str, start: int) -> list[tuple[str | None, int]]:
    numbers, position, gap = [], start, _PR_REF_OPEN
    for token in _PR_REF_NUMBER.finditer(line, start):
        if not gap.match(line[position:token.start()]):
            break
        numbers.append((token.group(1), int(token.group(2))))
        position, gap = token.end(), _PR_REF_SEPARATOR
    return numbers
def closing_issue_refs(body: str | None) -> list[str]:
    text = re.sub(r"`[^`\n]*`", " ", _HTML_COMMENT.sub(" ", _UNCLOSED_TICK.sub(" ", _TILDE_BLOCK.sub(" ", _FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n"))))))
    found: list[str] = []
    for line in text.splitlines():
        qualified = [tok.span() for tok in _PR_REF_NUMBER.finditer(line)]
        for m in CLOSING_WORD.finditer(line):
            if any(s <= m.start() < e for s, e in qualified) or (m.start() and line[m.start() - 1] in "'\"`"):
                continue
            if url := CLOSING_URL.match(line[m.end():]):
                found.append(f"{m[0]} {url[1]}#{url[2]}")
            else:
                found.extend(f"{m[0]} {f'{r}#{n}' if r else f'#{n}'}" for r, n in _reference_numbers(line, m.end()))
    return found
def partial_closing_refs(body: str | None, title: str | None = "") -> list[str]:
    text = _TILDE_BLOCK.sub(" ", _FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n")))
    return [] if partial_claim(body, title) is None and not _left_for_later_section(text) else closing_issue_refs(body)
def is_test_file_entry(f: Mapping[str, Any]) -> bool:
    name = str(f["filename"])
    return (base := name.rsplit("/", 1)[-1]).startswith("test_") or base.endswith("_test.py") or "selftest" in name or "tests" in name.split("/")
def counted_code_file(f: Mapping[str, Any]) -> bool:
    name = str(f["filename"])
    return not (name.startswith(SIZE_EXCLUDED_PREFIXES) or name.endswith(".md") or "fixtures" in name.split("/") or "proof" in name.rsplit("/", 1)[-1] or (f.get("status") != "added" and is_test_file_entry(f)))
def _patch_lines(f: Mapping[str, Any], sign: str) -> list[str]:
    return [ln[1:].strip() for ln in (f.get("patch") or "").splitlines() if ln.startswith(sign) and not ln.startswith(sign * 3) and ln[1:].strip()]
def moved_lines(files: Iterable[Mapping[str, Any]]) -> int:
    fl = list(files)
    return sum((Counter(t for f in fl for t in _patch_lines(f, "-")) & Counter(t for f in fl for t in _patch_lines(f, "+"))).values())
def code_size(files: Iterable[Mapping[str, Any]]) -> tuple[int, int]:
    code = [f for f in files if counted_code_file(f)]
    added = sum(len(_patch_lines(f, "+")) if f.get("patch") is not None else int(f["additions"]) for f in code)
    return added - moved_lines([f for f in code if f.get("patch") is not None]), len(code)
def size_numbers(files: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    fl = list(files)
    runtime, count = code_size(fl)
    return {"runtime": runtime, "proof": sum(int(f["additions"]) + int(f["deletions"]) for f in fl if not counted_code_file(f) and not str(f["filename"]).startswith("docs/") and (str(f["filename"]).startswith("evidence/") or not str(f["filename"]).endswith(".md"))), "files": count}
def deletion_only_summary(files: Iterable[Mapping[str, Any]], max_unwire: int = DELETION_ONLY_UNWIRE_MAX) -> dict[str, int] | None:
    non_ev = [f for f in files if not str(f["filename"]).startswith("evidence/")]
    removed = [f for f in non_ev if f.get("status") == "removed"]
    if not non_ev or not any(counted_code_file(f) for f in removed) or any(f.get("status") not in ("removed", "modified") or f.get("binary") for f in non_ev):
        return None
    kept = [f for f in non_ev if f.get("status") == "modified"]
    kept_lines = sum(int(f["additions"]) + int(f["deletions"]) for f in kept)
    return None if kept_lines > max_unwire else {"deleted_files": len(removed), "deleted_lines": sum(int(f["deletions"]) for f in removed), "kept_files": len(kept), "kept_lines": kept_lines}
def is_deletion_only(files: Iterable[Mapping[str, Any]], max_unwire: int = DELETION_ONLY_UNWIRE_MAX) -> bool:
    return deletion_only_summary(files, max_unwire) is not None
def _is_size_meta(path: str) -> bool:
    return path.startswith(SIZE_EXCLUDED_PREFIXES) or path.endswith(".md")
def is_new_web_only(files: Iterable[Mapping[str, Any]]) -> bool:
    fl = list(files)
    if any(((p := str(f.get("previous_filename") or "")) and not _is_size_meta(p)) or (f.get("status") == "renamed" and (not p or not _is_size_meta(p))) for f in fl):
        return False
    non_meta = [f for f in fl if not _is_size_meta(str(f["filename"]))]
    code = [f for f in non_meta if counted_code_file(f)]
    return bool(code) and all(f.get("status") == "added" for f in non_meta) and all("web" in str(f["filename"]).split("/")[:-1] for f in code)
def size_text(files: Iterable[Mapping[str, Any]], cap_lines: int, cap_files: int, *, guidance: bool = False) -> str:
    fl = list(files)
    n = size_numbers(fl)
    label = f"guidance {cap_lines} lines, {cap_files} files — a builder may exceed this when splitting would only create a dependent chain of PRs; judge on findings, not size alone" if guidance else f"caps {cap_lines} lines, {cap_files} files"
    text = f"Computed counts, from the same function as `ticket size`; do not recount: runtime {n['runtime']} code lines in {n['files']} code files ({label}); proof, fixture and evidence lines {n['proof']}. The cap counts runtime code only."
    if guidance and is_new_web_only(fl):
        text += " New files under web/ (no existing behavior changed): never re-cut for size."
    if (s := deletion_only_summary(fl, cap_lines)) is not None:
        text += (f" Deletion-only exception (preliminary count match: {s['deleted_files']} deleted files, {s['deleted_lines']} deleted lines; {s['kept_lines']} changed lines in {s['kept_files']} kept files <= {cap_lines} unwiring cap): "
                 f"grant exemption from the {cap_lines}-line and {cap_files}-file caps only after confirming kept-file edits are unwiring only, no kept callers remain, deleted tests/fixtures/proofs only cover deleted modules (tests covering kept code may not be deleted), and required (a)/(b)/(c) proofs pass.")
    return text
def edited_proof_or_test(files: Iterable[Mapping[str, Any]], max_unwire: int = DELETION_ONLY_UNWIRE_MAX) -> list[str]:
    fl = list(files)
    allow_removed = is_deletion_only(fl, max_unwire)
    return [str(f["filename"]) for f in fl if f.get("status") != "added" and not (allow_removed and f.get("status") == "removed") and (is_test_file_entry(f) or "proof" in str(f["filename"]).rsplit("/", 1)[-1] or str(f["filename"]).startswith("evidence/"))]
def partial_state(body: str | None, read_files: Callable[[], Iterable[Mapping[str, Any]]], title: str | None = "") -> bool | None:
    return None if (claim := partial_claim(body, title)) is None else bool(claim) and PARTIAL_MIN_LINES <= code_size(read_files())[0] <= RECUT_LINES
def thread_is_gone(report: Any) -> bool:
    text = report if isinstance(report, str) else json.dumps(report)
    return "thread_not_found" in text or "thread not found" in text
def pass_lines(reply: str | None, head: str | None = None) -> str:
    lines = [ln for raw in evidence_lines(reply) for ln in (raw if raw.startswith("CHECK RECORD:") else re.sub(r"[*`_]", "", raw),) if re.match(r"(?:PROVIDES|CHECK|CHECK RECORD|VERDICT):", ln)]
    return "\n".join(["VERDICT: PASS" if ln.startswith("VERDICT:") else ln for ln in lines] if head and minor_only_pass(reply or "", head, provides=False) else lines)

_MERGE_BAR = "\n\n".join((
    "Merge bar (Shyam, 2026-11-16). This overrides any stricter proof wording in the ticket.",
    "PASS when all of these hold:\n- The diff is correct: no bug you can point to at file:line.\n- The diff is scoped to the ticket: no runtime change outside it, no weakened unrelated test, no workflow file, no secret.\n- The repo check passed on this exact head (the status or the `Builder check: PASS <head>` line).",
    'Empirical proof (Shyam, 2026-11-30): be empirical, prove it empirically. Each acceptance check and each behavior claim (what the code now does) needs proof from a real run: the command and its output, a committed artifact path (for example `evidence/<KEY>-<n>/check-proof.md`), or before/after numbers. One command whose output covers several claims proves all of them. Background, attribution and plan sentences are not claims. For a bug fix, the proof shows the check failing on origin/main and passing on this head. A behavior claim or acceptance check backed only by prose ("done", "tests pass", "verified") is a major finding; the `Builder check: PASS <head>` line alone is not proof of a claim. This applies when the ticket has an "Empirical proof" section; for a ticket without one, list the gaps as minor under "Left for later".',
    'Beyond that, missing proof does not block. If the ticket asks for evidence the builder could not produce (a complete suite run, live or device receipts, acceptance artifacts), list each missing item as a minor finding headed "Left for later" and post that list as a PR comment before merging. Do not FAIL for missing proof alone.',
    "Exception, full proof bar kept: if the diff changes stop logic, exit logic, or trade execution (order placement, fills, sizing, booking of executed trades), every proof the ticket asks for is required, and missing proof is a major finding.",
    "Fixture or waiver, per acceptance case (Shyam, 2026-11-27). A case that names a fixture (a path in the repo) is proved with that fixture. A case with a `Waiver: <case> — <reason>` line in the ticket counts as met, including when the blast-radius rule below would otherwise ask for it: do not raise it as missing proof. The waiver is visible in the ticket, and you may still reject one whose reason does not hold, with a finding that names the case and why. A case that names neither a fixture nor a waiver is still required, and missing proof for it is a major finding under the exception above. Nothing else in this bar is weaker for a waiver.",
    "Deletion-only exception (Shyam, 2026-12-01): a PR whose diff only deletes files (plus at most 150 added-or-edited lines in kept files for import, route, link and config unwiring) is exempt from the 150-line and 3-file caps, and may delete tests, fixtures and proofs that only exercise deleted modules, when the PR shows (a) a git grep / import walk with no kept caller of any deleted path, (b) `timeout 900 bash scripts/check.sh` (or the repo's full check) CHECK: PASS on the head with the pinned dashboard case where applicable, and (c) the Bot 1 and parity proofs still pass where applicable. The gate still reviews it. Deleting any test that covers kept code is a major finding.",
    "Size guidance (Shyam, 2026-12-01): for product repositories, the 150-line and 3-file PR cap is guidance, not a hard cap. A builder may exceed it when splitting would only create a dependent chain of PRs. Judge the PR on its findings, not size alone. New files under `web/` that change no existing behavior are never re-cut for size. Keep paper-only rules, review holds and landing rules as they are. The `mac-ops` cap is lifted too (Shyam, 2026-12-06): size is guidance there as well.",
    "Zero-witness proof (Major finding): a proof that reports zero witnesses (0 matched cases, 0 replayed records, 0 tests executed, or an empty sample) counts as unmet and is a Major finding (`VERDICT: FAIL`).",
    "Trading-path golden-path proof (Major finding): for any diff touching trading, order, exit, stop, fill, sizing, copy, or provider-gate execution paths, require an end-to-end golden-path run (recorded production-shaped input to order or named refusal) on the exact PR head. Builder-written fixture-only proofs are a Major finding (`VERDICT: FAIL`).",
    "Single state owner (Major finding): any new cache or duplicated state (in-memory cache, file cache, shadow table, or second copy of state) is a Major finding (`VERDICT: FAIL`) unless the ticket explicitly names its single owner.",
    "Partial PRs never close their issue (Major finding): a partial PR (declared partial, partial title, or `## Left for later` holding undelivered ticket scope) must use `Refs #N`; any GitHub auto-closing keyword (`Closes #N`, `Fixes #N`, `Resolves #N`) in its PR body is a Major finding (`VERDICT: FAIL`).",
    "Say in one line which bar you applied and why.",
))
SEVERITY_BAR = "\n".join((
    "Severity bar (Shyam, 2026-11-19). This applies to every gate:",
    "- A finding is critical or major only when it is likely to happen in this fleet's real use, or would cause harm that is hard to undo: data loss, a merge or push that should not happen, a lane or queue that stays stuck, a secret leak, a wrong trade or exit. State in one sentence how it happens in practice: who or what triggers it, and how often.",
    "- A case that needs an unlikely sequence of events, an attacker inside our own agents, or input our own tools never produce is minor. Minors never fail a PR. List them under 'Left for later'; the Coordinator turns them into a follow-up issue.",
    "- A proof or check that fails the same way on origin/main is pre-existing: note it as minor, not the PR's finding. One that fails only on this PR's head, or fails differently, is the PR's finding. Compare against origin/main before calling a proof failure major.",
    "- If every remaining finding is minor, the verdict is PASS. A gate round with only minor findings passes when required CHECK/PROVIDES lines pass on the exact head.",
))
_REST = "\n\n".join((
    "Convergence rule (Shyam, 2026-11-18 09:55 PT, from Fable's review). This applies to every gate:\n- Round 1 must list every critical and major found, not just the first.\n- Round 2 and later: raise only findings in lines changed since the previous reviewed head, plus any earlier critical or major still open. Anything else you notice is a minor under 'Left for later'.\n- Every round lists all blocking findings it can find on the allowed lines, most severe first, and never stops at the first. End the findings with a `Failure paths checked:` line naming the failure paths you walked.\n- Earlier findings: confirm each is fixed; an unfixed earlier major still blocks.\n- After 3 review rounds without PASS, the PR is re-cut into smaller PRs or brought to Shyam; no 4th review as is.",
    "Failure blast radius (Shyam, 2026-11-18, after a sell-recovery check blocked every Bot 1 exit for 1.5 days):\n- For any change that can stop, skip or delay an order or an exit, state what happens to EVERY open trade when the new check fails or throws, and to trades unrelated to the bad input. A check that fails closed for all trades because of one record is a major finding, even if the ticket asks for it; flag the ticket instead.\n- Ask whether real production data could contain inputs the tests do not (old id formats, test trades, partial records). If the PR's proofs only use clean fixtures, list that as a major gap for exit and order paths.",
    "When a question is for Shyam, start it with 'Shyam,' so the board routes it to Needs you; otherwise the question goes to the coordinator.",
))
GATE_BAR = _MERGE_BAR + "\n\n" + SEVERITY_BAR + "\n\n" + _REST

KEEP_AT, MISSING = 7, "verdict_block_missing"
BLOCKING_WORD = re.compile(r"\b(?:critical|major)\b", re.IGNORECASE)
FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)
FOOTER = re.compile(r"^(?:CHECK|PROVIDES|VERDICT):.*$", re.MULTILINE)
SCORE_ASK = (
    "{bar}\n\n"
    "Below are the critical and major findings a reviewer raised on a pull request. Score each from 0 to 10 for how well it meets the severity bar: 10 is likely in real fleet use or hard to undo, 0 is an unlikely case that the bar calls minor.\n"
    "Reply with only a JSON list of {count} integers, one per finding, in order.\n\n{findings}"
)
def score_blocking(finding: Mapping[str, Any]) -> bool:
    return str(finding.get("severity")).lower() in ("critical", "major")
def findings_of(report: str) -> list[dict[str, Any]] | None:
    data = parse_verdict(report)
    return None if data is None else [f for f in data["findings"] if score_blocking(f)]
def scores_for(findings: Sequence[Mapping[str, Any]], call: Callable[[str], str | None], *, bar: str = SEVERITY_BAR,
               ask: str = SCORE_ASK, call_errors: tuple[type[BaseException], ...] = (OSError, ValueError)) -> list[int] | None:
    prompt = ask.format(bar=bar, count=len(findings), findings="\n".join(f"{i + 1}. {f['text']}" for i, f in enumerate(findings)))
    try:
        text = (call(prompt) or "").strip()
        fenced = FENCE.match(text)
        scores = json.loads(fenced.group(1) if fenced else text)
    except call_errors:
        return None
    if not (isinstance(scores, list) and len(scores) == len(findings) and all(type(n) is int and 0 <= n <= 10 for n in scores)):
        return None
    return [int(n) for n in scores]
def without(report: str, dropped: Collection[Mapping[str, Any]]) -> str:
    data = parse_verdict(report)
    if data is None:
        return report
    block = json.dumps({**data, "findings": [f for f in data["findings"] if f not in dropped]})
    return JSON_BLOCK.sub(lambda _: "```json\n" + block + "\n```", report)
def score_findings(report: str, call: Callable[[str], str | None], *, keep_at: int = KEEP_AT, bar: str = SEVERITY_BAR,
                   ask: str = SCORE_ASK, call_errors: tuple[type[BaseException], ...] = (OSError, ValueError),
                   scorer: Callable[[Sequence[Mapping[str, Any]], Callable[[str], str | None]], list[int] | None] | None = None) -> tuple[str, list[str]]:
    if read_verdict(report)[0] != "FAIL" or re.search(r"(?m)^(CHECK|PROVIDES): FAIL", report):
        return report, []
    findings = findings_of(report)
    if findings is None or len(BLOCKING_WORD.findall(report)) > len(findings) or any(len(BLOCKING_WORD.findall(str(f["text"]))) > 1 for f in findings):
        return report, []
    scores = (scorer(findings, call) if scorer is not None else scores_for(findings, call, bar=bar, ask=ask, call_errors=call_errors)) if findings else None
    if scores is None:
        return report, []
    dropped = [f for i, f in enumerate(findings) if scores[i] < keep_at]
    if not dropped:
        return report, []
    original, kept = report, FOOTER.findall(report)
    report = without(report, dropped)
    if not BLOCKING_WORD.search(report):
        kept = [line.replace("VERDICT: FAIL", "VERDICT: PASS") for line in kept]
        report = re.sub(r'("verdict":\s*)"FAIL"', r'\1"PASS"', re.sub(r"(?m)^VERDICT: FAIL", "VERDICT: PASS", report))
    if FOOTER.findall(report) != kept:
        return original, []
    titles = [(str(f["text"]).splitlines() or [""])[0][:160] for f in dropped]
    return "Second pass scored these below the merge bar and dropped them:\n" + "\n".join(f"- dropped: {t}" for t in titles) + "\n\n" + report, titles

LANE_REPOS: tuple[str, ...] = ("shyamsivakumar/mac-ops", "shyamsivakumar/strategy-replay-workbench", "shyamsivakumar/fantasy-football-toolkit", "shyamsivakumar/catalouge")
PERSONAL_OWNER, ASCEND_PARTS = "shyamsivakumar", ("action-underwriting-hub", "ascend-mcp", "data-ops", "/dbt", "/omni")
NO_LATER_MERGE = " This thread never merges this pull request later, whoever asks, and reports the request instead."
ACCEPTANCE_ASK = "Check every Acceptance item of the ticket on head {head}. Before the final CHECK and VERDICT lines, write one line per item as `ACCEPTANCE <n>: met | <evidence on head>` or `ACCEPTANCE <n>: unmet | <what is missing>`. A zero-witness proof (0 matched cases, 0 replayed records, 0 tests executed, or an empty sample) counts as unmet. An unmet item is a Major finding with `VERDICT: FAIL` unless the pull request is a declared partial that names the item under `## Left for later`."
PARTIAL_MARKER_ASK = " When the title or body calls the work partial, or `## Left for later` names ticket scope this diff does not deliver, and the body lacks the exact line `Partial: yes`, report a Major finding that tells the builder to add the line `Partial: yes`. If a partial PR body contains any GitHub auto-closing keyword (`Closes #N`, `Fixes #N`, `Resolves #N`), report a Major finding (`VERDICT: FAIL`) telling the builder to replace it with `Refs #N`."
PARTIAL_ASK = "This pull request is partial: its body has `Partial: yes` and lists the rest under `## Left for later`. Work listed there is no finding; anything missing that the list does not name is. The delivered part must be complete, safe and proven on its own. Nothing closes the issue. If the PR body uses any GitHub auto-closing keyword (`Closes #N`, `Fixes #N`, `Resolves #N`), report a Major finding (`VERDICT: FAIL`) telling the builder to replace it with `Refs #N`."
PARTIAL_PROVIDES = "Verify only the Provides claims the delivered part makes on head {head}; a claim the left work delivers is not checked. Include the exact line `PROVIDES: PASS {head}` before the final CHECK and VERDICT lines whenever every claim of the delivered part holds, and `PROVIDES: FAIL {head}` with `VERDICT: FAIL` when one does not. A PASS reply without the PROVIDES line is read as no verdict."
PROMPT_SCOPE, SHYAM_REVIEW_LABEL, SHYAM_REVIEW_HOLD = " This pull request's task is prompt, skill or playbook text.", "merge:shyam-review", "shyam review hold"
ANSWER_FORMAT = "When a turn ends by asking Shyam a question, put the question on one line, then 2 to 4 options as lines `1. <option>`, `2. <option>` and so on, and end with the line `(Recommended: <option text word for word>)`."
GATE_REVIEW_RULES = (
    "Type: review gate · finish in 4 minutes.\nCheck out nothing. Do NOT rerun the suite.\nRe-read prior gate findings and say whether each is resolved.\n"
    "Tag findings critical, major, minor with file:line. Runtime changes outside the task, unrelated test weakening, circular proof and workflow files are major; secrets are critical.\n"
    "List any test, selftest or fixture lines the PR deletes; a PR that removes test or selftest lines to satisfy a scope or size rule is a major finding. Exception (deletion-only PRs): a PR whose diff only deletes files plus at most 150 changed lines in kept files for import, route, link and config unwiring is exempt from the 150-line and 3-file caps and may delete tests, fixtures and proofs that ONLY exercise deleted modules when it shows (a) a git grep / import walk with no kept caller of any deleted path, (b) `timeout 900 bash scripts/check.sh` / repo check CHECK: PASS on head (with pinned dashboard case where applicable), and (c) Bot 1 and parity proofs still pass where applicable; deleting any test that covers kept code is still a major finding."
)
MAC_OPS_SIZE_BAR = "The strict cap for `mac-ops` is 300 counted lines and 3 code files (Shyam, 2026-12-02). Count new lines only. Lines moved between files are free."
PROOF_FOUND, PROOF_MISSING, PROOF_UNREADABLE = "found", "missing", "unreadable"
def check_records_required(repo: str, settings: Mapping[str, Any]) -> bool:
    return repo == MAC_OPS_REPO and settings.get("checkCountGuard") != "off"
def gate_verdict(report: str, head: str | None = None, *, check_names: Collection[str] | None = None) -> str | None:
    outcome = verdict(report)
    return None if (outcome == "PASS" and head is not None and (f"CHECK: PASS {head}" not in evidence_lines(report) or not check_record_count(report, head, check_names))) else outcome
def report_for_builder(report: str) -> str:
    if (data := parse_verdict(report)) is None:
        return report
    return report + "\n\nFindings from the verdict block:\n" + "\n".join(f"[{f.get('severity', '')}] {f.get('path', '')}:{f.get('line', '')} {f.get('text', '')} (fixed when: {f.get('fixed_when', '')})" for f in data["findings"])
def brief_base(message: str, head: str) -> str | None:
    return found.group(1) if (found := re.search(rf"git diff origin/(\S+?)\.\.\.{re.escape(head)}", message)) else None
def has_shyam_review_label(labels: Iterable[Any] | None) -> bool:
    return any((label.get("name") if isinstance(label, dict) else label) == SHYAM_REVIEW_LABEL for label in (labels or ()))
def merge_mode(repo: str, settings: Mapping[str, Any], ascend: bool | None = None, manual: bool = False,
               *, merge_repos: Collection[str] = (), personal_owner: str = PERSONAL_OWNER, ascend_parts: Iterable[str] = ASCEND_PARTS) -> str:
    if ascend is None:
        ascend = bool(settings.get("ascend", False) or repo.split("/")[0] != personal_owner or any(part in repo for part in ascend_parts))
    return "manual" if (settings.get("merge") == "manual" or manual) else "ascend" if ascend else ("lane" if repo in merge_repos else "reviewer")
def manual_gate_ending() -> str:
    return "Do not merge or close; Shyam merges passed PRs himself." + NO_LATER_MERGE
def gate_writes_tests(repo: str, settings: Mapping[str, Any]) -> bool:
    return repo == MAC_OPS_REPO and settings.get("gateWritesTests") == "on"
def gate_brief_prefix(json_verdict: bool = False, *, gate_bar: str = GATE_BAR, answer_format: str = ANSWER_FORMAT) -> str:
    parts = [GATE_REVIEW_RULES, gate_bar, MAC_OPS_SIZE_BAR, answer_format, "Never call emp. Never print secrets."]
    return "\n".join([*parts, JSON_VERDICT_ASK] if json_verdict else parts)
def gate_brief_prefix_sha(json_verdict: bool = False, *, gate_bar: str = GATE_BAR, answer_format: str = ANSWER_FORMAT) -> str:
    return hashlib.sha256(gate_brief_prefix(json_verdict=json_verdict, gate_bar=gate_bar, answer_format=answer_format).encode()).hexdigest()
def brief_merger(message: str, *, gate_bar: str = GATE_BAR, answer_format: str = ANSWER_FORMAT) -> str:
    if any(" trusted operator command is `gh pr merge " in line for line in evidence_lines(message)):
        return "reviewer-merges"
    if any(message.startswith(gate_brief_prefix(json_verdict=v, gate_bar=gate_bar, answer_format=answer_format) + "\n\nMerge owner: trusted launcher\n") for v in (False, True)):
        return "launcher-merges"
    return "reviewer-merges" if re.search(r"(?m)^If and only if CHECK and VERDICT are PASS on .+, run `gh pr merge ", message) else "lane-merges"
def _proof_section(state: str, text: str | None, path: str | None) -> str:
    if state == PROOF_FOUND:
        return f"Proof file `{path}` at this head:\n\n```\n{(text or '').strip()}\n```\n\nRead it before the diff. Every check it lists must be `passed`; a `failed` or `not run` check is a finding. It names the commit it checked: confirm that commit is this head or an ancestor of it, and that the diff between them only adds the proof file."
    if state == PROOF_UNREADABLE:
        return f"Proof file `{path}` could not be read ({text}). That is a failed read, not a confirmed absence: say so in one line, and treat the checks as unproven."
    return f"Proof file: this pull request carries none at `{path}`. Say so in one line; a missing proof file alone does not block."
def ui_visual_required(settings: Mapping[str, Any] | None, *, task_type: str | None = None,
                       labels: Iterable[str] | None = None) -> bool:
    if not (isinstance(settings, Mapping) and settings.get("uiVisualGate")):
        return False
    if isinstance(task_type, str) and task_type.strip().lower() == "ui":
        return True
    return any(isinstance(lbl, str) and lbl.strip().lower() == "type:ui" for lbl in (labels or ()))
def build_gate_brief(settings: Mapping[str, Any], repo: str, issue: int | str | None, number: int | str, head: str, publisher: Any,
                     base: str = "main", fast_forward_main: bool = True, ascend_override: bool | None = None, proof: str | None = None,
                     proof_path: str | None = None, proof_state: str | None = None, prompt: bool = False, json_verdict: bool = False,
                     partial: bool | None = None, sizes: str | None = None, manual: bool = False, acceptance: Iterable[str] | None = None,
                     ui_visual: bool = False,
                     *, merge_repos: Collection[str] = (), personal_owner: str = PERSONAL_OWNER, ascend_parts: Iterable[str] = ASCEND_PARTS,
                     answer_format: str = ANSWER_FORMAT, gate_bar: str = GATE_BAR, proof_section: Callable[[str, str | None, str | None], str] | None = None,
                     proof_missing: str = PROOF_MISSING) -> str:
    mode = merge_mode(repo, settings, ascend_override, manual=manual, merge_repos=merge_repos, personal_owner=personal_owner, ascend_parts=ascend_parts)
    lane = mode == "lane"
    merge = ((("Do not merge or fast-forward main: the lane does both on your verdict. Nothing closes the issue." if partial is not None else "Do not merge, close the issue or fast-forward main: the lane does all three on your verdict.") + NO_LATER_MERGE) if lane
             else "Ascend repo: do not merge; stop at the verdict." if mode == "ascend"
             else "Do not merge, close or fast-forward main. The launcher owns the merge." + NO_LATER_MERGE + f" The following landing checklist belongs to the launcher and trusted operators only. After CHECK, PROVIDES and VERDICT pass and GitHub checks are green, the launcher pins the squash merge to {head} with the same head check as `--match-head-commit {head}`. The launcher must report the merge commit or refusal.")
    provides_ask = (PARTIAL_ASK + " " + PARTIAL_PROVIDES.format(head=head)) if partial else f"Verify every Provides claim from the ticket on head {head}. A ticket with no Provides section has no claims, so it passes this check trivially. Include the exact line `PROVIDES: PASS {head}` before the final CHECK and VERDICT lines whenever every claim holds, and `PROVIDES: FAIL {head}` with `VERDICT: FAIL` when one does not. A PASS reply without the PROVIDES line is read as no verdict."
    fast_forward = "" if mode == "ascend" or lane or not fast_forward_main else " Only when that merge produced a merge commit, fast-forward this repository's local main to origin/main and never force: find the worktree that has main checked out in `git worktree list` and run `git fetch origin` then `git merge --ff-only origin/main` there; when no worktree has main checked out, run `git fetch origin main:main`. Report `git rev-parse main origin/main` (one hash twice) or the exact refusal. Fast-forward no other repository."
    close = ("" if lane else " Ascend repo: do not close the issue." if mode == "ascend" else
             f" Only when that merge produced a merge commit, verify every Provides claim from the ticket on that merge commit and report the commit SHA, evidence and result for each claim. If any Provides claim is false, missing or unverified, close nothing and report the refusal. Before the close, run the close checklist: `python3 coordinator/tools/close_check.py --repo {repo} --pr {number}" + (f" --issue {issue}" if issue is not None else "") + '` (the coordinator\'s mac-ops checkout holds it). If it ends `RESULT: FAIL`, send the work back to the builder with the failing item it names, close nothing, and report the refusal. ' + f'Only after every Provides claim passes on the merge commit and the checklist passes, close the ticket: run `gh issue close {issue} -R {repo} --comment "VERDICT: PASS. Merged via #{number} (<merge commit sha>)."` with <merge commit sha> the merge commit you reported, or read it with `gh pr view {number} -R {repo} --json mergeCommit --jq .mergeCommit.oid` when the merge output did not give it. On VERDICT: FAIL, or when the merge did not happen, close nothing.')
    if partial is not None and close and mode != "ascend":
        close = " Close nothing: this pull request is partial, so the issue stays open."
    if issue is None:
        close = " No ticket is associated with this PR; close no issue."
    check = f"Confirm srw/agent-check success on {head} using gh api repos/{repo}/commits/{head}/statuses." if publisher else f"Confirm the exact PR-body line `Builder check: PASS {head}`."
    task = f"https://github.com/{repo}/issues/{issue}" if issue is not None else f"https://github.com/{repo}/pull/{number}"
    label, source = (f"{settings['key']}-{issue}" if issue is not None else f"{settings['key']} PR"), ("ticket" if issue is not None else "PR description")
    receipt_state = proof_state or (PROOF_FOUND if proof else proof_missing)
    proof_text = (_proof_section if proof_section is None else proof_section)(receipt_state, proof, proof_path)
    if check_records_required(repo, settings):
        proof_text = f"Proof file: this pull request carries none at `{proof_path}`. The gate must retry." if receipt_state == proof_missing else proof_text.replace("only adds the proof file", "only adds or refreshes the proof file")
        check += f"\nBefore reviewing the diff or giving a verdict, read the proof file's check rows and run `gh pr view {number} -R {repo} --json headRefOid,statusCheckRollup`. Confirm both are for {head}. Confirm the receipt records a clean passing run. Use `git merge-base --is-ancestor` and `git diff --name-only <checked commit> <PR head>` to verify its scope. If the receipt names an ancestor, the only changed file may be the receipt itself. An empty rollup is unverified. If either source cannot be read or lists zero checks, report the gap and leave out the CHECK, PROVIDES and VERDICT lines and the JSON verdict so the gate can retry. The retry instruction overrides the reply format below. Object only to objective gaps such as later file changes, a required output without evidence, or a failed, skipped or pending check. When all checks pass, keep the check findings list empty. Before CHECK: PASS, cite a passed receipt row on its own line as `CHECK RECORD: {head} <check name> | passed`. Use the receipt's exact check name. A PASS without that record is discarded."
    if sizes:
        proof_text += "\n" + sizes
    writes_tests = gate_writes_tests(repo, settings)
    prefix = gate_brief_prefix(json_verdict=json_verdict or writes_tests, gate_bar=gate_bar, answer_format=answer_format)
    if writes_tests:
        prefix += "\n\nAdd a `Failing test:` line to every Major finding with the path and exact command. Use one new `tests/test_*.py` module with an assertion that fails on the reviewed head. Use `python3 -m unittest tests.test_name` with the module name matching the file. Keep the test self-contained and use fixtures or mocks for subprocesses, host files and network calls. In the JSON finding, set `failing_test` to an object with `path`, `content` and `command` strings. Put the file content only in that JSON field. When you cannot write one, say `Failing test: none (<why>)` and use `none (<why>)` as the JSON field. The harness runs the test. Keep the severity even when there is no test."
    acceptance_ask = "" if issue is None else ("\n" + ACCEPTANCE_ASK.format(head=head) + (PARTIAL_MARKER_ASK if partial is False else "") + " " + ("The ticket's Acceptance items:\n" + "\n".join(f"{n}. {item}" for n, item in enumerate(acceptance, 1)) if acceptance else "Number the items in the order the ticket lists them."))
    ui_ask = "" if not ui_visual else f"\nUI visual gate: run `python3 scripts/ui_evidence.py verify --dir evidence/{label}/ui --head {head} --repo {repo}`, inspect the rendered screenshots visually, and include exact-head `UI_VISUAL: PASS {head}` before CHECK and VERDICT (or `UI_VISUAL: FAIL {head}` with `VERDICT: FAIL` and structured findings if visual defects exist or evidence is missing/tampered)."
    tail = f"{label} review and merge{PROMPT_SCOPE if prompt else ''} · #{number} {head}\nTask: {task}\nRead the {source} and diff only: `git fetch origin && git diff origin/{base}...{head}`.\n{check}\n{proof_text}{ui_ask}\nReconfirm the PR head is {head}; otherwise CHECK: FAIL. End `CHECK: PASS {head}` or `CHECK: FAIL {head}`, then exactly `VERDICT: PASS` or `VERDICT: FAIL`, as plain text with no markdown and no sentence after them.\n{manual_gate_ending() if mode == 'manual' else merge + fast_forward + close} {provides_ask}{acceptance_ask}"
    return prefix + "\n\n" + ("Merge owner: trusted launcher\n" if mode == "reviewer" else "") + tail

FINDING_CLASSES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("scope", re.compile(r"(?i)\bedits?\b[^.\n]{0,30}\b(?:proofs?|tests?)\b|\boutside (?:the |this )?(?:ticket|scope)|\bscope drift\b|\bbelongs? in (?:its own|another|a separate)\b")),
    ("size", re.compile(r"(?i)\b\d+[- ](?:counted[- ]|changed[- ]|code[- ])*lines?\b[^.\n]{0,60}\b(?:cap|limit|aggregate)\b|\b(?:size|line|file) cap\b|\bover the cap\b|\b150[- ]line\b|\bcode files? (?:against|over)\b")),
    ("proof", re.compile(r"(?i)\bunproved\b|\bnot proved\b|\bproofs? (?:does not|doesn't|never|only|starts|hashes|calls)\b|\bnever exercised\b|\bis (?:still )?missing\b|\bno (?:owed|demonstrated|valid)\b|\bcase is missing\b|\breceipt\b")),
)
FINDING = re.compile(r"^\s*(?:[-*>] +|\d+[.)] +)?(?:#{1,6} +)?\**\[?(critical|major|minor)\b"
                     r"(?:\]|\*+|[ \t]*(?:\d+[.:)]|[:.,—–·-]|(?=\()))[ \t]*\**[ \t]*", re.I | re.M)
END = re.compile(r"\n[ \t]*(?:#{1,6} |(?:CHECK|PROVIDES|UI_VISUAL|VERDICT):|```json\b)", re.I)
LOCATION, LINK = re.compile(r"[\w./-]+:\d+(?::\d+)?(?:[,–-]\d+)*"), re.compile(r"\[([^\]\n]+)\]\(([^)\n]+)\)")
FINDING_PATH = re.compile(
    r"(?<![\w./:@-])(?:[.~]?/)?(?:(?:[\w.-]+/){2,}[\w-]+|"
    r"(?:[\w.-]+/)*(?:[\w.-]*\.[A-Za-z][\w-]*|[\w-]+(?=:\d)|Makefile|Dockerfile|README|LICENSE))(?![\w/-]|\.[\w-])"
)
REFUSALS: dict[str, str] = {
    "SIZE_CAP": r"\bover (?:the )?(?:size|line|file) cap\b|\b(?:exceeds?|against) (?:the )?(?:strict )?(?:\d+[- ](?:runtime |code )?(?:lines?|files?)|size) (?:cap|limit)\b",
    "ROUND_CAP": r"\breached the (?:gate )?round cap\b|\bround cap (?:reached|exhausted)\b",
    "PROOF_RECEIPT": r"\b(?:missing|invalid) (?:check )?proof receipt\b|\bproof receipt (?:is (?:missing|invalid|stale)|names the wrong head)\b",
    "POLICY_SCOPE": r"\bout-of-scope (?:edits?|runtime changes?)\b|\boutside (?:the |this )?(?:ticket(?:'s)? |declared |allowed )scope\b|\bscope check refused\b",
}
MODES: frozenset[str] = frozenset({*REFUSALS, "LOGIC_STATE", "LOGIC_WRONG_RESULT", "CLAIM_UNMET", "PROOF_GAP", "unlabeled"})
FINDING_EVENT, LABEL_EVENT = "gate_finding", "gate_finding_label"
def scope_refused_in_queue(repo: str | None, number: int | str, head: str | None, queue: Any) -> bool:
    if not repo or not head or not isinstance(queue, Mapping):
        return False
    heads = queue.get("scopeHeads")
    state = heads.get(f"gate:{repo}#{number}:{head}") if isinstance(heads, Mapping) else None
    refused = state.get("refused") if isinstance(state, Mapping) else None
    return isinstance(refused, list) and len(refused) > 0
def gatekeep_gave_up_in_queue(repo: str, number: int | str, head: str, queue: Any) -> bool:
    heads = queue.get("gatedHeads") if isinstance(queue, Mapping) else None
    state = heads.get(f"gate:{repo}#{number}:{head}") if isinstance(heads, Mapping) else None
    return isinstance(state, Mapping) and bool(state.get("givenUp"))
def classify_failure(report: str, size: str, prev_lines: Mapping[str, Collection[Any]]) -> str:
    if size == "recut":
        return "size"
    if "fails the same on origin/main" in report.lower():
        return "environment"
    findings = read_verdict(report)[1]
    if not findings:
        return "logic"
    blocking = [(f["path"], f.get("line")) for f in findings if f["severity"] in ("critical", "major")]
    if not blocking:
        return "minor_only"
    return "moved_bar" if all(line in prev_lines.get(path, ()) for path, line in blocking) else "logic"
def finding_class(report: str, *, finding_classes: Sequence[tuple[str, re.Pattern[str]]] = FINDING_CLASSES) -> str | None:
    findings = read_verdict(report)[1]
    texts = [str(f["text"]) for f in findings if f["severity"] in ("critical", "major")]
    if not findings:
        texts = [part for part in report.split("\n\n") if re.search(r"(?i)\b(?:critical|major)\b", part)]
    return next((name for name, pattern in finding_classes if pattern.search(texts[0].split(". ")[0])), "logic") if texts else None
def route_for(cls: str | None) -> str:
    return "recut" if cls == "size" else "today"
def failure_class(report: str, size: str, prev_lines: Mapping[str, Collection[Any]],
                  *, finding_classes: Sequence[tuple[str, re.Pattern[str]]] = FINDING_CLASSES) -> str:
    cls = classify_failure(report, size, prev_lines)
    return (finding_class(report, finding_classes=finding_classes) or cls) if cls == "logic" else cls
def builder_models_from_receipts(receipts: Any, handle: str) -> tuple[str | None, list[str] | None]:
    if not isinstance(receipts, Mapping):
        return None, None
    raw_models = receipts.get(f"builder_models:{handle}")
    cleaned = [m.strip() for m in raw_models if isinstance(m, str) and m.strip()] if isinstance(raw_models, list) else []
    raw_primary = receipts.get(f"builder_model:{handle}")
    primary = raw_primary.strip() if isinstance(raw_primary, str) and raw_primary.strip() else (cleaned[0] if cleaned else None)
    return primary, cleaned or None
def extract_findings(source: Mapping[str, Any], report: str, *, at_verdict: bool = False,
                     test_runner: Callable[[Any, Any], Any] | None = None) -> Iterator[dict[str, Any]]:
    block, outcome = parse_verdict(report), gate_verdict(report)
    failed_report = (block or {}).get("verdict", outcome) == "FAIL" and outcome != "PASS"
    if not (failed_report or at_verdict):
        return
    structured = block is not None and failed_report
    if structured and block is not None:
        records = [(str(entry["severity"]), str(entry["path"]).strip(), str(entry["text"])) for entry in block["findings"]]
    elif block is None and outcome != "PASS":
        parts = FINDING.split(report)
        records = [(parts[i], "", END.split(parts[i + 1], maxsplit=1)[0].strip()) for i in range(1, len(parts), 2)]
    else:
        records = []
    parsed: list[tuple[int, str | None, str, str]] = [
        (i, severity.lower(), path, text) for i, (severity, path, text) in enumerate(records, 1)
        if severity.lower() in {"critical", "major", "minor"} and text.strip()]
    if at_verdict and (not parsed or (structured and len(parsed) != len(records))):
        parsed = [(1, None, "", report)]
    for index, severity, path, text in parsed:
        lead = re.split(r"\n[ \t]*\n", text, maxsplit=1)[0] if severity and not structured else text
        plain = LOCATION.sub(" ", LINK.sub(r"\1", lead))
        fingerprint = " ".join(re.findall(r"\w+", plain.casefold()))
        mode = next((name for name, pattern in REFUSALS.items() if re.search(pattern, plain, re.I)), "unlabeled") if severity else "unparsed"
        refs = LINK.sub(lambda match: match[1] if FINDING_PATH.search(match[1]) else match[2], text)
        paths = [path] if path and path.casefold() != "n/a" else []
        paths.extend(FINDING_PATH.findall(re.sub(r"https?://\S+", "", refs)))
        row: dict[str, Any] = {
            **{k: source.get(k) for k in ("repo", "pr", "head", "thread", "ticket")}, "finding_index": index,
            "severity": severity, "text": text, "fingerprint": fingerprint, "paths": list(dict.fromkeys(paths)),
            "builder_model": source["data"].get("builder_model"), "mode": mode, "reason": source["data"].get("class"),
            "observed_at": source["ts"]}
        if test_runner is not None and severity == "major":
            attachment = block["findings"][index - 1].get("failing_test") if (structured and block is not None) else None
            row["failing_test"] = attachment
            row["test_result"] = ({"state": "none", "output": attachment}
                                  if isinstance(attachment, str) and re.fullmatch(r"none \(.+\)", attachment)
                                  else test_runner(source["head"], attachment))
        yield row
def finding_key(row: Mapping[str, Any]) -> tuple[Any, Any, Any, Any]:
    return (row["repo"], row["pr"], row["head"], row.get("data", row)["finding_index"])


PATH_TOKEN = re.compile(_NOT_IN_PATH + r"(?=[A-Za-z0-9_.*-]*/)[A-Za-z0-9_.*-]+(?:/[A-Za-z0-9_.*-]+)*/?")
URL_SPAN, SENTENCE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://\S+"), re.compile(r";|\.\s")
CODE_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
DOTFILE_TOKEN = re.compile(_NOT_IN_PATH + r"\.[A-Za-z0-9][A-Za-z0-9._-]*\b")
EXT_EXCLUSION = re.compile(_NOT_IN_PATH + r"[A-Za-z0-9_.*-]+\.[A-Za-z][A-Za-z0-9_-]{0,15}" + _FILE_END)
BACKTICK_TOKEN, STANDALONE_EXCLUSION = re.compile(r"`([^`\r\n]+)`"), re.compile(r"^[A-Za-z0-9_.@+\[\]()/*?-]+$")
BARE_EXCLUSION_FILE = re.compile(_NOT_IN_PATH + r"(?:Makefile|CODEOWNERS|README|LICENSE|CHANGELOG|Procfile|Gemfile|Brewfile|Rakefile|Justfile|Vagrantfile|Jenkinsfile|Tiltfile|NOTICE|CNAME)\b")
EXCLUSION_NOOPS: frozenset[str] = frozenset({"none", "nothing", "tbd", "e.g", "i.e", "and", "or", "/"})
_REMOVE_BEFORE = re.compile(r"\b(?:deletes?|removes?|drops?)\s+(?:the\s+)?(?:files?\s+)?$", re.I)
_REMOVE_AFTER, _PATH_PART = re.compile(r"^\s+(?:is|are|was|were|will be)\s+(?:deleted|removed|dropped)\b", re.I), r"[\w.@+()\[\]-]+"
def token_text(text: str | None) -> str:
    return URL_SPAN.sub(" ", text or "")
def markdown_section(body: Any, name: str) -> tuple[int, str] | None:
    if not isinstance(body, str):
        return None
    in_comment, level = False, 0
    fence: str | None = None
    start: int | None = None
    content: list[str] = []
    for index, line in enumerate(body.splitlines()):
        delimiter = CODE_FENCE.match(line)
        if fence is not None:
            if delimiter and delimiter[1].startswith(fence) and not delimiter[2].strip():
                fence = None
            continue
        if in_comment:
            _, end, line = line.partition("-->")
            if not end:
                continue
        line, comment, _ = re.sub(r"<!--.*?-->", "", line).partition("<!--")
        in_comment = bool(comment)
        if delimiter := CODE_FENCE.match(line):
            fence = delimiter[1]
            continue
        if heading := re.match(r"^ {0,3}(#{1,6})[ \t]+(.*)$", line):
            if start is not None and len(heading[1]) <= level:
                break
            title = re.sub(r"[ \t]+#+$", "", heading[2].strip()).rstrip(":").strip()
            if start is None and title.casefold() == name.casefold():
                start, level = index, len(heading[1])
                continue
        if start is not None:
            content.append(line)
    return None if start is None else (start, "\n".join(content).strip())
def _inline_code_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "`":
            i += 1
            continue
        j = i
        while j < n and text[j] == "`":
            j += 1
        run, end, closed = j - i, j, -1
        while end < n and (pos := text.find("`", end)) >= 0:
            k = pos
            while k < n and text[k] == "`":
                k += 1
            if k - pos == run:
                closed = k
                break
            end = k
        if closed >= 0:
            spans.append((i, closed))
            i = closed
        else:
            i = j
    return spans
def _in_spans(start: int, end: int, spans: Iterable[tuple[int, int]]) -> bool:
    return any(s < end and start < e for s, e in spans)
def _split_sentences(line: str) -> list[str]:
    spans, pos = _inline_code_spans(line), 0
    parts: list[str] = []
    for m in SENTENCE.finditer(line):
        if not _in_spans(m.start(), m.end(), spans):
            parts.append(line[pos:m.start()])
            pos = m.end()
    parts.append(line[pos:])
    return parts
def strip_token(raw: str) -> str:
    return raw.lstrip("([").rstrip(".,;:)]")
def _provides_tokens(body: Any) -> set[str]:
    if (section := markdown_section(body, "Provides")) is None:
        return set()
    paths: set[str] = set()
    for line in section[1].splitlines():
        previous, removing = 0, False
        for start, end in _inline_code_spans(line):
            before = line[previous:start]
            removing = bool(_REMOVE_BEFORE.search(before)) or (removing and before.strip().casefold() in (",", "and", ", and"))
            previous = end
            token = line[start:end].strip("`").strip()
            path = token.removeprefix("./")
            if not (removing or _REMOVE_AFTER.match(line[end:]) or path.startswith("-")
                    or not re.fullmatch(fr"{_PATH_PART}(?:/{_PATH_PART})*", path)
                    or any(p in (".", "..") for p in path.split("/"))):
                paths.add(token)
    return paths
def exclusion_tokens(text: str | None) -> set[str]:
    tokens: set[str] = set()
    prose_lines: list[str] = []
    text = token_text(text)
    def add(raw: str, quoted: bool = False) -> None:
        token = raw.strip()
        if token and "://" not in token and (quoted or token.lower() not in EXCLUSION_NOOPS):
            tokens.add(token)
    for match in BACKTICK_TOKEN.finditer(text):
        add(match.group(1), quoted=True)
    for raw_line in BACKTICK_TOKEN.sub(" ", text).splitlines():
        remainder: list[str] = []
        for part in re.sub(r"^\s*(?:[-*+]\s+)?", "", raw_line).strip().split(","):
            piece = part.strip()
            if len(piece) > 4 and piece[:2] == piece[-2:] and piece[:2] in ("**", "__"):
                piece = piece[2:-2].strip()
            piece = piece.rstrip(".,;:")
            if len(piece) > 2 and piece[0] == "(" and piece[-1] == ")":
                piece = piece[1:-1].strip()
            if piece and STANDALONE_EXCLUSION.fullmatch(piece):
                add(piece)
            elif part.strip():
                remainder.append(part)
        if remainder:
            prose_lines.append(",".join(remainder))
    for match in (m for pat in (PATH_TOKEN, EXT_EXCLUSION, DOCKERFILE_TOKEN, DOTFILE_TOKEN, BARE_EXCLUSION_FILE) for m in pat.finditer("\n".join(prose_lines))):
        add(strip_token(match.group(0)))
    return tokens


MAC_OPS_CHECK_CONTEXT, STANDING_INSTRUCTION, OPEN_QUESTIONS = "mo/agent-check", "Standing instruction", "Open questions and assumptions"
REVERT_TITLE, FULL_SHA = re.compile(r"^Revert #([1-9][0-9]*)(?:$|[: ])"), re.compile(r"[0-9a-f]{40}")
SEGMENT, OUT_MARKERS = re.compile(r"(?i)\b(in|inside|out|out of scope|not in scope|excludes|except)\b\s*:"), ("out", "out of scope", "not in scope", "excludes", "except")
PROHIBITION = re.compile(r"(?i)\b(?:must not|do not|never)\s+(?:change|changes|changing|touch|touches|touching|edit|edits|editing|include|includes)\b")
WITHOUT_CLAUSE = re.compile(r"(?i)\bwithout\s+(?:change|changes|changing|touch|touches|touching|edit|edits|editing|include|includes)\b")
HEADING, SCOPE_HEADING = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]*(.*)$"), re.compile(r"(?i)^[*_ ]*scope\b")
EXCLUSION_HEADING = re.compile(r"(?i)^[*_ ]*(out|out of scope|not in scope|excludes?|non-goals?|except(?: for)?)[*_ :]*$")
def scope_texts(body: str | None) -> tuple[str, str]:
    buckets: dict[str, list[str]] = {"declared": [], "exclusion": []}
    sections: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    kind = "plain"
    def record(text: str, k: str) -> str:
        if not text.strip():
            return k
        spans = _inline_code_spans(text)
        if any(not _in_spans(m.start(), m.end(), spans) for m in PROHIBITION.finditer(text)):
            buckets["exclusion"].append(text)
        elif k != "exclusion" and (clause := next((m for m in WITHOUT_CLAUSE.finditer(text) if not _in_spans(m.start(), m.end(), spans)), None)):
            record(text[:clause.start()], k)
            buckets["exclusion"].append(text[clause.start():])
        elif k in buckets:
            buckets[k].append(text)
        return k
    for line in (body or "").splitlines():
        if fence is not None:
            if (close := CODE_FENCE.match(line)) and close.group(1)[0] == fence[0] and len(close.group(1)) >= fence[1] and not close.group(2).strip():
                fence = None
            elif kind in buckets:
                buckets[kind].append(line)
            continue
        if (opened := CODE_FENCE.match(line)) and not (opened.group(1)[0] == "`" and "`" in opened.group(2)):
            fence = (opened.group(1)[0], len(opened.group(1)))
            continue
        if heading := HEADING.match(line):
            named, depth = (heading.group(2) or "").strip(), len(heading.group(1))
            while sections and sections[-1][0] >= depth:
                sections.pop()
            enclosing = sections[-1][1] if sections else "plain"
            kind = "exclusion" if EXCLUSION_HEADING.match(named) else (("exclusion" if enclosing == "exclusion" else "declared") if SCOPE_HEADING.match(named) else enclosing)
            sections.append((depth, kind))
        for sentence in _split_sentences(line):
            spans, pos = _inline_code_spans(sentence), 0
            for match in SEGMENT.finditer(sentence):
                if _in_spans(match.start(), match.end(), spans):
                    continue
                kind = record(sentence[pos:match.start()], kind)
                kind = "exclusion" if match.group(1).lower() in OUT_MARKERS else ("declared" if kind != "exclusion" else kind)
                if sections:
                    sections[-1] = (sections[-1][0], kind)
                pos = match.end()
            kind = record(sentence[pos:], kind)
    return "\n".join(buckets["declared"]), "\n".join(buckets["exclusion"])
def scope_tokens(body: str | None) -> set[str]:
    permission, exclusion = scope_texts(body)
    excluded, text = exclusion_tokens(exclusion), token_text(permission)
    tokens = {t for m in PATH_TOKEN.finditer(text) if (t := strip_token(m.group(0))) and "://" not in t} | {strip_token(m.group(0)) for pat in (FILE_TOKEN, DOCKERFILE_TOKEN) for m in pat.finditer(text)}
    return {token for token in tokens if not token_matches_any(token, excluded)}
def item_scope(body: str | None, files: Iterable[str], evidence: str | None = "", error: str = "", *, strict: bool = True, added: Iterable[str] | None = (), repo: str | None = MAC_OPS_REPO,
               scope_texts_fn: Callable[[str | None], tuple[str, str]] = scope_texts, scope_tokens_fn: Callable[[str | None], set[str]] = scope_tokens, exclusion_tokens_fn: Callable[[str | None], set[str]] = exclusion_tokens) -> dict[str, Any]:
    return (evaluate_scope(files, (), (), evidence, error, strict=strict, added=added, repo=repo) if error
            else evaluate_scope(files, scope_tokens_fn(body), exclusion_tokens_fn(scope_texts_fn(body)[1]), evidence, error, strict=strict, added=added, repo=repo))
def checklist(body: str | None, pr_body: str | None, files: Iterable[str], proof_state: str, proof_text: str | None, proof_path: str | None, report_state: str, report_detail: str = "", proof_detail: str = "",
              scope_files: Iterable[str] | None = None, scope_error: str = "", repo_items: tuple[dict[str, Any], dict[str, Any]] | None = None, *, strict_scope: bool = True, scope_override: dict[str, Any] | None = None,
              pr_title: str = "", added_files: Iterable[str] = (), repo: str | None = MAC_OPS_REPO, scope_fn: Callable[..., dict[str, Any]] | None = None,
              section_fn: Callable[[Any, str], tuple[int, str] | None] | None = None, closing_refs_fn: Callable[[str | None, str | None], list[str]] | None = None) -> list[dict[str, Any]]:
    proof_item, checks_item = repo_items or (item_proof(proof_state, proof_path or "", proof_detail), item_checks(proof_state, proof_text))
    scope = scope_override or (item_scope if scope_fn is None else scope_fn)(body, files if scope_files is None else scope_files, evidence_dir(proof_path), scope_error, strict=strict_scope, added=added_files, repo=repo)
    if scope_override is None and scope["status"] == PASS and pr_body is not None:
        sec = markdown_section if section_fn is None else section_fn
        if (ins := sec(body, STANDING_INSTRUCTION)) and f"'{OPEN_QUESTIONS}'" in ins[1] and sec(pr_body, OPEN_QUESTIONS) is None:
            scope = {"item": "scope", "status": FAIL, "required": True, "detail": f"the pull request body is missing the '{OPEN_QUESTIONS}' section"}
    if closing := (partial_closing_refs if closing_refs_fn is None else closing_refs_fn)(pr_body, pr_title):
        detail = f"partial pull request uses GitHub auto-closing keyword(s): {', '.join(closing)} (must use `Refs #N`, never closing keywords on a partial PR)"
        scope = {**scope, "status": FAIL, "required": True, "unknown": False, "detail": f'{scope["detail"]}. {detail}' if scope["status"] == FAIL else detail}
    return [scope, proof_item, checks_item, item_cost(pr_body, report_state, report_detail)]
def classify_report_state(returncode: int, stderr: str) -> tuple[str, str]:
    error = stderr.strip()
    return ("exists", "") if returncode == 0 else (("absent", error) if ("404" in error or "Not Found" in error) else ("unknown", error.splitlines()[0] if error else f"gh exited {returncode}"))
def commit_tree_is_complete(listing: Mapping[str, Any], files: Mapping[str, tuple[str, str, str]] | None) -> bool:
    entries = listing.get("tree")
    return (files is not None and listing.get("truncated") is False and isinstance(entries, list)
            and all(isinstance(row, Mapping) and "type" in row for row in entries) and len(files) == sum(row["type"] != "tree" for row in entries)
            and not any(not kind or not mode or not FULL_SHA.fullmatch(sha) for kind, mode, sha in files.values()))
def revert_proof_items(head: str, path: str, state: str, check_state: str | None = None, *, context: str = MAC_OPS_CHECK_CONTEXT) -> tuple[dict[str, Any], dict[str, Any]]:
    if check_state is not None:
        status, unknown, detail = PASS if check_state == "success" else FAIL, check_state != "success", f"{context} is {check_state} on {head}"
        return ({"item": "proof file", "status": status, "required": True, "unknown": unknown, "detail": detail}, {"item": "checks", "status": status, "required": True, "unknown": unknown, "detail": detail})
    effective = PROOF_MISSING if state == PROOF_FOUND else state
    return (item_proof(effective, path, f"no passing full-check receipt for the revert at {path}"), item_checks(effective, None))
def provided_file_targets(body: Any, provided: Iterable[str] | None = None) -> tuple[set[str], set[str]]:
    if not (tokens := _provides_tokens(body) if provided is None else set(provided)):
        return set(), set()
    declarations = {f.strip().strip("`") for line in scope_texts(body if isinstance(body, str) else None)[0].splitlines() for f in re.sub(r"^\s*[-*+]\s+", "", line).split(": ", 1)[0].split(",")}
    required = {p for p in tokens if p.startswith("./") or any(token_matches(p, s) for s in declarations) or ("/" not in p and (token_matches_any(p, declarations) or BARE_EXCLUSION_FILE.fullmatch(p) or DOCKERFILE_TOKEN.fullmatch(p)))}
    return required, {p for p in tokens - required if "/" in p and "." in p.rsplit("/", 1)[1]}
def validate_git_tree_listing(listing: Any) -> dict[str, Any]:
    if not isinstance(listing, dict) or not isinstance(listing.get("truncated"), bool):
        raise ValueError("invalid Git tree response")
    if not listing["truncated"] and (not isinstance(entries := listing.get("tree"), list) or any(
        not isinstance(r, dict) or r.get("type") not in ("blob", "commit", "tree") or not isinstance(r.get("path"), str) or not r["path"] for r in entries)):
        raise ValueError("invalid Git tree entries")
    return listing
def missing_provided_files(required: Iterable[str], unscoped_paths: Iterable[str], tree: Mapping[str, Any]) -> list[str]:
    roots, basenames = {p.split("/", 1)[0] for p in tree if "/" in p}, {p.rsplit("/", 1)[-1] for p in tree}
    req = set(required) | {p for p in unscoped_paths if p.split("/", 1)[0] in roots}
    return sorted(({p.removeprefix("./") for p in req if "/" in p} - tree.keys()) | ({p for p in req if "/" not in p} - basenames))
def apply_provided_files_result(scope: MutableMapping[str, Any], missing: Sequence[str] | None) -> None:
    if missing is None:
        if scope["status"] == PASS:
            scope.update(status=FAIL, unknown=True, detail="could not read the PR head tree to check Provides files")
    elif missing:
        detail = "missing Provides files at the PR head: " + ", ".join(missing)
        scope.update(status=FAIL, unknown=False, detail=f'{scope["detail"]}. {detail}' if scope["status"] == FAIL else detail)

FILE_PAGES = 30
def collect_pr_files(read_page: Callable[[int], Any], expected: int | None = None, *, added: set[str] | None = None, max_pages: int = FILE_PAGES) -> tuple[list[str], list[str], str]:
    changed: list[str] = []
    scope: list[str] = []
    error = ""
    for page in range(1, max_pages + 1):
        try:
            entries = read_page(page)
        except RuntimeError as exc:
            error = str(exc)
            break
        if not isinstance(entries, list) or not entries:
            break
        for entry in (e for e in entries if isinstance(e, Mapping)):
            if isinstance(path := entry.get("filename"), str) and path:
                changed.append(path)
                scope.append(path)
                if added is not None and entry.get("status") == "added":
                    added.add(path)
            if isinstance(prev := entry.get("previous_filename"), str) and prev:
                scope.append(prev)
        if len(entries) < 100:
            break
    return changed, scope, (f"the pull request changes {expected} files and {len(changed)} were read" if not error and expected is not None and len(changed) != expected else error)
def validate_full_sha(ref: Any, message: str = "expected full commit SHAs") -> str:
    if not isinstance(ref, str) or not FULL_SHA.fullmatch(ref):
        raise ValueError(message)
    return ref
def merge_base_sha(base: Any, head: Any, api_fn: Callable[[str], Any]) -> str:
    if not isinstance(sha := api_fn(f"compare/{validate_full_sha(base)}...{validate_full_sha(head)}?per_page=1")["merge_base_commit"]["sha"], str):
        raise ValueError("expected full commit SHAs")
    return sha
def tree_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {p: (before.get(p), after.get(p)) for p in sorted(before.keys() | after.keys()) if p not in before or p not in after or before[p] != after[p]}
def _tree_entries_from_listing(listing: Any) -> dict[str, tuple[str, str, str]] | None:
    if not isinstance(listing, Mapping) or listing.get("truncated") or not isinstance(entries := listing.get("tree"), list):
        return None
    rows = [e for e in entries if isinstance(e, Mapping) and e.get("type") != "tree"]
    if any(not isinstance(e.get("path"), str) or not e["path"] for e in rows):
        return None
    return {e["path"]: (str(e.get("type") or ""), str(e.get("mode") or ""), str(e.get("sha") or "")) for e in rows}
def evaluate_inverse_revert(pr: Mapping[str, Any], api_fn: Callable[[str], Any], *, proof_path: str | None = None, checked: str | None = None,
                            tree_entries_fn: Callable[[Any], Mapping[str, tuple[str, str, str]] | None] | None = None,
                            merge_base_fn: Callable[[str, str], str] | None = None, tree_delta_fn: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, tuple[Any, Any]]] | None = None) -> tuple[int, dict[str, tuple[Any, Any]], bool] | None:
    if not (match := REVERT_TITLE.match(pr.get("title") or "")):
        return None
    head, trees = pr.get("headRefOid") or "", {}
    parse_entries, diff_trees = (_tree_entries_from_listing if tree_entries_fn is None else tree_entries_fn), (tree_delta if tree_delta_fn is None else tree_delta_fn)
    find_base = (lambda b, h: merge_base_sha(b, h, api_fn)) if merge_base_fn is None else merge_base_fn
    def tree(ref: str) -> Mapping[str, tuple[str, str, str]]:
        validate_full_sha(ref, "expected a full tree ref")
        if ref not in trees:
            listing = api_fn(f"git/trees/{ref}?recursive=1")
            files = parse_entries(listing)
            if not commit_tree_is_complete(listing, files) or files is None:
                raise ValueError("incomplete commit tree")
            trees[ref] = files
        return trees[ref]
    try:
        number, original = int(match[1]), api_fn(f"pulls/{int(match[1])}")
        if original.get("merged") is not True or not isinstance(merged := original.get("merge_commit_sha"), str) or not FULL_SHA.fullmatch(merged):
            return None
        parent = api_fn(f"git/commits/{merged}")["parents"][0]["sha"]
        inverse, base, tip = diff_trees(tree(merged), tree(parent)), tree(find_base(pr["baseRefOid"], head)), tree(head)
        actual = diff_trees(base, tip)
        if inverse and actual == inverse:
            return number, inverse, checked == head
        if (checked and checked != head and actual.keys() == inverse.keys() and proof_path is not None
                and tip.get(proof_path, ())[:2] == ("blob", "100644") and find_base(checked, head) == checked
                and diff_trees(tree(checked), tip).keys() == {proof_path} and diff_trees(base, tree(checked)) == inverse):
            return number, inverse, True
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None
    return None
def extract_pr_metadata(pull: Mapping[str, Any], issue: int | None = None, *, issue_of_fn: Callable[[str | None], int | None] | None = None) -> tuple[str, str, int | None, str]:
    return (h := str(pull["headRefOid"])), str((pull.get("mergeCommit") or {}).get("oid") or h), (issue if issue is not None else (issue_of if issue_of_fn is None else issue_of_fn)(pull.get("body"))), str(pull.get("title") or "")
def extract_ticket_metadata(ticket: Mapping[str, Any] | None, fallback_title: str = "") -> tuple[str, str]:
    return ("", fallback_title) if ticket is None else ((raw if isinstance(raw := ticket.get("body"), str) else ""), str(ticket.get("title") or fallback_title))
def classify_check_repo(repo: str | None) -> tuple[bool, bool]:
    return (low := (repo or "").lower()) == MAC_OPS_REPO.lower(), low == SRW_REPO.lower()
def resolve_repo_proof(repo: str, pull: Mapping[str, Any], head: str, merge: str, proof_path: str, scope_files: Iterable[str], files_error: str, *,
                       read_proof: Callable[[str, str], tuple[str, str | None]], inverse_revert_fn: Callable[[str | None], tuple[int, dict[str, tuple[Any, Any]], bool] | None], revert_proof_fn: Callable[[str, Any], tuple[dict[str, Any], dict[str, Any]]],
                       read_statuses: Callable[[], Iterable[Mapping[str, Any]]], revert_receipt_fn: Callable[[str | None], tuple[str | None, dict[str, Any] | None]] | None = None, item_proof_fn: Callable[[str, str], dict[str, Any]] | None = None,
                       item_agent_check_fn: Callable[[str | None, str, str | None, Iterable[Mapping[str, Any]]], dict[str, Any]] | None = None, item_checks_skipped_fn: Callable[[str | None], dict[str, Any]] | None = None) -> tuple[str, str | None, tuple[int, dict[str, tuple[Any, Any]], bool] | None, tuple[dict[str, Any], dict[str, Any]] | None]:
    is_mac_ops, is_srw = classify_check_repo(repo)
    if not is_mac_ops:
        return PROOF_MISSING, None, None, ((item_agent_check if item_agent_check_fn is None else item_agent_check_fn)(repo, head, pull.get("body"), read_statuses() if is_srw else []), (item_checks_skipped if item_checks_skipped_fn is None else item_checks_skipped_fn)(repo))
    candidate = bool(not files_error and REVERT_TITLE.match(pull.get("title") or ""))
    state, text = read_proof(proof_path, head if candidate else merge)
    if not candidate:
        return state, text, None, None
    checked, receipt_checks = (_revert_receipt if revert_receipt_fn is None else revert_receipt_fn)(text if state == PROOF_FOUND else None)
    revert = inverse_revert_fn(checked)
    if revert and revert[1].keys() != set(scope_files):
        revert = None
    if not revert and head != merge:
        state, text = read_proof(proof_path, merge)
    if not revert:
        return state, text, None, None
    _, changes, receipt_matches = revert
    return state, text, revert, (((item_proof if item_proof_fn is None else item_proof_fn)(state, proof_path), receipt_checks) if receipt_matches and receipt_checks else revert_proof_fn(state, changes.get(proof_path)))
def resolve_proof_change(state: str, text: str | None, files: Iterable[str], proof_path: str, files_error: str = "", *, changed_proof_fn: Callable[[Iterable[str], str], bool] | None = None) -> tuple[str, str | None, str, bool]:
    if state == PROOF_FOUND and not (changed_proof if changed_proof_fn is None else changed_proof_fn)(files, proof_path):
        return PROOF_MISSING, None, f"the proof file at {proof_path} is not part of this change: the pull request does not change it, so it is an earlier run's proof", bool(files_error)
    return state, text, "", False
def reader_report_state(found: str) -> tuple[str, str]:
    return {"found": "exists", "missing": "absent"}.get(found, "unknown"), ""
def revert_scope_override(revert: tuple[int, Mapping[str, Any], bool] | None) -> dict[str, Any] | None:
    return None if not revert else {"item": "scope", "status": PASS, "required": True, "detail": f"the diff reverses the merged changes from PR #{revert[0]}"}
def finalize_check_result(repo: str, pr: int, issue: int | None, merge: str, files: list[str], items: list[dict[str, Any]], proof_unknown: bool = False) -> dict[str, Any]:
    for item in (i for i in (items if proof_unknown else ()) if i.get("item") in ("proof file", "checks")):
        item["unknown"] = True
    return {"repo": repo, "pr": pr, "issue": issue, "merge": merge, "files": files, "items": items}
def render_close_check_output(repo: str, pr: int, result: Mapping[str, Any], *, blocking_fn: Callable[[Iterable[Mapping[str, Any]]], list[dict[str, Any]]] | None = None) -> tuple[list[str], int]:
    items, failed = result["items"], bool((blocking if blocking_fn is None else blocking_fn)(result["items"]))
    target = f" {repo}#{result['issue']}" if result.get("issue") is not None else ""
    return [f"close check: {repo}#{pr} (merge {str(result['merge'])[:12]})", *(f"{i['item']}: {i['status']} - {i['detail']}" for i in items), f"RESULT: {'FAIL' if failed else 'PASS'}{target}"], (1 if failed else 0)
def render_close_check_error(error: Any) -> tuple[list[str], int]:
    return [f"close check: could not read the pull request: {error}", "RESULT: FAIL"], 1

PROOF_SHA, PROOF_TIMEOUT, SELFTEST_TIMEOUT = re.compile(r"^[0-9a-f]{40}$"), 120, 180
PROOF_LINE = re.compile(r"^\s*(?:\d+\.\s*)?proof command:[ \t]*(.*)$", re.I | re.M)
SELFTEST_PATHS: frozenset[str] = frozenset({"coordinator/overnight/selftest.py", "tests/overnight_selftest_proof.py"})
UNITTEST_PATH, FINDING_TEST_PATH, FINDING_TEST_MAX_CHARS = re.compile(r"tests/test[^/]*\.py"), re.compile(r"tests/test_[a-zA-Z0-9_]+\.py"), 16000
UNITTEST_RAN, UNITTEST_SKIPPED, UNITTEST_FAILED = re.compile(r"^Ran ([1-9]\d*) tests? in ", re.M), re.compile(r"\bskipped=(\d+)"), re.compile(r"^FAILED \((.*)\)$", re.M)
SELFTEST_STATUS_LINE, SELFTEST_IMPORT_ERROR = re.compile(r"^(PASS|FAIL) ", re.M), re.compile(r"^(?:ImportError|ModuleNotFoundError|AttributeError):", re.M)
SANDBOX_LIBRARIES: tuple[str, ...] = ("/System/Library", "/usr/lib", "/usr/share", "/opt/homebrew/Cellar")
SANDBOX_RLIMIT_SCRIPT = "import os, resource, sys\nresource.setrlimit(resource.RLIMIT_FSIZE, (1048576, 1048576))\nos.execv(sys.executable, [sys.executable, *sys.argv[1:]])"
_PROOF_META_KEYS = {"expected red signature": "signature", "expected on main": "expected_main", "expected on the head": "expected_head"}
def parse_proof_body(text: str) -> dict[str, str | None]:
    lines = text.splitlines()
    if (found := next(((i, m) for i, line in enumerate(lines) if (m := PROOF_LINE.match(line))), None)) is None:
        raise ValueError("the ticket body carries no proof command")
    inline = found[1].group(1).strip()
    inline = inline.strip("`").strip() if len(inline) > 1 and inline.startswith("`") and inline.endswith("`") else inline
    cmd_lines, i = ([inline] if inline else []), found[0] + 1
    if not cmd_lines and i < len(lines) and lines[i].strip().startswith("```"):
        i += 1
    while i < len(lines) and not (lines[i].strip().startswith("```") or lines[i].strip().lower().startswith(("expected on", "expected red signature"))):
        cmd_lines.append(lines[i])
        i += 1
    if not (cmd := "\n".join(cmd_lines).strip()):
        raise ValueError("the ticket body carries no proof command")
    spec: dict[str, str | None] = {"cmd": cmd, "expected_main": None, "expected_head": None, "signature": None}
    for line in lines[i:i + 6]:
        head, sep, tail = line.partition(":")
        if sep and (key := _PROOF_META_KEYS.get(head.lstrip().lower())):
            spec[key] = tail.strip() or (None if key == "signature" else "")
    return spec
def classify_proof_run(mode: str, sha: str, code: int, output: str, timed_out: bool, signature: str | None = None) -> dict[str, Any]:
    matched = bool(re.search(signature, output)) if signature else None
    state = "unresolved" if timed_out else (("red" if code != 0 and (signature is None or matched) else "unresolved") if mode == "red" else ("green" if code == 0 else "unresolved"))
    return {"state": state, "exit": code, "matched": matched, "ref": sha}
def format_proof_record(mode: str, sha: str, cmd: str, output: str, result: Mapping[str, Any]) -> str:
    return f"## Proof run: {mode} {sha}\n\n```sh\n{cmd}\n```\n\n```\n{output[-4000:]}\n```\n\n{json.dumps(result)}\n"
def proof_test_command(path: str, python: str = "python3", *, selftest_paths: Collection[str] = SELFTEST_PATHS) -> str | None:
    return shlex.join([python, "-m", "unittest", path]) if UNITTEST_PATH.fullmatch(path) else (shlex.join([python, "coordinator/overnight/overnight", "selftest"]) if path in selftest_paths else None)
def parse_name_status_z(raw: str) -> dict[str, str]:
    return {f[i + 1]: f[i] for f in (raw.split("\0")[:-1],) for i in range(0, len(f) - 1, 2)}
def select_changed_proof_tests(paths: Mapping[str, str], command_fn: Callable[[str], str | None], *, selftest_paths: Collection[str] = SELFTEST_PATHS) -> tuple[dict[str, str], bool]:
    tests = {p: cmd for p, st in paths.items() if st in ("A", "M", "T") and (cmd := command_fn(p))}
    return tests, bool(tests) and all(p.startswith(("tests/", "evidence/")) or p.endswith(".md") or p in selftest_paths for p in paths)
def build_head_only_outcomes(results: Mapping[str, int | str]) -> dict[str, Any]:
    head_only = [p for p, r in results.items() if r == 0]
    skip_reasons = {p: (r if isinstance(r, str) else "head_not_green") for p, r in results.items() if r != 0}
    return {"red": [], "green": [], "skipped": list(skip_reasons), "head_only": head_only, **({"skip_reasons": skip_reasons} if skip_reasons else {})}
def proof_test_timeout(path: str, *, default_timeout: int = PROOF_TIMEOUT, selftest_paths: Collection[str] = SELFTEST_PATHS) -> int:
    return SELFTEST_TIMEOUT if path in selftest_paths or not path.startswith("tests/") else default_timeout
def classify_test_exit(path: str, code: int | None, output: str, timed_out: bool, *, reverted: bool = False, selftest_paths: Collection[str] = SELFTEST_PATHS) -> int | str:
    is_selftest, failed_run = path in selftest_paths, "base_crash" if reverted else "head_not_green"
    if timed_out:
        return "base_timeout" if reverted else "head_timeout"
    if code is None or code not in (0, 1):
        return failed_run
    if path.startswith("tests/") and not is_selftest:
        ran, skipped = UNITTEST_RAN.search(output), UNITTEST_SKIPPED.search(output)
        if "unittest.loader._FailedTest" in output:
            return 1 if reverted and code == 1 else failed_run
        if not ran:
            return "base_no_tests" if reverted and code == 0 else failed_run
        if skipped and skipped[1] == ran[1]:
            return "base_all_skipped" if reverted else failed_run
    elif not SELFTEST_STATUS_LINE.search(output):
        return 1 if reverted and code == 1 and SELFTEST_IMPORT_ERROR.search(output) else failed_run
    return code
def build_revert_overlay(commands: Mapping[str, str | None], changed_z: str) -> list[str]:
    return [f":(literal){p}" for p in sorted({p for p, c in commands.items() if c} | set(filter(None, changed_z.split("\0"))))]
def evaluate_revert_tests(commands: Mapping[str, str | None], run_test: Callable[[str, str, bool], int | str] | None = None, *, overlay_failed: bool = False) -> dict[str, Any]:
    outcomes: dict[str, Any] = {"red": [], "green": [], "skipped": []}
    skip_reasons: dict[str, str] = dict.fromkeys(commands, "overlay_failed") if overlay_failed else {}
    if not overlay_failed:
        for path, command in commands.items():
            if not command:
                skip_reasons[path] = "unsupported_test"
            elif run_test is None:
                raise ValueError("run_test callback is required")
            elif (after := run_test(path, command, False)) != 0:
                skip_reasons[path] = after if isinstance(after, str) else "head_not_green"
            elif isinstance(before := run_test(path, command, True), str):
                skip_reasons[path] = before
            else:
                outcomes["red" if before else "green"].append(path)
    return {**outcomes, "skipped": list(skip_reasons), "skip_reasons": skip_reasons} if skip_reasons else outcomes
def validate_finding_test(repo_dir: Any, head: Any, test: Any) -> tuple[str, str, str] | dict[str, str]:
    if not isinstance(test, dict) or not all(isinstance(test.get(k), str) for k in ("path", "content", "command")):
        return {"state": "error", "output": "expected path, content and command for one new unittest module"}
    path, content = test["path"], test["content"]
    if not FINDING_TEST_PATH.fullmatch(path) or not content.strip() or len(content) > FINDING_TEST_MAX_CHARS:
        return {"state": "error", "output": "expected a non-empty tests/test_*.py attachment (at most 16000 characters)"}
    module = path[:-3].replace("/", ".")
    if test["command"] != f"python3 -m unittest {module}":
        return {"state": "error", "output": f"expected python3 -m unittest {module}"}
    if not repo_dir or not isinstance(head, str) or not PROOF_SHA.fullmatch(head):
        return {"state": "error", "output": "a repository checkout and full commit SHA are required"}
    return path, content, module
def build_finding_sandbox_argv(python: str, base_prefix: str, scratch_dir: str, git_path: str, module: str) -> list[str]:
    scratch, libraries = json.dumps(scratch_dir), " ".join(f"(subpath {json.dumps(str(p))})" for p in (base_prefix, *SANDBOX_LIBRARIES))
    profile = (f"(version 1)(deny default)(deny network*)(allow file-read-metadata sysctl-read)\n(allow process-exec (literal {json.dumps(python)}))\n"
               f'(allow file-read* file-map-executable {libraries} (subpath {scratch})\n  (literal "/") (literal "/dev/null") (literal "/dev/urandom"))\n'
               f"(allow file-write* (subpath {scratch}))\n(deny file-write* (literal {json.dumps(git_path)}))")
    return ["/usr/bin/sandbox-exec", "-p", profile, python, "-I", "-c", SANDBOX_RLIMIT_SCRIPT, "-m", "unittest", module]
def classify_finding_test_output(returncode: int, output: str) -> tuple[str, str]:
    ran, skipped = UNITTEST_RAN.search(output), UNITTEST_SKIPPED.search(output)
    ok = bool(ran and not (skipped and skipped[1] == ran[1]))
    state = "green" if ok and returncode == 0 else ("red" if ok and returncode == 1 and (s := UNITTEST_FAILED.search(output)) and "failures=" in s[1] and "errors=" not in s[1] else "error")
    return state, output or f"test exited {returncode} without output"
