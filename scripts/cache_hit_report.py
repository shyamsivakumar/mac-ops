#!/usr/bin/env python3
"""Report cache shares from pi session usage records without modifying them."""
import argparse
import datetime as dt
import json
import statistics
import sys
from pathlib import Path


def instant(value):
    parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timestamps must include a timezone')
    return parsed


def report(paths, start, cutoff, end, limit=10):
    rows = {'before': [], 'after': []}
    skipped = 0
    seen = set()
    for path in paths:
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if identity in seen:
            continue
        seen.add(identity)
        with open(path, encoding='utf-8') as source:
            for line in source:
                try:
                    entry = json.loads(line)
                    message = entry.get('message', {})
                    if not isinstance(message, dict) or message.get('role') != 'assistant':
                        continue
                    timestamp = instant(entry['timestamp'])
                    if not start <= timestamp < end:
                        continue
                    usage = message.get('usage')
                    if not isinstance(usage, dict):
                        skipped += 1
                        continue
                    tokens, cached = usage.get('input'), usage.get('cacheRead')
                    if (type(tokens) is not int or type(cached) is not int or
                            tokens < 0 or cached < 0 or tokens + cached == 0):
                        skipped += 1
                        continue
                    group = 'before' if timestamp < cutoff else 'after'
                    rows[group].append((timestamp, tokens, cached, cached / (tokens + cached)))
                except (ValueError, KeyError, TypeError, AttributeError):
                    skipped += 1
    for group in rows:
        rows[group] = sorted(rows[group])[:limit]
    return rows, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', type=Path)
    parser.add_argument('--start', required=True)
    parser.add_argument('--cutoff', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--limit', type=int, default=10)
    args = parser.parse_args()
    try:
        start, cutoff, end = map(instant, (args.start, args.cutoff, args.end))
        if not start < cutoff < end or args.limit < 1:
            raise ValueError('require start < cutoff < end and a positive limit')
        rows, skipped = report(args.paths, start, cutoff, end, args.limit)
    except (OSError, ValueError) as error:
        print('error: {}'.format(error), file=sys.stderr)
        return 1
    for group, turns in rows.items():
        print('{}: {} turns'.format(group, len(turns)))
        for timestamp, tokens, cached, share in turns:
            print('{} input={} cached={} share={:.6%}'.format(timestamp.isoformat(), tokens, cached, share))
        if turns:
            print('median={:.6%}'.format(statistics.median(row[3] for row in turns)))
        else:
            print('median=UNVERIFIED (no valid turns)')
        if len(turns) < args.limit:
            print('UNVERIFIED (fewer than {} turns)'.format(args.limit))
    print('skipped={}'.format(skipped))
    return 0


if __name__ == '__main__':
    sys.exit(main())
