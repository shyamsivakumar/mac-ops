# Stack on open branches

Run `python3 -m unittest tests.test_stack_on_open_branch_proof`.

On detached `origin/main` at `86a4dc72906301ff6de11b8745724bf045628921`, with the new proof module copied in, the launch hit the old refusal:

```text
Refuse: text blockers: shyamsivakumar/mac-ops#1 is still open
Ran 10 tests
FAILED (failures=2, errors=4)
```

The same command on the candidate reports `Ran 10 tests` and `OK`. It exercises ticket start, the actual claim journal, and the lane's recurring send path with controlled GitHub and queue inputs. The live stack and its merge order remain unverified.
