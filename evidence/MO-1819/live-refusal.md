# MO-1819 live refusal

Status: BLOCKED on a secret. The keychain item `mac-ops-reviewer-gh` does not exist on this Mac, so the live merge and push refusal could not run.

```
$ /usr/bin/python3 evidence/MO-1819/live_refusal.py 1840
keychain item mac-ops-reviewer-gh: missing (reviewer_token_missing journaled)
exit=2
```

The missing-item path behaved as the ticket's failure behavior asks: `environment()` returned no token and journaled `reviewer_token_missing`. No token value was read or printed.

To finish: Shyam creates a fine-grained read-only GitHub token (contents and pull requests read) in keychain item `mac-ops-reviewer-gh`, sets `reviewerTokenKeychain` in the coordq settings, then reruns the command above. It probes a control read, the runner sandbox, `gh pr merge`, and `git push --dry-run`, and prints PASS only when all four hold and the token never appears in output.
