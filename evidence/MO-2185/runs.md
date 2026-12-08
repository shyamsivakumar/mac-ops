# MO-2185 (`MO-2124`) Empirical Runs — `rule-gh-pr-cli`

## 1. Red Proof on `origin/main` (`ae7c6ad33d8294163435c78666c919b6ca61cfbd` and `985e48ad7f4914227f5b6b70a8cb72059c47be5a`)

Command:
```sh
python3 -m unittest tests.test_enforce_rule_gh_pr_cli
```

Output (exit `1`, matches expected red signature `(No module named|ModuleNotFoundError|AssertionError)`):
```text
E
======================================================================
ERROR: test_enforce_rule_gh_pr_cli (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_enforce_rule_gh_pr_cli
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_enforce_rule_gh_pr_cli'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green Proof on `mo2185-block-gh-pr-cli`

Command:
```sh
python3 -m unittest -v tests.test_enforce_rule_gh_pr_cli
```

Output (exit `0`):
```text
test_activation_signals_and_allowed_commands (tests.case_enforce_rule_gh_pr_cli_proof.EnforceRuleGhPrCliTest) ... ok
test_active_pr_mcp_blocks_bash_and_seshi_exec_witnesses (tests.case_enforce_rule_gh_pr_cli_proof.EnforceRuleGhPrCliTest) ... ok
test_malformed_inputs_fail_closed_and_pi_guard_enforces (tests.case_enforce_rule_gh_pr_cli_proof.EnforceRuleGhPrCliTest) ... ok
test_spec_and_matcher_register_gh_pr_cli_and_exec (tests.case_enforce_rule_gh_pr_cli_proof.EnforceRuleGhPrCliTest) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.592s

OK
```

No-network sandbox verification:
```sh
sandbox-exec -p '(version 1) (allow default) (deny network*)' /usr/bin/python3 -m unittest tests.test_enforce_rule_gh_pr_cli
```

Output (exit `0`):
```text
....
----------------------------------------------------------------------
Ran 4 tests in 0.476s

OK
```

Quick CI check (`python3 scripts/mac_ops_fast_check.py --quick`, exit `0`):
```text
fast-check quick: passed     0.2s ruff F,B 24 findings, all in the baseline
fast-check quick: passed     0.0s python syntax: runtime/agents/deny-merge-guard.py
fast-check quick: passed     0.0s python syntax: tests/case_enforce_rule_gh_pr_cli_proof.py
fast-check quick: passed     0.0s python syntax: tests/test_enforce_rule_gh_pr_cli.py
fast-check quick: passed     4.6s tests: tests/test_deny_ios_on_m4_proof.py
fast-check quick: passed     1.1s tests: tests/test_enforce_rule_gh_pr_cli.py
fast-check quick: passed    15.2s tests: tests/test_install_deny_rules.py
fast-check quick: passed in 15s; not a proof run
```

## 3. Witness & Failure-Path Coverage

- **2026-12-06 seshi trace witnesses replayed**:
  - `01a248b9-be27-7200-adc7-c75843a34688:0` / `01a248c3-e004-7b10-bc64-f56c7e891ba1:3` / `01a248cf-e489-7283-b2aa-aafa5a248d68:5` / `01a248d0-e41c-7d40-826c-5c85e5c61769:3`: `exec` calling `tools.exec_command({cmd: \`gh pr view <n> --json ...\`})` -> `permissionDecision: "deny"`, family `gh_pr_cli`.
  - `01a248cf-e489-7283-b2aa-aafa5a248d68:3`: `exec` `Promise.all(cmds.map(cmd => tools.exec_command({ cmd })))` with `gh pr view 1941 -R shyamsivakumar/mac-ops --json ...` -> `permissionDecision: "deny"`, family `gh_pr_cli`.
- **Shell forms denied when PR MCP tools are active**: `gh pr *`, `gh run *`, `gh co *`, global flags (`-R`, `--repo=`, `--hostname`), wrappers (`heavy`, `timeout`, `env`, `/opt/homebrew/bin/gh`), nested shells (`bash -lc`, `eval`, `$()`), directory escapes (`cd /tmp && gh pr view 1938`).
- **Allowed commands**: `gh issue *`, `gh api *`, `gh repo *`, `gh auth *`, commit messages, `echo`, heredoc bodies, and standalone sessions outside `.t3/worktrees/` where PR MCP tools are not active.
- **Fail-closed paths**: malformed `MAC_OPS_PR_MCP_TOOLS`, non-boolean `pr_mcp_active`, malformed `mcp_tools` / `mcp_servers`, malformed/unterminated `exec` payloads containing `gh pr`/`gh run`, and interactive `permission_mode="default"` (hard-denied even with approval).
