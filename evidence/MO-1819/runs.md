# MO-1819 runs

Base: origin/main e0c0dcb8415ed21238e6e6f385f407dc35551596

## Red on origin/main (test file copied into a detached origin/main worktree)

```
$ /usr/bin/python3 -m unittest tests.test_reviewer_read_only_token
   5 AttributeError: module 'cli_runner' has no attribute 'journal'
   1 FAILED (errors=7)
   2 KeyError: 'tokenKeychain'
```

## Green on head

```
$ /usr/bin/python3 -m unittest tests.test_reviewer_read_only_token
Ran 7 tests
OK
```

## Ticket size

```
$ /usr/bin/python3 coordinator/bin/ticket size --base origin/main --repo shyamsivakumar/mac-ops --issue 1819
runtime lines: 131 (cap 150)
code files: 3 (cap 3)
exit=0
```
