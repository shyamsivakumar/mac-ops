#!/usr/bin/env python3
"""Layer 4 Macro A/B Harbor trial runner and proof reporter."""
from __future__ import annotations

import argparse, contextlib, json, math, shlex, shutil, subprocess, sys, tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_OVERLAY_PATHS = ("coordinator/config/AGENT-RULES.md", "coordinator/config/tickets.json")


def exact_sign_test_pvalue(ups: int, downs: int) -> float:
    """One-sided binomial tail P(X >= ups) for X ~ Binomial(ups + downs, 0.5)."""
    n = ups + downs
    return 1.0 if (n <= 0 or ups <= 0) else (0.0 if ups > n else sum(math.comb(n, k) for k in range(ups, n + 1)) / (1 << n))


def _pct(vals: list[float], q: float) -> float | None:
    if not vals: return None
    s = sorted(vals)
    idx = q * (len(s) - 1)
    lo, hi = int(idx), min(int(idx) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def _normalize_run(raw: dict, fb_task: str = "", rfb: float | None = None) -> dict | None:
    tid = raw.get("task_id")
    task_id = (Path(str(tid.get("path", ""))).name or fb_task) if isinstance(tid, dict) else str(tid or raw.get("task_name") or fb_task)
    ar = raw.get("agent_result") if isinstance(raw.get("agent_result"), dict) else {}
    exc, st = raw.get("exception_info"), raw.get("status")
    if st not in ("passed", "failed", "timed_out", "errored"):
        rew = raw.get("reward", ((raw.get("verifier_result") or {}).get("rewards") or {}).get("reward", rfb))
        st = "timed_out" if raw.get("timed_out") or (isinstance(exc, dict) and exc and "timeout" in str(exc.get("exception_type") or "").lower()) else ("errored" if raw.get("errored") or (isinstance(exc, dict) and exc) else (("passed" if raw["passed"] else "failed") if isinstance(raw.get("passed"), bool) else (None if rew is None else ("passed" if float(rew) >= 1.0 else "failed"))))
    if not task_id or st is None: return None
    cost = raw["cost_usd"] if "cost_usd" in raw else ar.get("cost_usd")
    toks = raw["total_tokens"] if "total_tokens" in raw else ar.get("total_tokens")
    parts = [ar.get(k, raw.get(k)) for k in ("n_input_tokens", "n_cache_tokens", "n_output_tokens")]
    if toks is None and any(p is not None for p in parts): toks = sum(float(p) for p in parts if p is not None)
    wall = raw.get("wall_clock_sec")
    if wall is None and isinstance(raw.get("started_at"), str) and isinstance(raw.get("finished_at"), str):
        try: wall = max(0.0, (datetime.fromisoformat(raw["finished_at"].replace("Z", "+00:00")) - datetime.fromisoformat(raw["started_at"].replace("Z", "+00:00"))).total_seconds())
        except ValueError: wall = None
    diff, oos = raw.get("diff_size_ratio", (raw.get("guard_metrics") or raw.get("metadata") or {}).get("diff_size_ratio")), raw.get("out_of_scope_files", 0)
    return {"task_id": task_id, "status": st, "cost_usd": None if cost is None else float(cost), "total_tokens": None if toks is None else float(toks), "wall_clock_sec": None if wall is None else float(wall), "diff_size_ratio": None if diff is None else float(diff), "out_of_scope_files": len(oos) if isinstance(oos, list) else int(oos or 0)}


def _read_reward(path: Path) -> float | None:
    try: return float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError): return None


def load_harbor_run_dir(run_dir: Path) -> dict:
    """Parse Harbor result.json, jsonl, or reward.txt entries; skip malformed lines/files."""
    runs, errs, seen = [], 0, set()
    for p in sorted(run_dir.rglob("result.json")):
        try: data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError): errs += 1; continue
        if isinstance(data, dict) and "n_total_trials" in data and "stats" in data and "task_id" not in data: continue
        rfb = next((_read_reward(c) for c in (p.parent / "verifier/reward.txt", p.parent / "reward.txt") if c.is_file()), None)
        if (norm := _normalize_run(data, p.parent.name.split("__")[0], rfb) if isinstance(data, dict) else None) is None: errs += 1
        else: runs.append(norm); seen.add(p.parent)
    for p in sorted(run_dir.rglob("*.jsonl")):
        try: lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError: errs += 1; continue
        for line in lines:
            try: norm = _normalize_run(obj) if isinstance((obj := json.loads(line)), dict) else None
            except ValueError: norm = None
            errs += norm is None
            if norm is not None: runs.append(norm)
    for p in sorted(run_dir.rglob("reward.txt")):
        if (td := p.parent.parent if p.parent.name == "verifier" else p.parent) not in seen:
            errs += (rew := _read_reward(p)) is None
            if rew is not None: runs.append(_normalize_run({"reward": rew}, td.name.split("__")[0])); seen.add(td)
    return {"runs": runs, "parse_errors": errs}


