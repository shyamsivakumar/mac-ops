from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_scheduler, models
from scripts import design_matrix
from tests.case_core_names_no_backend import BACKEND
BIN_DIR = ROOT / "coordinator/bin"
CORE_SCHEDULER_FILE = BIN_DIR / "core_scheduler.py"
MODELS_FILE = BIN_DIR / "models.py"

SLICE4B_HELPERS = (
    "entry_blocked",
    "router_entry",
    "router_covers",
    "selection_identities",
    "in_order",
    "load_of",
    "first_available",
    "find",
    "vendor_of",
    "reviewers",
    "distinct_vendor_reviewers",
    "first_other",
    "measured_pick",
)

MODELS_ONLY_SYMBOLS = (
    "write_blocked",
    "block_provider",
    "cool_provider",
    "unblock",
    "probe_started",
    "pi_identity",
    "_pi_spec",
    "pi_routes",
    "pi_identities",
    "is_retired_morph",
    "VENDOR_PREFIXES",
    "PI_PROVIDERS",
)

PROVIDER_TOKENS = re.compile(r"\b(?:amp|t3|claude|codex|orb|pi)\b", re.IGNORECASE)


def _catalog() -> dict[str, object]:
    e_alpha = {
        "id": "alpha",
        "vendor": "acme",
        "maxConcurrent": 2,
        "selection": {"instanceId": "inst-a", "model": "prov/model-a"},
    }
    e_beta = {
        "id": "beta",
        "vendor": "beta-co",
        "leads": ["quick"],
        "maxConcurrent": 1,
        "selection": {"instanceId": "inst-b", "model": "prov/model-b"},
    }
    e_only = {
        "id": "gamma",
        "vendor": "gamma-co",
        "only": ["deep"],
        "selection": {"instanceId": "inst-g", "model": "model-g"},
    }
    e_router = {
        "id": "route-box",
        "vendor": "multi",
        "maxConcurrent": 2,
        "selection": {"instanceId": "router", "model": "task/standard"},
        "chains": {
            "standard": ["p1/chain-1", "p2/chain-2"],
            "deep": ["p2/chain-2"],
        },
        "routes": {"standard": "standard", "deep": "deep"},
    }
    r_acme = {"id": "rev-acme", "vendor": "acme", "selection": {"instanceId": "inst-a", "model": "rev-a"}}
    r_b1 = {"id": "rev-b1", "vendor": "beta-co", "selection": {"instanceId": "inst-b", "model": "rev-b1"}}
    r_b2 = {"id": "rev-b2", "vendor": "beta-co", "selection": {"instanceId": "inst-b", "model": "rev-b2"}}
    r_g1 = {"id": "rev-g1", "vendor": "gamma-co", "selection": {"instanceId": "inst-g", "model": "rev-g1"}}
    return {
        "build": [e_alpha, e_beta, e_only, e_router],
        "fix": [e_beta, e_alpha],
        "review": [r_acme, r_b1, r_b2, r_g1],
        "panel": [r_b1, r_g1],
        "measured": {"floor": 0.5, "noise": 0.1, "stats": {}},
    }


class CoreSchedulerModelsBDelegationProof(unittest.TestCase):
    def test_models_delegates_slice4b_helpers_without_duplicate_logic(self) -> None:
        self.assertIs(models.core_scheduler, core_scheduler)
        tree = ast.parse(MODELS_FILE.read_text(encoding="utf-8"))
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        for name in SLICE4B_HELPERS:
            with self.subTest(helper=name):
                self.assertTrue(hasattr(core_scheduler, name), f"core_scheduler missing {name}")
                self.assertTrue(hasattr(models, name), f"models missing {name}")
                node = top_defs.get(name)
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertEqual(len(node.body), 1, f"models.{name} should be a single-statement delegator")
                self.assertIsInstance(node.body[0], ast.Return)
                src = ast.unparse(node)
                self.assertIn(f"core_scheduler.{name}(", src)

        for kept in MODELS_ONLY_SYMBOLS:
            with self.subTest(models_only=kept):
                self.assertTrue(hasattr(models, kept), f"models missing {kept}")
                self.assertFalse(hasattr(core_scheduler, kept), f"core_scheduler must not own {kept}")

    def test_core_scheduler_remains_stdlib_only_and_zero_backend_strings(self) -> None:
        source = CORE_SCHEDULER_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])

        forbidden = {
            "subprocess", "urllib", "http", "socket",
            "core_store", "core_policy", "quota", "models", "route", "coordq",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")

        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"missing spec for {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import: {name}")

        for lineno, line in enumerate(source.splitlines(), start=1):
            self.assertIsNone(BACKEND.search(line), f"backend match at core_scheduler.py:{lineno}: {line}")

        slice_text = source[source.index("LISTS:"):]
        self.assertIsNone(
            PROVIDER_TOKENS.search(slice_text),
            f"provider token leaked into core_scheduler.py: {PROVIDER_TOKENS.findall(slice_text)}",
        )


