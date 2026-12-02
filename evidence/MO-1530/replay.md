# MO-1530 launch refusal proof

## Red and green

Command: `python3 -m unittest tests.test_route_never_breaks_proof`

Base `7c3f340ef9e81c57892091dd98271af2fe3f6495`, with the new test module copied into a detached checkout:

```text
AttributeError: module 'coordq_route_proof' has no attribute 'route'
AssertionError: Lists differ: ['router', 'cursor', 'terra'] != ['router', 'cursor', 'terra', 'sonnet', 'carbon']
AssertionError: Lists differ: ['router', 'router'] != ['router', 'cursor']
Ran 9 tests
FAILED (failures=5, errors=3)
```

On the branch, the same command returns `Ran 9 tests` and `OK`. The test takes the delay from a December 2 Morph refusal format and uses fake launch replies against the real queue and provider block store.

| Fixture | Result |
| --- | --- |
| Four refusals with a fifth route available | Morph router, Cursor, Terra and Sonnet refuse. Carbon starts. Zero dropped items. |
| Every route refused | The same item stays queued at 0 attempts. No automated probe or launch runs before the reset. The Morph router starts at the reset. |
| A preceding launch refuses | The completed send runs once. The preceding launch moves from Morph router to Cursor. The final send runs once. |
| HTTP 400 on a field called rate_limit | The failure consumes the normal three attempts and blocks no provider. |
| HTTP 429 header | An absolute reset, an HTTP date and relative seconds are accepted. Oversized and malformed resets and a header attached to HTTP 400 are ignored. |
| Oversized reset values | A 429 header and a named delay are rejected as reset times. The third route starts. Zero dropped items. |
| One-second resets and two seconds between queue scans | Each provider is tried once in this drain. An unrelated send runs, and the build remains queued at 0 attempts. |
| Interruption after writing a block | A pinned build resumes through a different provider on the next drain. |
| Probe in flight when a named reset arrives | A successful probe leaves the new reported reset in the block store. |

## December 2 records

`coordq logs dispatch --since 2d --grep 'FAILED #[0-9]+|DROPPED #[0-9]+|build retry #[0-9]+|429|daily (usage )?limit' --tail 1200` exposed two December 2 lines containing 429. Neither matched a dispatch item or recorded a destination. The redacted journal command exposes selected error events and omits gate selections and launch attempts. The row-by-row build refusal replay remains unverified. The gate replay below uses the journal queue records.

## Catalog check

`python3 -m unittest tests.test_capacity_15_agents tests.test_gate_reviewer_astra` passed all 13 tests on base. An in-memory copy of the catalog with all 12 `maxConcurrent` keys removed produced `FAILED (failures=1, errors=2)` in `tests.test_capacity_15_agents`. Two tests raised `KeyError: 'maxConcurrent'` and one compared a sum of 0 against a required 15. The current gate tests also require the Astra and Opus list and assert no alternate when those entries are blocked. The gate fix removes the catalog fields and replaces the numeric assertions with checks for the absence of catalog caps and for observed growth and shrinkage.

## December 2 gate routing

Replayed 259 gate-queue records from the available December 2 UTC journal using `journal.recent_rows` and `route.reviewer`. Model outcomes, latency and refusal events were limited to rows that preceded each queue record. Builder vendor came from a matching gate verdict for the same repository, PR and head. 126 rows lacked usable builder attribution and have no predicted choice. Per-attempt cost and point-in-time provider block files were unavailable for this replay. The identifier hashes the repository, PR and head. Queue records capture requested gate launches.