def _arm_summary(runs: list[dict]) -> dict:
    return {"runs": len(runs), **{k: sum(r["status"] == k for r in runs) for k in ("passed", "failed", "timed_out", "errored")}, "out_of_scope_files": sum(r["out_of_scope_files"] for r in runs), **{k: {"median": _pct(vals, 0.5), "p90": _pct(vals, 0.9)} for k in ("cost_usd", "total_tokens", "wall_clock_sec", "diff_size_ratio") for vals in ([r[k] for r in runs if r[k] is not None],)}}


def _pair_counts(base: list[dict], cand: list[dict]) -> tuple[int, int, int, int]:
    bm, cm = {}, {}
    for r in base: bm[r["task_id"]] = bm.get(r["task_id"], 0) + (r["status"] == "passed")
    for r in cand: cm[r["task_id"]] = cm.get(r["task_id"], 0) + (r["status"] == "passed")
    tasks = sorted(set(bm) & set(cm))
    ups, downs = sum(cm[t] > bm[t] for t in tasks), sum(cm[t] < bm[t] for t in tasks)
    return ups, downs, len(tasks) - ups - downs, len(tasks)


def _split_aa(aa_runs: object, base: list[dict]) -> tuple[list[dict], list[dict]] | None:
    if aa_runs is None: return None
    if isinstance(aa_runs, dict): vals = list(aa_runs.values()); return (list(vals[0]), list(vals[1])) if len(vals) >= 2 else None
    if isinstance(aa_runs, (list, tuple)) and len(aa_runs) == 2 and all(isinstance(x, (list, tuple)) for x in aa_runs): return list(aa_runs[0]), list(aa_runs[1])
    grouped: dict[object, list[dict]] = {}
    for r in aa_runs:
        if (lbl := r.get("arm", r.get("run", r.get("batch")))) is not None: grouped.setdefault(lbl, []).append(r)
    return (list(grouped.values())[0], list(grouped.values())[1]) if len(grouped) >= 2 else (base, list(aa_runs))


def _ratio(cand: float | None, base: float | None) -> float | None:
    return None if (cand is None or base is None) else ((1.0 if cand == 0 else float("inf")) if base == 0 else cand / base)


