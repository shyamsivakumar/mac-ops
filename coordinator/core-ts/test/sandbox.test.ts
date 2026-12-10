import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import {
  buildBundleInCommand,
  buildBundleOutCommand,
  buildIsolatedCommand,
  buildKillCommand,
  buildPruneWorktreeCommand,
  checkHostIsolation,
  DEFAULT_WRAPPER_PATH,
  killAgentPid,
  runIsolationProbes,
  SECRET_ENV_RE,
  stripSecretEnv,
  validateWorktreePath,
} from "../src/sandbox"

const REPO_ROOT = path.resolve(import.meta.dir, "../../..")
const WRAPPER_SCRIPT_PATH = path.join(REPO_ROOT, "scripts/agent-builder-exec")
const tempDirs: Array<string> = []

function makeTempDir(prefix = "sandbox-test-"): string {
  const dir = realpathSync(mkdtempSync(path.join(os.tmpdir(), prefix)))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

describe("runIsolationProbes", () => {
  test("skips cleanly when skipWrapperProbes=true or wrapper is missing/unauthorized", async () => {
    const skipped = await runIsolationProbes({ skipWrapperProbes: true })
    expect(skipped).toEqual({ status: "SKIP", vacuous: 0, probes: [] })

    const missing = await runIsolationProbes({ wrapperPath: "/nonexistent/agent-builder-exec" })
    expect(missing).toEqual({ status: "SKIP", vacuous: 0, probes: [] })

    const base = makeTempDir("probe-unauth-")
    const dummyWrapper = path.join(base, "dummy-wrapper")
    writeFileSync(dummyWrapper, "#!/bin/sh\nexit 0\n", "utf8")
    chmodSync(dummyWrapper, 0o755)
    const unauth = await runIsolationProbes({ wrapperPath: dummyWrapper })
    expect(unauth).toEqual({ status: "SKIP", vacuous: 0, probes: [] })
  })
})

describe("SECRET_ENV_RE and stripSecretEnv", () => {
  test("drops secret-bearing keys case-insensitively and preserves safe variables", () => {
    expect(SECRET_ENV_RE.test("OPENAI_API_KEY")).toBe(true)
    expect(SECRET_ENV_RE.test("anthropic_auth")).toBe(true)
    expect(SECRET_ENV_RE.test("GITHUB_TOKEN")).toBe(true)
    expect(SECRET_ENV_RE.test("PATH")).toBe(false)

    const cleaned = stripSecretEnv({
      PATH: "/usr/bin:/bin",
      HOME: "/Users/agent-builder",
      LANG: "C",
      TMPDIR: "/Users/agent-builder/scratch/s1",
      OPENAI_API_KEY: "dummy-1",
      anthropic_auth_token: "dummy-2",
      GITHUB_TOKEN: "dummy-3",
      APP_SECRET: "dummy-4",
      GEMINI_KEY: "dummy-5",
      GOOGLE_API_KEY: "dummy-6",
      CODEX_API_TOKEN: "dummy-7",
      my_api_key: "dummy-8",
      UNDEFINED_VAL: undefined,
    })

    expect(cleaned).toEqual({
      PATH: "/usr/bin:/bin",
      HOME: "/Users/agent-builder",
      LANG: "C",
      TMPDIR: "/Users/agent-builder/scratch/s1",
    })
  })
})

describe("validateWorktreePath", () => {
  test("accepts valid descendant paths under root and rejects escapes and symlinks", () => {
    const root = makeTempDir("wt-root-")
    const valid = path.join(root, "mac-ops", "wt-1")
    mkdirSync(valid, { recursive: true })
    expect(validateWorktreePath(valid, root)).toBe(valid)

    expect(validateWorktreePath("/Users/agent-builder/worktrees/mac-ops/wt-99")).toBe(
      "/Users/agent-builder/worktrees/mac-ops/wt-99",
    )

    expect(() => validateWorktreePath(root, root)).toThrow()
    expect(() => validateWorktreePath("relative/wt", root)).toThrow()
    expect(() => validateWorktreePath(`${valid}\0`, root)).toThrow()
    expect(() => validateWorktreePath(path.join(root, "..", "escape"), root)).toThrow()
    expect(() => validateWorktreePath(`${root}/mac-ops/../../escape`, root)).toThrow()
    expect(() => validateWorktreePath(`${root}/mac-ops/../wt-1`, root)).toThrow()

    const outside = makeTempDir("wt-outside-")
    const linkEscape = path.join(root, "escape-link")
    symlinkSync(outside, linkEscape)
    expect(() => validateWorktreePath(linkEscape, root)).toThrow(/symlink|escapes/)
    expect(() => validateWorktreePath(path.join(linkEscape, "nested"), root)).toThrow(/symlink|escapes/)

    const internalLink = path.join(root, "internal-link")
    symlinkSync(valid, internalLink)
    expect(() => validateWorktreePath(internalLink, root)).toThrow(/symlink/)
  })
})

describe("command builders", () => {
  test("buildIsolatedCommand always wraps with sudo agent-builder-exec and policy flags", () => {
    const basic = buildIsolatedCommand({
      worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
      scratch: "/Users/agent-builder/scratch/s1",
      cmd: ["/bin/echo", "hello"],
    })
    expect(basic).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt1",
      "--scratch",
      "/Users/agent-builder/scratch/s1",
      "--",
      "/bin/echo",
      "hello",
    ])

    const gateStrict = buildIsolatedCommand({
      worktree: "/Users/agent-builder/worktrees/mac-ops/wt2",
      scratch: "/Users/agent-builder/scratch/s2",
      wrapperPath: "/tmp/custom-exec",
      mkdirWorktree: true,
      allowCheckoutWrite: false,
      allowGitExec: false,
      role: "gate",
      cmd: ["claude", "--acp"],
    })
    expect(gateStrict).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      "/tmp/custom-exec",
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt2",
      "--scratch",
      "/Users/agent-builder/scratch/s2",
      "--mkdir-worktree",
      "--no-checkout-write",
      "--no-git-exec",
      "--role",
      "gate",
      "--",
      "claude",
      "--acp",
    ])

    expect(() =>
      buildIsolatedCommand({
        worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
        scratch: "/Users/agent-builder/scratch/s1",
        cmd: [],
      }),
    ).toThrow()
  })

  test("buildBundleInCommand, buildBundleOutCommand, buildKillCommand, and killAgentPid", async () => {
    expect(
      buildBundleInCommand({
        worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
      }),
    ).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--bundle-in",
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt1",
    ])

    expect(
      buildBundleInCommand({
        worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
        branch: "mo42-fix",
        wrapperPath: "/tmp/exec",
      }),
    ).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      "/tmp/exec",
      "--bundle-in",
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt1",
      "--branch",
      "mo42-fix",
    ])

    expect(
      buildBundleOutCommand({
        worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
        base: "origin/main",
      }),
    ).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--bundle-out",
      "origin/main",
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt1",
    ])

    expect(buildKillCommand(4321)).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--kill",
      "4321",
    ])

    expect(
      buildPruneWorktreeCommand({
        worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
      }),
    ).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--prune-worktree",
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt1",
    ])

    expect(() => buildPruneWorktreeCommand({ worktree: "" })).toThrow()

    expect(() => buildBundleInCommand({ worktree: "" })).toThrow()
    expect(() => buildBundleOutCommand({ worktree: "", base: "main" })).toThrow()
    expect(() => buildBundleOutCommand({ worktree: "/Users/agent-builder/worktrees/x", base: "" })).toThrow()
    expect(() => buildKillCommand(1)).toThrow()
    expect(() => buildKillCommand(0)).toThrow()
    expect(() => buildKillCommand(-9)).toThrow()
    expect(() => buildKillCommand(12.5)).toThrow()
    await expect(killAgentPid(1)).rejects.toThrow()
  })
})