| UTC | Gate head ID | Recorded route | Builder vendor | Replayed route |
| --- | --- | --- | --- | --- |
| 00:02:10 | 8f019392b4ef | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:03:15 | 81fff2a8d40c | gpt-6.2-astra | unavailable | unverified |
| 00:03:24 | 2da91fe7a6a2 | gpt-6.2-astra | unavailable | unverified |
| 00:07:08 | 8ada7f8981ba | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:08:59 | 88d56d9019c8 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:09:13 | 30488646bceb | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 00:17:14 | ac0aab719222 | gpt-6.2-astra | unavailable | unverified |
| 00:18:50 | 275605bcb520 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:20:22 | c9d5973c6d73 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:21:42 | a029a1f60a1c | gpt-6.2-astra | unavailable | unverified |
| 00:23:27 | 5d286145e4f5 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:26:48 | d4379949cf44 | gpt-6.2-astra | openai | anthropic/claude-opus-5-5 |
| 00:31:25 | 1e50a02c60d2 | gpt-6.2-astra | unavailable | unverified |
| 00:33:53 | 5ef9c1e5b7fa | gpt-6.2-astra | unavailable | unverified |
| 00:36:16 | 952b81d057c3 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:36:32 | 29cbf8691dd7 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 00:36:40 | 33c2448bb952 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 00:38:51 | dee12df57f6a | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:38:56 | 75654ad44d14 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:42:56 | ef2b30772fad | gpt-6.2-astra | unavailable | unverified |
| 00:43:02 | 3e33a755f61d | gpt-6.2-astra | unavailable | unverified |
| 00:43:08 | f904edd426d5 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:43:12 | 6f456e31151a | gpt-6.2-astra | unavailable | unverified |
| 00:46:30 | 6737102cc60b | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 00:47:28 | 607d15db9b9c | gpt-6.2-astra | unavailable | unverified |
| 00:47:53 | ce68581ad01f | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:48:05 | 40d6fa00f316 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:49:00 | 46a34688910f | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:52:10 | 6328d5224f6e | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:52:43 | 8d1ffabf2f59 | gpt-6.2-astra | unavailable | unverified |
| 00:55:51 | d2f07cf07630 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 00:56:36 | 34ec0f20f8ea | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 00:57:10 | c4ef25004369 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:02:58 | 60700c0f91a4 | gpt-6.2-astra | unavailable | unverified |
| 01:04:31 | 8ae2737b8439 | gpt-6.2-astra | unavailable | unverified |
| 01:04:44 | b90d8383e265 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:05:06 | 974a522deb1f | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:06:16 | 7f05839cba5e | gpt-6.2-astra | unavailable | unverified |
| 01:06:22 | ae279816a787 | gpt-6.2-astra | unavailable | unverified |
| 01:11:08 | 3a9c9452115b | gpt-6.2-astra | unavailable | unverified |
| 01:12:24 | 4a849dd7a06c | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:12:27 | 1dfec6a9b695 | gpt-6.2-astra | anthropic | openai/gpt-6.2-astra |
| 01:14:01 | d065a4177191 | gpt-6.2-astra | openai | anthropic/claude-opus-5-5 |
| 01:16:44 | ec2af503ff24 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:16:46 | 922cdc71cffc | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:16:50 | d1c7bacdf7af | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:16:55 | 48be7c8dea02 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:21:12 | c99f31944678 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:21:46 | 7a8f0fd40c8f | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:23:21 | c560b3e96f82 | gpt-6.2-astra | unavailable | unverified |
| 01:24:25 | 829bae862076 | gpt-6.2-astra | unavailable | unverified |
| 01:24:27 | aa84a3c0aa0d | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:24:32 | 2a7ba3fd39e0 | gpt-6.2-astra | unavailable | unverified |
| 01:24:45 | 76aea992e58e | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 01:24:46 | eb77a56b4ee8 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:24:50 | 4078ac0f11a0 | gpt-6.2-astra | unavailable | unverified |
| 01:25:21 | 07daf982804a | gpt-6.2-astra | unavailable | unverified |
| 01:30:45 | 5b4601bc8373 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 01:32:26 | 9b3b21dd791d | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:34:14 | 73fa827e27a4 | gpt-6.2-astra | unavailable | unverified |
| 01:35:13 | 03d1e5483527 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:36:24 | 8d5048d4cb36 | gpt-6.2-astra | openai | anthropic/claude-opus-5-5 |
| 01:36:24 | 94baa0e0da7f | gpt-6.2-astra | unavailable | unverified |
| 01:36:29 | d3c0223d5d10 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 01:39:35 | 5c8a10d5e525 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:40:07 | 2b176cf7508d | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:40:08 | 766e27b078d8 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 01:40:44 | de73a00bacd4 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:42:04 | c71d0106f4ab | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 01:44:33 | 7231b819f01e | gpt-6.2-astra | unavailable | unverified |
| 01:47:06 | 7084475aad2a | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 01:48:17 | f4e4d9ed08d9 | gpt-6.2-astra | unavailable | unverified |
| 01:50:53 | d55e5cd61289 | gpt-6.2-astra | unavailable | unverified |
| 01:51:27 | 15918aedfcaf | gpt-6.2-astra | unavailable | unverified |
| 01:52:42 | 57ac7336a55e | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:01:01 | 8721285b982e | gpt-6.2-astra | unavailable | unverified |
| 02:01:45 | 357db5ceb9ad | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 02:02:18 | 3dfe286be777 | gpt-6.2-astra | unavailable | unverified |
| 02:10:18 | 3ecbbda09cce | gpt-6.2-astra | unavailable | unverified |
| 02:10:28 | e2215e528a2d | gpt-6.2-astra | openai | anthropic/claude-opus-5-5 |
| 02:13:09 | c7ea121e8676 | gpt-6.2-astra | unavailable | unverified |
| 02:15:52 | 6b327d6b4114 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:16:27 | bab0369a9129 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 02:18:29 | ccaa1d08796e | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 02:19:06 | 614dc09dacd7 | gpt-6.2-astra | unavailable | unverified |
| 02:20:35 | 1fd9f5eb9c17 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 02:22:43 | 322328f1c772 | gpt-6.2-astra | unavailable | unverified |
| 02:23:12 | 55ee1c1a1877 | gpt-6.2-astra | unavailable | unverified |
| 02:23:21 | 4df9841026ed | gpt-6.2-astra | unavailable | unverified |
| 02:24:24 | 0e34ec8c2557 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:26:21 | 6c3ce9e65e97 | gpt-6.2-astra | unavailable | unverified |
| 02:27:19 | edc3977219ea | gpt-6.2-astra | unavailable | unverified |
| 02:27:55 | fd92a2fc582a | gpt-6.2-astra | unavailable | unverified |
| 02:30:03 | b35f227ff94e | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:31:42 | 5ee8aa6a63e3 | gpt-6.2-astra | unavailable | unverified |
| 02:35:37 | d65ce4678908 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 02:35:47 | 04bfcc3374b2 | gpt-6.2-astra | unavailable | unverified |
| 02:35:50 | 3c015b5857e7 | gpt-6.2-astra | unavailable | unverified |
| 02:39:52 | d25e7c9fde41 | gpt-6.2-astra | unavailable | unverified |
| 02:39:53 | 22f2ff7e88a1 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 02:40:11 | 6f839fdcf564 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:40:22 | 467e874eb2c8 | gpt-6.2-astra | unavailable | unverified |
| 02:40:44 | 987c85102434 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 02:43:56 | 7480f916a71f | gpt-6.2-astra | unavailable | unverified |
| 02:47:34 | 0c302fdfd812 | gpt-6.2-astra | unavailable | unverified |
| 02:48:00 | 3390e1a450b6 | gpt-6.2-astra | unavailable | unverified |
| 02:52:06 | fb878b2f9f93 | gpt-6.2-astra | unavailable | unverified |
| 02:52:32 | 2e8e3f22e98e | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:52:48 | 8c5096cd9fbb | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 02:55:50 | 3752954e19df | gpt-6.2-astra | unavailable | unverified |
| 02:56:24 | 8b9004b81dbc | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 02:56:34 | fcaeffe03f3c | gpt-6.2-astra | unavailable | unverified |
| 02:56:36 | dd573ba37ce9 | gpt-6.2-astra | unavailable | unverified |
| 03:00:23 | c0c4801286ba | gpt-6.2-astra | unavailable | unverified |
| 03:00:41 | 3f32b7d33eba | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 03:04:32 | 21ea35211058 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 03:04:36 | 18d2f219fadb | gpt-6.2-astra | unavailable | unverified |
| 03:05:12 | c2dd16f2a4e0 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 03:09:08 | 51cee20b9a04 | gpt-6.2-astra | unavailable | unverified |
| 03:12:36 | e4ba5e67822e | gpt-6.2-astra | unavailable | unverified |
| 03:12:51 | a7afd9adba82 | gpt-6.2-astra | unavailable | unverified |
| 03:13:04 | a6e64705646d | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 03:13:33 | 3fe3f1ad5ae8 | gpt-6.2-astra | unavailable | unverified |
| 03:17:16 | adf6bd0a1bfd | gpt-6.2-astra | unavailable | unverified |
| 03:21:01 | cb503816e855 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 03:21:05 | 0c1287922f09 | gpt-6.2-astra | unavailable | unverified |
| 03:21:27 | 8819c6a2cfd6 | gpt-6.2-astra | unavailable | unverified |
| 03:24:58 | 15a15360a4c9 | gpt-6.2-astra | unavailable | unverified |
| 03:28:35 | 8e828d6b5f1d | gpt-6.2-astra | unavailable | unverified |
| 03:35:40 | f8b392c0eb7b | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 03:43:05 | 60427b4f33a0 | gpt-6.2-astra | unavailable | unverified |
| 03:45:32 | 21bb3446d193 | gpt-6.2-astra | unavailable | unverified |
| 03:46:32 | 5d37723dd112 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 03:51:11 | a579b77e106d | gpt-6.2-astra | unavailable | unverified |
| 03:57:30 | cbe94fb5bbd8 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 04:01:00 | 636ea0012dd4 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 04:15:37 | d840c62e300d | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 04:22:38 | 1875d85c0ccb | gpt-6.2-astra | unavailable | unverified |
| 04:26:42 | 35940df19c87 | gpt-6.2-astra | unavailable | unverified |
| 04:26:52 | 1f37fa6d3195 | gpt-6.2-astra | unavailable | unverified |
| 04:30:43 | 603f833e526e | gpt-6.2-astra | unavailable | unverified |
| 04:38:13 | 702b318654b7 | gpt-6.2-astra | unavailable | unverified |
| 04:38:16 | 327dfc9fffcd | gpt-6.2-astra | unavailable | unverified |
| 04:42:24 | 06450d8181c5 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 04:44:57 | 44deb23f2ca9 | gpt-6.2-astra | unavailable | unverified |
| 04:46:17 | 203857e5533f | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 04:49:10 | 32ac318424d5 | gpt-6.2-astra | unavailable | unverified |
| 04:50:00 | 43043b207af7 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 04:50:12 | 025c32e16ab7 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 04:51:22 | e5a222123d3a | gpt-6.2-astra | unavailable | unverified |
| 04:55:08 | d531938538c8 | gpt-6.2-astra | unavailable | unverified |
| 04:55:11 | dad3d142795c | gpt-6.2-astra | unavailable | unverified |
| 04:55:27 | ac253d18ecc8 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 04:55:47 | cce05d56f308 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 04:59:40 | d7b515b70c6a | gpt-6.2-astra | unavailable | unverified |
| 05:02:34 | 55b8a0afec28 | gpt-6.2-astra | unavailable | unverified |
| 05:03:51 | eb9c8f4b4c79 | gpt-6.2-astra | unavailable | unverified |
| 05:04:14 | eb729bd98610 | gpt-6.2-astra | unavailable | unverified |
| 05:04:19 | c6e0c3fa9cac | gpt-6.2-astra | unavailable | unverified |
| 05:04:41 | 275b4261c211 | gpt-6.2-astra | unavailable | unverified |
| 05:06:57 | d926719cf4a9 | gpt-6.2-astra | unavailable | unverified |
| 05:08:18 | f6398b88cb17 | gpt-6.2-astra | unavailable | unverified |
| 05:09:23 | 248747cdedfc | gpt-6.2-astra | unavailable | unverified |
| 05:11:45 | 532af2cd7ad5 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 05:12:40 | f522de108e9e | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 05:14:12 | f326c8d19ffc | gpt-6.2-astra | unavailable | unverified |
| 05:16:46 | 344c2fd2a24f | gpt-6.2-astra | unavailable | unverified |
| 05:17:08 | a0e9148cd194 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 05:17:25 | f6fc46cf3228 | gpt-6.2-astra | unavailable | unverified |
| 05:21:48 | 88bfc7d0e1da | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 05:21:54 | e10b25440284 | gpt-6.2-astra | unavailable | unverified |
| 05:22:17 | 2ca5baf0b6d0 | gpt-6.2-astra | unavailable | unverified |
| 05:29:09 | dab64de8cff1 | gpt-6.2-astra | deepseek | openai/gpt-6.2-astra |
| 05:32:56 | 4f6b5bdfb2d5 | gpt-6.2-astra | unavailable | unverified |
| 05:35:00 | e34a5abb9a96 | gpt-6.2-astra | unavailable | unverified |
| 05:35:51 | e8f505362d42 | gpt-6.2-astra | unavailable | unverified |
| 05:36:36 | f636ad281cfc | gpt-6.2-astra | unavailable | unverified |
| 05:49:15 | 215ce964efbb | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 06:16:43 | 6eb2692b8383 | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 06:17:09 | 4ffeca865145 | gpt-6.2-astra | unavailable | unverified |
| 06:19:54 | a286730be192 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 06:24:04 | 7d325312a7ab | gpt-6.2-astra | google | openai/gpt-6.2-astra |
| 06:26:10 | 93aaa51d83a9 | gpt-6.2-astra | unavailable | unverified |
| 06:32:51 | ef509e52366b | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 06:50:46 | e1fa96e415dc | anthropic/claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 06:51:01 | aa4f297d374a | openai/gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 06:53:47 | 481a1f28416a | openai/gpt-6.2-astra | unavailable | unverified |
| 06:54:39 | 968047f44b39 | anthropic/claude-opus-5-5 | unavailable | unverified |
| 07:00:48 | b1964ba18710 | openai/gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 07:02:33 | bd29309a254d | anthropic/claude-opus-5-5 | unavailable | unverified |
| 07:02:41 | 0ceb3627a456 | anthropic/claude-opus-5-5 | unavailable | unverified |
| 07:15:11 | 60e8be22f73b | openai/gpt-6.2-astra | unavailable | unverified |
| 07:15:19 | b939ae45c0b1 | anthropic/claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 07:18:47 | b8fda39aad44 | anthropic/claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 07:22:41 | d5377a729d43 | openai/gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 07:24:46 | aa4f297d374a | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 07:25:02 | b939ae45c0b1 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 07:25:11 | b1964ba18710 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 07:25:18 | b8fda39aad44 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 07:27:32 | 1b4c149fbf91 | claude-opus-5-5 | unavailable | unverified |
| 07:40:36 | 5148a63872af | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 07:40:47 | 14d6b6170b11 | claude-opus-5-5 | unavailable | unverified |
| 07:43:33 | bb1a8514011d | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 07:54:25 | e9d4ad7e4e3a | claude-opus-5-5 | unavailable | unverified |
| 07:54:26 | 912a014a9a34 | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 08:04:00 | bff97de02904 | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 08:20:55 | 300af4ae6cca | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 08:30:51 | fa826442b179 | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 08:38:57 | 5a00c0619696 | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 09:29:49 | d5377a729d43 | gpt-6.2-astra | cursor | claude-opus-5-5 |
| 09:29:56 | e1fa96e415dc | claude-opus-5-5 | openai | claude-opus-5-5 |
| 09:33:46 | 23b75c2f0f1f | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 09:40:16 | d5377a729d43 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 09:40:22 | e1fa96e415dc | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 09:44:26 | 4df8dd6bc34b | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 09:44:44 | 72d3bf6fde38 | gpt-6.2-astra | unavailable | unverified |
| 09:49:58 | 5ec93eb020fe | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 09:51:57 | ffe965273ea9 | gpt-6.2-astra | unavailable | unverified |
| 09:52:24 | d03d37a7d39a | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 09:56:08 | 6b12f7d9bea8 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 09:58:41 | 7816d0ef809f | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 09:59:57 | dfb68d21e4c1 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 10:00:14 | eaedf7499a9b | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 10:02:01 | b02cdc30ba91 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 10:03:47 | b967e17147ce | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 10:06:25 | 0a69ff730abf | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 10:10:00 | 29452355feb7 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 10:15:20 | f6449688d8d1 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 10:20:44 | edad66110877 | gpt-6.2-astra | cursor | openai/gpt-6.2-astra |
| 10:39:41 | 7719a9b97fc0 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 10:42:19 | 743824d98656 | claude-opus-5-5 | unavailable | unverified |
| 10:43:49 | ecc3a947c513 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 10:49:16 | ed5c017d43b5 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 10:49:23 | 1cfffeb99394 | gpt-6.2-astra | unavailable | unverified |
| 10:54:44 | 373525057313 | gpt-6.2-astra | unavailable | unverified |
| 11:17:30 | 6788023514df | gpt-6.2-astra | unavailable | unverified |
| 11:17:43 | 80107a09adde | gpt-6.2-astra | unavailable | unverified |
| 11:24:23 | 0da3dd7099a0 | gpt-6.2-astra | unavailable | unverified |
| 11:26:58 | 04cd92a802a7 | gpt-6.2-astra | unavailable | unverified |
| 11:39:31 | 17381d83b426 | gpt-6.2-astra | unavailable | unverified |
| 11:43:45 | a6b81b641204 | gpt-6.2-astra | unavailable | unverified |
| 11:43:53 | 6bb5ecca1c76 | gpt-6.2-astra | unavailable | unverified |
| 11:46:38 | c496b4eb6463 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 11:56:12 | b8c23d6125cf | gpt-6.2-astra | unavailable | unverified |
| 12:12:41 | fb05ed36c58f | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 12:12:56 | 6d043141b667 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 12:22:15 | a2a3c80410d9 | gpt-6.2-astra | unavailable | unverified |
| 12:29:34 | 90dc0394410e | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 12:35:58 | 0493ed2e3f9e | gpt-6.2-astra | unavailable | unverified |
| 12:57:29 | 17381d83b426 | gpt-6.2-astra | unavailable | unverified |
| 12:59:51 | a852369a3ade | claude-opus-5-5 | unavailable | unverified |
| 13:03:02 | b1527bf6a560 | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 13:03:34 | 5a3b69b4c659 | claude-opus-5-5 | unavailable | unverified |
| 13:03:50 | 6cde64488645 | claude-opus-5-5 | unavailable | unverified |
| 13:25:10 | 4278613c86dd | claude-opus-5-5 | openai | anthropic/claude-opus-5-5 |
| 13:41:44 | 4ce16dd95f50 | gpt-6.2-astra | unavailable | unverified |
| 13:43:07 | ee1e733512a4 | claude-opus-5-5 | unavailable | unverified |
| 13:44:10 | 4ce16dd95f50 | gpt-6.2-astra | unavailable | unverified |
| 13:55:27 | 88df07268951 | gpt-6.2-astra | unavailable | unverified |

