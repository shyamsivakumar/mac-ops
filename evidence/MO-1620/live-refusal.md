# MO-1620 reviewer evidence

## Live refusal

UNVERIFIED. The installed `t3mcp schema t3_thread_launch` lists `environmentId`,
`projectId`, `scratch`, `title`, `modelSelection`, `runtimeMode`,
`interactionMode`, `workspaceStrategy`, `message`, `attachments`,
`clientRequestId`, and `delegatedFrom`. It has no field for a per-thread
environment or a credential reference. `environmentId` selects the linked
environment. The T3 merge tool checks MCP access separately from shell credentials.

Shyam confirmed that the read-only credential is provisioned. The Keychain
lookup, missing-item journal, and live merge and push refusals still need a
supported boundary for the provider process. The schema check and replay used
read-only metadata. The Keychain and live GitHub writes were untouched.

- [Credential provisioning confirmation](https://github.com/shyamsivakumar/mac-ops/issues/1620#issuecomment-7395053473)

- [T3 per-thread environment request](https://github.com/pingdotgg/t3code/discussions/39447)
- [T3 0.1.11 MCP tool access](https://github.com/pingdotgg/t3code/blob/v0.1.11/apps/server/src/mcp/McpToolAccess.ts#L112)

## Historical verdict replay

The replay read the journal from 12:00 UTC on December 3 through 00:00 UTC on
December 4. It paired each PASS with the preceding FAIL for the same repo and PR.
For each historical row it used the most recent assistant message recorded in
that reviewer thread as of the verdict timestamp, when the message contained the
corresponding verdict. It fed that reply to `lane_driver.journal_verdict`. The
writer emitted new verdict rows into a temporary journal. Provider turns give
the reported model. A pinned workspace reference gives the base SHA, and an
explicit model option gives the effort. The replay leaves unknown values null.

```text
gate_verdict shyamsivakumar/catalouge#137 FAIL 5a3bb19b {"base_sha": null, "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
gate_verdict shyamsivakumar/catalouge#137 PASS 6cecd0dd {"base_sha": null, "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
gate_verdict shyamsivakumar/CineJar#81 FAIL 89ba2729 {"base_sha": null, "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
gate_verdict shyamsivakumar/CineJar#81 PASS ec8fe89a {"base_sha": null, "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
gate_verdict shyamsivakumar/mac-ops#1698 FAIL 4848eff7 {"base_sha": "bd1ab338143f36f8f627d77f491b9f9cfe3b1439", "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
gate_verdict shyamsivakumar/mac-ops#1698 PASS 67ba0a62 {"base_sha": "bd1ab338143f36f8f627d77f491b9f9cfe3b1439", "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
gate_verdict shyamsivakumar/mac-ops#1725 FAIL 431a7384 {"base_sha": "b9f5988c9be0a7eef39c7cf8de20d6d8300dce05", "reviewer_effort": null, "reviewer_model": "claude-opus-5-5"}
gate_verdict shyamsivakumar/mac-ops#1725 PASS e0b0cc53 {"base_sha": "b9f5988c9be0a7eef39c7cf8de20d6d8300dce05", "reviewer_effort": null, "reviewer_model": "claude-opus-5-5"}
gate_verdict shyamsivakumar/alpha-agent#696 FAIL e55ce44c {"base_sha": null, "reviewer_effort": null, "reviewer_model": null}
gate_verdict shyamsivakumar/alpha-agent#696 PASS 5aad039a {"base_sha": null, "reviewer_effort": null, "reviewer_model": null}
gate_verdict shyamsivakumar/mac-ops#1697 FAIL fb3a2787 {"base_sha": "bd1ab338143f36f8f627d77f491b9f9cfe3b1439", "reviewer_effort": null, "reviewer_model": null}
gate_verdict shyamsivakumar/mac-ops#1697 PASS 592c265d {"base_sha": "e219ad588ba92d01f94b307ead1c0159e241e2b3", "reviewer_effort": null, "reviewer_model": "claude-opus-5-5"}
gate_verdict shyamsivakumar/alpha-agent#700 FAIL ddfcb16b {"base_sha": null, "reviewer_effort": null, "reviewer_model": null}
gate_verdict shyamsivakumar/alpha-agent#700 PASS d36bba1f {"base_sha": null, "reviewer_effort": null, "reviewer_model": "gpt-6.2-astra"}
7 transitions, 14 verdict rows, fields present {'reviewer_model': 10, 'base_sha': 6}
```

None of the 14 historical runs had an explicit effort option available. The
fixture `test_records_the_reply_run_after_a_new_run_starts` verifies the
complete row with effort and verifies that a later run does not supply its
metadata. The replay neither changed the live journal nor proved a deployed
writer.

## Completed review reaches the launcher

A scratch `coordq gatekeep` dry run exercised the existing launcher with a
recorded completed review and two green checks. The fixture supplied GitHub
and T3 reads and captured any attempted writes. The older head fixture took
the existing retry path, which opened a scratch queue lock. Queue data and
receipts matched byte for byte before and after both cases.

```text
completed reviewer at aaaaaaaa: would merge; 0 GitHub writes, queue and receipts unchanged
completed reviewer at bbbbbbbb: refused older head; 0 GitHub writes, queue and receipts unchanged
```

A real launcher merge and a live older-head refusal remain UNVERIFIED.

## Reviewer brief

UNVERIFIED on the PR head. Local candidate
`01b2b6a34726c83218fa9512c456e36b798ddc3e` removed the executable merge example
and refused stale queued instructions in the focused proof. The full run
failed because four existing tests in `tests/test_prompt_paths.py` require the
exact command. The size check rejects existing test edits. The PR carries
verdict provenance independently of that brief change.
