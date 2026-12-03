# Journal spool proof

The proof command is `python3 -m unittest tests.test_journal_no_silent_drop`.

- Original `origin/main` at `0fcb3644185e860d2acc0c45dde19c9af6859e69` exited 1 with `ModuleNotFoundError: No module named 'tests.test_journal_no_silent_drop'`.
- The interim main revision `cfee6eaf13c8afde2b074ce6ef29f0a0eeba59ea` with the proof module copied into a detached checkout exited 1 with `AttributeError: 'NoneType' object has no attribute 'pop'`. The baseline returned `None` on the first injected write error.
- The branch proof checks three cases. The recovery case verifies three deferred `job_ended` rows in order, original timestamps across the month boundary, and one inbox callback for each completed append. The other cases check disabled or invalid settings and the merge failure return value.

The exact branch result and the full check output are recorded on the PR and in `check-proof.md`.
