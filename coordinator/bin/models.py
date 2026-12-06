"""The one model list.

`models.json` is the only place a model is listed. The ticket tool, coordq,
the lane driver and the pi route generator read it through this module.
Lists: `build` (every build type; an entry's optional `leads` names the task types it goes first for and `only` the task types it serves), `fix` (fix and finish rounds), `review`
(the gate) and `panel` (only when Shyam asks for one).

A provider that fails for a blocking reason is recorded in
`providers-blocked.json` in the queue folder, so every caller skips the same
blocked providers. An entry stays until `unblock` removes it, which coordq
does after a probe of the provider succeeds; time alone never clears it.
`block_provider` writes `blocked_at`, and a failed probe refreshes it, so
`stale_blocks` names the entries that are due a probe. An entry without a
`blocked_at` (one written before that rule) is due at once. A manual block (no
finite `expires_at` or `until`) is never probed and only an operator removes it.
`expires_at` and `until` are kept as a record of when the block was meant to
end. The reader drops an entry whose model is no longer listed in `models.json`.
"""

import contextlib
import fcntl
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import core_scheduler
else:
    _BIN_DIR = str(Path(__file__).resolve().parent)
    if _BIN_DIR not in sys.path:
        sys.path.insert(0, _BIN_DIR)
    import core_scheduler

