# MO-1257 runs

## Red (origin/main)

```
env -u COORDQ_DIR python3 -m unittest tests.test_gatekeep_backstop_reviewer.GatekeepBackstopTest.test_missing_orb_metadata_uses_backstop_without_aborting
```

Expected: AttributeError / test missing on main (or FAIL: cannot read builder run abort).

## Green (branch)

```
env -u COORDQ_DIR python3 -m unittest tests.test_gatekeep_backstop_reviewer
```

Expected: OK (13 tests).
