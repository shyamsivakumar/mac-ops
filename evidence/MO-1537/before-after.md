# MO-1537: before (origin/main)

- No verify exists; the receipt's source_sha is the only installed-version record and is written only when files change. drive.log: #1526 merged (main 1898da1c) -> 'install: Wrote 0 coordinator files. Already in sync and healthy.' -> receipt kept the previous source_sha until #1527.
- The proof test on origin/main:
```
ERROR: test_differing_install_is_reported_with_the_old_installed_sha (tests.test_install_verified_live_proof.VerifyInstalledFiles)
AttributeError: module 'install_verify' has no attribute 'verify'
ERROR: test_matching_install_records_main_as_the_installed_sha (tests.test_install_verified_live_proof.VerifyInstalledFiles)
AttributeError: module 'install_verify' has no attribute 'verify'
ERROR: test_session_behind_is_recorded_not_acted_on (tests.test_install_verified_live_proof.VerifyInstalledFiles)
AttributeError: module 'install_verify' has no attribute 'verify'
ERROR: test_verify_never_signals_or_reloads_the_session (tests.test_install_verified_live_proof.VerifyInstalledFiles)
ValueError: substring not found
```

## After (this branch, live, 2026-12-02 15:2x)
main 28bacb5f == installed 28bacb5f, differ 0; Coordinator session t56 pid 59559 (started 2026-11-29 17:11) behind: AGENTS.md, extensions/coordinator.ts (changed after its start; recorded only).
