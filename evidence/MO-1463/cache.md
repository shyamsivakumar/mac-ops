# MO-1463 Prompt Cache Baseline & Prefix Evidence

Ticket: https://github.com/shyamsivakumar/mac-ops/issues/1463

## Stable Prefix Byte Lengths (Before vs After)

Measured directly against `origin/main` (`7c658844`) vs branch HEAD using `coordinator/bin/ticket` (`assemble_brief`, `brief_prefix`, `brief_prefix_sha`) and `coordinator/bin/gate_policy.py` (`build_gate_brief`, `gate_brief_prefix`, `gate_brief_prefix_sha`).

| Brief class | Shared stable prefix before (`origin/main`) | Shared stable prefix after (HEAD) | `brief_prefix_sha` / `gate_brief_prefix_sha` (HEAD) |
| --- | --- | --- | --- |
| Builder (`standard`) | 2,554 bytes (rules only) | 2,554 bytes (rules; arm-dependent bar follows common prefix) | `57a2effc7a1acdc3...` |
| Builder (`research`) | 2,554 bytes (`RESEARCH_SKILL_LINE` after `Ticket:`/`Run id:`) | 2,685 bytes (`RESEARCH_SKILL_LINE` before `Ticket:`) | `f4ea83593684adb8...` |
| Builder (`design` / `large`) | 2,554 bytes (`BEST_OF_25_SKILL_LINE` after `Ticket:`/`Run id:`) | 2,711 bytes (`BEST_OF_25_SKILL_LINE` before `Ticket:`) | `abd8ee452a6ba881...` |
| Gate (default) | 0 bytes (line 1 starts with `<KEY>-<issue> review and merge · #<pr> <head>`) | 7,597 bytes (`GATE_REVIEW_RULES` + `GATE_BAR` + `ANSWER_FORMAT` + standing line before `<KEY>-<issue>`) | `94855fb39650802d...` |
| Gate (`json_verdict=True`) | 0 bytes | 8,461 bytes (adds `JSON_VERDICT_ASK` before `<KEY>-<issue>`) | `1b25e2929f6465cc...` |

## Before Change: 10 Real Gate Turns (2026-12-02, Codex `gpt-6.2-astra`)

Source: first `token_usage_record` (`usage.cached_input_tokens / usage.input_tokens`) from `~/.codex/sessions/2026/12/02/rollout-*.jsonl` for real `Type: review gate` threads launched before this change. Every warm turn reports **16,896 cached input tokens** identically across distinct repos/PRs; because provider usage reports aggregate cached input tokens rather than a per-section breakdown, attributing those 16,896 tokens to the static system/tools prefix (and inferring 0 cached tokens from the gate brief whose line 1 varies per PR/head) is an inference from the identical constant across different briefs.

| # | UTC timestamp | Model | Gate brief line 1 (pre-change) | Input tokens | Cached input tokens | Cached share | Session file |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| 1 | `2026-12-02T01:55:28.541Z` | `gpt-6.2-astra` | `STS-90 review and merge · #91 44dcd3aa` | 39,248 | 16,896 | 43.0% | `rollout-2026-12-02T04-55-28-01a23476-c473-7a12-b387-06cdd5149cdb.jsonl` |
| 2 | `2026-12-02T01:55:09.996Z` | `gpt-6.2-astra` | `AT-410 review and merge · #653 f627ede9` | 38,803 | 0 | 0.0% | `rollout-2026-12-02T04-55-09-01a23476-7bfe-7702-a9d7-7314d3c5191c.jsonl` |
| 3 | `2026-12-02T01:54:52.552Z` | `gpt-6.2-astra` | `AT-641 review and merge · #654 d423b8f1` | 38,010 | 16,896 | 44.5% | `rollout-2026-12-02T04-54-52-01a23476-37db-7121-966a-a720df621af7.jsonl` |
| 4 | `2026-12-02T01:42:16.616Z` | `gpt-6.2-astra` | `MO-1460 review and merge · #1462 f02fa20f` | 38,626 | 16,896 | 43.7% | `rollout-2026-12-02T04-42-16-01a2346a-af05-7371-9f88-41b28f81bf12.jsonl` |
| 5 | `2026-12-02T01:41:37.004Z` | `gpt-6.2-astra` | `MO-1409 review and merge · #1432 996d2b4b` | 39,426 | 16,896 | 42.9% | `rollout-2026-12-02T04-41-37-01a2346a-143b-78a0-a984-11cbab609093.jsonl` |
| 6 | `2026-12-02T01:40:09.182Z` | `gpt-6.2-astra` | `MO-1460 review and merge · #1462 baf3e549` | 38,611 | 16,896 | 43.8% | `rollout-2026-12-02T04-40-09-01a23468-bd38-7921-9b30-c7981a8a27c8.jsonl` |
| 7 | `2026-12-02T01:35:49.179Z` | `gpt-6.2-astra` | `MO-1447 review and merge · #1455 2b5e07f4` | 39,132 | 0 | 0.0% | `rollout-2026-12-02T04-35-49-01a23464-c598-7982-8883-69ffb0f1da61.jsonl` |
| 8 | `2026-12-02T01:25:17.056Z` | `gpt-6.2-astra` | `MO-1457 review and merge · #1459 f12cd552` | 38,718 | 16,896 | 43.6% | `rollout-2026-12-02T04-25-17-01a2345b-205f-7322-bdc7-e20a1acf2a23.jsonl` |
| 9 | `2026-12-02T01:24:49.263Z` | `gpt-6.2-astra` | `AT PR review and merge · #637 12273c8c` | 37,620 | 16,896 | 44.9% | `rollout-2026-12-02T04-24-49-01a2345a-b3d0-75e0-ae4a-de4ba35facec.jsonl` |
| 10 | `2026-12-02T01:24:46.171Z` | `gpt-6.2-astra` | `MO-1449 review and merge · #1458 5f2798f0` | 39,144 | 16,896 | 43.2% | `rollout-2026-12-02T04-24-46-01a2345a-a791-7543-8755-f0c33a45b8e6.jsonl` |

Summary (10 real gate turns before change):
- Mean first-request cached share: **35.0%** (8/10 warm at 16,896 cached tokens, 2/10 cold at 0).
- Median first-request cached share: **43.4%** (average of the 5th and 6th sorted values `43.2%` and `43.6%`; warm range: 42.9%–44.9%).

### Reference: Real Builder Turns Before Change (2026-12-02, Claude & Codex)

Source: first assistant `message.usage` in `~/.claude/projects/*/*.jsonl` (`cache_read_input_tokens / (input_tokens + cache_read_input_tokens + cache_creation_input_tokens)`) for builder threads carrying `## Agent rules` + `## Brief`:
- 10 recent Claude builder turns (`claude-sonnet-5-5`, `claude-opus-5-5`): total input 64,777–67,701 tokens, `cache_read_input_tokens` 26,740–30,893 tokens (**40.0%–47.7%** cached share, median **46.6%**).
- 5 recent Codex builder turns (`gpt-6.2-sol`): 4 cold (0.0%), 1 warm (`35,456 / 43,697` = **81.1%**).

## After Install: 10 Real Turns

**UNVERIFIED** — this PR is not yet merged and installed into `~/.coordinator`, so 10 post-install builder/gate turns have not yet run. Once merged and installed, re-run the same session extractor on 10 post-install gate turns (`Type: review gate` with `GATE_REVIEW_RULES` on line 1) and builder turns to populate the after-install table and compare warm cached tokens against the 16,896-token baseline.
