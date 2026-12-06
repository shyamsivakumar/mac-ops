#!/usr/bin/env python3
"""Daily 3: put three real decisions to Shyam a day and log the guess first.

Two commands:

  pick    Choose the next three real decisions from the live decision inbox
          (~/Code/coordinator/decisions.json) and, when that is empty, from the
          mined backlog (burst_queue.jsonl). The coordinator's guess is written
          to daily3_guesses.jsonl BEFORE the questions are printed, so the guess
          can never be edited after seeing the answer.

  post    Run pick once a day and raise each question as a card on the decision
          inbox, with the logged guess as the recommended option.

  record  Take Shyam's choice and a one-line reason, append the label to
          labels.jsonl, route it into split.json with the same hash rule the
          rest of the set uses, and re-run `score.py lock`.

An escaped bug (a bug that reached production or a merged PR) is written to
hard_set.jsonl instead, never into DEV / HELDOUT / FINAL.

Nothing here changes a harness prompt or a rule. It only records decisions.
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import fcntl, gzip, hashlib, re
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_labels as B  # noqa: E402  (same split rule, same normalisation)

DATA = B.data_dir(HERE)

DECISIONS = Path(os.environ.get("COORDINATOR_DECISIONS") or os.path.expanduser("~/Code/coordinator/decisions.json"))
GUESSES = DATA / "daily3_guesses.jsonl"
LABELS = DATA / "labels.jsonl"
SPLIT = DATA / "split.json"
BURST = DATA / "burst_queue.jsonl"
def _bin_dirs():
    repo_bin, local_bin = HERE.parent.parent / "bin", Path.home() / ".local/bin"
    return (repo_bin,) if repo_bin == local_bin else (repo_bin, local_bin)


def _resolve_bin_dir(marker="tickets_config.py"):
    dirs = _bin_dirs()
    for folder in dirs:
        if marker and (folder / marker).is_file():
            return folder
    return dirs[0] if dirs[0].is_dir() else dirs[-1]


HARD, TRACE_FILED, BIN_DIR = DATA / "hard_set.jsonl", DATA / "daily_trace_filed.jsonl", _resolve_bin_dir()
SCORE_PY = Path(os.environ.get("SCORE_PY", os.path.expanduser("~/Code/mac-ops/evals/ladder/score.py")))


# ------------------------------------------------------------------ helpers


def now():
    return datetime.now(timezone.utc).isoformat()


def read_jsonl(path):
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def append_jsonl(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def write_jsonl(path, rows):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    tmp.replace(path)


def norm(s):
    return B.norm(s)


def option_for(text, options):
    """Map a free recommendation to one of the options, or None."""
    if not options:
        return None
    n = norm(text)
    for o in options:
        if norm(o) == n:
            return o
    for o in options:
        no = norm(o)
        if no and (no in n or n in no):
            return o
    return None


def live_items():
    """Open ask cards on the live decision board."""
    if not DECISIONS.exists():
        return []
    try:
        board = json.loads(DECISIONS.read_text())
    except json.JSONDecodeError:
        return []
    out = []
    for it in board.get("items") or []:
        if it.get("kind") != "ask":
            continue
        options = [o.get("label") for o in it.get("options") or [] if o.get("label")]
        if not options:
            continue
        rec = [o.get("label") for o in it.get("options") or [] if o.get("recommended")]
        out.append(
            {
                "id": it["id"],
                "kind": B.classify(it.get("title", ""), options),
                "item_text": (it.get("title") or "")[:300],
                "options": options,
                "recommended": rec[0] if rec else "",
                "recommended_option": rec[0] if rec else None,
                "source": "decisions.json (live inbox)",
                "ts": board.get("updated"),
            }
        )
    return out


def backlog_items():
    """Mined decisions with no recorded answer yet."""
    return [r for r in read_jsonl(BURST) if not (r.get("answer") or "").strip()]


def guess_of(item):
    """The coordinator's guess and where it came from."""
    rec = item.get("recommended_option") or item.get("recommended") or ""
    opt = option_for(rec, item.get("options") or [])
    if item.get("recommended_option"):
        source = "recorded recommended option"
    elif rec:
        source = "recorded recommendation"
    else:
        source = "no recorded recommendation"
    return rec, opt, source


# --------------------------------------------------------------------- pick


