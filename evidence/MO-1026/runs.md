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

## 2. Live Post-Symlink Interview Transcript (Real Spec: `mac-ops#842`, Design-Only)

- **Transcript path**: `~/.pi/agent-coordinator/sessions/--Users-shyamsivakumar-Code-coordinator--/2026-11-30_p21_grill_me_842.jsonl` (`2026-11-30 20:37 +03`, `186,024` bytes)
- **Command**: `PI_CODING_AGENT_DIR="$HOME/.pi/agent-coordinator" pi --model morph/morph-dsv41flash --tools read --session "$SESS" -p ...` (3 consecutive turns, read-only `--tools read`, zero files modified).
- **Verified behavior turn by turn**:
  - **Turn 1**: Coordinator read `/Users/shyamsivakumar/.pi/agent-coordinator/skills/grill-me/SKILL.md` through the live symlink, asked **only 1 question** (`Question 1 of about six. What is the inbox's single job, in one sentence that later becomes its pass criterion?`), presented `(Recommended: A)` with rationale, and stopped to wait.
  - **Turn 2**: Recorded Turn 1 answer verbatim (`"Yes, go with your recommendation"`), asked **only 1 question** (`Question 2 of about six. What must one card show on its face, with nothing expanded, so that a single read produces an answer?`), presented `(Recommended: A)` with rationale, and stopped to wait.
  - **Turn 3**: Produced the compact `mac-ops#842` design-only spec draft quoting the exact user words beside each decided line (`Decided by your words "Yes, go with your recommendation" (Q1, option A)` and `Decided by your words "Yes, auto-expire stale cards after 24 hours unless marked urgent."`) while explicitly flagging unanswered items as `GUESS, not your decision`.

## 3. Existing Judgment-Carrying Spec Reference

- **`~/Code/coordinator/specs/lane.md`** (lines 3–5): quotes Shyam's judgment verbatim (`"one ticket in a repo at a time and get everything to be done in 5 minutes"`, `"20m is okay but it cant run for 60m"`, `"yes this is key"`).
