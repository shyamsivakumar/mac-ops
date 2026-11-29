# Proof runs for #1223 (MO-1404)

Re-cut piece of #1221 (source head e0e0f2d1). Standard-library checker; no `npx`, so it runs offline.

## Red (origin/main c7eaa46b)
`HQFlow reference checker missing` (exit 1)

## Green (branch)
- `python3 scripts/check_hqflow.py` -> `HQFLOW_CHECK_OK 1 workflow(s) indexed, all references resolve`
- Ticket proof (disposable copy): one run reports `DRIFT` for a missing symbol (`hqflow_missing_fixture_symbol`), an escaping relative path (`../outside.py`), an absolute path outside the checkout, a symlink pointing outside (`outside-link.py`), and an invalid line (`line 0`). Malformed JSON (`{`) also exits 1 with `DRIFT`. -> `HQFlow drift proof OK`.

## Bug caught while building
The first draft took `argv[0]` as the root and never parsed `--root`, so every subprocess run silently checked the real checkout and printed OK. The proof's red case exposed it. Fixed with argparse; `--root` now works and defaults to the checkout the script lives in.

## Reference shapes checked
Index `workflows[].entryPoint`, workflow `entryPoint`, and each step's `sources` and `tests`. Paths must resolve inside the root with no symlink hop out. `line`/`endLine` must be ints with `1 <= line <= endLine <= file length`. Python files and Python-shebang executables (e.g. `coordq`) use the AST for functions, classes and class-qualified methods; other files use a declaration match.