class CoreSchedulerModelsBFunctionalProof(unittest.TestCase):
    def test_in_order_load_of_and_first_available_with_load_balancing_and_blocking(self) -> None:
        cat = _catalog()
        build_entries = cat["build"]  # type: ignore[assignment]
        assert isinstance(build_entries, list)

        self.assertEqual(
            [e["id"] for e in core_scheduler.in_order("build", task_type="quick", table=cat)],  # type: ignore[arg-type]
            ["beta", "alpha", "route-box"],
        )
        self.assertEqual(
            [e["id"] for e in core_scheduler.in_order("build", preferred="gamma", task_type="quick", table=cat)],  # type: ignore[arg-type]
            ["gamma", "beta", "alpha", "route-box"],
        )
        self.assertEqual(
            [e["id"] for e in core_scheduler.in_order("build", task_type="deep", table=cat)],  # type: ignore[arg-type]
            ["alpha", "beta", "gamma", "route-box"],
        )

        router_entry = build_entries[3]
        chain_ids = lambda e: {f"sub:{m.split('/')[-1]}" for m in core_scheduler.chain_models(e)} if core_scheduler.is_router(e) else {core_scheduler.identity(e["selection"])}
        self.assertEqual(core_scheduler.load_of(router_entry, None, entry_identities_fn=chain_ids), 0)
        self.assertEqual(
            core_scheduler.load_of(
                router_entry,
                {"sub:chain-1": 2, "router:deep": 1, "sub:chain-2": True, "router:standard": -3, "other:x": 9},
                entry_identities_fn=chain_ids,
            ),
            3,
        )

        entries_fn = lambda name, tbl=None: (cat if tbl is None else tbl)[name]  # type: ignore[index]
        in_order_fn = lambda ln, pref=None, tt=None: core_scheduler.in_order(ln, pref, tt, entries_fn=entries_fn)
        entry_blk_fn = lambda e, b: core_scheduler.entry_blocked(e, b, entry_identities_fn=chain_ids)
        load_fn = lambda e, c: core_scheduler.load_of(e, c, entry_identities_fn=chain_ids)

        # Router blocked only when its own id or EVERY chain id is blocked.
        self.assertFalse(entry_blk_fn(router_entry, {"sub:chain-1"}))
        self.assertTrue(entry_blk_fn(router_entry, {"sub:chain-1", "sub:chain-2"}))
        self.assertTrue(entry_blk_fn(router_entry, {"router:standard"}))

        # Dynamic load balancing spreads across unblocked entries by (at_cap, load/cap, rank).
        picked = core_scheduler.first_available(
            "build",
            blocked={"inst-b:model-b"},
            task_type="standard",
            active_counts={"inst-a:model-a": 2, "sub:chain-1": 1},
            in_order_fn=in_order_fn,
            entry_blocked_fn=entry_blk_fn,
            load_of_fn=load_fn,
        )
        assert picked is not None
        self.assertEqual(picked["id"], "route-box")

        # Preferred bypasses load balancing when unblocked.
        pref_pick = core_scheduler.first_available(
            "build",
            preferred="alpha",
            blocked=set(),
            task_type="standard",
            active_counts={"inst-a:model-a": 10},
            in_order_fn=in_order_fn,
            entry_blocked_fn=entry_blk_fn,
            load_of_fn=load_fn,
        )
        assert pref_pick is not None
        self.assertEqual(pref_pick["id"], "alpha")

        # `allow` filter and all-blocked return None.
        self.assertIsNone(
            core_scheduler.first_available(
                "build",
                blocked=set(),
                allow=lambda _: False,
                in_order_fn=in_order_fn,
                entry_blocked_fn=entry_blk_fn,
            )
        )

    def test_find_router_helpers_vendor_reviewers_first_other_and_measured_pick(self) -> None:
        cat = _catalog()
        entries_fn = lambda name: cat[name]  # type: ignore[index]
        chain_ids = lambda e: {f"sub:{m.split('/')[-1]}" for m in core_scheduler.chain_models(e)} if core_scheduler.is_router(e) else {core_scheduler.identity(e["selection"])}

        r_entry = core_scheduler.router_entry("build", entries_fn=entries_fn)
        assert r_entry is not None
        self.assertEqual(r_entry["id"], "route-box")
        self.assertIsNone(core_scheduler.router_entry("fix", entries_fn=entries_fn))

        self.assertIs(
            core_scheduler.router_covers(
                "build",
                {"instanceId": "sub", "model": "p1/chain-1"},
                router_entry_fn=lambda ln: core_scheduler.router_entry(ln, entries_fn=entries_fn),
                entry_identities_fn=chain_ids,
            ),
            r_entry,
        )
        self.assertIsNone(
            core_scheduler.router_covers(
                "build",
                "not-a-dict",
                router_entry_fn=lambda ln: core_scheduler.router_entry(ln, entries_fn=entries_fn),
                entry_identities_fn=chain_ids,
            )
        )

        find_fn = lambda sel, names=core_scheduler.LISTS: core_scheduler.find(sel, names, entries_fn=entries_fn)
        self.assertEqual(find_fn({"instanceId": "router", "model": "task/deep"})["id"], "route-box")  # type: ignore[index]
        self.assertEqual(
            core_scheduler.selection_identities(
                {"instanceId": "router", "model": "task/deep"},
                "build",
                find_fn=find_fn,
                entry_identities_fn=chain_ids,
            ),
            {"sub:chain-1", "sub:chain-2"},
        )
        self.assertEqual(
            core_scheduler.selection_identities(
                {"instanceId": "unknown", "model": "p/x"},
                "build",
                find_fn=find_fn,
                entry_identities_fn=chain_ids,
            ),
            {"unknown:x"},
        )

        vendor_fn = lambda m: core_scheduler.vendor_of(
            m,
            find_fn=lambda s: find_fn(s),
            entries_fn=entries_fn,
            vendor_prefixes=(("nova", "novacorp"),),
        )
        self.assertEqual(vendor_fn({"instanceId": "inst-a", "model": "prov/model-a"}), "acme")
        self.assertEqual(vendor_fn("prov/model-b:high"), "beta-co")
        self.assertEqual(vendor_fn("prov/nova-2:medium"), "novacorp")
        self.assertIsNone(vendor_fn("unknown-model"))

        in_order_fn = lambda ln, pref=None: core_scheduler.in_order(ln, pref, entries_fn=lambda n, t=None: cat[n])  # type: ignore[index]
        rev_fn = lambda b=(), preferred=None, blocked=None, key=None, exclude_vendors=(): core_scheduler.reviewers(
            b,
            preferred,
            blocked,
            key=key,
            exclude_vendors=exclude_vendors,
            blocked_identities_fn=lambda: {"inst-b:rev-b1"},
            vendor_of_fn=vendor_fn,
            in_order_fn=in_order_fn,
        )
        self.assertEqual([e["id"] for e in rev_fn(["prov/model-a"])], ["rev-b2", "rev-g1"])
        self.assertEqual([e["id"] for e in rev_fn(["prov/model-a"], preferred="rev-g1", blocked=set(), exclude_vendors=("beta-co",))], ["rev-g1"])
        self.assertEqual(
            [e["id"] for e in core_scheduler.distinct_vendor_reviewers(["prov/model-a"], blocked=set(), reviewers_fn=rev_fn)],
            ["rev-b1", "rev-g1"],
        )

        other = core_scheduler.first_other(
            "fix",
            "other-prov/model-b",
            entries_fn=entries_fn,
            blocked_identities_fn=lambda: set(),
        )
        assert other is not None
        self.assertEqual(other["id"], "alpha")

        fa_fn = lambda ln, blocked=None: core_scheduler.first_available(
            ln,
            blocked=blocked,
            in_order_fn=lambda n, p=None, tt=None: core_scheduler.in_order(n, p, tt, entries_fn=lambda k, t=None: cat[k]),  # type: ignore[index]
        )
        mp = lambda st: core_scheduler.measured_pick(
            "fix",
            st,
            load_fn=lambda: cat,
            blocked_identities_fn=lambda: set(),
            first_available_fn=fa_fn,
            entries_fn=entries_fn,
        )
        pick_none, reason_none = mp({})
        assert pick_none is not None
        self.assertEqual(pick_none["id"], "beta")
        self.assertTrue(reason_none.startswith("unsure: no measured model"))

        _, reason_floor = mp({"alpha": {"pass_rate": 0.4, "cost_per_solved": 1.0}})
        self.assertIn("under the floor", reason_floor)

        _, reason_no_metric = mp({"alpha": {"pass_rate": 0.9}, "beta": {"pass_rate": 0.85, "cost_per_solved": 0.5}})
        self.assertIn("share no cost, token or turn figure", reason_no_metric)

        pick_cost, reason_cost = mp({
            "alpha": {"pass_rate": 0.82, "cost_per_solved": 0.4},
            "beta": {"pass_rate": 0.9, "cost_per_solved": 1.2},
        })
        assert pick_cost is not None
        self.assertEqual(pick_cost["id"], "alpha")
        self.assertIn("lowest cost_per_solved", reason_cost)

        pick_turns, reason_turns = mp({
            "alpha": {"pass_rate": 0.82, "turns_per_solved": 4},
            "beta": {"pass_rate": 0.9, "turns_per_solved": 9},
        })
        assert pick_turns is not None
        self.assertEqual(pick_turns["id"], "alpha")
        self.assertIn("lowest turns_per_solved", reason_turns)


