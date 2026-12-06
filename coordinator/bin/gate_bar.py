"""The merge bar both gate brief builders read, so the text lives only once."""
import os, sys

if __package__:
    from . import core_policy
else:
    if (d := os.path.dirname(os.path.abspath(__file__))) not in sys.path:
        sys.path.insert(0, d)
    import core_policy

_MERGE_BAR, SEVERITY_BAR, _REST, GATE_BAR = core_policy._MERGE_BAR, core_policy.SEVERITY_BAR, core_policy._REST, core_policy.GATE_BAR
