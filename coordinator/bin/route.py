import fcntl
import os
import stat
import subprocess as subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import core_scheduler
elif __package__:
    from . import core_scheduler
else:
    import core_scheduler

import journal
import models
import quota
from orb_dispatch import checkpoint_heads, first_run_matches as _first_run_checkpoints, live_runner


refusal_response = core_scheduler.refusal_response


def signals():
    try:
        quota_rows, _ = quota.read_rows(quota.quota_path())
    except (OSError, ValueError):
        quota_rows = []
    return [*journal.recent_rows(), *quota_rows]


provider_load = core_scheduler.provider_load
number = core_scheduler.number


def _same_checkpoint_head(path, initial, final, timeout):
    before, after = checkpoint_heads(path, initial, final, timeout)
    return before is not None and before == after


def evidence(task_type, rows, now, *, runner=None):
    return core_scheduler.route_evidence(task_type, rows, now, runner=runner, first_run_checkpoints_fn=_first_run_checkpoints, same_checkpoint_head_fn=_same_checkpoint_head, monotonic_fn=time.monotonic)


def place(job, manifests, *, live_local, slots, load, cpus, local_repos=(), rows=None, active_counts=None, now=None):
    return core_scheduler.place(job, manifests, live_local=live_local, slots=slots, load=load, cpus=cpus, local_repos=local_repos, rows=rows, active_counts=active_counts, now=now, signals_fn=signals, evidence_fn=evidence, now_fn=time.time)


def choose(task_type, candidates, rows, *, blocked=(), active_counts=None, now=None, why=None):
    return core_scheduler.select_route(task_type, candidates, rows, blocked=blocked, active_counts=active_counts, now=now, why=why, evidence_fn=evidence, runner_fn=live_runner, now_fn=time.time, selection_for_fn=models.selection_for, load_of_fn=models.load_of, provider_load_fn=provider_load, entry_blocked_fn=models.entry_blocked, identity_fn=models.identity)


def shadow_default(task_type, chosen, rows, *, ticket=None, request_id=None, candidates=None,
                   blocked=None, active_counts=None, now=None):
    if chosen != "default":
        return chosen
    try:
        config = os.environ.get("COORDQ_TICKETS_CONFIG") or Path.home() / ".coordinator/tickets.json"
        try:
            settings = models.read_json(config)
        except FileNotFoundError:
            settings = {}
        if not core_scheduler.router_shadow_enabled(settings):
            return chosen
        now = time.time() if now is None else now
        if candidates is None:
            candidates = models.in_order("fix" if task_type == "fix" else "build", task_type=task_type)
        if blocked is None:
            blocked_path = models.blocked_path()
            provider_blocks = models.read_blocked_file(blocked_path)["blocked"]
            anchor = models._file_anchor(blocked_path, now)
            blocked = {key for key, data in provider_blocks.items() if models.expiry(data, anchor) > now}
        line = core_scheduler.format_shadow_record(task_type, chosen, signals() if rows is None else rows, ticket=ticket, request_id=request_id, candidates=candidates, blocked=blocked, active_counts=active_counts, now=now, parse_request_id_fn=journal.parse_request_id, choose_fn=choose, selection_for_fn=models.selection_for)
        journal_dir = Path(os.environ.get("COORD_JOURNAL_DIR") or journal.DEFAULT_DIR).expanduser()
        path = journal_dir.with_name("router-shadow.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("shadow target must be a regular file")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            size = os.fstat(fd).st_size
            if os.write(fd, line) != len(line):
                os.ftruncate(fd, size)
                raise OSError("incomplete shadow write")
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError, ArithmeticError, RecursionError) as exc:
        try:
            print(f"router-shadow: could not record launch ({type(exc).__name__})", file=sys.stderr)
        except (OSError, ValueError):
            pass
    return chosen


def reviewer(builder_vendor, rows, *, candidates=None, blocked=(), now=None):
    return core_scheduler.select_reviewer(builder_vendor, rows, candidates=candidates, blocked=blocked, now=now, entries_fn=models.entries, choose_fn=choose)


def gate_model(builder_models, *, table, candidates, rows, blocked, exclude_vendors, now):
    return core_scheduler.gate_model(builder_models, table=table, candidates=candidates, rows=rows, blocked=blocked, exclude_vendors=exclude_vendors, now=now, reviewer_fn=reviewer, vendor_prefixes=models.VENDOR_PREFIXES, list_names=models.LISTS)


def rebalance_launch_args(args, *, entry, blocked, refused, unsupported, after_refusal):
    return core_scheduler.rebalance_launch_args(args, entry=entry, blocked=blocked, refused=refused, unsupported=unsupported, after_refusal=after_refusal, identity_fn=models.identity, entry_blocked_fn=models.entry_blocked)


def available(list_name, task_type, *, active_counts=None, allow=None, blocked=None):
    return core_scheduler.select_available(list_name, task_type, active_counts=active_counts, allow=allow, blocked=blocked, blocked_identities_fn=models.blocked_identities, in_order_fn=models.in_order, signals_fn=signals, choose_fn=choose)


def on_refusal(selection, task_type, list_name, *, active_counts, allow):
    return core_scheduler.select_after_refusal(selection, task_type, list_name, active_counts=active_counts, allow=allow, selection_identities_fn=models.selection_identities, blocked_identities_fn=models.blocked_identities, available_fn=available)
