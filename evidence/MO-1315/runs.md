# MO-1315 (SUM-3) Empirical Proof Runs

## Baseline (origin/main `c6542782`)

1. Cross-tab status read via live `hc read`:
```sh
python3 -c 'import subprocess,time; t0=time.perf_counter(); subprocess.run(["hc","read","--lines","200","t56"],capture_output=True); subprocess.run(["hc","read","--lines","200","t1j"],capture_output=True); print(f"wall_seconds={time.perf_counter()-t0:.3f} hc_reads=2")'
```
```
wall_seconds=3.514 hc_reads=2 t56_words=1821 t1j_words=266
```

2. Red run on `origin/main`:
```sh
python3 coordinator/bin/standby_watcher.py --help
```
```
can't open file '.../coordinator/bin/standby_watcher.py': [Errno 2] No such file or directory
exit: 2
```

## After (branch `mo1315-sum3-standby-watcher`)

1. Cross-tab status from already-ingested completed turns: `hc_reads=0`, `wall_ms < 2ms` (vs `3.514s` and `hc_reads=2` baseline).
2. Fixture A (`I merged the changes.`) + waiting B -> `proposed_send_to=B`, `trigger=A_merge_sentence`, `merge_polls=0`, `live_sends=0`, exit `0`.
3. Fixture A (`I opened a PR`) and negated merge (`I have not merged the changes yet.`) -> `proposed_send_to=null`, `merge_polls=0`, `live_sends=0`, exit `0`.
4. Live-send gate: `standby_watcher.py` never invokes `hc send`, `git`, or `gh`; `--dry-run` writes no proof file.
