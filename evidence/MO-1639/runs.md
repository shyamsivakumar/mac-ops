# MO-1639 proof runs

The baseline is `826d99f779810474a4f87278fa640d428471caf2` from `origin/main`. It includes PR #1675 for #1621 and PR #1668 for #1623.

## Red and green

`python3 -m unittest tests.test_model_choice_in_route_proof` on the base exited 1 with `ModuleNotFoundError: No module named 'tests.test_model_choice_in_route_proof'`. After copying the new test into a detached checkout of the base, the command still exited 1. The replay passed there and the two direct Route tests raised `AttributeError` for `rebalance_launch_args` and `gate_model`.

On the candidate the same command reported `Ran 3 tests` and `OK`. The focused suite with `tests.test_gate_reviewer_astra`, `tests.test_route_never_breaks_proof`, and `tests.test_frdp_baseline` reported `Ran 30 tests` and `OK`.

## Launch replay

The ten `coordq enqueued` rows from the December journal are identified by item number in the test. The fixture preserves `taskType` and `modelSelection`, including the recorded option fields. The test supplies a fixed provider block set and marks two recorded inputs as retries. Project placement and historic provider state are outside what these rows can replay.

Run `python3 -c 'from tests.test_model_choice_in_route_proof import replay_launch_args; import sys; sys.stdout.buffer.write(replay_launch_args())'` in the branch and in a detached base checkout with the new test copied in. The two outputs compared equal byte for byte. Each was 801 bytes with SHA-256 `0951f9f79487fa5fdd4038dc360c2f60d5aee610d7586c0c8118eed1c908a655`. Items 19834 and 20176 stayed queued. Items 19837 and 20259 rerouted to `task/standard`.

## Route to Dispatch evidence

`python3 scripts/design_matrix.py --frdp` reported 25 coupled cells before and after. Its first Route to Dispatch reference moved from `coordinator/bin/coordq:691` to `coordinator/bin/orb_bridge.py:193`. The following probe records all sources of the same cell when the scanner adds it.

```python
import inspect, json, sys
from scripts import design_matrix as dm
from collections import defaultdict

fn = dm.frdp_cells
lines, start = inspect.getsourcelines(fn)
collector = start + next(i for i, line in enumerate(lines) if "cells.setdefault" in line)
sites = defaultdict(set)
def record(frame, event, _):
    if frame.f_code is fn.__code__ and event == "line" and frame.f_lineno == collector:
        state = frame.f_locals
        if (state["source"], state["target"]) == ("Route", "Dispatch"):
            unit = next(key for key, nodes in state["units"].items() if state["site"] in nodes)
            sites[str(state["path"]), unit.name].add(state["site"].lineno)
    return record

for ref in ("826d99f779810474a4f87278fa640d428471caf2", None):
    data = dm.git(dm.ROOT, "show", f"{ref}:policy/fr_dp.json") if ref else (dm.ROOT / "policy/fr_dp.json").read_bytes()
    sites.clear()
    sys.settrace(record)
    try:
        fn(dm.ROOT, json.loads(data), ref)
    finally:
        sys.settrace(None)
    print(f"{ref or 'candidate'} Route -> Dispatch: {len(sites)} source functions, {sum(map(len, sites.values()))} line sites")
    for (path, unit), loc in sorted(sites.items()):
        print(f"{path}::{unit}", sorted(loc))
```

```text
826d99f779810474a4f87278fa640d428471caf2 Route -> Dispatch: 4 source functions, 25 line sites
coordinator/bin/coordq::gate_model [3533, 3534, 3536, 3553]
coordinator/bin/coordq::rebalance_launch_args [684, 686, 687, 688, 689, 691, 693, 700, 703]
coordinator/bin/orb_bridge.py::eligible [209, 210]
coordinator/bin/orb_bridge.py::place [190, 191, 192, 193, 195, 197, 199, 202, 204, 205]
candidate Route -> Dispatch: 2 source functions, 12 line sites
coordinator/bin/orb_bridge.py::eligible [209, 210]
coordinator/bin/orb_bridge.py::place [190, 191, 192, 193, 195, 197, 199, 202, 204, 205]
```

`git grep -c -E 'named_vendors =|entry_blocked\(allowed, refused\)' 826d99f7 -- coordinator/bin/coordq coordinator/bin/route.py` found two policy sites in `coordq`. On the branch the corresponding policy sites are in `route.py`. The two dispatch adapters retain their callable names.

## Locality

`python3 scripts/locality.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..826d99f779810474a4f87278fa640d428471caf2 --squash-only --seam gate_model,rebalance_launch_args` measures the history before the extraction. Six PRs touched the exact selectors. All six touched coordq and at least two functional requirements. The median was three requirements. The after measurements are UNVERIFIED until 10 model-choice PRs and 20 seam PRs have merged.

## Generated part map

The first full check failed at `test_checkout_map_matches_source`. Regenerating `coordinator/PARTS.md` with `python3 scripts/part_map_check.py --print` updated only the Route row. It removed the two former Route-owned coordq wrappers and picked up the existing Recover caller from #1621. `python3 -m unittest tests.test_part_map` then reported `Ran 3 tests`, `OK`, and `15 parts, 71 files, 0 unowned, callers match the graph`.
