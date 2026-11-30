"""Load the parking missing-thread retry proof (Refs #1275)."""
import importlib.util
import unittest
from pathlib import Path

_PROOF = (
    Path(__file__).resolve().parents[1]
    / "evidence"
    / "MO-1428"
    / "parking_thread_missing_retry.py"
)
_SPEC = importlib.util.spec_from_file_location("mo1428_parking_missing", _PROOF)
_MOD = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_MOD)
ThreadRecordMissingTests = _MOD.ThreadRecordMissingTests
ParkingMissingRetryTests = _MOD.ParkingMissingRetryTests

if __name__ == "__main__":
    unittest.main()
