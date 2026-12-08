#!/usr/bin/env python3
"""Record and verify SHA-pinned UI screenshot evidence manifests."""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping, Sequence
import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

_SHA_RE, _HEX64_RE = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[0-9a-f]{64}$")


def is_valid_image_bytes(data: bytes) -> bool:
    if not isinstance(data, (bytes, bytearray)) or not data:
        return False
    return data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
        len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    )


def _safe_target(root: Path, rel: str) -> Path | None:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return None
    resolved = (root / rel).resolve()
    return resolved if root in resolved.parents else None


def _unpack_entry(entry: Any) -> tuple[str, str, str]:
    if isinstance(entry, Mapping):
        rel, vp, route = entry.get("path"), entry.get("viewport"), entry.get("route")
    elif isinstance(entry, Sequence) and not isinstance(entry, (str, bytes)) and len(entry) == 3:
        rel, vp, route = entry
    else:
        raise ValueError("entry must be (path, viewport, route) or mapping")
    if not all(isinstance(v, str) and v for v in (rel, vp, route)):
        raise ValueError("entry path, viewport, and route must be non-empty strings")
    return rel, vp, route


def record_manifest(ui_dir: str | Path, *, repo: str, head: str, entries: Iterable[Any]) -> dict[str, Any]:
    if not isinstance(repo, str) or not repo.strip(): raise ValueError("invalid repo")
    if not isinstance(head, str) or not _SHA_RE.fullmatch(head): raise ValueError("invalid head sha")
    root = Path(ui_dir).resolve()
    if not root.is_dir(): raise ValueError(f"ui_dir does not exist: {ui_dir}")
    shots: list[dict[str, Any]] = []
    for entry in entries:
        rel, vp, route = _unpack_entry(entry)
        target = _safe_target(root, rel)
        if target is None: raise ValueError(f"path escapes ui_dir: {rel}")
        if not target.is_file(): raise ValueError(f"missing screenshot: {rel}")
        raw = target.read_bytes()
        if not is_valid_image_bytes(raw): raise ValueError(f"invalid image header: {rel}")
        shots.append({"path": Path(rel).as_posix(), "route": route, "viewport": vp, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
    if not shots: raise ValueError("at least one screenshot is required")
    manifest: dict[str, Any] = {
        "schema_version": 1, "repo": repo, "head": head,
        "captured_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "screenshots": shots,
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify_manifest(ui_dir: str | Path, *, expected_head: str, expected_repo: str | None = None, min_screenshots: int = 1) -> tuple[bool, list[str]]:
    if not isinstance(expected_head, str) or not _SHA_RE.fullmatch(expected_head): return False, ["invalid expected_head"]
    if min_screenshots < 1: return False, ["min_screenshots must be >= 1"]
    root = Path(ui_dir).resolve()
    mpath = root / "manifest.json"
    if not root.is_dir() or not mpath.is_file() or root not in mpath.resolve().parents: return False, ["missing manifest.json"]
    try: data = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError): return False, ["malformed manifest.json"]
    if not isinstance(data, dict) or data.get("schema_version") != 1: return False, ["malformed manifest schema"]
    errors: list[str] = []
    if data.get("head") != expected_head: errors.append(f"head mismatch: expected {expected_head}, got {data.get('head')!r}")
    if expected_repo is not None and data.get("repo") != expected_repo: errors.append(f"repo mismatch: expected {expected_repo!r}, got {data.get('repo')!r}")
    shots = data.get("screenshots")
    if not isinstance(shots, list): return False, [*errors, "malformed screenshots list"]
    if len(shots) < min_screenshots: errors.append(f"too few screenshots: {len(shots)} < {min_screenshots}")
    for idx, item in enumerate(shots):
        if not isinstance(item, dict): errors.append(f"screenshot[{idx}] malformed"); continue
        rel, route, vp, digest, nbytes = item.get("path"), item.get("route"), item.get("viewport"), item.get("sha256"), item.get("bytes")
        if not all(isinstance(v, str) and v for v in (rel, route, vp, digest)) or not _HEX64_RE.fullmatch(digest) or not isinstance(nbytes, int) or isinstance(nbytes, bool) or nbytes < 1:
            errors.append(f"screenshot[{idx}] malformed"); continue
        target = _safe_target(root, rel)
        if target is None: errors.append(f"path escapes ui_dir: {rel}"); continue
        if not target.is_file(): errors.append(f"missing screenshot: {rel}"); continue
        try: raw = target.read_bytes()
        except OSError: errors.append(f"unreadable screenshot: {rel}"); continue
        if not is_valid_image_bytes(raw): errors.append(f"invalid image header: {rel}"); continue
        if len(raw) != nbytes: errors.append(f"byte size mismatch: {rel}")
        if hashlib.sha256(raw).hexdigest() != digest: errors.append(f"sha256 mismatch: {rel}")
    return (not errors), errors


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Record and verify UI screenshot evidence.")
    sub = p.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("record")
    for flag in ("--dir", "--repo", "--head"): rec.add_argument(flag, required=True)
    rec.add_argument("--shot", action="append", required=True, help="path:viewport:route")
    ver = sub.add_parser("verify")
    for flag in ("--dir", "--head"): ver.add_argument(flag, required=True)
    ver.add_argument("--repo")
    ver.add_argument("--min-screenshots", type=int, default=1)
    args = p.parse_args(argv)
    if args.cmd == "record":
        try:
            entries = [tuple(s.split(":", 2)) for s in args.shot]
            if any(len(e) != 3 or not all(e) for e in entries): raise ValueError("each --shot must be path:viewport:route")
            manifest = record_manifest(args.dir, repo=args.repo, head=args.head, entries=entries)
        except (OSError, ValueError) as exc:
            print(f"UI_EVIDENCE: FAIL {str(exc).splitlines()[0]}", file=sys.stderr); return 1
        print(f"UI_EVIDENCE: RECORDED {manifest['head']} ({len(manifest['screenshots'])} screenshots)")
        return 0
    ok, errors = verify_manifest(args.dir, expected_head=args.head, expected_repo=args.repo, min_screenshots=args.min_screenshots)
    if ok:
        count = len(json.loads((Path(args.dir) / "manifest.json").read_text(encoding="utf-8"))["screenshots"])
        print(f"UI_EVIDENCE: PASS {args.head} ({count} screenshots)")
        return 0
    print(f"UI_EVIDENCE: FAIL {args.head}: {'; '.join(errors)}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
