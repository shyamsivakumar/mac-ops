# Amp adapter proof

Run `python3 -m unittest tests.test_runner_amp_adapter`.

- On `origin/main` at `e219ad588ba92d01f94b307ead1c0159e241e2b3`, the command returned `ModuleNotFoundError: No module named 'tests.test_runner_amp_adapter'`. Copying the PR's proof files into a detached checkout of that commit exercised the same entry point. The result was `Ran 4 tests`, `FAILED (failures=1, errors=1)`. The legacy receipt failed the opaque handle assertion, and the old bridge lacked `AmpRunner`.
- The branch proof uses the queue's production dispatch and journal paths with a fake Amp CLI. It reported `Ran 4 tests`, `OK`, and `Default on: 2 expected job_ended rows, 2 recorded after journal failure and rollback, 0 lost, 0 duplicates.`
- The rollback test reported `Flag off: original launch arguments and native receipt, no port completion.`
- The failure tests reported `Gate transcript must name its requested head, including after it is cached.` and `Bad input and provider archive failure leave the job running.`
- Provider-live measurements and the next 20 merged PRs remain unverified.