def choose(n, today=None):
    asked = {r.get("label_id") for r in read_jsonl(GUESSES)}
    pool = [i for i in live_items() if i["id"] not in asked]
    if len(pool) < n:
        pool += [i for i in backlog_items() if i["id"] not in asked and i["id"] not in {p["id"] for p in pool}]
    chosen = [i for i in pool if len(i["options"]) >= 2][:n]
    ts = now()
    for item in chosen:
        guess, guess_opt, source = guess_of(item)
        item["guess_option"] = guess_opt
        row = {
            "ts": ts,
            "label_id": item["id"],
            "kind": item["kind"],
            "item_text": item["item_text"],
            "options": item["options"],
            "guess": guess_opt or guess,
            "guess_source": source,
        }
        if today:
            row["day"] = today
        append_jsonl(GUESSES, row)
    return chosen, ts


def cmd_pick(args):
    chosen, ts = choose(args.n)
    if not chosen:
        print("daily3: nothing to ask; the inbox and the backlog hold no question with two options", file=sys.stderr)
        return 1

    # Only now show the questions, with the guess hidden.
    print(f"Daily 3 ({ts}) — guess logged to {GUESSES.name} before this line.\n")
    for n, item in enumerate(chosen, 1):
        print(f"{n}. [{item['kind']}] {item['item_text']}")
        for k, opt in enumerate(item["options"], 1):
            print(f"     {k}) {opt}")
        print()
    print("Answer with: python3 daily3.py record --id <id> --choice '<option>' [--reason '<one line>']")
    print("ids: " + ", ".join(i["id"] for i in chosen))
    return 0


# --------------------------------------------------------------------- post


def alarms_module():
    for folder in (HERE.parent.parent / "overnight", Path.home() / ".local/bin"):
        if (folder / "alarms.py").is_file():
            sys.path.insert(0, str(folder))
            import alarms
            return alarms
    raise SystemExit("daily3: alarms.py not found beside the repo or in ~/.local/bin")


def cmd_post(args):
    today = datetime.now().strftime("%Y-%m-%d")
    if any(r.get("posted") == today for r in read_jsonl(GUESSES)):
        print(f"daily3: already posted on {today}; nothing to do")
        return 0
    alarms = alarms_module()
    logged = [r for r in read_jsonl(GUESSES) if r.get("day") == today]
    if logged:
        chosen = [
            {"id": r["label_id"], "kind": r["kind"], "item_text": r["item_text"], "options": r["options"],
             "guess_option": r["guess"] if r["guess"] in r["options"] else None}
            for r in logged
        ]
    else:
        chosen, _ = choose(args.n, today)
    if not chosen:
        print("daily3: nothing to ask; the inbox and the backlog hold no question with two options")
        return run_daily_learner()[0] if getattr(args, "learn", False) else 0
    failed = 0
    for item in chosen:
        card = {
            "id": f"daily3-{today}-{item['id']}",
            "group": "Daily 3",
            "kind": "ask",
            "title": item["item_text"],
            "why": f"Daily 3 question ({item['kind']}). Your answer becomes a scored label: daily3.py record --id {item['id']} --choice '<option>'",
            "options": [
                {"label": o, "detail": "", "recommended": o == item["guess_option"]} for o in item["options"]
            ],
        }
        if alarms.route_update(str(DECISIONS), card["id"], "raise", card) != "wrote":
            print(f"daily3: card {card['id']} could not be published", file=sys.stderr)
            failed += 1
    if not failed:
        append_jsonl(GUESSES, {"ts": now(), "posted": today})
    print(f"daily3: posted {len(chosen) - failed} of {len(chosen)} cards to {DECISIONS}")
    return 1 if (failed or (run_daily_learner()[0] if getattr(args, "learn", False) else 0)) else 0


# ------------------------------------------------------------------- record


def find_item(label_id):
    for item in live_items() + backlog_items():
        if item["id"] == label_id:
            return item
    for g in reversed(read_jsonl(GUESSES)):
        if g.get("label_id") == label_id:
            return {
                "id": label_id,
                "kind": g.get("kind", "other"),
                "item_text": g.get("item_text", ""),
                "options": g.get("options") or [],
                "recommended": g.get("guess", ""),
                "recommended_option": g.get("guess") if g.get("guess") in (g.get("options") or []) else None,
                "source": "daily3_guesses.jsonl",
                "ts": g.get("ts"),
            }
    return None


def find_guess(label_id):
    for g in reversed(read_jsonl(GUESSES)):
        if g.get("label_id") == label_id:
            return g
    return None


