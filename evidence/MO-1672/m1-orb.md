# M1 execution evidence for #1672

Observed on December 3, 2026. The coordinator dispatch log records attempt 1 as queue item 20338.

## Open questions and assumptions

- **Which executor is on the M1?** The running Amp process serves runner ID `m1`. Its LaunchAgent is `com.shyamsivakumar.amp-runner-m1`, and the host's process list showed zero `amp orb provider` processes. Amp uses runner IDs with `--executor runner:<id>` and provider names or IDs with `--orb-provider`. [Runner documentation](https://ampcode.com/docs/cli/runners) and [provider documentation](https://ampcode.com/docs/orbs/self-hosted).
- **Can the documented orb setup run Xcode on that host?** Amp's self-hosted orb runtime requires Linux, even when the provider runs on an Apple silicon host. Amp's macOS satellite runs in the cloud. A separate supported path to run the build on this M1 would be required for an orb proof. [Self-hosted orb requirements](https://ampcode.com/docs/orbs/self-hosted#bring-your-own-image) and [macOS satellite documentation](https://ampcode.com/docs/orbs/mac).
- **When does normal placement change?** `orb_bridge.call` still decides which launches reach `orb_dispatch.launch`. Issue #1673 owns normal iOS routing and the M4 build refusal. All six iOS entries have `maxBuilders: 0` in both the tracked and installed ticket configs. [Placement ticket](https://github.com/shyamsivakumar/mac-ops/issues/1673).
- **What counts as live proof?** One Amp thread tied to an approved iOS ticket must show the M1 host, a completed `heavy xcodebuild` on that host, and a PR from the same run.

## Proof

The host probe ran over `ssh m1`. It used `hostname -s`, `sysctl -n machdep.cpu.brand_string`, `xcode-select -p`, and filtered process and LaunchAgent listings.

```text
host Shyams-MacBook-Pro
chip Apple M1 Pro
Xcode developer dir /Users/shyamsivakumar/Applications/Xcode.app/Contents/Developer
runner pid 84773
Amp orb provider processes 0
```

`amp runner list` initially showed four iOS checkouts plus `/`. The two missing checkouts were cloned from their GitHub SSH remotes on the M1.

```text
catalouge        fe9996f41c3771f7bd70fb1200af6cc82a41e0c7
scripture-scroll bc7bf7138139dde0def3ad2a286558efd6120cb6
```

On the M1, `amp runner dirs add --runner-id m1 "$HOME/Code/catalouge" "$HOME/Code/scripture-scroll"` returned exit 0. A separate `amp runner dirs list --runner-id m1` confirmed six iOS checkout directories plus the existing root directory. The following output omits the Git remote suffixes.

```text
Runner m1 serves 7 directories:
  /
  ~/Code/openscan
  ~/Code/recoup
  ~/Code/tunerise
  ~/Code/CineJar
  ~/Code/catalouge
  ~/Code/scripture-scroll
```

## Dispatcher proof

Run `python3 -m unittest tests.test_ios_m1_orb_setup`. On base `2062e953424813b2b02e16a7955d9bc65e37aff3`, the module is absent. With the test file copied into a detached base worktree, the base is also red on behavior. The six platform marks and the iOS launch arguments are absent.

The fixture supplies a synthetic provider for each of the six iOS platform entries and checks the original Amp arguments for a non-iOS launch. Missing or invalid provider input stops before Amp is called. A CLI rejection, a timeout, or a reply without a thread URL produces one journal row and no retry.

## Acceptance still open

The self-hosted provider ID and end-to-end iOS ticket, Xcode build, and PR are **UNVERIFIED**. The launch tests cover synchronous errors from Amp. A router or provider must separately handle an outage reported after Amp has accepted a thread. Issue #1673 owns normal iOS placement and the M4 refusal.
