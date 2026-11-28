# Proof runs for MO-1171 (#1171 / MO-1380)

## Red run (base `68201f4e029400f9ea3a1c03f9eff746ec15521c`)
Command:
```sh
python3 -c "import json,sys; h=json.load(open('coordinator/config/tickets.json'))['repos']['shyamsivakumar/mac-ops'].get('hotFiles', []); print(h); sys.exit(not (len(h) >= 2 and 'coordinator/bin/coordq' in h and 'coordinator/overnight/selftest.py' in h))"
```
Exit code: `1`
Output:
```
[]
```

## Green run (working tree after change)
Command:
```sh
python3 -c "import json,sys; h=json.load(open('coordinator/config/tickets.json'))['repos']['shyamsivakumar/mac-ops'].get('hotFiles', []); print(h); sys.exit(not (len(h) >= 2 and 'coordinator/bin/coordq' in h and 'coordinator/overnight/selftest.py' in h))"
```
Exit code: `0`
Output:
```
['coordinator/bin/coordq', 'coordinator/overnight/selftest.py']
```

## Selftest eval
`python3 -c "import sys; sys.path.insert(0, 'coordinator/overnight'); import selftest; selftest.hot_file_guard(); selftest.stop_rules()"` -> PASS (refuses hot file with open PR #10 reading open PR list once, allows start after PR merges, refuses on unreadable PR list).