## Scope of the test updates

A detached scratch checkout at `da749c97ced0d8b3f2994023b60bc65a7ccaf015` kept the routing implementation and restored only the nine files below from `021c59c1`. Running their unittest modules together produced `Ran 74 tests` and `FAILED (failures=17, errors=2)`. Every restored file failed at least one assertion. Running the same modules with the updated files produced `Ran 75 tests` and `OK`.

| Module under tests/ | Previous contract that conflicts with the ticket |
| --- | --- |
| `test_capacity_15_agents.py` | The catalog must contain fixed numeric limits and coordq must expose the cap predicate. |
| `test_coordinator_picks_model_proof.py` | Explicit launches wait at configured caps, and Anthropic is the only independent reviewer for an OpenAI builder. |
| `test_coordq_dynamic_load_proof.py` | The dispatcher defers when the fixture's static caps are reached. |
| `test_coordq_rate_limit.py` | A structured HTTP 429 without rate-limit prose leaves the provider available. |
| `test_gate_reviewer_astra.py` | Gate selection overrides the prereview vendor exclusion, and the cached and exhausted paths have no Neon route. |
| `test_gate_reviewer_quota.py` | Independent reviewer retry ends after the two Opus routes. |
| `test_models_block_provider.py` | Review membership and independent fallback exclude the new candidates. |
| `test_orb_amp_model_resolution_proof.py` | Amp launches wait at fixture caps even when a compatible route is available. |
| `test_reviewer_vendor_split.py` | The catalog has only two review vendors, so the prereview and gate reuse Anthropic for an OpenAI builder. |

The strict scope checker reads the ticket's allowlist. The PR rationale documents the updates for review, and the scope check continues to flag them while the ticket lists only the new proof module.