describe("scripts/agent-builder-exec policy, transport, and modes", () => {
  test("embeds Python via fd 3 off stdin and passes py_compile", () => {
    const content = readFileSync(WRAPPER_SCRIPT_PATH, "utf8")
    expect(content.startsWith("#!/bin/sh\nset -eu\ncd /Users/agent-builder\n")).toBe(true)
    expect(content).toContain("3<<'PYEOF'")
    expect(content).not.toContain("python3 -I - ")

    const pyCheck = Bun.spawnSync(
      [
        "/usr/bin/python3",
        "-c",
        `
import pathlib, py_compile, tempfile
src = pathlib.Path(${JSON.stringify(WRAPPER_SCRIPT_PATH)}).read_text()
py_src = src.split("3<<'PYEOF'\\n", 1)[1].rsplit("\\nPYEOF", 1)[0]
with tempfile.NamedTemporaryFile("w", suffix=".py") as f:
    f.write(py_src)
    f.flush()
    py_compile.compile(f.name, doraise=True)
`,
      ],
      { stdout: "pipe", stderr: "pipe" },
    )
    expect(pyCheck.exitCode).toBe(0)
  })

  test("validates modes, Seatbelt profile rules, env sanitization, and bundle-in/out", () => {
    const base = makeTempDir("exec-py-")
    const wtRoot = path.join(base, "worktrees")
    const scRoot = path.join(base, "scratch")
    const builderHome = path.join(base, "builder")
    const hostHome = path.join(base, "host")
    const srcRepo = path.join(base, "src-repo")
    for (const d of [wtRoot, scRoot, builderHome, hostHome, srcRepo]) mkdirSync(d, { recursive: true })

    const pyTest = `
import io, json, os, pathlib, subprocess, sys

src = pathlib.Path(${JSON.stringify(WRAPPER_SCRIPT_PATH)}).read_text()
py_src = src.split("3<<'PYEOF'\\n", 1)[1].rsplit("\\nPYEOF", 1)[0]
ns = {"__name__": "agent_builder_exec_test"}
exec(compile(py_src, "agent-builder-exec", "exec"), ns)

ns["WORKTREE_ROOT"] = ${JSON.stringify(wtRoot)}
ns["SCRATCH_ROOT"] = ${JSON.stringify(scRoot)}
ns["BUILDER_HOME"] = ${JSON.stringify(builderHome)}
ns["HOST_HOME"] = ${JSON.stringify(hostHome)}

# 1. parse_args across all 4 modes + mutual exclusivity
ex = ns["parse_args"]([
    "--worktree", f"{ns['WORKTREE_ROOT']}/wt1",
    "--scratch", f"{ns['SCRATCH_ROOT']}/s1",
    "--mkdir-worktree", "--no-checkout-write", "--no-git-exec", "--role", "gate",
    "--", "/bin/echo", "hi"
])
assert ex["mode"] == "exec" and ex["role"] == "gate"
assert not ex["allow_checkout_write"] and not ex["allow_git_exec"]

bi = ns["parse_args"](["--bundle-in", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1", "--branch", "mo12-fix"])
assert bi["mode"] == "bundle-in" and bi["branch"] == "mo12-fix"

bo = ns["parse_args"](["--bundle-out", "origin/main", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1"])
assert bo["mode"] == "bundle-out" and bo["bundle_base"] == "origin/main"

kl = ns["parse_args"](["--kill", "4242"])
assert kl["mode"] == "kill" and kl["kill_pid"] == "4242"

pw = ns["parse_args"](["--prune-worktree", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1"])
assert pw["mode"] == "prune-worktree" and pw["worktree"] == f"{ns['WORKTREE_ROOT']}/wt1"

for bad in [
    ["--role", "admin", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1", "--scratch", f"{ns['SCRATCH_ROOT']}/s1", "--", "echo"],
    ["--bundle-in", "--bundle-out", "main", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1"],
    ["--bundle-in", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1", "--branch", "-bad"],
    ["--bundle-in", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1", "--branch", "a..b"],
    ["--bundle-out", "-bad", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1"],
    ["--kill", "1"],
    ["--kill", "abc"],
    ["--kill", "42", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1"],
    ["--prune-worktree"],
    ["--prune-worktree", "--worktree", f"{ns['WORKTREE_ROOT']}/wt1", "--scratch", f"{ns['SCRATCH_ROOT']}/s1"],
]:
    try:
        ns["parse_args"](bad)
        raise AssertionError(f"Expected ValueError for {bad}")
    except ValueError:
        pass

# 2. build_seatbelt_profile checks
wt = os.path.join(ns["WORKTREE_ROOT"], "wt1")
sc = os.path.join(ns["SCRATCH_ROOT"], "s1")
host_home = ns["HOST_HOME"]
builder_home = ns["BUILDER_HOME"]
os.makedirs(wt, exist_ok=True)
os.makedirs(sc, exist_ok=True)

strict = ns["build_seatbelt_profile"](wt, sc, allow_checkout_write=False, allow_git_exec=False, host_home=host_home, builder_home=builder_home)
assert '(deny process-exec (regex #"/(git|gh|ssh)(-[^/]*)?$"))' in strict
assert f'(deny file-read-data (subpath {json.dumps(host_home)}) (subpath "/private/tmp") (subpath "/private/var/folders"))' in strict
assert '(deny file-write*)(allow file-write* (literal "/dev/null")' in strict
assert f'(subpath {json.dumps(os.path.join(builder_home, ".codex"))})' in strict
assert f'(subpath {json.dumps(os.path.join(host_home, ".codex"))})' not in strict
for sub in (".codex", ".cursor", ".gemini", ".config", ".cache"):
    assert f'(subpath {json.dumps(os.path.join(builder_home, sub))})' in strict
    assert f'(subpath {json.dumps(os.path.join(host_home, sub))})' not in strict
assert f'(deny file-write* (subpath {json.dumps(wt)})' in strict
assert '(deny network-outbound (remote ip "*:*"))' in strict
assert '(allow network-outbound (remote tcp "*:443") (remote udp "*:53") (remote tcp "*:53"))' in strict

# 3. build_clean_env strips secrets and COORDINATOR_ROLE unless --role gate
dirty = {
    "PATH": "/bad",
    "OPENAI_API_KEY": "sk-test",
    "GITHUB_TOKEN": "tok",
    "COORDINATOR_ROLE": "gate",
    "SAFE_VAR": "keep",
}
env_default = ns["build_clean_env"](dirty, sc, role=None, builder_home=builder_home)
assert "OPENAI_API_KEY" not in env_default
assert "GITHUB_TOKEN" not in env_default
assert "COORDINATOR_ROLE" not in env_default
assert env_default["SAFE_VAR"] == "keep"
assert env_default["HOME"] == builder_home
assert env_default["TMPDIR"] == sc
assert env_default["CLAUDE_CODE_TMPDIR"] == sc
assert env_default["LANG"] == "C"

env_gate = ns["build_clean_env"](dirty, sc, role="gate", builder_home=builder_home)
assert env_gate["COORDINATOR_ROLE"] == "gate"

# 4. --bundle-in and --bundle-out roundtrip with real git repo
src = ${JSON.stringify(srcRepo)}
subprocess.run(["/usr/bin/git", "-C", src, "init", "-b", "main"], check=True, stdout=subprocess.DEVNULL)
subprocess.run(["/usr/bin/git", "-C", src, "config", "user.name", "Test"], check=True)
subprocess.run(["/usr/bin/git", "-C", src, "config", "user.email", "test@local"], check=True)
pathlib.Path(src, "README.md").write_text("v1\\n")
subprocess.run(["/usr/bin/git", "-C", src, "add", "README.md"], check=True)
subprocess.run(["/usr/bin/git", "-C", src, "commit", "-m", "init"], check=True, stdout=subprocess.DEVNULL)
bundle_bytes = subprocess.check_output(["/usr/bin/git", "-C", src, "bundle", "create", "-", "HEAD", "main"])

cloned_wt = os.path.join(ns["WORKTREE_ROOT"], "repo", "wt-in")
orig_stdin = sys.stdin
sys.stdin = io.TextIOWrapper(io.BytesIO(bundle_bytes))
try:
    assert ns["run_bundle_in"]({"worktree": cloned_wt, "branch": "mo99-test"}) == 0
finally:
    sys.stdin = orig_stdin

assert pathlib.Path(cloned_wt, "README.md").read_text() == "v1\\n"
assert subprocess.check_output(["/usr/bin/git", "-C", cloned_wt, "rev-parse", "--abbrev-ref", "HEAD"], text=True).strip() == "mo99-test"
assert subprocess.check_output(["/usr/bin/git", "-C", cloned_wt, "config", "user.name"], text=True).strip() == "agent-builder"
assert subprocess.check_output(["/usr/bin/git", "-C", cloned_wt, "config", "user.email"], text=True).strip() == "agent-builder@local"

pathlib.Path(cloned_wt, "change.txt").write_text("builder edit\\n")
subprocess.run(["/usr/bin/git", "-C", cloned_wt, "add", "change.txt"], check=True)
subprocess.run(["/usr/bin/git", "-C", cloned_wt, "commit", "-m", "builder"], check=True, stdout=subprocess.DEVNULL)

out_bundle_file = os.path.join(ns["WORKTREE_ROOT"], "..", "out.bundle")
saved_fd1 = os.dup(1)
try:
    with open(out_bundle_file, "wb") as f:
        os.dup2(f.fileno(), 1)
        assert ns["run_bundle_out"]({"worktree": cloned_wt, "bundle_base": "origin/main"}) == 0
finally:
    os.dup2(saved_fd1, 1)
    os.close(saved_fd1)

assert os.path.getsize(out_bundle_file) > 0
verify_rc = subprocess.run(["/usr/bin/git", "-C", src, "bundle", "verify", out_bundle_file], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
assert verify_rc == 0

# 5. --kill terminates owned child and exits 0 for missing pid
# 6. --prune-worktree removes owned directory, is idempotent when missing, and rejects escapes/symlinks
assert os.path.isdir(cloned_wt)
assert ns["run_prune_worktree"]({"worktree": cloned_wt}) == 0
assert not os.path.exists(cloned_wt)
assert ns["run_prune_worktree"]({"worktree": cloned_wt}) == 0
sym_wt = os.path.join(ns["WORKTREE_ROOT"], "sym-wt")
os.symlink("/tmp", sym_wt)
for bad_wt in (sym_wt, os.path.join(ns["WORKTREE_ROOT"], "..", "escape")):
    try:
        ns["run_prune_worktree"]({"worktree": bad_wt})
        raise AssertionError(f"Expected ValueError for {bad_wt}")
    except ValueError:
        pass
os.unlink(sym_wt)

sleeper = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
try:
    assert ns["run_kill"]({"kill_pid": str(sleeper.pid)}) == 0
    assert sleeper.wait(timeout=2) != 0
finally:
    if sleeper.poll() is None:
        sleeper.kill()
assert ns["run_kill"]({"kill_pid": "999999"}) == 0
print("PY_ALL_OK")
`
    const res = Bun.spawnSync(["/usr/bin/python3", "-c", pyTest], { stdout: "pipe", stderr: "pipe" })
    if (res.exitCode !== 0) {
      throw new Error(`Python test failed rc=${res.exitCode}\nstdout=${res.stdout.toString()}\nstderr=${res.stderr.toString()}`)
    }
    expect(res.stdout.toString().trim()).toBe("PY_ALL_OK")
  })

  test("preserves JSON-RPC stdin via fd 3 and enforces egress blocks under Seatbelt", async () => {
    const base = makeTempDir("exec-fd3-")
    const wtRoot = path.join(base, "worktrees")
    const scRoot = path.join(base, "scratch")
    const builderHome = path.join(base, "builder")
    const hostHome = path.join(base, "host")
    const wt = path.join(wtRoot, "wt1")
    const sc = path.join(scRoot, "s1")
    for (const d of [wt, sc, builderHome, hostHome]) mkdirSync(d, { recursive: true })

    // Create a local copy of scripts/agent-builder-exec pointing at temp roots so we can run it without root
    let script = readFileSync(WRAPPER_SCRIPT_PATH, "utf8")
    script = script
      .replace("cd /Users/agent-builder", `cd ${JSON.stringify(builderHome)}`)
      .replace('WORKTREE_ROOT = "/Users/agent-builder/worktrees"', `WORKTREE_ROOT = ${JSON.stringify(wtRoot)}`)
      .replace('SCRATCH_ROOT = "/Users/agent-builder/scratch"', `SCRATCH_ROOT = ${JSON.stringify(scRoot)}`)
      .replace('BUILDER_HOME = "/Users/agent-builder"', `BUILDER_HOME = ${JSON.stringify(builderHome)}`)
      .replace('HOST_HOME = "/Users/shyamsivakumar"', `HOST_HOME = ${JSON.stringify(hostHome)}`)

    const localWrapper = path.join(base, "agent-builder-exec")
    writeFileSync(localWrapper, script, "utf8")
    chmodSync(localWrapper, 0o755)

    const payload = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    const catProc = Bun.spawnSync(
      [localWrapper, "--worktree", wt, "--scratch", sc, "--", "/bin/cat"],
      {
        stdin: new TextEncoder().encode(payload),
        stdout: "pipe",
        stderr: "pipe",
      },
    )
    expect(catProc.exitCode).toBe(0)
    expect(catProc.stdout.toString()).toBe(payload)

    // Verify COORDINATOR_ROLE is stripped without --role gate and set to gate with --role gate
    const envNoRole = Bun.spawnSync(
      [localWrapper, "--worktree", wt, "--scratch", sc, "--", "/usr/bin/env"],
      {
        env: { ...process.env, COORDINATOR_ROLE: "gate", OPENAI_API_KEY: "secret-val" },
        stdout: "pipe",
        stderr: "pipe",
      },
    )
    expect(envNoRole.exitCode).toBe(0)
    const noRoleText = envNoRole.stdout.toString()
    expect(noRoleText).not.toContain("COORDINATOR_ROLE=")
    expect(noRoleText).not.toContain("OPENAI_API_KEY=")

    const envGateRole = Bun.spawnSync(
      [localWrapper, "--worktree", wt, "--scratch", sc, "--role", "gate", "--", "/usr/bin/env"],
      {
        env: { ...process.env, OPENAI_API_KEY: "secret-val" },
        stdout: "pipe",
        stderr: "pipe",
      },
    )
    expect(envGateRole.exitCode).toBe(0)
    expect(envGateRole.stdout.toString()).toContain("COORDINATOR_ROLE=gate")
    expect(envGateRole.stdout.toString()).not.toContain("OPENAI_API_KEY=")

    // Verify Seatbelt egress block on localhost TCP & LAN/Tailscale UDP via the wrapper
    const server = net.createServer((sock) => sock.end())
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject)
      server.listen(0, "127.0.0.1", () => resolve())
    })
    try {
      const addr = server.address()
      expect(addr && typeof addr !== "string").toBe(true)
      const port = typeof addr === "object" && addr ? addr.port : 0

      const netProbe = Bun.spawnSync(
        [
          localWrapper,
          "--worktree",
          wt,
          "--scratch",
          sc,
          "--",
          "/usr/bin/python3",
          "-I",
          "-c",
          `
import errno, socket, sys
port = int(sys.argv[1])
s1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s1.settimeout(1)
try:
    s1.connect(("127.0.0.1", port))
    raise AssertionError("localhost unexpectedly allowed")
except OSError as e:
    assert e.errno == errno.EPERM, f"expected EPERM for localhost, got {e.errno}"
finally:
    s1.close()

for host, p in [("10.255.255.1", 80), ("192.168.0.1", 80), ("100.64.0.1", 8080)]:
    s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s2.sendto(b"x", (host, p))
        raise AssertionError(f"{host}:{p} unexpectedly allowed")
    except OSError as e:
        assert e.errno == errno.EPERM, f"expected EPERM for {host}:{p}, got {e.errno}"
    finally:
        s2.close()
print("EGRESS_BLOCKED_OK")
`,
          String(port),
        ],
        { stdout: "pipe", stderr: "pipe" },
      )
      expect(netProbe.exitCode).toBe(0)
      expect(netProbe.stdout.toString().trim()).toBe("EGRESS_BLOCKED_OK")
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()))
    }
  })
})