class CoreSchedulerModelsBSeamsAndParityProof(unittest.TestCase):
    def test_models_monkeypatch_seams_remain_intact(self) -> None:
        cat = _catalog()
        fake_entries = cat["fix"]  # type: ignore[assignment]
        assert isinstance(fake_entries, list)

        with mock.patch.object(models, "in_order", return_value=fake_entries) as m_order, \
             mock.patch.object(models, "blocked_identities", return_value={"inst-b:model-b"}) as m_blk, \
             mock.patch.object(models, "load_of", side_effect=lambda e, c: 0) as m_load:
            picked = models.first_available("build", active_counts={"inst-a:model-a": 1})
            assert picked is not None
            self.assertEqual(picked["id"], "alpha")
            m_order.assert_called_once_with("build", None, None)
            m_blk.assert_called_once_with()
            self.assertEqual(m_load.call_count, 1)

        with mock.patch.object(models, "reviewers", return_value=[cat["review"][1], cat["review"][2], cat["review"][3]]) as m_rev:  # type: ignore[index]
            picked_revs = models.distinct_vendor_reviewers(["m"], blocked=set(), key="k", exclude_vendors=("acme",))
            self.assertEqual([e["id"] for e in picked_revs], ["rev-b1", "rev-g1"])
            m_rev.assert_called_once_with(["m"], blocked=set(), key="k", exclude_vendors=("acme",))

        with mock.patch.object(models, "load", return_value=cat), \
             mock.patch.object(models, "blocked_identities", return_value={"inst-b:model-b"}):
            other = models.first_other("fix", "model-a")
            self.assertIsNone(other)
            mp_entry, mp_reason = models.measured_pick("fix", {"alpha": {"pass_rate": 0.9, "tokens_per_solved": 100}})
            assert mp_entry is not None
            self.assertEqual(mp_entry["id"], "alpha")
            self.assertIn("lowest tokens_per_solved", mp_reason)

    def test_source_file_loader_script_mode_and_design_matrix_parity(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = (
            "import importlib.util, sys\n"
            "from importlib.machinery import SourceFileLoader\n"
            "from pathlib import Path\n"
            f"script = Path({str(MODELS_FILE)!r})\n"
            "bin_dir = str(script.resolve().parent)\n"
            "sys.path[:] = [p for p in sys.path if p and str(Path(p).resolve()) != bin_dir]\n"
            "loader = SourceFileLoader('models_b_under_test', str(script))\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            "cs = sys.modules['core_scheduler']\n"
            f"for name in {SLICE4B_HELPERS!r}:\n"
            "    assert hasattr(cs, name) and hasattr(mod, name), name\n"
            "cat = {'build': [{'id': 'a', 'vendor': 'v', 'selection': {'instanceId': 'i', 'model': 'm'}}]}\n"
            "print(mod.in_order('build', table=cat)[0]['id'])\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-I", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "a")

        script_env = {**env, "PYTHONPATH": str(BIN_DIR)}
        script_probe = (
            "import core_scheduler, models; "
            f"assert all(hasattr(core_scheduler, n) and hasattr(models, n) for n in {SLICE4B_HELPERS!r}); "
            "cat = {'build': [{'id': 'a', 'vendor': 'v', 'selection': {'instanceId': 'i', 'model': 'm'}}]}; "
            "print(models.in_order('build', table=cat)[0]['id'])"
        )
        script_proc = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(BIN_DIR),
            env=script_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(script_proc.returncode, 0, script_proc.stderr)
        self.assertEqual(script_proc.stdout.strip(), "a")

        self.assertEqual(design_matrix.tier(Path("coordinator/bin/models.py")), 1)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_scheduler.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(("import", Path("coordinator/bin/models.py"), Path("coordinator/bin/core_scheduler.py")), rows)
        findings = design_matrix.violations(rows)
        self.assertFalse(any("core_scheduler" in f for f in findings), f"unexpected violations: {sorted(findings)}")


if __name__ == "__main__":
    unittest.main()
