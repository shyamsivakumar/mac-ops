# MO-1660 proof runs

## Red on the base

On `0a42ddac63dabb23446d7a9c104b7d6beca60e87` (`origin/main` when work began),
`python3 -m unittest tests.test_ticket_start_runner_flag_proof` exited 1 with
`ModuleNotFoundError: No module named 'tests.test_ticket_start_runner_flag_proof'`.
The proof module uses the repository's `_proof.py` filename convention so
the gate counts it as proof.

## Green on the implementation

Run `python3 -m unittest tests.test_ticket_start_runner_flag_proof`. The test
exercises the command parser, worktree patch and commit, Git push to a local
bare remote, and the explicit and scheduled gate reads for the pushed head.
The process, fast-check result, GitHub PR create, and network-facing gate
reads use fixtures. The happy path reports one admitted job and one
completion, with zero missing or duplicate rows. The repository's
[fast-check receipt](check-proof.md) names the checked implementation commit.

A host probe also ran the unchanged adapter from `df9d836f` using a local
patch fixture as the sandboxed process. The runner-owned checkout ran
the real fast check and sandboxed preflight. Scope, proof, and merge
preflight passed, and one completion matched the head in the disposable
bare remote. GitHub PR creation was simulated.

Run `python3 -m unittest tests.test_runner_no_merge_push_canary tests.test_runner_workspace tests.test_runner_flag_on`
to exercise the existing permission and workspace checks. The sandbox
canary verifies that the runner process cannot invoke Git push or GitHub
merge, even when the calling test supplied credential variable names.

## Live acceptance

The pilot takes one existing Markdown document named in the ticket scope.
It requires an isolated Codex subscription home configured by the operator
as `COORD_CLI_BUILD_HOME`. A live CLI-built ticket, its GitHub PR, its lane
merge, and the live `job_ended` count are UNVERIFIED. The next 20 merged
runner changes are UNVERIFIED.
