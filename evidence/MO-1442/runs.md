# MO-1442 (#1322) Empirical Proof — `ticket start --alongside` Evidence/Docs-Only Tickets

## Before (`origin/main` `716e7a5a`)
- `scope_files()` strips `evidence/`, `docs/`, `evals/harbor/tasks/`, and `*.md` paths and requires exact `In:` on its own line plus `- \`path\`` at bullet start.
- Started evidence/docs-only tickets (`alpha-agent` `#345`, `#356`, `#382`) returned `[]`, causing `ticket start --alongside` to fail on every parallel code start with `Refuse: #345 is started and names no files and has no open pull request`, and refusing evidence/docs-only target tickets with `Refuse: --alongside needs a Scope In that names a readable file`.

## After (branch `mo-alongside-evidence`)
- Added `_scope_in_lines()`, `_clean_path_tokens()`, and `is_evidence_or_docs_only()` in `coordinator/bin/ticket`.
- Updated `scope_overlap()` so tickets whose `Scope In` names only `evidence/` or `docs/` paths (and zero code files, with no `..` traversal) are treated as non-overlapping and allowed in `--alongside` starts (both as target and as already-started tickets).
- Truly unscoped tickets (zero readable paths) and non-`evidence/`/`docs/` markdown files (`coordinator/config/AGENT-RULES.md`) continue to fail closed with `Refuse`.

### Unit test run (`python3 -m unittest tests.test_ticket_preflight tests.test_ticket_section_headings tests.test_ticket_text_blockers`)
Exit code: `0`
```
....................................................................................................................
----------------------------------------------------------------------
Ran 116 tests in 1.560s

OK
```
