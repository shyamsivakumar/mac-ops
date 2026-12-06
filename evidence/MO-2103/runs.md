# MO-2103 (MO-2100) Proof Runs

## Red on `origin/main` (`589f16892e9ecff697a23a88e3e5faaf9d08b3c2`)

Command:
```
python3 -m unittest tests.test_daily3_installed_bin_proof
```

Output (exit 1):
```
FF.FF.
======================================================================
FAIL: test_installed_layout_learn_dry_run_imports_from_local_bin (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests)
----------------------------------------------------------------------
AssertionError: 1 != 0 : stdout=''
stderr='Traceback (most recent call last):\n  File ".../home/Code/coordinator/evals/hillclimb/daily3.py", line 510, in <module>\n    sys.exit(main())\n  ...\n  File ".../home/Code/coordinator/evals/hillclimb/daily3.py", line 372, in _cmod\n    def _cmod(name): (str(BIN_DIR) in sys.path or sys.path.insert(0, str(BIN_DIR))); return __import__(name)\nModuleNotFoundError: No module named \'tickets_config\'\n'

Ran 6 tests in 1.330s

FAILED (failures=4)
```

Live installed copy reproduction on `origin/main`:
```
$ python3 ~/Code/coordinator/evals/hillclimb/daily3.py learn --dry-run
...
ModuleNotFoundError: No module named 'tickets_config'
EXIT=1
```

## Green on branch `mo2103-daily3-installed-bin`

Command:
```
python3 -m unittest -v tests.test_daily3_installed_bin_proof
```

Output (exit 0):
```
test_bad_input_and_mid_wait_state_change (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok
test_installed_layout_learn_dry_run_imports_from_local_bin (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok
test_installed_layout_post_nothing_to_ask_exits_zero_without_filing (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok
test_missing_module_in_both_bin_dirs_reports_paths_tried (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok
test_partial_and_multi_dir_layouts_and_missing_dependency (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok
test_repo_layout_still_works_without_local_bin (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok
test_sys_modules_and_sys_path_shadowing_load_selected_origin (tests.test_daily3_installed_bin_proof.Daily3InstalledBinProofTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 3.366s

OK
```
