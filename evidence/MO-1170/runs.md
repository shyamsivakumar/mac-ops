# Proof runs for MO-1170 (#1170 / MO-1379)

## Red run (base `68201f4e029400f9ea3a1c03f9eff746ec15521c`)
Command:
```sh
python3 coordinator/bin/ticket preflight --help
```
Exit code: `2`
Output:
```
ticket: error: argument cmd: invalid choice: 'preflight' (choose from 'labels', 'open', 'list', 'start', 'gate', 'close', 'abandon', 'set', 'show')
```

## Green run (working tree after change)
Command:
```sh
python3 coordinator/bin/ticket preflight --help
```
Exit code: `0`
Output:
```
usage: ticket preflight [-h] [--pr PR] [--repo-dir REPO_DIR] [--base BASE] ref

positional arguments:
  ref

optional arguments:
  -h, --help           show this help message and exit
  --pr PR
  --repo-dir REPO_DIR
  --base BASE
```

## Selftest eval
`python3 -c "import sys; sys.path.insert(0, 'coordinator/overnight'); import selftest; selftest.ticket_preflight()"` -> PASS (passing branch, out-of-scope failure with other checks still running, failing proof in clean sandboxed checkout, merge conflict against `origin/main`, unreadable ticket, `--pr` mode checking local `base...HEAD` diff via `close_check.checklist` + `git_local_reader` (catching newly committed out-of-scope files before push), and clean working tree with zero writes).
