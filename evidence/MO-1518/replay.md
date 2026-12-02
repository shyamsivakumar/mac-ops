# December 2 claim replay

The fixture uses the GitHub close times for #1501 and #1507, the incident report's 13:19 end of work for #1489, and the reference from PR #1517 to #1489. Times below are UTC+03:00. The fixture supplies the observed ticket and PR states to the dispatch pass and uses a temporary journal. The open-PR case is a separate replay of the same claim.

A read-only projection of the December 2 journal through 13:36 contained 1,109 progress rows and 49 positive gaps from a terminal attempt to the next progress row. Twelve gaps could be assigned to the standard ticket type. That was below the 20 samples needed for a nearest-rank 95th percentile that can exclude an extreme value, so the learner used all 49 gaps. The pooled p95 was 259.004 seconds. The fixture rounds it to 259 seconds.

| Local time | Fixture input | Result |
| --- | --- | --- |
| 13:05:57 | #1501 closes | One release row |
| 13:23:19 | #1489 reaches the idle limit | Still held |
| 13:23:20 | #1489 exceeds the idle limit | One recovery queued and one release row |
| 13:24:25 | #1507 closes | One release row |
| 13:36:00 | PR #1517 opens as the supervisor checks liveness | #1489 stays held |
| 16:28:00 | Open PR and live runs after their advisory expiry | Holds still block overlap |

Run `python3 -m unittest tests.test_supervisor_claim_holds_proof`. The tests also check unreadable journal and PR data, a failed recovery enqueue, open PRs that refer to multiple tickets, and a newly acquired claim's learned lease. The enqueue goes through the existing supervisor recovery path. A refused enqueue leaves the hold in place.

The claim board preserves the existing numeric `expires_at` field. For supervised claims it is advisory, since only a supervisor decision releases an idle hold. With no completed gap to learn from, the supervisor waits for evidence and the ticket CLI uses its existing duplicate-start and submit windows to fill that field. Ordinary claims still expire on reads and writes, and Ascend ticket claims retain their previous lease.

The claims API check runs before the supervisor and writes to a temporary journal. Run `python3 -m unittest tests.test_supervisor_claim_holds_proof.SupervisorClaimHoldsProof.test_legacy_claim_survives_a_board_read_and_conflict_preview`. At the claim's recorded expiry, the check on `fc15323d` found two failures. The conflicting preview succeeded (`Refused not raised`) and `claims.live()` returned an empty list. Both checks pass with the supervised hold. A separate case verifies that releasing a closed ticket does not run clock-only expiry on another ticket’s lease.

The proof failed on `origin/main` with `AttributeError: module 'supervisor_mo1500_proof' has no attribute 'claim_actions'` and passed on the proposed implementation.
