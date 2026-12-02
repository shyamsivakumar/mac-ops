# December 2 supervisor replay

The fixture reconstructs the 11:30 to 12:30 incident from the journal and queue evidence in issue #1508 and the earlier local replay at `43573366`. It uses a temporary journal and queue, with GitHub and T3 responses supplied by the fixture. Dispatch, queue writes and gate retry selection run through the repository code.

| Pass time (UTC+03:00) | Stuck item | Observed recovery |
| --- | --- | --- |
| 12:27:56 | Tickets #1489, #1499 and #1501, attempt 1 | One `resend` to each completed builder |
| 12:27:56 | PR #1494 at `9106d7a3` and PR #1503 at `e68aaf0a` | One `regate` per head, with a replacement queue record and a distinct retry request ID |
| 12:27:56 | PR #1490 at `b28064de` | One `scope_to_builder` for ticket #1488 with the refusal about `coordinator/bin/journal.py` |
| 12:27:56 | Dropped item #19772, ticket #1506 attempt 2 | One `relaunch` via a send to the recorded Harness builder |

The dispatch replay queues seven actions across all four kinds and leaves the queue identical after a second pass. An earlier snapshot at 12:27:35 also resends ticket #1506 attempt 1. The journal replay checks one receipt per action and zero additional receipts on repeat.

The completed attempt samples give a 95th percentile gap of 1,096 seconds for builds and 123 seconds for gates. A terminal thread is direct evidence that it ended. When a started build lacks a launch receipt and there is no drop, recovery waits for the learned gap before looking up the ticket's existing builder. When there are no completed samples, it skips recovery based on age alone. If no existing builder can be resolved, the pass logs the missing destination and the existing Coordinator stale-ticket path retains ownership.

- `python3 -m unittest tests.test_supervisor_acts_proof` exits 1 on detached `origin/main` at `88bcad04b2dfc0cd9324c497ec561bae4e4aab10` with the proof module copied in. The replay reports `AttributeError: module 'supervisor_mo1500_proof' has no attribute 'pass_once'`.
- `python3 -m unittest tests.test_supervisor_acts_proof tests.test_design_matrix` reports `Ran 13 tests` and `OK`. The test invokes the arguments from the existing dispatch plist and verifies one call to `pass_once`. The prior direct import fails the matrix with `import coordinator/bin/coordq -> coordinator/bin/supervisor.py`.
- `plutil -lint coordinator/launchd/dev.coordinator.dispatch.plist` reports `OK`. With a kill switch in a temporary queue directory, `coordinator/bin/supervisor.py --dispatch` prints `kill switch is on: no new work starts, running work is left alone`.

- `coordq logs dispatch --since 6h --grep 'DROPPED #19772' --tail 4` returned `2026-12-02 12:27:55 DROPPED #19772 after 3 attempts`.

The replay also checks that a fix waits for delivery of its original queue item, that a hold prevents sending, that a later attempt survives a partial merge, and that configured and foreign-owner Ascend repositories receive no recovery.

## Closed ticket recovery

Run `python3 -m unittest -v tests.test_supervisor_acts_proof.SupervisorActsProof.test_dispatch_remembers_closed_ticket_attempt`. The test uses the dispatch entry point for each revision and a temporary journal and queue.

- Detached `origin/main` at `702869f3823e5c48b0ce5c8c668ef955db1ba562` with the test module copied in exits 1 with `Expected 'gh_json' to be called once. Called 0 times.` Scheduled dispatch did no recovery lookup.
- PR head before the fix, `5db4e99690de6fb7640648b81dacb7ff2407b26f`, exits 1 with `Expected 'gh_json' to be called once. Called 2 times.` Dispatch queried issue #1499 again when a drop arrived for the same attempt.
- With the fix, the test passes. Two dispatches make one issue lookup, write one `issue_already_closed` journal row for attempt 1, and leave the queue empty. When the issue reopens and attempt 2 starts, dispatch looks it up and queues one resend for attempt 2.
