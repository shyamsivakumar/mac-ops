# Coordinator cache shares

The long-running Coordinator session spans the cutoff. The first 10 valid assistant usage records in each 24-hour window are shown. The cutoff is 05:20 Europe/Istanbul, or 02:20 UTC. This is a descriptive sample, not a causal estimate. The requested formula excludes cacheWrite tokens.

Command:

```sh
python3 scripts/cache_hit_report.py --start 2026-12-01T02:20:00Z --cutoff 2026-12-02T02:20:00Z --end 2026-12-03T02:20:00Z /Users/shyamsivakumar/.pi/agent-coordinator/sessions/--Users-shyamsivakumar-Code-coordinator--/2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl
```

Output:

```text
before: 10 turns
2026-12-01T02:48:50.580000+00:00 input=4 cached=742538 share=99.999461%
2026-12-01T02:49:19.253000+00:00 input=2 cached=742977 share=99.999731%
2026-12-01T02:49:29.871000+00:00 input=2 cached=744609 share=99.999731%
2026-12-01T02:49:48.093000+00:00 input=2 cached=746429 share=99.999732%
2026-12-01T02:49:59.096000+00:00 input=2 cached=747353 share=99.999732%
2026-12-01T02:51:09.309000+00:00 input=4 cached=749200 share=99.999466%
2026-12-01T02:51:13.160000+00:00 input=4 cached=749963 share=99.999467%
2026-12-01T02:51:27.824000+00:00 input=4 cached=750414 share=99.999467%
2026-12-01T02:51:33.420000+00:00 input=2 cached=750796 share=99.999734%
2026-12-01T03:21:52.787000+00:00 input=4 cached=752280 share=99.999468%
median=99.999600%
after: 10 turns
2026-12-02T02:29:09.242000+00:00 input=4 cached=351577 share=99.998862%
2026-12-02T02:30:23.249000+00:00 input=4 cached=351783 share=99.998863%
2026-12-02T02:30:28.197000+00:00 input=4 cached=352139 share=99.998864%
2026-12-02T02:30:49.874000+00:00 input=2 cached=352311 share=99.999432%
2026-12-02T02:30:54.161000+00:00 input=2 cached=353246 share=99.999434%
2026-12-02T02:31:26.985000+00:00 input=2 cached=354698 share=99.999436%
2026-12-02T02:31:31.449000+00:00 input=4 cached=355209 share=99.998874%
2026-12-02T02:31:51.157000+00:00 input=2 cached=355565 share=99.999438%
2026-12-02T02:31:54.238000+00:00 input=2 cached=356469 share=99.999439%
2026-12-02T02:32:05.341000+00:00 input=2 cached=356862 share=99.999440%
median=99.999433%
skipped=14
```
