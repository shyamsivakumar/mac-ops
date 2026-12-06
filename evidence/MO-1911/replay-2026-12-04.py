#!/usr/bin/env python3
"""Read-only replay of local 2026-12-04 traces into evidence/MO-1911/."""
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
sys.path.insert(0, str(ROOT / "coordinator/evals/hillclimb"))
import build_labels as B
import learner

DAY = "2026-12-04"


def scrub(text):
    return B.PRIVATE.sub("[redacted]", str(text or ""))


def load_real_rows():
    rows, unreadable = [], []
    jp = Path.home() / ".local/state/coordinator/journal/events-2026-12.jsonl"
    with jp.open(encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh, 1):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                r["row_id"] = f"{jp.name}:{idx}"
                rows.append(r)
    pi = Path.home() / ".pi/agent-coordinator/sessions/--Users-shyamsivakumar-Code-coordinator--/2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl"
    with pi.open(encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh, 1):
            if DAY not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") != "message":
                continue
            m = o.get("message") or {}
            c = m.get("content")
            txt = " ".join(str(x.get("text", "")) for x in c if isinstance(x, dict) and x.get("type") == "text") if isinstance(c, list) else str(c or "")
            if txt.strip():
                rows.append({"row_id": f"pi:{pi.name}:{idx}", "ts": o.get("timestamp"), "thread": f"pi:{pi.name}", "event": "trace_message",
                             "data": {"role": m.get("role"), "text": scrub(txt), "source": "pi"}})
    sdir = Path.home() / ".local/share/seshi/store"
    for mp in sorted(sdir.glob("owners/*/sessions/*/metadata.json")):
        try:
            meta = json.loads(mp.read_bytes())
            if str(meta.get("updated_at") or meta.get("created_at") or "")[:10] != DAY:
                continue
            sid = meta.get("session_id")
            for gz in sorted(mp.parent.glob("trace.*.json.gz")):
                with gzip.open(gz, "rt", encoding="utf-8", errors="replace") as fh:
                    trace = json.load(fh)
                for idx, ev in enumerate(trace.get("events") or ()):
                    if isinstance(ev, dict):
                        raw = ev.get("text") or ev.get("content") or ""
                        if isinstance(raw, list):
                            raw = " ".join(str(x.get("text") or x.get("command") or "") for x in raw if isinstance(x, dict))
                        txt = scrub(raw)
                        if txt.strip():
                            rows.append({"row_id": f"seshi:{sid}:{idx}", "ts": ev.get("timestamp") or ev.get("ts") or meta.get("updated_at"),
                                         "thread": f"seshi:{sid}", "event": "trace_message",
                                         "data": {"role": ev.get("role"), "text": txt[:600], "source": meta.get("source") or "seshi"}})
        except (OSError, ValueError) as exc:
            unreadable.append(f"seshi({mp.parent.name}): {exc}")
    dm = Path.home() / "Code/coordinator/loop/decisions.md"
    for idx, line in enumerate(dm.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if DAY in line:
            rows.append({"row_id": f"harness:{dm.name}:{idx}", "ts": f"{DAY}T12:00:00Z", "thread": f"harness:{dm.name}",
                         "event": "trace_message", "data": {"role": "assistant", "text": scrub(line), "source": "harness"}})
    return rows, unreadable


def main():
    rows, unreadable = load_real_rows()
    lessons = learner.daily_lessons(rows, DAY)
    report = learner.morning_report(rows, DAY, lessons=lessons, unreadable=unreadable)
    ev_dir = ROOT / "evidence/MO-1911"
    assert not B.PRIVATE.search(report)
    (ev_dir / "morning-report-2026-12-04-v2.md").write_text(report, encoding="utf-8")
    wanted = set()
    for item in lessons:
        if item["id"] in ("enqueue-bug-pattas", "gate-cache-deadlock", "partial-pr-closes-issue", "lane-merged-held-pr", "stale-busy-markers",
                          "review-over-3:shyamsivakumar/alpha-agent#715", "rule-heavy-wrapper", "rule-gh-pr-cli", "wasted-runs", "human-relay-delays") or item["id"].startswith("correction:"):
            wanted.update(item["evidence"] if "715" in item["id"] or item["id"] == "human-relay-delays" else item["evidence"][:3])
    by_id = {r.get("row_id"): r for r in rows if r.get("row_id")}
    fixture = []
    for rid in sorted(wanted):
        if (r := by_id.get(rid)):
            c = dict(r)
            if isinstance(c.get("data"), dict):
                d = dict(c["data"])
                if isinstance(d.get("text"), str):
                    d["text"] = scrub(d["text"])[:400]
                c["data"] = d
            fixture.append(c)
    for r in rows:
        if r.get("row_id") not in wanted and r.get("event") == "merged" and ((r.get("repo") == "shyamsivakumar/alpha-agent" and r.get("pr") == 715) or (r.get("repo") == "shyamsivakumar/mac-ops" and r.get("pr") in (1805, 1801))):
            fixture.append(r)
    blob = "\n".join(json.dumps(r, ensure_ascii=False) for r in fixture) + "\n"
    assert not B.PRIVATE.search(blob)
    (ev_dir / "traces-2026-12-04-v2.jsonl").write_text(blob, encoding="utf-8")
    print(f"replayed={len(rows)} lessons={len(lessons)} fixture_rows={len(fixture)} unreadable={len(unreadable)}")


if __name__ == "__main__":
    main()
