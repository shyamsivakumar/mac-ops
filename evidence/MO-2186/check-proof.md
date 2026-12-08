# MO-2186 check proof

| check | command | result | notes | seconds |
| --- | --- | --- | --- | --- |
| proof red | `python3 -m unittest tests.test_enforce_rule_sleep_loop` on origin/main | failed | ModuleNotFoundError | 0.0 |
| proof green | `python3 -m unittest -v tests.test_enforce_rule_sleep_loop` | passed | 4 tests | 0.0 |
| fast check | `python3 scripts/mac_ops_fast_check.py --quick` | passed | deny-rules + sleep_loop + ios proofs | 11 |
| finding rules | `check_finding_rules(changed files)` | passed | via fast-check | 0.2 |