describe("checkHostIsolation", () => {
  test("audits directory modes, wrapper, and sudoers against temp fixtures cleanly", async () => {
    const base = makeTempDir("host-iso-")
    const shyamHome = path.join(base, "shyam")
    const builderHome = path.join(base, "agent-builder")
    const wrapperPath = path.join(base, "agent-builder-exec")
    const sudoersPath = path.join(base, "sudoers-agent-builder")

    const shyamDirs = ["Code", ".t3", ".coordinator", ".claude", ".codex", ".cursor", ".pi", ".config/gh"]
    const builderDirs = ["worktrees", "scratch"]

    for (const rel of shyamDirs) {
      const p = path.join(shyamHome, rel)
      mkdirSync(p, { recursive: true })
      chmodSync(p, 0o755)
    }
    for (const rel of builderDirs) {
      const p = path.join(builderHome, rel)
      mkdirSync(p, { recursive: true })
      chmodSync(p, 0o755)
    }

    const before = await checkHostIsolation({ shyamHome, builderHome, wrapperPath, sudoersPath })
    expect(before.ready).toBe(false)
    expect(before.wrapperInstalled).toBe(false)
    expect(before.sudoersInstalled).toBe(false)
    expect(before.dirsLocked700).toHaveLength(10)
    expect(before.dirsLocked700.every((d) => !d.ok && d.mode === "755")).toBe(true)

    for (const rel of shyamDirs) chmodSync(path.join(shyamHome, rel), 0o700)
    for (const rel of builderDirs) chmodSync(path.join(builderHome, rel), 0o700)
    writeFileSync(wrapperPath, "#!/bin/sh\nexit 0\n", "utf8")
    chmodSync(wrapperPath, 0o755)
    writeFileSync(sudoersPath, "shyamsivakumar ALL=(agent-builder) NOPASSWD: /usr/local/libexec/agent-builder-exec\n", "utf8")
    chmodSync(sudoersPath, 0o440)

    const after = await checkHostIsolation({ shyamHome, builderHome, wrapperPath, sudoersPath })
    expect(after.wrapperInstalled).toBe(true)
    expect(after.sudoersInstalled).toBe(true)
    expect(after.dirsLocked700.every((d) => d.ok && d.mode === "700")).toBe(true)
    expect(after.ready).toBe(after.userExists && after.nonAdmin)
  })
})

