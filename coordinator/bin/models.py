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
import datetime
import fcntl
import json
import math
import os
import re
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
COOLDOWN_BASE_SECONDS = 180
COOLDOWN_MAX_SECONDS = 900
MANUAL_BLOCK_SECONDS = 6 * 3600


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


def builder_evidence(thread, runs, *, read_chain=None) -> list[str]:
    executed = _executed_models(runs[0]) if runs else []
    if executed:
        return executed
    instance, stored = thread.get("providerInstanceId"), thread.get("model")
    if instance == ROUTER_INSTANCE or (isinstance(stored, str) and stored.startswith(ROUTE_PREFIX)):
        entries = (read_chain or router_chain)(stored) or []
        return [] if any("claude" in m.lower() or "anthropic" in m.lower() for m in entries) else entries
    if not nonempty_string(stored) or not instance:
        return []
    return ["claude" if instance == "claudeAgent" else stored]


def pi_identity(model):
    """The blocked-store identity of a model the `pi` instance runs."""
    return identity({"instanceId": "pi", "model": model})


def entry_identities(entry):
    """The blocked-store identities an entry covers.

    A router entry covers one identity per Morph model in its chains, so it is
    blocked only when every one of them is blocked."""
    if is_router(entry):
        return {pi_identity(model) for model in chain_models(entry)}
    return {identity(entry["selection"])}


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


FRACTION = re.compile(r"\.(\d+)")


def moment(value):
    """The epoch second an ISO 8601 timestamp names, or None when it names none.

    Python 3.9 reads a fractional second only at three or six digits, so the
    fraction is padded or cut to six before parsing."""
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    text = FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.timezone.utc)
    return stamp.timestamp()


def _raw_expiry(entry):
    """The epoch second the entry stops blocking, or infinity for a manual entry.

    `expires_at` is the epoch second `block_provider` writes. An entry written
    before that rule carries only an ISO 8601 `until`, so `until` is read when
    `expires_at` is absent. Anything that is not a finite number counts as
    manual, including an integer too large for a float, which JavaScript's
    JSON.parse reads as an infinity.
    """
    if not isinstance(entry, dict):
        return math.inf
    if "expires_at" in entry:
        value = entry["expires_at"]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return math.inf
        try:
            seconds = float(value)
        except OverflowError:
            return math.inf
        return seconds if math.isfinite(seconds) else math.inf
    until = moment(entry.get("until"))
    return math.inf if until is None else until

def _norm_blocked(blocked, now, a):
    [print(f"models: dropped expired block {k}", file=sys.stderr) for k, v in sorted(blocked.items()) if expiry(v, a) <= now]
    return {k: ({**(v if isinstance(v, dict) else {}), "expires_at": expiry(v, a)} if _raw_expiry(v) == math.inf else v) for k, v in blocked.items() if expiry(v, a) > now}
def _file_anchor(path, now):
    try: return min(os.path.getmtime(path), now)
    except OSError: return now
def expiry(entry, now=None):
    exp, s = _raw_expiry(entry), _finite_number(entry.get("blocked_at")) if isinstance(entry, dict) else None
    return exp if exp != math.inf else (s if s and s > 0 else (time.time() if now is None else now)) + MANUAL_BLOCK_SECONDS


def known_identities(table=None):
    """Every blocked-store identity a list can produce.

    An entry whose key is not one of these names a model no list carries any
    more, so the reader drops it instead of keeping a stale block forever."""
    known = set()
    catalog = load() if table is None else table
    for name in LISTS:
        for entry in catalog[name]:
            known |= entry_identities(entry)
            known.add(identity(entry["selection"]))
            if is_router(entry):
                instance = entry["selection"]["instanceId"]
                known |= {f"{instance}:{chain}" for chain in entry.get("chains") or {}}
    return {k for k in known if not is_retired_morph(k)}


def ended_cooldown(entry, now):
    """A rate-limit cooldown stops blocking at its expiry; a quota block waits for a probe."""
    return isinstance(entry, dict) and bool(entry.get("cooldown")) and expiry(entry) <= now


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


def blocked_at(entry):
    value = entry.get("blocked_at") if isinstance(entry, dict) else None
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def stale_blocks(max_age_seconds, now=None):
    """The temporary blocked identities not set or probed in the last `max_age_seconds`. A manual block is never listed."""
    now = time.time() if now is None else now
    blocked = read_blocked_file(blocked_path())["blocked"]
    return [key for key in sorted(set(blocked) & known_identities())
            if _raw_expiry(blocked[key]) != math.inf and (not isinstance(blocked[key], dict) or blocked[key].get("by") != "manual")
            and expiry(blocked[key], _file_anchor(blocked_path(), now)) > now and now - blocked_at(blocked[key]) > max_age_seconds]