def compare_arms(without_runs: list[dict], with_runs: list[dict], *, aa_runs: object = None, claim: str = "A", stage: int = 1) -> dict:
    """Compare baseline vs candidate runs under Claim A or Claim B rules."""
    bn, cn = [_normalize_run(r) or r for r in without_runs], [_normalize_run(r) or r for r in with_runs]
    base, cand = _arm_summary(bn), _arm_summary(cn)
    ups, downs, ties, n_tasks = _pair_counts(bn, cn)
    pval, cm = exact_sign_test_pvalue(ups, downs), "total_tokens" if (not bn or not cn or any(r["cost_usd"] is None for r in bn + cn)) else "cost_usd"
    aa_pair, aa_info = _split_aa(aa_runs, bn), None
    if aa_pair is not None:
        a1, a2 = [_normalize_run(r) or r for r in aa_pair[0]], [_normalize_run(r) or r for r in aa_pair[1]]
        au, ad, _, _ = _pair_counts(a1, a2)
        aa_info = {"aa_ups": au, "aa_downs": ad, "aa_net": abs(au - ad), "aa_total_diff": abs(sum(r["status"] == "passed" for r in a2) - sum(r["status"] == "passed" for r in a1))}
    aa_net, aa_tdiff = (aa_info["aa_net"], aa_info["aa_total_diff"]) if aa_info else (0, 0)
    cr, wr, dr = _ratio(cand[cm]["median"], base[cm]["median"]), _ratio(cand["wall_clock_sec"]["median"], base["wall_clock_sec"]["median"]), _ratio(cand["diff_size_ratio"]["median"], base["diff_size_ratio"]["median"])
    to_err_delta = (cand["timed_out"] + cand["errored"]) - (base["timed_out"] + base["errored"])
    diff_ok, to_err_ok = (dr is None or dr <= 1.5 + 1e-9), to_err_delta <= 2
    if claim.upper() == "A":
        guards = {"sign_test": pval <= (0.10 if stage == 1 else 0.05), "aa_net": (ups - downs) > aa_net, "errors_timeouts": to_err_ok, "cost_and_time": (cr is None or cr <= 1.25 + 1e-9) and (wr is None or wr <= 1.25 + 1e-9), "diff_size_ratio": diff_ok, "total_passed_rise": (cand["passed"] - base["passed"]) > aa_tdiff}
        non_p = all(v for k, v in guards.items() if k != "sign_test")
        verdict = "ACCEPT" if guards["sign_test"] and non_p else ("BORDERLINE" if stage == 1 and ups > downs and pval <= 0.25 and non_p else "REJECT")
    else:
        ratios = [r for r in (cr, wr) if r is not None]
        guards = {"pass_drop": (base["passed"] - cand["passed"]) <= 0.05 * max(1, base["runs"]) + 1e-9, "down_bounds": (downs - ups) <= 2 and downs <= 4, "aa_downs": True if aa_info is None else downs <= aa_info["aa_downs"] + 2, "cost_or_time_saving": bool(ratios) and any(r <= 0.85 + 1e-9 for r in ratios) and all(r <= 1.05 + 1e-9 for r in ratios), "errors_timeouts": to_err_ok, "diff_size_ratio": diff_ok}
        verdict = "ACCEPT" if all(guards.values()) else "REJECT"
    min_tasks = 20 if stage == 1 else 40
    stage_valid = n_tasks >= min_tasks
    return {"claim": claim.upper(), "stage": stage, "task_count": n_tasks, "min_tasks": min_tasks, "stage_valid": stage_valid, "verdict": verdict if stage_valid else "INSUFFICIENT_TASKS", "ups": ups, "downs": downs, "ties": ties, "p_value": pval, "cost_metric": cm, "cost_ratio": cr, "wall_ratio": wr, "diff_ratio": dr, "to_err_delta": to_err_delta, "passed_delta": cand["passed"] - base["passed"], "aa": aa_info, "guards": guards, "without": base, "with": cand}


def render_proof_markdown(report: dict) -> str:
    """Render compact Markdown proof table with SHAs, arm counts, guards, A/A noise, and verdict."""
    fmt = lambda v: "n/a" if v is None else f"{v:.3g}"
    cm, aa = report["cost_metric"], report.get("aa")
    lines = [f"## Harbor Trial Proof ({report['verdict']})", f"- Claim: {report['claim']} | Stage: {report['stage']} | Tasks: {report['task_count']}/{report['min_tasks']} (stage_valid={report['stage_valid']})"]
    if report.get("without_sha") or report.get("with_sha"): lines.append(f"- SHAs: without=`{report.get('without_sha', 'n/a')}` with=`{report.get('with_sha', 'n/a')}`")
    lines.append(f"- Sign test: ups={report['ups']} downs={report['downs']} ties={report['ties']} p={report['p_value']:.4f}" + (f" | A/A net={aa['aa_net']} total_diff={aa['aa_total_diff']}" if aa else ""))
    lines.extend(["", f"| Arm | Runs | Passed | Failed | Timeout+Err | {cm} med (p90) | Wall s med (p90) | Diff med | OOS |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"])
    for name in ("without", "with"):
        a = report[name]
        lines.append(f"| {name} | {a['runs']} | {a['passed']} | {a['failed']} | {a['timed_out'] + a['errored']} | {fmt(a[cm]['median'])} ({fmt(a[cm]['p90'])}) | {fmt(a['wall_clock_sec']['median'])} ({fmt(a['wall_clock_sec']['p90'])}) | {fmt(a['diff_size_ratio']['median'])} | {a['out_of_scope_files']} |")
    lines.extend(["", "| Guard | Pass |", "| --- | --- |"] + [f"| {k} | {'PASS' if ok else 'FAIL'} |" for k, ok in report["guards"].items()])
    return "\n".join(lines) + "\n"


