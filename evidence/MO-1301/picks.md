# Reviewer picks, 60 keys

The gate is Astra for every builder by design (#1251, kept). Pre-reviews and fallbacks skip the builder's vendor.

```
$ python3 evidence/MO-1301/pick.py   # origin/main
review list: ['kimi', 'neon', 'grok', 'astra-api', 'astra-sub', 'opus-api', 'opus-sub']
morph/morph-dsv41flash builder, prereview picks (60 keys): {'pi/morph/morph-kimik31': 18, 'openai-api/openai/gpt-6.2-astra': 13, 'anthropic-api/anthropic/claude-opus-5-5': 9, 'antigravity/gemini-4-neon': 9, 'cursor/grok-4.7': 11}
morph/morph-dsv41flash builder, gate picks (60 keys): {'openai-api/openai/gpt-6.2-astra': 60}
gpt-6.2-sol builder, prereview picks (60 keys): {'cursor/grok-4.7': 13, 'antigravity/gemini-4-neon': 22, 'anthropic-api/anthropic/claude-opus-5-5': 15, 'pi/morph/morph-kimik31': 10}
gpt-6.2-sol builder, gate picks (60 keys): {'openai-api/openai/gpt-6.2-astra': 60}
$ python3 evidence/MO-1301/pick.py   # this branch
review list: ['astra-api', 'astra-sub', 'opus-api', 'opus-sub']
morph/morph-dsv41flash builder, prereview picks (60 keys): {'openai-api/openai/gpt-6.2-astra': 60}
morph/morph-dsv41flash builder, gate picks (60 keys): {'openai-api/openai/gpt-6.2-astra': 60}
gpt-6.2-sol builder, prereview picks (60 keys): {'anthropic-api/anthropic/claude-opus-5-5': 60}
gpt-6.2-sol builder, gate picks (60 keys): {'openai-api/openai/gpt-6.2-astra': 60}
```