def selection_of(key):
    """The selection a blocked identity names, from the lists or from its own text."""
    for name in LISTS:
        for entry in entries(name):
            if identity(entry["selection"]) == key:
                return entry["selection"]
            if is_router(entry):
                for model in chain_models(entry):
                    if pi_identity(model) == key:
                        return {"instanceId": "pi", "model": model}
    instance, _, model = key.partition(":")
    return {"instanceId": instance, "model": model}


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
        if expires_at <= now or (key in blocked and expiry(blocked[key], a) >= expires_at): return
        entry = {**(blocked[key] if isinstance(blocked.get(key), dict) else {}), "expires_at": expires_at, "blocked_at": now}
        entry.pop("cooldown", None)
        if cooldown:
            entry["cooldown"] = True
        if manual: entry["by"] = "manual"
        if reason: entry["reason"] = str(reason)
        data["blocked"] = {**blocked, key: entry}
        write_blocked(file_path, data)


def _finite_number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _cooldown_delay(strikes, base_seconds, max_seconds):
    step = max(0, int(strikes) - 1)
    return min(max_seconds, base_seconds * (2 ** min(step, 6)))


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
        existing = blocked.get(key)
        if key in blocked:
            if not (isinstance(existing, dict) and existing.get("cooldown")):
                return None
            prev_probe = _finite_number(existing.get("probe_after"))
            prev_strikes = existing.get("strikes")
            have_strikes = isinstance(prev_strikes, int) and not isinstance(prev_strikes, bool) and prev_strikes >= 1
            if prev_probe is not None and prev_probe > now and not force_escalate:
                return max(0.0, prev_probe - now)
            strikes = (prev_strikes if have_strikes else 1) + 1 if prev_probe is not None else 1
        else:
            strikes = 1
        delay = _cooldown_delay(strikes, base, cap)
        expires_at = now + max(delay * 2, cap)
        if isinstance(existing, dict) and expiry(existing, a) > max(now, expires_at):
            expires_at = expiry(existing, a)
        entry = {**(existing if isinstance(existing, dict) else {}),
                 "cooldown": True, "strikes": strikes, "blocked_at": now,
                 "probe_after": now + delay, "expires_at": expires_at}
        if reason:
            entry["reason"] = str(reason)
        data["blocked"] = {**blocked, key: entry}
        write_blocked(file_path, data)
        return delay


def extend_cooldown(selection, now=None, base_seconds=COOLDOWN_BASE_SECONDS,
                    max_seconds=COOLDOWN_MAX_SECONDS):
    """Back off an active cooldown after a recovery probe fails."""
    return cool_provider(selection, now=now, base_seconds=base_seconds,
                         max_seconds=max_seconds, force_escalate=True)


def due_cooldown_probes(now=None):
    """Probeable cooldown identities whose `probe_after` timestamp has passed."""
    now = time.time() if now is None else now
    blocked = read_blocked_file(blocked_path())["blocked"]
    due = []
    for key in sorted(set(blocked) & known_identities()):
        entry = blocked[key]
        if not isinstance(entry, dict) or not entry.get("cooldown"):
            continue
        if expiry(entry, _file_anchor(blocked_path(), now)) <= now:
            continue
        probe_after = _finite_number(entry.get("probe_after"))
        if probe_after is not None and probe_after <= now:
            due.append(key)
    return due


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


def is_blocked(selection, blocked=None):
    blocked = blocked_identities() if blocked is None else blocked
    return identity(selection) in blocked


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


def _pi_spec(entry):
    sel = entry["selection"]
    model = sel["model"]
    if "/" in model:
        return None if is_retired_morph(sel) else model
    provider = PI_PROVIDERS.get(sel["instanceId"])
    return f"{provider}/{model}" if provider else None


def pi_routes(task_type=None):
    """The build list as pi route specs, `provider/model`, in the order the
    task type uses."""
    specs = []
    for entry in in_order("build", task_type=task_type):
        if is_router(entry):
            specs += [m for m in (entry.get("chains") or {}).get(chain_of(entry, task_type), []) if not is_retired_morph(m)]
        elif (spec := _pi_spec(entry)):
            specs.append(spec)
    return specs


def pi_identities():
    """The blocked-store identity of each pi route spec, so pi can skip a blocked provider."""
    identities = {}
    for entry in entries("build"):
        if is_router(entry):
            for model in chain_models(entry):
                if not is_retired_morph(model):
                    identities[model] = pi_identity(model)
        elif (spec := _pi_spec(entry)):
            identities[spec] = identity(entry["selection"])
    return identities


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