def prepare_arm_overlay(repo_root: Path, rev: str, out_dir: Path, *, paths: tuple[str, ...] = DEFAULT_OVERLAY_PATHS) -> dict:
    """Resolve 40-char SHA and extract overlay files via git show without touching working tree."""
    if not rev or rev.startswith("-"): raise ValueError(f"invalid git revision: {rev!r}")
    res = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "--verify", f"{rev}^{{commit}}"], capture_output=True, text=True, check=False)
    if res.returncode != 0: raise RuntimeError(res.stderr.strip() or f"git rev-parse failed for {rev}")
    sha, extracted = res.stdout.strip(), {}
    for rel in paths:
        show = subprocess.run(["git", "-C", str(repo_root), "show", f"{sha}:{rel}"], capture_output=True, check=False)
        if show.returncode != 0: raise FileNotFoundError(f"{rel} not found at {sha}")
        dest = out_dir / rel; dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(show.stdout); extracted[rel] = str(dest)
    return {"rev": rev, "sha": sha, "out_dir": str(out_dir), "files": extracted}


def verify_task_oracle(
    repo_root: Path,
    task: Mapping[str, Any],
    tasks_dir: Path,
    *,
    repo_cfg: Mapping[str, Any] | None = None,
    python_bin: str = sys.executable,
) -> dict:
    """Verify a Harbor task fails on parent and passes after applying fix.patch."""
    task_id = str(task["id"])
    src_repo = (repo_root if task.get("repo") == "mac-ops" else (Path(repo_cfg["local"]).expanduser() if repo_cfg and repo_cfg.get("local") else repo_root)).resolve()
    if not src_repo.is_dir():
        return {"id": task_id, "ok": False, "red_rc": None, "green_rc": None, "reason": "repo_not_found"}
    task_dir = tasks_dir.resolve() / task_id
    test_files = list(task.get("test_files") or ())
    is_python = bool(test_files) and all(f.endswith(".py") for f in test_files) and (repo_cfg is None or repo_cfg.get("profile", "python") == "python")
    cmd = [python_bin, "-m", "unittest", *(f[:-3].replace("/", ".") for f in test_files)] if is_python else shlex.split(str(task["test_command"]))
    with tempfile.TemporaryDirectory() as td:
        wt, added = Path(td) / "wt", False
        try:
            if subprocess.run(["git", "-C", str(src_repo), "worktree", "add", "--detach", str(wt), str(task["parent"])], capture_output=True, text=True, check=False).returncode != 0:
                return {"id": task_id, "ok": False, "red_rc": None, "green_rc": None, "reason": "worktree_failed"}
            added = True
            if (files_dir := task_dir / "tests" / "files").is_dir():
                shutil.copytree(files_dir, wt, dirs_exist_ok=True)
            red_rc = subprocess.run(cmd, cwd=wt, capture_output=True, text=True, check=False).returncode
            if red_rc == 0:
                return {"id": task_id, "ok": False, "red_rc": 0, "green_rc": None, "reason": "vacuous_red_passed"}
            if subprocess.run(["git", "-C", str(wt), "apply", "--whitespace=nowarn", str(task_dir / "solution" / "fix.patch")], capture_output=True, text=True, check=False).returncode != 0:
                return {"id": task_id, "ok": False, "red_rc": red_rc, "green_rc": None, "reason": "patch_failed"}
            green_rc = subprocess.run(cmd, cwd=wt, capture_output=True, text=True, check=False).returncode
            ok = green_rc == 0
            return {"id": task_id, "ok": ok, "red_rc": red_rc, "green_rc": green_rc, "reason": "ok" if ok else "green_failed"}
        finally:
            if added:
                subprocess.run(["git", "-C", str(src_repo), "worktree", "remove", "--force", str(wt)], capture_output=True, text=True, check=False)


def verify_set(
    set_path: Path,
    *,
    tasks_dir: Path | None = None,
    task_ids: Sequence[str] | None = None,
    limit: int | None = None,
) -> dict:
    """Run verify_task_oracle across tasks in a Harbor set file."""
    data = json.loads(set_path.read_text(encoding="utf-8"))
    repos, all_tasks = data.get("repos", {}), list(data.get("tasks", []))
    by_id = {t["id"]: t for t in all_tasks}
    selected = [by_id[tid] for tid in task_ids if tid in by_id] if task_ids else all_tasks
    missing = [tid for tid in (task_ids or ()) if tid not in by_id]
    if limit is not None:
        selected = selected[:limit]
    resolved_tasks_dir = tasks_dir if tasks_dir is not None else set_path.resolve().parent.parent / "tasks"
    repo_root = Path(__file__).resolve().parents[2]
    results = [verify_task_oracle(repo_root, t, resolved_tasks_dir, repo_cfg=repos.get(t.get("repo"))) for t in selected]
    results.extend({"id": tid, "ok": False, "red_rc": None, "green_rc": None, "reason": "task_not_found"} for tid in missing)
    if limit is not None:
        results = results[:limit]
    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed
    return {"total": len(results), "passed": passed, "failed": failed, "ok": bool(results) and failed == 0, "results": results}


