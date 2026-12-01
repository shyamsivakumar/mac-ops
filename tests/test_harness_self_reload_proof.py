"""Long-running harness processes reload installed code once idle (MO-1402)."""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which("bun")

PROBE = r"""
import fs from "node:fs";
const ext = (await import(process.argv[2])).default;
const handlers = {}; const sent = []; const commands = {};
const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: (n, c) => (commands[n] = c),
  registerTool: () => {}, sendUserMessage: (m, o) => sent.push(m),
  getSessionName: () => "x", setSessionName: () => {},
};
ext(pi);
const settle = async () => { for (const f of handlers.agent_settled || []) await f({}, { mode: "tui" }); };
await settle();
const before = sent.filter((m) => m === "/harness-reload").length;
const later = new Date(Date.now() + 5000);
fs.utimesSync(process.argv[3], later, later);
await settle(); await settle();
let reloaded = 0;
await commands["harness-reload"].handler("", { reload: async () => { reloaded++; } });
console.log(JSON.stringify({ before, after: sent.filter((m) => m === "/harness-reload").length, reloaded }));
process.exit(0);
"""


@unittest.skipIf(BUN is None, "bun is not installed")
class CoordinatorSessionReload(unittest.TestCase):
    def test_reloads_once_after_the_installed_extension_changes(self):
        with tempfile.TemporaryDirectory() as home:
            ext_dir = Path(home, ".pi/agent-coordinator/extensions")
            ext_dir.mkdir(parents=True)
            ext = ext_dir / "coordinator.ts"
            shutil.copy(ROOT / "coordinator/pi/extensions/coordinator.ts", ext)
            Path(home, ".pi/agent-coordinator/AGENTS.md").write_text("rules\n")
            probe = Path(home, "probe.mjs")
            probe.write_text(PROBE)
            env = {**os.environ, "HOME": home}
            out = subprocess.run([BUN, str(probe), str(ext), str(ext)], env=env, capture_output=True,
                                 text=True, timeout=60, stdin=subprocess.DEVNULL)
            result = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(result, {"before": 0, "after": 1, "reloaded": 1})


class TurnCapRestart(unittest.TestCase):
    def load(self):
        path = ROOT / "coordinator/overnight/turn_cap.py"
        spec = importlib.util.spec_from_loader("turn_cap_reload", SourceFileLoader("turn_cap_reload", str(path)))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def run_main(self, module, mtime):
        with mock.patch.object(module, "one_pass"), mock.patch.object(module.time, "sleep"), \
                mock.patch.object(module.os.path, "getmtime", return_value=mtime), \
                mock.patch.object(module.os, "execv", side_effect=SystemExit("execv")) as execv, \
                mock.patch("sys.argv", ["turn_cap.py"]):
            with self.assertRaises(SystemExit):
                if mtime == module.LOADED_MTIME:
                    module.one_pass.side_effect = [None, SystemExit("stop")]
                module.main()
        return execv

    def test_restarts_itself_when_its_file_changed(self):
        module = self.load()
        self.assertTrue(self.run_main(module, module.LOADED_MTIME + 10).called)

    def test_keeps_running_when_unchanged(self):
        module = self.load()
        self.assertFalse(self.run_main(module, module.LOADED_MTIME).called)


if __name__ == "__main__":
    unittest.main()
