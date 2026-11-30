# MO-1018 proof runs

## Baseline, origin/main `dd8f233659f5ad5bbb92641ab6f82a16dd06eabd`

Command, in a detached worktree of that commit:

```
python3 -c "import sys; sys.path.insert(0,'coordinator/bin'); import journal; print(journal._valid_experiments([{'name':'x','side':'builder','split':0.5,'names':['a','b']}]))"
```

```
[{'name': 'x', 'side': 'builder', 'split': 0.5, 'names': ['a', 'b']}]
```

The bundled entry is kept. stderr is empty.

## Head

Same command:

```
journal: experiment x refused, it turns on 2 factors (a, b); split it into one run per factor
[]
```

One name:

```
python3 -c "import sys; sys.path.insert(0,'coordinator/bin'); import journal; print(journal._valid_experiments([{'name':'x','side':'builder','split':0.5,'names':['a']}]))"
```

```
[{'name': 'x', 'side': 'builder', 'split': 0.5, 'names': ['a']}]
```

Builder `['a']` and gate `['b']`:

```
python3 -c "import sys; sys.path.insert(0,'coordinator/bin'); import journal; print(journal._valid_experiments([{'name':'x','side':'builder','split':0.5,'names':['a']},{'name':'g','side':'gate','split':0.5,'names':['b']}]))"
```

```
journal: experiment g refused, x and g turn on 2 factors (a, b); one factor per run
[{'name': 'x', 'side': 'builder', 'split': 0.5, 'names': ['a']}]
```

Unit tests:

```
python3 -m unittest tests.test_journal
```

```
Ran 4 tests in 0.003s

OK
```