def relock():
    if not SCORE_PY.exists():
        print(f"daily3: score.py not found at {SCORE_PY}; run the lock by hand", file=sys.stderr)
        return False
    done = subprocess.run(
        [sys.executable, str(SCORE_PY), "lock", "--labels", str(DATA)],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        print(f"daily3: lock failed: {done.stderr.strip()}", file=sys.stderr)
        return False
    return True


MAX_REASON = 200


def cmd_record(args):
    reason = (args.reason or "").strip()
    if len(reason) > MAX_REASON or "\n" in reason or "\r" in reason:
        print(f"daily3: --reason must be one line of at most {MAX_REASON} characters", file=sys.stderr)
        return 2
    item = find_item(args.id)
    if item is None:
        print(f"daily3: no item with id {args.id!r} in the inbox, backlog or guess log", file=sys.stderr)
        return 2

    options = item.get("options") or []
    choice = args.choice.strip()
    picked = option_for(choice, options)
    if options and picked is None and not args.allow_free_text:
        print(f"daily3: {choice!r} is not one of the options: {options}", file=sys.stderr)
        return 2
    answer = picked or choice

    guess_row = find_guess(args.id)
    if guess_row:
        recommended = guess_row.get("guess") or ""
        recommended_option = recommended if recommended in options else option_for(recommended, options)
        guess_source = guess_row.get("guess_source", "daily3_guesses.jsonl")
    else:
        recommended, recommended_option, guess_source = guess_of(item)

    agree = B.agreement(recommended_option or recommended, answer, options)
    label = {
        "id": args.id,
        "kind": item.get("kind", "other"),
        "item_text": item.get("item_text", "")[:300],
        "options": options,
        "answer": answer,
        "recommended": recommended,
        "recommended_option": recommended_option,
        "agree": agree,
        "ts": now(),
        "source": f"daily3 record <- {item.get('source', 'unknown')} (guess: {guess_source})",
        "reason": reason,
    }

    if args.escaped_bug:
        append_jsonl(HARD, label)
        queue = read_jsonl(BURST)
        if any(r.get("id") == args.id for r in queue):
            write_jsonl(BURST, [r for r in queue if r.get("id") != args.id])
        print(f"daily3: escaped bug {args.id} written to {HARD.name} (not scored)")
        return 0

    existing = {r["id"] for r in read_jsonl(LABELS)}
    if args.id in existing:
        print(f"daily3: {args.id} is already labelled; not adding it twice", file=sys.stderr)
        return 2
    append_jsonl(LABELS, label)

    split = json.loads(SPLIT.read_text())
    bucket = B.split_of(args.id)
    if args.id not in split["splits"][bucket]:
        split["splits"][bucket].append(args.id)
    split["counts"] = {k: len(v) for k, v in split["splits"].items()}
    split["final"] = split["splits"]["FINAL"]
    split["dev"] = split["splits"]["DEV"]
    split["heldout"] = split["splits"]["HELDOUT"]
    SPLIT.write_text(json.dumps(split, indent=1) + "\n")

    # An answered backlog item leaves the queue.
    queue = read_jsonl(BURST)
    if any(r.get("id") == args.id for r in queue):
        write_jsonl(BURST, [r for r in queue if r.get("id") != args.id])

    locked = relock()
    print(f"daily3: {args.id} -> {bucket} (agree={agree}); lock {'re-run' if locked else 'NOT re-run'}")
    return 0


class _BinModuleError(ModuleNotFoundError):
    pass


def _cmod(name):
    if not isinstance(name, str) or not name.isidentifier():
        raise ValueError(f"daily3: invalid module name {name!r}")
    tried = []
    for folder in _bin_dirs():
        tried.append(str(folder))
        target = (folder / f"{name}.py") if (folder / f"{name}.py").is_file() else (folder / name / "__init__.py")
        if not target.is_file():
            continue
        target_resolved = target.resolve()
        cached = sys.modules.get(name)
        cached_file = getattr(cached, "__file__", None)
        if cached is not None and cached_file and Path(cached_file).resolve() == target_resolved:
            return cached
        folder_s = str(folder)
        if sys.path[:1] != [folder_s]:
            if folder_s in sys.path:
                sys.path.remove(folder_s)
            sys.path.insert(0, folder_s)
        locs = [str(target.parent)] if target.name == "__init__.py" else None
        spec = importlib.util.spec_from_file_location(name, target, submodule_search_locations=locs)
        if spec is None or spec.loader is None:
            raise _BinModuleError(f"daily3: failed loading {name} from {target} (tried: {', '.join(tried)})", name=name)
        mod, prev = importlib.util.module_from_spec(spec), sys.modules.get(name)
        sys.modules[name] = mod
        try:
            spec.loader.exec_module(mod)
        except ModuleNotFoundError as exc:
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev
            raise _BinModuleError(
                f"daily3: failed importing {name} from {folder}: {exc} (tried: {', '.join(tried)})",
                name=exc.name or name,
            ) from exc
        except BaseException:
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev
            raise
        return mod
    raise _BinModuleError(f"daily3: module {name!r} not found; tried: {', '.join(tried)}", name=name)
def _scrub(c): return B.PRIVATE.sub("[redacted]", " ".join(str(x.get("text") or x.get("command") or "") for x in c if isinstance(x, dict)) if isinstance(c, list) else str(c or ""))
def collect_day_traces(day, *, sources=None):
    home, prev = Path.home(), (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    srcs = sources if sources is not None else {"journal": Path(os.environ.get("COORD_JOURNAL_DIR") or home / ".local/state/coordinator/journal"), "seshi": Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "seshi/store", "pi": home / ".pi/agent-coordinator/sessions/--Users-shyamsivakumar-Code-coordinator--", "codex": home / ".codex/sessions" / day.replace("-", "/"), "claude": home / ".claude/projects", "amp": home / ".local/share/amp/threads", "harness": home / "Code/coordinator/loop/decisions.md"}
    rows, unreadable, seen = [], [], set()
    for name, target in srcs.items():
        try:
            p = Path(target).expanduser()
            if not p.exists(): unreadable.append(f"{name}: missing ({p})")
            elif name == "seshi":
                for mp in sorted(p.glob("owners/*/sessions/*/metadata.json")):
                    meta = json.loads(mp.read_bytes())
                    if str(meta.get("updated_at") or meta.get("created_at") or "")[:10] not in (day, prev): continue
                    seen.update(x for x in (meta.get("session_id"), meta.get("native_session_id")) if x)
                    for gz in sorted(mp.parent.glob("trace.*.json.gz")):
                        with gzip.open(gz, "rt", encoding="utf-8", errors="replace") as fh:
                            for idx, ev in enumerate(json.load(fh).get("events") or ()):
                                if isinstance(ev, dict) and (txt := _scrub(ev.get("text") or ev.get("content") or "")).strip():
                                    rows.append({"row_id": f"seshi:{meta.get('session_id')}:{idx}", "ts": ev.get("timestamp") or ev.get("ts") or meta.get("updated_at"), "thread": f"seshi:{meta.get('session_id')}", "event": "trace_message", "data": {"role": ev.get("role"), "text": txt[:600], "source": meta.get("source") or "seshi"}})
            elif name == "harness": rows.extend({"row_id": f"harness:{p.name}:{i}", "ts": f"{day}T12:00:00Z", "thread": f"harness:{p.name}", "event": "trace_message", "data": {"role": "assistant", "text": _scrub(ln), "source": "harness"}} for i, ln in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1) if day in ln)
            else:
                files = [p] if p.is_file() else ([p / f"events-{m}.jsonl" for m in sorted({prev[:7], day[:7]}) if (p / f"events-{m}.jsonl").is_file()] if name == "journal" else sorted(p.rglob("*.jsonl")))
                if name == "journal" and not files: unreadable.append(f"{name}: missing events-{day[:7]}.jsonl in {p}")
                for fp in files:
                    if fp.stem in seen: continue
                    with fp.open(encoding="utf-8", errors="replace") as fh:
                        for idx, line in enumerate(fh, 1):
                            if name != "journal" and day not in line and prev not in line: continue
                            try: obj = json.loads(line)
                            except ValueError: continue
                            if not isinstance(obj, dict): continue
                            if name == "journal": obj.setdefault("row_id", f"{fp.name}:{idx}"); rows.append(obj)
                            elif (msg := obj.get("message") if isinstance(obj.get("message"), dict) else obj) and (txt := _scrub(msg.get("content", msg.get("text", "")))).strip() and (ts := obj.get("timestamp") or obj.get("ts")): rows.append({"row_id": f"{name}:{fp.name}:{idx}", "ts": ts, "thread": f"{name}:{fp.name}", "event": "trace_message", "data": {"role": msg.get("role") or obj.get("role"), "text": txt[:600], "source": name}})
        except (OSError, ValueError) as exc: unreadable.append(f"{name}: {exc}")
    return rows, unreadable
_LESSON_TAG_RE, _DUP_ERR_RE = re.compile(r"\[([^\[\]\n]+)\]\s*$"), re.compile(r"(?m)^refused:\s+issue #\d+ already has this title\b")
def _remote_lesson_titles(repo):
    found = {}
    for page in range(1, 201):
        res = subprocess.run(["gh", "api", f"repos/{repo}/issues?state=all&per_page=100&page={page}"], capture_output=True, text=True, timeout=40)
        if res.returncode != 0: raise RuntimeError((res.stderr or res.stdout or f"gh api exited {res.returncode}").strip())
        batch = json.loads(res.stdout or "[]")
        if not isinstance(batch, list): raise RuntimeError("gh api returned non-list issue page")
        for issue in batch:
            if isinstance(issue, dict) and "pull_request" not in issue and (t := str(issue.get("title") or "").strip()) and (m := _LESSON_TAG_RE.search(t)):
                found.setdefault(m.group(1), t)
        if len(batch) < 100: return found
    raise RuntimeError(f"issue list for {repo} exceeded 200 pages")
def file_lessons(lessons, *, ledger_path=None, opener=None, dry_run=False, repo_dir=None):
    ledger, repo = Path(ledger_path) if ledger_path is not None else TRACE_FILED, "shyamsivakumar/mac-ops"
    filed, errors, seen = [], [], {r.get("lesson_id") for r in read_jsonl(ledger) if r.get("lesson_id")}
    if not dry_run: ledger.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(str(ledger) + ".lock", "w") if not dry_run else None
    try:
        if lock_fh: fcntl.flock(lock_fh, fcntl.LOCK_EX); seen |= {r.get("lesson_id") for r in read_jsonl(ledger) if r.get("lesson_id")}
        for item in lessons:
            lid = " ".join(item["id"].split()) if isinstance(item, dict) and isinstance(item.get("id"), str) else ""
            if not lid or not item.get("enforceable") or lid in seen: continue
            raw_slug = re.sub(r"[^a-z0-9]+", "_", lid.lower()).strip("_") or "lesson"
            slug = raw_slug if len(raw_slug) <= 40 else f"{raw_slug[:31].rstrip('_')}_{hashlib.sha256(lid.encode()).hexdigest()[:8]}"
            title = f"{' '.join(_scrub(item.get('title') or lid).split())[:110]} [{lid}]"
            ev_s = ", ".join(" ".join(str(x).split()) for x in (item.get("evidence") or ())[:5]) or "none"
            enf, cat = " ".join(str(item.get("enforcement") or "test").split()), " ".join(str(item.get("category") or "incident").split())
            body = f"## Goal and why\nDaily trace lesson ({item.get('day') or ''}): {' '.join(_scrub(item.get('summary') or lid).split())}\n\n## Context\n`{lid}` ({cat}, {enf}); evidence: {ev_s}\n\n## Scope and non-goals\nIn: `coordinator/bin/`, `tests/test_enforce_{slug}.py`. Out: AGENT-RULES.md, secrets.\n\n## Design fit\nDeterministic {enf} check.\n\n## Blocked by\nNone.\n\n## Acceptance and proof\n- Regression check catches `{lid}`.\n\n## Empirical proof\nBe empirical. Prove it empirically.\n- `python3 -m unittest tests.test_enforce_{slug}` is red on origin/main and green on head.\n\nProof command:\n```\npython3 -m unittest tests.test_enforce_{slug}\n```\nExpected red signature: (No module named|ModuleNotFoundError|AssertionError)\n\n## CI\n`python3 scripts/mac_ops_fast_check.py --quick`\n\n## Must not cause\n- Duplicate tickets\n\n## Data/secrets and stop conditions\nNo secrets.\n\n## Failure behavior\nFail closed.\n\n## Rollback\nRevert PR.\n\n## Gate\nSol.\n\n## Finish\nRefs #ISSUE, Builder check: PASS <head>.\n"
            if dry_run: filed.append(f"dry-run:{lid}"); seen.add(lid); continue
            existing = None
            if opener is None:
                try: existing = _remote_lesson_titles(repo).get(lid)
                except Exception as exc: raw = getattr(exc, "stderr", "") or ""; errors.append(f"ticket-reconcile({repo}): {(raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else raw).strip() or exc}"); break
            try:
                if existing is not None:
                    append_jsonl(ledger, {"ts": now(), "day": item.get("day"), "lesson_id": lid, "title": existing, "result": "reconciled"}); seen.add(lid); continue
                cmd = [sys.executable, str(_resolve_bin_dir("ticket") / "ticket"), "open", "--repo", repo, "--title", title, "--body", body, "--label", "stage:todo,type:standard,priority:2"] + (["--repo-dir", str(repo_dir)] if repo_dir is not None else [])
                res = opener(repo, title, body, "stage:todo,type:standard,priority:2") if opener else subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=True).stdout.strip()
                info = None
                if isinstance(res, str) and res.strip().startswith("{"):
                    try: info = json.loads(res)
                    except ValueError: info = None
                key = info.get("key") if isinstance(info, dict) and isinstance(info.get("key"), str) else None
                url = info.get("url") if isinstance(info, dict) and isinstance(info.get("url"), str) else None
                row = {"ts": now(), "day": item.get("day"), "lesson_id": lid, "title": title, "result": str(res)}
                if key: row["key"] = key
                if url: row["url"] = url
                append_jsonl(ledger, row); seen.add(lid); filed.append(f"{key} ({lid})" if key else lid)
            except Exception as exc:
                raw_err = getattr(exc, "stderr", "") or ""
                if isinstance(raw_err, bytes): raw_err = raw_err.decode("utf-8", "replace")
                is_dup = bool(_DUP_ERR_RE.search(raw_err)) if isinstance(exc, subprocess.SubprocessError) else ("already has this title" in str(exc))
                if is_dup: append_jsonl(ledger, {"ts": now(), "day": item.get("day"), "lesson_id": lid, "title": title, "result": "duplicate"}); seen.add(lid)
                else: errors.append(f"ticket-open({lid}): {(raw_err.strip() if raw_err.strip() else str(exc).strip())}")
    finally:
        if lock_fh: lock_fh.close()
    return filed, errors
