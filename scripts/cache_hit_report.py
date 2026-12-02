#!/usr/bin/env python3
"""Report cache shares from pi session usage records without modifying them."""
import argparse
import datetime as dt
import json
import os
import re
import statistics
import sys
from pathlib import Path


METADATA = {
    'timestamp': 'string',
    'message': {'role': 'string', 'usage': {'input': 'number', 'cacheRead': 'number'}},
}
JSON_TOKEN = re.compile(
    rb'(?P<space>[ \t\r\n]+)'
    rb'|(?P<string>"[^"\\\x00-\x1f]*(?:\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})[^"\\\x00-\x1f]*)*")'
    rb'|(?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)'
    rb'|(?P<literal>true|false|null)'
    rb'|(?P<object_start>{)|(?P<object_end>})|(?P<array_start>\[)|(?P<array_end>\])'
    rb'|(?P<colon>:)|(?P<comma>,)|(?P<invalid>.)'
)


def usage_metadata(line):
    tokens = (match for match in JSON_TOKEN.finditer(line) if match.lastgroup != 'space')
    token = next(tokens, None)

    def accept(kind):
        nonlocal token
        if token is not None and token.lastgroup == kind:
            matched = token
            token = next(tokens, None)
            return matched
        return None

    def value(selection):
        if accept('object_start'):
            fields = selection if isinstance(selection, dict) else {}
            result = {}
            if not accept('object_end'):
                while True:
                    key_token = accept('string')
                    if key_token is None or not accept('colon'):
                        raise ValueError('invalid JSON object')
                    key = json.loads(key_token[0]) if fields else None
                    item = value(fields.get(key))
                    if key in fields:
                        result[key] = item
                    if accept('object_end'):
                        break
                    if not accept('comma'):
                        raise ValueError('invalid JSON object')
            return result if fields else None
        if accept('array_start'):
            if not accept('array_end'):
                while True:
                    value(None)
                    if accept('array_end'):
                        break
                    if not accept('comma'):
                        raise ValueError('invalid JSON array')
            return None
        scalar = accept('string') or accept('number') or accept('literal')
        if scalar is None:
            raise ValueError('invalid JSON value')
        return json.loads(scalar[0]) if scalar.lastgroup == selection else None

    entry = value(METADATA)
    if token is not None or not isinstance(entry, dict):
        raise ValueError('invalid JSON record')
    return entry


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
        with open(path, 'rb') as source:
            stat = os.fstat(source.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            for line in source:
                try:
                    entry = usage_metadata(line)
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
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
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
