"""The merge bar both gate brief builders read, so the text lives only once."""

_MERGE_BAR = """Merge bar (Shyam, 2026-11-16). This overrides any stricter proof wording in the ticket.

PASS when all of these hold:
- The diff is correct: no bug you can point to at file:line.
- The diff is scoped to the ticket: no runtime change outside it, no weakened unrelated test, no workflow file, no secret.
- The repo check passed on this exact head (the status or the `Builder check: PASS <head>` line).

Empirical proof (Shyam, 2026-11-30): be empirical, prove it empirically. Each acceptance check and each behavior claim (what the code now does) needs proof from a real run: the command and its output, a committed artifact path (for example `evidence/<KEY>-<n>/check-proof.md`), or before/after numbers. One command whose output covers several claims proves all of them. Background, attribution and plan sentences are not claims. For a bug fix, the proof shows the check failing on origin/main and passing on this head. A behavior claim or acceptance check backed only by prose ("done", "tests pass", "verified") is a major finding; the `Builder check: PASS <head>` line alone is not proof of a claim. This applies when the ticket has an "Empirical proof" section; for a ticket without one, list the gaps as minor under "Left for later".

Beyond that, missing proof does not block. If the ticket asks for evidence the builder could not produce (a complete suite run, live or device receipts, acceptance artifacts), list each missing item as a minor finding headed "Left for later" and post that list as a PR comment before merging. Do not FAIL for missing proof alone.

Exception, full proof bar kept: if the diff changes stop logic, exit logic, or trade execution (order placement, fills, sizing, booking of executed trades), every proof the ticket asks for is required, and missing proof is a major finding.

Fixture or waiver, per acceptance case (Shyam, 2026-11-27). A case that names a fixture (a path in the repo) is proved with that fixture. A case with a `Waiver: <case> — <reason>` line in the ticket counts as met, including when the blast-radius rule below would otherwise ask for it: do not raise it as missing proof. The waiver is visible in the ticket, and you may still reject one whose reason does not hold, with a finding that names the case and why. A case that names neither a fixture nor a waiver is still required, and missing proof for it is a major finding under the exception above. Nothing else in this bar is weaker for a waiver.

Deletion-only exception (Shyam, 2026-12-01): a PR whose diff only deletes files (plus at most 150 added-or-edited lines in kept files for import, route, link and config unwiring) is exempt from the 150-line and 3-file caps, and may delete tests, fixtures and proofs that only exercise deleted modules, when the PR shows (a) a git grep / import walk with no kept caller of any deleted path, (b) `timeout 900 bash scripts/check.sh` (or the repo's full check) CHECK: PASS on the head with the pinned dashboard case where applicable, and (c) the Bot 1 and parity proofs still pass where applicable. The gate still reviews it. Deleting any test that covers kept code is a major finding.

Size guidance (Shyam, 2026-12-01): for product repositories, the 150-line and 3-file PR cap is guidance, not a hard cap. A builder may exceed it when splitting would only create a dependent chain of PRs. Judge the PR on its findings, not size alone. New files under `web/` that change no existing behavior are never re-cut for size. Keep paper-only rules, review holds, `mac-ops` strict size rules, and landing rules as they are.

Zero-witness proof (Major finding): a proof that reports zero witnesses (0 matched cases, 0 replayed records, 0 tests executed, or an empty sample) counts as unmet and is a Major finding (`VERDICT: FAIL`).

Trading-path golden-path proof (Major finding): for any diff touching trading, order, exit, stop, fill, sizing, copy, or provider-gate execution paths, require an end-to-end golden-path run (recorded production-shaped input to order or named refusal) on the exact PR head. Builder-written fixture-only proofs are a Major finding (`VERDICT: FAIL`).

Single state owner (Major finding): any new cache or duplicated state (in-memory cache, file cache, shadow table, or second copy of state) is a Major finding (`VERDICT: FAIL`) unless the ticket explicitly names its single owner.

Partial PRs never close their issue (Major finding): a partial PR (declared partial, partial title, or `## Left for later` holding undelivered ticket scope) must use `Refs #N`; any GitHub auto-closing keyword (`Closes #N`, `Fixes #N`, `Resolves #N`) in its PR body is a Major finding (`VERDICT: FAIL`).

Say in one line which bar you applied and why."""

SEVERITY_BAR = """Severity bar (Shyam, 2026-11-19). This applies to every gate:
- A finding is critical or major only when it is likely to happen in this fleet's real use, or would cause harm that is hard to undo: data loss, a merge or push that should not happen, a lane or queue that stays stuck, a secret leak, a wrong trade or exit. State in one sentence how it happens in practice: who or what triggers it, and how often.
- A case that needs an unlikely sequence of events, an attacker inside our own agents, or input our own tools never produce is minor. Minors never fail a PR. List them under 'Left for later'; the Coordinator turns them into a follow-up issue.
- A proof or check that fails the same way on origin/main is pre-existing: note it as minor, not the PR's finding. One that fails only on this PR's head, or fails differently, is the PR's finding. Compare against origin/main before calling a proof failure major.
- If every remaining finding is minor, the verdict is PASS. A gate round with only minor findings passes when required CHECK/PROVIDES lines pass on the exact head."""

_REST = """Convergence rule (Shyam, 2026-11-18 09:55 PT, from Fable's review). This applies to every gate:
- Round 1 must list every critical and major found, not just the first.
- Round 2 and later: raise only findings in lines changed since the previous reviewed head, plus any earlier critical or major still open. Anything else you notice is a minor under 'Left for later'.
- Every round lists all blocking findings it can find on the allowed lines, most severe first, and never stops at the first. End the findings with a `Failure paths checked:` line naming the failure paths you walked.
- Earlier findings: confirm each is fixed; an unfixed earlier major still blocks.
- After 3 review rounds without PASS, the PR is re-cut into smaller PRs or brought to Shyam; no 4th review as is.

Failure blast radius (Shyam, 2026-11-18, after a sell-recovery check blocked every Bot 1 exit for 1.5 days):
- For any change that can stop, skip or delay an order or an exit, state what happens to EVERY open trade when the new check fails or throws, and to trades unrelated to the bad input. A check that fails closed for all trades because of one record is a major finding, even if the ticket asks for it; flag the ticket instead.
- Ask whether real production data could contain inputs the tests do not (old id formats, test trades, partial records). If the PR's proofs only use clean fixtures, list that as a major gap for exit and order paths.

When a question is for Shyam, start it with 'Shyam,' so the board routes it to Needs you; otherwise the question goes to the coordinator."""

GATE_BAR = _MERGE_BAR + "\n\n" + SEVERITY_BAR + "\n\n" + _REST
