"""Domain test-suite aggregation that preserves every leaf test and lifecycle hook."""

import os
import sys
import traceback
import unittest

EXECUTED_LEAVES = 0


def _iter_leaves(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_leaves(item)
        else:
            yield item


def _group_by_class(leaves):
    groups = {}
    for leaf in leaves:
        groups.setdefault(type(leaf), []).append(leaf)
    return list(groups.items())


def _bundle_slug(bundles, index):
    stems = []
    for mod, _ in bundles:
        short = mod.__name__.rsplit(".", 1)[-1]
        for prefix in ("test_", "case_"):
            if short.startswith(prefix):
                short = short[len(prefix):]
        stems.append(short)
    label = "_and_".join(stems[:2])
    if len(stems) > 2:
        label += f"_plus{len(stems) - 2}"
    return f"test_{index + 1:02d}_{label}"


def _run_bucket(self, bucket):
    global EXECUTED_LEAVES
    for mod, class_groups in bucket:
        saved_env = os.environ.copy()
        setup_mod = getattr(mod, "setUpModule", None)
        teardown_mod = getattr(mod, "tearDownModule", None)
        mod_ready = False
        try:
            if callable(setup_mod):
                try:
                    setup_mod()
                except unittest.SkipTest:
                    continue
            mod_ready = True
            for cls, leaves in class_groups:
                if getattr(cls, "__unittest_skip__", False):
                    continue
                try:
                    cls.setUpClass()
                except unittest.SkipTest:
                    continue
                except Exception:
                    cls.doClassCleanups()
                    with self.subTest(case=f"{cls.__module__}.{cls.__qualname__}.setUpClass"):
                        self.fail(traceback.format_exc())
                    continue
                try:
                    for leaf in leaves:
                        res = unittest.TestResult()
                        leaf(res)
                        EXECUTED_LEAVES += 1
                        for failed, tb in (*res.failures, *res.errors):
                            with self.subTest(case=failed.id()):
                                self.fail(tb)
                        for unexpected in res.unexpectedSuccesses:
                            with self.subTest(case=unexpected.id()):
                                self.fail("unexpected success")
                finally:
                    try:
                        cls.tearDownClass()
                    finally:
                        cls.doClassCleanups()
                        for exc_info in getattr(cls, "tearDown_exceptions", ()):
                            with self.subTest(case=f"{cls.__module__}.{cls.__qualname__}.tearDown"):
                                self.fail("".join(traceback.format_exception(*exc_info)))
        finally:
            try:
                if mod_ready and callable(teardown_mod):
                    teardown_mod()
            finally:
                try:
                    unittest.case.doModuleCleanups()
                except Exception:
                    with self.subTest(case=f"{getattr(mod, '__name__', repr(mod))}.doModuleCleanups"):
                        self.fail(traceback.format_exc())
                finally:
                    os.environ.clear()
                    os.environ.update(saved_env)


def domain_load_tests(owner_name, class_name, case_modules, *, groups=12, extra_loader=None):
    """Build a `load_tests` hook that packs a domain's modules into `groups` balanced methods."""

    def load_tests(loader, standard_tests, _pattern):
        owner_mod = sys.modules[owner_name]
        owner_leaves = list(_iter_leaves(standard_tests))
        if extra_loader is not None:
            owner_leaves.extend(_iter_leaves(extra_loader(loader)))
        bundles = []
        if owner_leaves:
            bundles.append((owner_mod, _group_by_class(owner_leaves)))
        for mod in case_modules:
            leaves = list(_iter_leaves(loader.loadTestsFromModule(mod)))
            if leaves:
                bundles.append((mod, _group_by_class(leaves)))
        count = max(1, min(groups, len(bundles)))
        buckets = [[] for _ in range(count)]
        loads = [0] * count
        ranked = sorted(bundles, key=lambda b: -sum(len(leaves) for _, leaves in b[1]))
        for bundle in ranked:
            slot = min(range(count), key=lambda i: loads[i])
            buckets[slot].append(bundle)
            loads[slot] += sum(len(leaves) for _, leaves in bundle[1])
        attrs = {"__module__": __name__}
        for idx, bucket in enumerate(buckets):
            if not bucket:
                continue

            def _method(self, _b=bucket):
                _run_bucket(self, _b)

            name = _bundle_slug(bucket, idx)
            _method.__name__ = name
            attrs[name] = _method
        domain_cls = type(class_name, (unittest.TestCase,), attrs)
        return loader.loadTestsFromTestCase(domain_cls)

    return load_tests