def run_daily_learner(day=None, *, sources=None, report_path=None, ledger_path=None, opener=None, config=None, dry_run=False, repo_dir=None):
    cfg = config if config is not None else (_cmod("tickets_config").load() if os.environ.get("DAILY_TRACE_LEARNER") != "off" else {})
    if os.environ.get("DAILY_TRACE_LEARNER") == "off" or cfg.get("dailyTraceLearner") == "off": print("daily3: dailyTraceLearner is off; skipped"); return 0, "", [], []
    day = day or (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    rows, unreadable = collect_day_traces(day, sources=sources); learner = _cmod("learner"); lessons = learner.daily_lessons(rows, day)
    filed, errors = file_lessons(lessons, ledger_path=ledger_path, opener=opener, dry_run=dry_run, repo_dir=repo_dir); report = learner.morning_report(rows, day, lessons=lessons, unreadable=unreadable + errors, filed=filed)
    if not dry_run:
        out = Path(report_path) if report_path is not None else DATA / f"morning-report-{day}.md"
        out.parent.mkdir(parents=True, exist_ok=True); tmp = out.with_suffix(out.suffix + ".tmp"); tmp.write_text(report, encoding="utf-8"); tmp.replace(out)
    return (1 if errors else 0), report, lessons, filed
def cmd_learn(args):
    rc, report, _, _ = run_daily_learner(day=args.day, report_path=args.report, dry_run=args.dry_run)
    report and print(report, end=""); return rc


# ---------------------------------------------------------------------- cli


def main(argv=None):
    parser = argparse.ArgumentParser(prog="daily3.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("pick", help="choose and print the next three decisions")
    p.add_argument("-n", type=int, default=3)
    p.set_defaults(func=cmd_pick)

    q = sub.add_parser("post", help="raise today's questions as decision cards, once a day")
    q.add_argument("-n", type=int, default=3)
    q.set_defaults(func=cmd_post, learn=True)
    t = sub.add_parser("learn", help="daily trace lessons, tickets and morning report"); t.add_argument("--day"); t.add_argument("--dry-run", action="store_true"); t.add_argument("--report"); t.set_defaults(func=cmd_learn)

    r = sub.add_parser("record", help="record Shyam's answer as a label")
    r.add_argument("--id", required=True)
    r.add_argument("--choice", required=True)
    r.add_argument("--reason", default="")
    r.add_argument("--escaped-bug", action="store_true", help="route to hard_set.jsonl, never a split")
    r.add_argument("--allow-free-text", action="store_true")
    r.set_defaults(func=cmd_record)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except _BinModuleError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
