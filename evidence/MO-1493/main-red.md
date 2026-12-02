# MO-1493: the proof test on origin/main 2021b999 (old behaviour)

```
python3 -m unittest tests.test_morph_daily_limit_learned
FAIL: test_daily_refusal_blocks_until_the_reported_reset (tests.test_morph_daily_limit_learned.MorphDailyLearned)
AssertionError: Lists differ: [1796192400] != [1796255998]
FAIL: test_daily_refusal_with_a_short_delay_still_blocks_until_that_reset (tests.test_morph_daily_limit_learned.MorphDailyLearned)
AssertionError: Lists differ: [1796256030] != [1796256000]
FAIL: test_reset_from_clock_text_only (tests.test_morph_daily_limit_learned.MorphDailyLearned)
AssertionError: Lists differ: [1796192400] != [1796256000]
Ran 4 tests in 0.003s
FAILED (failures=3)
```

Old behaviour: a daily refusal gets the ~120 s cooldown (1796192400 = now + cooldown) instead of the reset the refusal names (now + 63718, or 00:00 UTC).
