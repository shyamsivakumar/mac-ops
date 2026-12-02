# MO-1446 routing proof

Command: `python3 -m unittest tests.test_sol_gates_neon_chain_proof`

## Baseline `28bacb5f572b857850392f24fe612d786dcac204`

Copied the new proof file into the detached baseline checkout before running it. Both tests reached the assertions.

```text
First differing element 0:
('astra-api', 'openai-api', 'openai/gpt-6.2-astra', 'openai')
('sol-api', 'openai-api', 'openai/gpt-6.2-sol', 'openai')
- ('openai/gpt-6.2-astra', 'openai/gpt-6.2-astra')
+ ('openai/gpt-6.2-sol', 'openai/gpt-6.2-sol')
Ran 2 tests in 0.002s
FAILED (failures=2)
```

## Branch

```text
..
----------------------------------------------------------------------
Ran 2 tests in 0.017s

OK
```
