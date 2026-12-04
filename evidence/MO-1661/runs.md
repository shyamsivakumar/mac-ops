# MO-1661 slice: send and probe reads through the runner

Base `ca9c0b60be89efd75afdeda1b59c43a135314171`.

## Change

`unsettle_before_send` and `probe_reply` in `coordinator/bin/coordq` now read the thread through
`LiveRunner(_read_transport, None).read(...)` instead of calling the backend read tool directly.
The arguments and timeout are the same, so the reads return what they returned before.
`launcher_merge` still reads directly; it is on the merge path, which is out of scope for this ticket.

## Backend names in coordq (`BACKEND` regex from `tests/test_core_names_no_backend.py`)

| File | Base | Head |
| --- | --- | --- |
| `coordinator/bin/coordq` sites | 170 | 164 |
| `coordinator/bin/coordq` direct `t3_call(` calls | 13 | 11 |

## Red then green

`python3 -m unittest tests.test_core_names_no_backend`

- Base `coordq` with the head test: `FAIL: test_send_and_probe_reads_go_through_the_runner`, `AssertionError: runner read bypassed`, `FAILED (failures=1)`.
- Head: `Ran 10 tests`, `OK`.

## Other targeted checks on head

- `python3 -m unittest tests.test_core_names_no_backend tests.test_part_map tests.test_frdp_baseline tests.test_design_matrix tests.test_route_never_breaks_proof`: OK.
- `coordinator/overnight/overnight selftest`: 0 FAIL lines.
- `uvx ruff@0.14.0 check --select F,B` on the three files: 51 findings on base and the same 51 on head (all pre-existing, none added).
