# Native M1 runner proof for #1672

The M1 reported `Apple M1 Pro` and `Darwin` over SSH. On that host, `xcrun --find xcodebuild` returned `/Users/shyamsivakumar/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild`. Amp documents native runner dispatch and the absolute checkout selector. [Amp execute mode](https://ampcode.com/docs/cli/execute-mode#spawning-runner-threads)

`amp runner dirs list --runner-id m1` on the M1 returned seven served directories, including the six configured checkouts below. The directories are under `/Users/shyamsivakumar/Code`.

```text
Runner m1 serves 7 directories:
  ~/Code/openscan
  ~/Code/recoup
  ~/Code/tunerise
  ~/Code/CineJar
  ~/Code/catalouge
  ~/Code/scripture-scroll
```

The tracked and installed M4 configs both reported six of six iOS repos with `maxBuilders: 0`.

## Dispatch proof

Run `python3 -m unittest tests.test_ios_m1_runner_proof`. With only that fixture copied into the detached baseline `b4266c990657b75674ba3569a8a59a6b46245614`, the configured runner assertions failed with `None != 'm1'`. The bridge fixture observed the default orb command in the same baseline. On the change, six tests pass.

The fixture exercises six native runner commands, the default non-iOS orb command, and a repository launch through `orb_bridge.call`. Missing config, a missing repo map, invalid runner or checkout, CLI rejection, timeout, and malformed output all produce a refusal. The bridge returns the launch error without handing the request to the local transport.

The requested live product ticket, `heavy xcodebuild`, and resulting PR are **UNVERIFIED**. The test replaces Amp execution, and the SSH probes inspect only host and runner state. #1673 owns mandatory placement, the M4 build guard, and the decision to lift the builder holds.

The fast check receipt for this attempt is [check-proof-native-m1.md](check-proof-native-m1.md). The earlier [check-proof.md](check-proof.md) belongs to #1705.