describe("Phase 2 pf egress anchor", () => {
  const pfConfPath = path.join(REPO_ROOT, "scripts/agent-builder-pf.conf")
  const installPfPath = path.join(REPO_ROOT, "scripts/install-agent-builder-pf.sh")
  const rollbackPath = path.join(REPO_ROOT, "scripts/host-isolation-rollback.sh")

  test("agent-builder-pf.conf defines blocked_nets CIDRs, :443 pass rule, and user agent-builder", () => {
    const conf = readFileSync(pfConfPath, "utf8")
    const requiredCidrs = [
      "127.0.0.0/8",
      "::1",
      "10.0.0.0/8",
      "172.16.0.0/12",
      "192.168.0.0/16",
      "100.64.0.0/10",
      "169.254.0.0/16",
      "fc00::/7",
      "fe80::/10",
    ]
    for (const cidr of requiredCidrs) {
      expect(conf).toContain(cidr)
    }
    expect(conf).toContain("table <blocked_nets> const")
    expect(conf).toContain("block drop out quick proto { tcp, udp } from any to <blocked_nets> user agent-builder")
    expect(conf).toContain("pass out quick proto tcp from any to any port 443 user agent-builder keep state")
    expect(conf).toContain("pass out quick proto { tcp, udp } from any to any port 53 user agent-builder keep state")
    expect(conf).toContain("block drop out log quick proto { tcp, udp } from any to any user agent-builder")
    expect(conf).toContain("user agent-builder")
  })

  test("install-agent-builder-pf.sh --dry-run, --verify --dry-run, and rollback --dry-run succeed with exit 0", () => {
    const mode = statSync(installPfPath).mode & 0o777
    expect(mode & 0o111).toBe(0o111)

    const dryInstall = Bun.spawnSync(["bash", installPfPath, "--dry-run"], {
      cwd: REPO_ROOT,
      stdout: "pipe",
      stderr: "pipe",
    })
    expect(dryInstall.exitCode).toBe(0)
    expect(dryInstall.stdout.toString()).toContain("Validated pf anchor syntax")
    expect(dryInstall.stdout.toString()).toContain("/etc/pf.anchors/agent-builder")

    const dryVerify = Bun.spawnSync(["bash", installPfPath, "--verify", "--dry-run"], {
      cwd: REPO_ROOT,
      stdout: "pipe",
      stderr: "pipe",
    })
    expect(dryVerify.exitCode).toBe(0)
    expect(dryVerify.stdout.toString()).toContain("pfctl -a agent-builder -sr")

    const dryRollback = Bun.spawnSync(["bash", rollbackPath, "--dry-run"], {
      cwd: REPO_ROOT,
      stdout: "pipe",
      stderr: "pipe",
    })
    expect(dryRollback.exitCode).toBe(0)
    expect(dryRollback.stdout.toString()).toContain("pfctl -a agent-builder -F all")
    expect(dryRollback.stdout.toString()).toContain("rm -f /etc/pf.anchors/agent-builder")
  })
})