LISTS = core_scheduler.LISTS
INSTALLED_PATH = "~/.coordinator/models.json"
SEED_PATH = Path(__file__).resolve().parent.parent / "models.json"
BLOCKED_FILE = "providers-blocked.json"
VENDOR_PREFIXES = (
    ("claude", "anthropic"),
    ("gpt", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("kimi", "moonshot"),
    ("gemini", "google"),
    ("grok", "xai"),
    ("deepseek", "deepseek"),
    ("glm", "zai"),
    ("qwen", "qwen"),
    ("minimax", "minimax"),
)
PI_PROVIDERS = {"antigravity": "antigravity-acp"}
ROUTER_INSTANCE = core_scheduler.ROUTER_INSTANCE
ROUTE_PREFIX = core_scheduler.ROUTE_PREFIX
DEFAULT_CHAIN = core_scheduler.DEFAULT_CHAIN
ROUTER_SOURCE = "~/.pi/agent/extensions/task-router.ts"
COOLDOWN_BASE_SECONDS, COOLDOWN_MAX_SECONDS, MANUAL_BLOCK_SECONDS = core_scheduler.COOLDOWN_BASE_SECONDS, core_scheduler.COOLDOWN_MAX_SECONDS, core_scheduler.MANUAL_BLOCK_SECONDS


def is_retired_morph(value):
    """True for retired Morph selections or blocked-store identities (never probed or cooled)."""
    if isinstance(value, dict):
        inst = str(value.get("instanceId") or "").lower()
        model = str(value.get("model") or "").lower()
        return inst == "morph" or model.startswith(("morph/", "morph-")) or "/morph-" in model
    if isinstance(value, str):
        inst, _, model = value.partition(":")
        low_inst, low_model = inst.lower(), model.lower()
        return low_inst == "morph" or low_model.startswith(("morph/", "morph-"))
    return False


ModelsError = core_scheduler.ModelsError
nonempty_string = core_scheduler.nonempty_string
validate = core_scheduler.validate
reject_constant = core_scheduler.reject_constant
is_router = core_scheduler.is_router
validate_router = core_scheduler.validate_router
chain_of = core_scheduler.chain_of
router_route = core_scheduler.router_route
route_of = core_scheduler.route_of
selection_for = core_scheduler.selection_for
chain_models = core_scheduler.chain_models
_executed_models = core_scheduler._executed_models
read_json = core_scheduler.read_json
identity = core_scheduler.identity
same_selection = core_scheduler.same_selection


def path():
    override = os.environ.get("COORDINATOR_MODELS")
    if override:
        return Path(override)
    installed = Path(os.path.expanduser(INSTALLED_PATH))
    return installed if installed.exists() else SEED_PATH


def router_chain(route):
    return core_scheduler.read_router_chain(route, os.path.expanduser(ROUTER_SOURCE))


def builder_evidence(thread, runs, *, read_chain=None) -> list[str]: return core_scheduler.builder_evidence(thread, runs, read_chain=read_chain or router_chain, excluded_tokens=("claude", "anthropic"), instance_aliases={"claudeAgent": "claude"})


def pi_identity(model):
    """The blocked-store identity of a model the `pi` instance runs."""
    return identity({"instanceId": "pi", "model": model})


def entry_identities(entry): return core_scheduler.entry_identities(entry, chain_identity_fn=pi_identity)


def entry_blocked(entry, blocked=None):
    return core_scheduler.entry_blocked(entry, blocked, blocked_identities_fn=blocked_identities, entry_identities_fn=entry_identities)


def router_entry(list_name):
    return core_scheduler.router_entry(list_name, entries_fn=entries)


def router_covers(list_name, selection):
    return core_scheduler.router_covers(list_name, selection, router_entry_fn=router_entry, entry_identities_fn=entry_identities)


def selection_identities(selection, list_name="build"):
    return core_scheduler.selection_identities(selection, list_name, find_fn=find, entry_identities_fn=entry_identities)


def load():
    try:
        return validate(read_json(path()))
    except FileNotFoundError as e:
        raise ModelsError(f"{path()} does not exist") from e


def entries(list_name, table=None):
    return (load() if table is None else table)[list_name]


def blocked_path():
    queue = os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue"))
    return os.path.join(queue, BLOCKED_FILE)


def read_blocked_file(file_path):
    try:
        data = read_json(file_path)
    except FileNotFoundError:
        return {"blocked": {}}
    if not isinstance(data, dict) or not isinstance(data.get("blocked"), dict):
        raise ModelsError(f"{BLOCKED_FILE} must hold a blocked object")
    return {**data, "blocked": {k: v for k, v in data["blocked"].items() if not is_retired_morph(k)}}


FRACTION, moment, _raw_expiry, _file_anchor = core_scheduler.FRACTION, core_scheduler.moment, core_scheduler._raw_expiry, core_scheduler._file_anchor
blocked_at, _finite_number, _cooldown_delay = core_scheduler.blocked_at, core_scheduler._finite_number, core_scheduler._cooldown_delay
def _norm_blocked(blocked, now, a): return core_scheduler._norm_blocked(blocked, now, a, expiry_fn=expiry, on_drop=lambda k: print(f"models: dropped expired block {k}", file=sys.stderr))
def expiry(entry, now=None): return core_scheduler.expiry(entry, now, manual_seconds=MANUAL_BLOCK_SECONDS, now_fn=time.time)
def known_identities(table=None): return core_scheduler.known_identities(table, load_fn=load, entry_identities_fn=entry_identities, exclude_key_fn=is_retired_morph, list_names=LISTS)
def ended_cooldown(entry, now): return core_scheduler.ended_cooldown(entry, now, expiry_fn=expiry)


def blocked_identities(table=False):
    """The identities that block now. `table` False (the default) reads the
    model list to drop stale rows. A caller that already found the list
    unreadable passes `None`, and every unexpired row then blocks, because an
    unreadable list must never free a provider that was blocked on purpose."""
    return set(active_blocks(table=table))
def active_blocks(table=False, now=None):
    now, fp = time.time() if now is None else now, blocked_path(); blocked, a = read_blocked_file(fp)["blocked"], _file_anchor(fp, now)
    if any(expiry(v, a) <= now for v in blocked.values()):
        try:
            with open(fp + ".lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); data = read_blocked_file(fp); blocked = _norm_blocked(data["blocked"], now, _file_anchor(fp, now))
                if len(blocked) != len(data["blocked"]): data["blocked"] = blocked; write_blocked(fp, data, now)
        except (OSError, ModelsError): blocked = _norm_blocked(blocked, now, a)
    return {k: blocked[k] for k in (set(blocked) if table is None else set(blocked) & known_identities(table or None))}
def block_reason(selection, table=None): e = active_blocks(table=table).get(identity(selection)); return e["reason"] if isinstance(e, dict) and nonempty_string(e.get("reason")) else None


def stale_blocks(max_age_seconds, now=None):
    now, fp = time.time() if now is None else now, blocked_path()
    return core_scheduler.stale_blocks(read_blocked_file(fp)["blocked"], known_identities(), max_age_seconds, now, _file_anchor(fp, now), expiry_fn=expiry)
def selection_of(key): return core_scheduler.selection_of(key, entries_fn=entries, chain_identity_fn=pi_identity, chain_instance="pi", list_names=LISTS)


@contextlib.contextmanager
def blocked_lock():
    """Hold the lock `block_provider` takes, so a caller that reads the block
    list sees no block recorded until it releases. `block_provider` cannot run
    under it in the same process."""
    with open(blocked_path() + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def block_provider(selection, expires_at=None, now=None, cooldown=False, reason=None):
    """Block a provider until `expires_at` (epoch seconds), keeping every other entry.

    A manual block or a longer block is kept, so a late refusal never releases
    a provider early. A file that cannot be parsed is left alone and refused.
    """
    key = identity(selection)
    now, manual = time.time() if now is None else now, expires_at is None
    expires_at = now + MANUAL_BLOCK_SECONDS if manual else _finite_number(expires_at)
    if not key or expires_at is None:
        raise ModelsError(f"block_provider needs a selection and a finite expires_at: {selection!r}, {expires_at!r}")
    if is_retired_morph(selection) or is_retired_morph(key):
        return
    file_path = blocked_path()
    with blocked_lock():
        try:
            data = read_blocked_file(file_path)
        except ModelsError as e:
            print(f"models: refusing to write {file_path}: {e}", file=sys.stderr)
            raise
        a = _file_anchor(file_path, now)
        blocked = _norm_blocked(data["blocked"], now, a)
        entry = core_scheduler.plan_block_entry(blocked, key, expires_at, now, a, cooldown=cooldown, manual=manual, reason=reason, expiry_fn=expiry)
        if entry is None: return
        data["blocked"] = {**blocked, key: entry}
        write_blocked(file_path, data)


def cool_provider(selection, now=None, base_seconds=COOLDOWN_BASE_SECONDS,
                  max_seconds=COOLDOWN_MAX_SECONDS, reason=None, force_escalate=False):
    """Record or escalate an exponential-backoff probeable cooldown.

    Manual blocks and non-cooldown quota blocks are preserved untouched.
    Concurrent failures while a probe window is still in the future coalesce
    instead of escalating strikes prematurely. Returns the probe delay in
    seconds, or None when an existing stronger block was kept.
    """
    key = identity(selection)
    base = _finite_number(base_seconds)
    cap = _finite_number(max_seconds)
    if not key or base is None or cap is None or base <= 0 or cap < base:
        raise ModelsError(f"cool_provider needs a selection and positive bounds: {selection!r}")
    if is_retired_morph(selection) or is_retired_morph(key):
        return None
    now = time.time() if now is None else now
    file_path = blocked_path()
    with blocked_lock():
        try:
            data = read_blocked_file(file_path)
        except ModelsError as e:
            print(f"models: refusing to write {file_path}: {e}", file=sys.stderr)
            raise
        a = _file_anchor(file_path, now)
        blocked = _norm_blocked(data["blocked"], now, a)
        entry, delay = core_scheduler.plan_cooldown_entry(blocked, key, now, a, base, cap, reason=reason, force_escalate=force_escalate, expiry_fn=expiry)
        if entry is not None: data["blocked"] = {**blocked, key: entry}; write_blocked(file_path, data)
        return delay


def extend_cooldown(selection, now=None, base_seconds=COOLDOWN_BASE_SECONDS,
                    max_seconds=COOLDOWN_MAX_SECONDS):
    """Back off an active cooldown after a recovery probe fails."""
    return cool_provider(selection, now=now, base_seconds=base_seconds,
                         max_seconds=max_seconds, force_escalate=True)


def due_cooldown_probes(now=None):
    now, fp = time.time() if now is None else now, blocked_path()
    return core_scheduler.due_cooldown_probes(read_blocked_file(fp)["blocked"], known_identities(), now, _file_anchor(fp, now), expiry_fn=expiry)


def write_blocked(file_path, data, now=None):
    if isinstance(data, dict) and isinstance(data.get("blocked"), dict): a = _file_anchor(file_path, time.time() if now is None else now); data = {**data, "blocked": {k: ({**(v if isinstance(v, dict) else {}), "expires_at": expiry(v, a)} if _raw_expiry(v) == math.inf else v) for k, v in data["blocked"].items()}}
    try:
        text = json.dumps(data, allow_nan=False)
    except ValueError as e:
        print(f"models: refusing to write {file_path}: {e}", file=sys.stderr)
        raise ModelsError(f"{BLOCKED_FILE} holds a number JSON cannot store: {e}") from e
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(file_path), prefix=f".{BLOCKED_FILE}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, file_path)
    except BaseException:
        os.unlink(tmp)
        raise


def unblock(selection):
    """Remove the block after a probe of the provider succeeded."""
    with blocked_lock():
        data = read_blocked_file(blocked_path())
        if data["blocked"].pop(identity(selection), None) is not None:
            write_blocked(blocked_path(), data)


def probe_started(selection, now=None):
    """Keep the block and record the time of the probe as the new `blocked_at`, so a failed probe waits a full interval."""
    key = identity(selection)
    with blocked_lock():
        data = read_blocked_file(blocked_path())
        if key in data["blocked"]:
            entry = data["blocked"][key]
            data["blocked"][key] = {**(entry if isinstance(entry, dict) else {}), "blocked_at": time.time() if now is None else now}
            write_blocked(blocked_path(), data)


def is_blocked(selection, blocked=None): return core_scheduler.is_blocked(selection, blocked, blocked_identities_fn=blocked_identities)


def in_order(list_name, preferred=None, task_type=None, table=None):
    return core_scheduler.in_order(list_name, preferred, task_type, table, entries_fn=entries)


def load_of(entry, active_counts):
    return core_scheduler.load_of(entry, active_counts, entry_identities_fn=entry_identities)


def first_available(list_name, preferred=None, blocked=None, task_type=None, active_counts=None, allow=None):
    return core_scheduler.first_available(list_name, preferred, blocked, task_type, active_counts, allow, blocked_identities_fn=blocked_identities, in_order_fn=in_order, entry_blocked_fn=entry_blocked, load_of_fn=load_of)


def find(selection, list_names=LISTS):
    return core_scheduler.find(selection, list_names, entries_fn=entries)


def vendor_of(model):
    return core_scheduler.vendor_of(model, find_fn=find, entries_fn=entries, vendor_prefixes=VENDOR_PREFIXES, list_names=LISTS)


def reviewers(builder_models=(), preferred=None, blocked=None, key=None, exclude_vendors=()):
    return core_scheduler.reviewers(builder_models, preferred, blocked, key, exclude_vendors, blocked_identities_fn=blocked_identities, vendor_of_fn=vendor_of, in_order_fn=in_order)


def distinct_vendor_reviewers(builder_models=(), blocked=None, key=None, exclude_vendors=()):
    return core_scheduler.distinct_vendor_reviewers(builder_models, blocked=blocked, key=key, exclude_vendors=exclude_vendors, reviewers_fn=reviewers)


def _pi_spec(entry): return core_scheduler.provider_spec(entry, PI_PROVIDERS, exclude_fn=is_retired_morph)
def pi_routes(task_type=None): return core_scheduler.route_specs("build", task_type, in_order_fn=in_order, spec_fn=_pi_spec, exclude_fn=is_retired_morph)
def pi_identities(): return core_scheduler.route_identities("build", entries_fn=entries, spec_fn=_pi_spec, chain_identity_fn=pi_identity, exclude_fn=is_retired_morph)


def first_other(list_name, own_model=None):
    return core_scheduler.first_other(list_name, own_model, entries_fn=entries, blocked_identities_fn=blocked_identities, entry_blocked_fn=entry_blocked)


def measured_pick(list_name, stats=None):
    return core_scheduler.measured_pick(list_name, stats, load_fn=load, blocked_identities_fn=blocked_identities, first_available_fn=first_available, entries_fn=entries, entry_blocked_fn=entry_blocked)


def main(argv):
    if len(argv) == 3 and argv[1] == "measured" and argv[2] in LISTS:
        entry, reason = measured_pick(argv[2])
        print(f"models measured {argv[2]}: {reason}", file=sys.stderr)
        if entry is None:
            return 1
        print(f"{entry['id']} {entry['selection']['model']}")
        return 0
    if len(argv) not in (3, 4) or argv[1] != "first" or argv[2] not in LISTS:
        print(f"usage: models.py first|measured {{{'|'.join(LISTS)}}} [own-model]", file=sys.stderr)
        return 2
    entry = first_other(argv[2], argv[3] if len(argv) == 4 else None)
    if entry is None:
        print(f"no unblocked model in the {argv[2]} list", file=sys.stderr)
        return 1
    print(f"{entry['id']} {entry['selection']['model']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
