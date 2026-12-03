# Amp adapter proof

Run `python3 -m unittest tests.test_runner_amp_adapter`.

- On `origin/main` at `e219ad588ba92d01f94b307ead1c0159e241e2b3`, the command returned `ModuleNotFoundError: No module named 'tests.test_runner_amp_adapter'`. Copying the branch fixture into a detached checkout of that commit returned `Ran 8 tests`, `FAILED (failures=3, errors=3)`. Among the failures, the old path returned a native receipt and lacked `AmpRunner`.
- With the same fixture at the first PR head, `09d8d3c418ca5c5e94813b7b02f842bbe3e18189`, the command returned `Ran 8 tests`, `FAILED (failures=4, errors=1)`. The tests reproduced a duplicate submission, a provider fallback on replay, a lost finish during archive, and rejection of the public runner stop call.
- The fixed branch uses the queue's production dispatch and journal paths with a fake Amp CLI. It reported `Ran 8 tests`, `OK`, and `Default on: 2 expected job_ended rows, 2 recorded after journal failure and rollback, 0 lost, 0 duplicates.`
- The launch tests reported `Two overlapping starts with one request reached the provider once.` and `A failed receipt write left a pending request and did not relaunch it after rollback.` The queue fixture also recovers the original handle when placement would move a replay to the local provider.
- The stop tests reported `LiveRunner.stop archived the registered job without a provider run ID.`, `A finish during archive preserved the final transcript and finished outcome.`, and `Bad input and provider archive failure leave the job running.`
- The rollback and gate cases reported `Flag off: original launch arguments and native receipt, no port completion.` and `Gate transcript must name its requested head, including after it is cached.`
- Provider-live measurements and the next 20 merged PRs remain unverified.
