# MO-1504: the proof test on origin/main (old counting)

```
ERROR: test_cap_is_300_for_mac_ops_and_150_guidance_for_products (tests.test_cap_300_move_aware.Cap300)
AttributeError: module 'coordq_cap' has no attribute 'STRICT_CAP_LINES'
FAIL: test_blank_lines_in_a_moved_module_are_free (tests.test_cap_300_move_aware.Cap300)
AssertionError: Tuples differ: (907, 2) != (1, 2)
FAIL: test_pure_move_counts_only_new_lines (tests.test_cap_300_move_aware.Cap300)
AssertionError: Tuples differ: (801, 2) != (1, 2)
FAIL: test_replacing_lines_counts_only_the_new_ones (tests.test_cap_300_move_aware.Cap300)
AssertionError: Tuples differ: (320, 1) != (160, 1)
Ran 5 tests in 0.001s
FAILED (failures=3, errors=1)
```
