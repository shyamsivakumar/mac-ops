# MO-1579 launchd proof

## Mac run

I used `/usr/bin/python3 -B` to import the installer from the worktree. The Git
blob for `install_coordinator.py` was `c97a7571f6aaef86f41de5895acb6807d00b1c9e`.
The proof passed only `dev.coordinator.zz-proof` to `converge_jobs`. It created
one plist in the real user's LaunchAgents directory with `/usr/bin/true` and
no `RunAtLoad` key. The hold was read from a temporary JSON file with the
same schema as `job-holds.json`. Launchd commands that change state addressed
only the proof label.

```text
$ launchctl list dev.coordinator.zz-proof -> exit 113
$ launchctl print-disabled gui/501 -> exit 0
$ launchctl bootstrap gui/501 /Users/shyamsivakumar/Library/LaunchAgents/dev.coordinator.zz-proof.plist -> exit 0
$ launchctl bootout gui/501/dev.coordinator.zz-proof -> exit 0
$ launchctl list dev.coordinator.zz-proof -> exit 113
$ converge_jobs(home, {}, {proof_label: plist}, set())
Loaded the launchd job dev.coordinator.zz-proof.
1 job actions
$ launchctl list dev.coordinator.zz-proof -> exit 0
$ converge_jobs(home, {}, {proof_label: plist}, set())
0 job actions
$ launchctl list dev.coordinator.zz-proof -> exit 0
$ launchctl bootout gui/501/dev.coordinator.zz-proof -> exit 0
$ converge_jobs(home, json.loads(proof_hold_file), {proof_label: plist}, set())
held: dev.coordinator.zz-proof (proof hold)
0 job actions
$ launchctl list dev.coordinator.zz-proof -> exit 113
$ launchctl list dev.coordinator.zz-proof -> exit 113
Cleanup verified. Proof plist and hold fixture are absent.
```

## Regression

Base `02e9328d661c0950fec7d6ca6522d0865059ba55` was a detached worktree at the
fetched `origin/main`. The proof command ran there first. I then overlaid
only the test module and reran the same command against the base installer.

```text
$ python3 -m unittest tests.test_install_coordinator.ConvergeJobs
AttributeError: module 'tests.test_install_coordinator' has no attribute 'ConvergeJobs'
FAILED (errors=1)
$ python3 -m unittest tests.test_install_coordinator.ConvergeJobs  # with the new tests overlaid
AttributeError: module 'install_coordinator' has no attribute 'converge_jobs'
Ran 10 tests in 0.024s
FAILED (failures=1, errors=26)
```

The `ConvergeJobs` fake is installed on both versions in the following
comparison. The first install writes the same plists on each version. The
fixture then clears the loaded jobs and calls install again with those files
in place.

```text
origin/main
first install exit=0
second install exit=0
Wrote 0 coordinator files. Already in sync and healthy.
bootstrap labels: []

candidate
first install exit=0
second install exit=0
Wrote 0 coordinator files. Already in sync and healthy.
2 job actions
bootstrap labels: ['dev.coordinator.alpha.plist', 'dev.coordinator.beta.plist']
```

## Retry correction

The same disposable-job command ran on the correction with installer blob
`982d9126ed79e6d8a763c64dd5a01a8f3d9c47a6`.

```text
$ launchctl list dev.coordinator.zz-proof -> exit 113
$ launchctl print-disabled gui/501 -> exit 0
$ launchctl bootstrap gui/501 /Users/shyamsivakumar/Library/LaunchAgents/dev.coordinator.zz-proof.plist -> exit 0
$ launchctl bootout gui/501/dev.coordinator.zz-proof -> exit 0
$ launchctl list dev.coordinator.zz-proof -> exit 113
$ converge_jobs(home, {}, {proof_label: plist}, set())
Loaded the launchd job dev.coordinator.zz-proof.
1 job actions
$ launchctl list dev.coordinator.zz-proof -> exit 0
$ converge_jobs(home, {}, {proof_label: plist}, set())
0 job actions
$ launchctl list dev.coordinator.zz-proof -> exit 0
$ launchctl bootout gui/501/dev.coordinator.zz-proof -> exit 0
$ converge_jobs(home, json.loads(proof_hold_file), {proof_label: plist}, set())
held: dev.coordinator.zz-proof (proof hold)
0 job actions
$ launchctl list dev.coordinator.zz-proof -> exit 113
$ launchctl list dev.coordinator.zz-proof -> exit 113
Cleanup verified. Proof plist and hold fixture are absent.
```

I overlaid the two retry tests on `c1b226b736833b2f48d71fd6da4bfead9fe19bec`,
the merged #1585 code. Before the correction, a failed bootstrap lost the
pending reload. Removing a hold or reviving a disabled job also left its old
definition loaded. The proof ran via the following commands.

```text
$ python3 -m unittest tests.test_install_coordinator.ConvergeJobs.test_retry_reloads_unapplied_plists_after_bootstrap_failure tests.test_install_coordinator.ConvergeJobs.test_released_loaded_job_reloads_its_deferred_plist
ERROR: test_retry_reloads_unapplied_plists_after_bootstrap_failure (tests.test_install_coordinator.ConvergeJobs)
KeyError: 'launchd_pending'
FAIL: test_released_loaded_job_reloads_its_deferred_plist (tests.test_install_coordinator.ConvergeJobs) (protection='hold')
FAIL: test_released_loaded_job_reloads_its_deferred_plist (tests.test_install_coordinator.ConvergeJobs) (protection='disabled')
Ran 2 tests in 0.042s
FAILED (failures=2, errors=1)
```

On the correction, the failed install records exactly the two unapplied
plists. The next install bootstraps the missing job and reloads the two
changed jobs. It then clears the receipt. Both a released hold and an
explicit revive reload the previously deferred plist.
