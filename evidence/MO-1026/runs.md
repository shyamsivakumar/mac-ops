# MO-1300 / #1026 · P21 Interview One Question Per Turn

## 1. Verified `llmwiki` edits (already merged on `origin/main`)

- **`runtime/codex/skills/grill-me/SKILL.md`** (commit `2da225834978f3bc5ffa53d930cac5e6f82bbe89`):
  - Lines 20–26 enforce: one question per turn (wait for answer before next), show the recommended answer with each question so Shyam can reply `"yes"`, and quote his answers in his words next to the line each one decided.
- **`claude/rules/core.md`** (commit `8e01211fc0a95d8f58f97629bdc657b469c98ff9`):
  - Line 175 (exact single trigger line):
    ```markdown
    | Rule or spec that carries Shyam's judgment | `grill-me`; one question per turn, recommended answer shown, his answers quoted in the result |
    ```
- **Live Coordinator skill symlink**:
  ```text
  $ ls -la ~/.pi/agent-coordinator/skills/grill-me
  ~/.pi/agent-coordinator/skills/grill-me -> /Users/shyamsivakumar/Code/llmwiki/runtime/codex/skills/grill-me
  ```

## 2. Spec & Transcript Verification

- **Judgment-carrying spec quoting Shyam's answers verbatim**:
  - Path: `~/Code/coordinator/specs/lane.md`
  - Quoted judgment lines (lines 3–5): `"one ticket in a repo at a time and get everything to be done in 5 minutes"`, `"20m is okay but it cant run for 60m"`, `"yes this is key"`.
- **Coordinator session transcript (post-rule-merge check)**:
  - Path: `~/.pi/agent-coordinator/sessions/--Users-shyamsivakumar-Code-coordinator--/2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl` (lines 34–57).
  - Observation: Coordinator presented recommended actions and Shyam replied `"go as recommended"` (line 57), but line 34 bundled 2 decisions in one turn because `grill-me` was not yet symlinked into `~/.pi/agent-coordinator/skills/grill-me`. That symlink is now installed so future judgment specs load `grill-me` directly.
