# Push-early rule reaches builders
```
$ python3 evidence/MO-1304/probe.py; python3 -m unittest tests.test_gate_bar_convergence   # origin/main
push-early line in build launch message: False
FAILED (failures=1)
$ (same, this head)
push-early line in build launch message: True
Ran 9 tests in 0.006s

OK
```
