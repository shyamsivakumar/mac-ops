# Item I / #1278

## Doctor (coordinator pi dir)
```
PI_CODING_AGENT_DIR=~/.pi/agent-coordinator
rea doctor --client pi --json
healthy=true
registration:pi -> ~/.pi/agent-coordinator/mcp.json
command: /opt/homebrew/bin/node ~/.local/bin/rea mcp (owned)
```

## t56 load
Nudge delivered via hc. Coordinator reply 2026-11-30T07:06:48Z:
`rea: connected, 274 tools visible via ~/.pi/agent-coordinator/mcp.json`
Hopper/Frida not installed.

## Rules PR
Gated re-apply after revert of accidental direct main land (#1279).
