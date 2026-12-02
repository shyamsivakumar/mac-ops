# MO-1481 learned limits replay

The gym and the turn-cap decision both reported zero healthy cuts across 3,048 completed held-out runs. The median among detected terminal stalls rose from 10.00 to 12.47 minutes. The incumbent detected 14 of 59 recorded stalls, and the learned policy detected 13.

| Policy | Healthy runs cut | Median detection | Stalls detected | Replay loss |
| --- | ---: | ---: | ---: | ---: |
| Incumbent (10, 50, 135 minutes) | 0/3,048 | 10.00 min | 14/59 | 14.547 h |
| Learned, with incumbent fallback | 0/3,048 | 12.47 min | 13/59 | 14.494 h |

The input is the recorded T3 archive. Its SHA-256 is `20f2ca4c8c082ab4b62f2341d60e20260c1030584e9fbd634da03d8827dbc02d`. The timestamp projection from [MO-1479](../MO-1479/replay.md) retained all 18,070 scoped runs. The gym fit the limits on 14,596 development runs and used 3,470 runs from held-out days. The split was `2026-11-25T21:00:00Z`.

## Commands and acceptance row

Use the first Python block from [MO-1479](../MO-1479/replay.md) as `$work/project.py`, and the Python block below as `$work/consumer.py`. Run from the repository root.

```sh
work=$(mktemp -d)
PYTHONPATH=. python3 "$work/project.py" "$HOME/.t3/userdata/statev2.sqlite" \
  "$HOME/Code/artifacts/self-healing-harness/cap-raw.tgz" "$work/replay"
cp policy/turn_cap.json policy/history.jsonl "$work/"
python3 coordinator/bin/policy_gym.py --learn --gate --data "$work/replay" \
  --incumbent "$work/turn_cap.json" --history "$work/history.jsonl" \
  --trigger "MO-1481 held-out replay"
PYTHONPATH=. python3 "$work/consumer.py" "$work"
tail -n 1 "$work/history.jsonl"
```

```text
replay: dev=14596 held=3470 restart=4.1 min
incumbent: 14.547 h lost, healthy runs killed=0, median hang detection=10.00 min (14/59 detected)
learned: 14.494 h lost, healthy runs killed=0, median hang detection=12.47 min (13/59 detected)
learned limits (seconds): {"full_check": 722, "gh": 254, "git": 602, "model_turn": 748} -> ACCEPT
incumbent: healthy runs killed=0/3048, median hang detection=10.00 min (14/59)
learned: healthy runs killed=0/3048, median hang detection=12.47 min (13/59)
{"id": "turn_cap-2", "trigger": "MO-1481 held-out replay", "expected_outcome": "zero healthy cuts and fewer held-out hours lost", "before_metric": 14.547, "after_metric": 14.494, "version": 2, "rollback_id": "turn_cap-1", "accepted": true, "learned": {"model_turn": 748, "git": 602, "gh": 254, "full_check": 722}}
```

The consumer loads the actual scratch ACCEPT row and passes each recorded silence interval through the production `cut_decision`. The median uses terminal silences of at least 120 seconds and counts only stalls that lasted long enough to cross the threshold. It excludes the daemon's poll delay. The archived rows contain activity timestamps and command starts. The focused tests cover output, file changes and CPU progress that the archive does not record. The promoted values are in scratch. The checked-in policy continues to fall back to the incumbent until the gym publishes an accepted map there.

```python
import statistics
import sys
from pathlib import Path

from coordinator.bin import policy_gym as gym
from coordinator.overnight.turn_cap import cut_decision, load_learned

root = Path(sys.argv[1])
held = gym.load_replay(root / "replay", classify=True)["held"]
learned = load_learned(root)
assert learned
for name, limits in (("incumbent", {}), ("learned", learned)):
    healthy_cuts, hangs, detections = 0, 0, []
    for start, healthy, end, _, gaps, tail in held:
        def decide(gap):
            at, duration, kind = gap
            tool = kind is True or kind in gym.COMMAND_PREFIXES
            return cut_decision(at + duration - start, duration if kind else None,
                                tool, kind=kind, limits=limits)

        if healthy:
            healthy_cuts += any(decide(gap)[0] for gap in gaps or [tail])
        elif tail[1] >= 120:
            hangs += 1
            cut, _, limit, _ = decide(tail)
            if cut:
                detections.append(limit / 60)
    healthy = sum(row[1] for row in held)
    print(f"{name}: healthy runs killed={healthy_cuts}/{healthy}, "
          f"median hang detection={statistics.median(detections):.2f} min ({len(detections)}/{hangs})")
    assert healthy_cuts == 0
```

## Focused proof

`python3 -m unittest tests.test_learned_limits_proof` at origin/main `734900d284809c931faac1e97321ed67df00d6a2` exited 1 with `ModuleNotFoundError: No module named 'tests.test_learned_limits_proof'`. The implementation ran 13 tests and reported `OK`. The suite observes the interrupt and park path through a fake T3 transport. It also runs Git in a scratch repository to check the file sampler.
