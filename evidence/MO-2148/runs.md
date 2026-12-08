# MO-2148 / #2229 Empirical Runs

## 1. Red run on `origin/main` (`72be9c4e7`)

Command:
```sh
python3 -m unittest tests.test_heavy_laptop_ios_proof
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_heavy_laptop_ios_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_heavy_laptop_ios_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_heavy_laptop_ios_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
EXIT:1
```

## 2. Green run on branch `mo2229-laptop-ios-override`

Command:
```sh
python3 -m unittest -v tests.test_heavy_laptop_ios_proof
```

Output (exit 0):
```text
test_booted_sim_blocks_foreign_udid_job (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_booted_sim_blocks_second_boot (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_false_positive_peers_do_not_block (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_job_aimed_at_booted_udid_allowed (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_down_no_switch_allows (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_port_reopen_refuses_again (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_up_no_switch_refuses (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_peer_maestro_and_simctl_boot_one_at_a_time (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_peer_xcodebuild_ios_one_at_a_time (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_switch_allows_even_when_m1_up (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok

----------------------------------------------------------------------
Ran 10 tests in 0.015s

OK
EXIT:0
```

## 3. Related M1-only proof (override mocked off)

Command:
```sh
python3 -m unittest -v tests.test_ios_m1_only_proof
```

Result: Ran 7 tests — OK (`_m4_ios_override_allows` patched to False so the baseline stays independent of the live laptop switch).

## Empirical (repo heavy.py on M4, switch present)

```
-rw-r--r--@ 1 shyamsivakumar  staff  126 Dec  8 18:13 /Users/shyamsivakumar/.local/state/mac-ops/ios-on-laptop
```

Host check `xcrun simctl list devices booted`:
allowed

```
== Devices ==
-- iOS 27.0 --
    iPhone 17 (0A9E4E19-72CD-45FD-B9E7-097D7727BBC9) (Booted) 
-- tvOS 27.0 --

```

```
$ heavy xcodebuild -destination platform=iOS Simulator,id=11111111-2222-3333-4444-555555555555 test
heavy: laptop iOS: a simulator is already booted (0A9E4E19-72CD-45FD-B9E7-097D7727BBC9); at most one
exit:75
```