def _fail(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Harbor Layer 4 Macro A/B trial runner")
    sub = p.add_subparsers(dest="cmd", required=True)
    cp, dp, vp = sub.add_parser("compare"), sub.add_parser("dry-run"), sub.add_parser("verify-set")
    for f, kw in (("--without", {"required": True, "type": Path}), ("--with", {"dest": "with_dir", "required": True, "type": Path}), ("--aa", {"type": Path}), ("--claim", {"choices": ("A", "B"), "default": "A"}), ("--stage", {"type": int, "choices": (1, 2), "default": 1}), ("--without-sha", {"default": ""}), ("--with-sha", {"default": ""}), ("--out", {"type": Path}), ("--json", {"action": "store_true"})): cp.add_argument(f, **kw)
    for f, kw in (("--without-rev", {"default": "HEAD"}), ("--with-rev", {"default": "HEAD"}), ("--set", {"dest": "task_set", "required": True, "type": Path}), ("--out-dir", {"type": Path})): dp.add_argument(f, **kw)
    for f, kw in (("--set", {"dest": "task_set", "required": True, "type": Path}), ("--ids", {"nargs": "+"}), ("--limit", {"type": int}), ("--json", {"action": "store_true"})): vp.add_argument(f, **kw)
    args = p.parse_args(argv)
    if args.cmd == "verify-set":
        if not args.task_set.is_file(): return _fail(f"task set not found: {args.task_set}")
        try: rep = verify_set(args.task_set, task_ids=args.ids, limit=args.limit)
        except (OSError, ValueError) as exc: return _fail(f"invalid task set {args.task_set}: {exc}")
        if args.json: print(json.dumps(rep, indent=2))
        else:
            for r in rep["results"]:
                print(f"{'PASS' if r['ok'] else 'FAIL'} {r['id']} red_rc={r['red_rc']} green_rc={r['green_rc']} reason={r['reason']}")
            print(f"verify-set: {rep['passed']}/{rep['total']} passed (ok={rep['ok']})")
        return 0 if rep["ok"] else 1
    if args.cmd == "compare":
        for d in (args.without, args.with_dir) + ((args.aa,) if args.aa else ()):
            if not d.is_dir(): return _fail(f"run directory not found: {d}")
        w, c, aa = load_harbor_run_dir(args.without), load_harbor_run_dir(args.with_dir), load_harbor_run_dir(args.aa) if args.aa else None
        rep = compare_arms(w["runs"], c["runs"], aa_runs=aa["runs"] if aa else None, claim=args.claim, stage=args.stage)
        rep["parse_errors"] = w["parse_errors"] + c["parse_errors"] + (aa["parse_errors"] if aa else 0)
        for k in ("without_sha", "with_sha"):
            if getattr(args, k): rep[k] = getattr(args, k)
        md = render_proof_markdown(rep)
        if args.out: args.out.parent.mkdir(parents=True, exist_ok=True); args.out.write_text(md, encoding="utf-8")
        print(json.dumps(rep, indent=2) if args.json else md, end=""); return 0
    if not args.task_set.is_file(): return _fail(f"task set not found: {args.task_set}")
    try: tasks = json.loads(args.task_set.read_text(encoding="utf-8")).get("tasks", [])
    except (OSError, ValueError) as exc: return _fail(f"invalid task set {args.task_set}: {exc}")
    try:
        with (contextlib.nullcontext(args.out_dir) if args.out_dir else tempfile.TemporaryDirectory()) as td:
            root = Path(__file__).resolve().parents[2]
            w_ov, c_ov = prepare_arm_overlay(root, args.without_rev, Path(td) / "without"), prepare_arm_overlay(root, args.with_rev, Path(td) / "with")
    except (ValueError, RuntimeError, FileNotFoundError) as exc: return _fail(str(exc))
    print(f"without_sha={w_ov['sha']} files={len(w_ov['files'])}\nwith_sha={c_ov['sha']} files={len(c_ov['files'])}\ntask_set={args.task_set} tasks={len(tasks)}")
    if len(tasks) < 20: print(f"WARNING: INSUFFICIENT_TASKS ({len(tasks)} < 20 required for stage 1)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
