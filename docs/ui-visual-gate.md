# Layer 3 Multimodal UI Visual Gate (`type:ui`)

This document defines the Layer 3 visual evidence contract for `type:ui` PRs.
It pairs SHA-pinned screenshot manifests (`scripts/ui_evidence.py`) with an
independent multimodal reviewer verdict (`UI_VISUAL: PASS|FAIL <head>`).

## Flow

1. **Builder capture**: On the PR branch head, the standard web capture step for
   `type:ui` PRs uses Playwright headless Chromium to capture full-page PNGs
   (default `1280x800` and `390x844`), fail closed on HTTP `>= 400`, record
   `console_errors` / `page_errors`, and write the SHA-pinned `manifest.json`:

   ```sh
   python3 scripts/ui_evidence.py capture \
     --url http://127.0.0.1:3000/ \
     --dir evidence/<KEY>/ui \
     --repo <owner/repo> \
     --head <40-hex-head>
   ```

   Optional flags: `--viewports 1280x800,390x844`, `--route /`, `--wait-ms 250`.
   For pre-captured PNG, JPEG, or WebP files, `record` remains supported:

   ```sh
   python3 scripts/ui_evidence.py record \
     --dir evidence/<KEY>/ui \
     --repo <owner/repo> \
     --head <40-hex-head> \
     --shot home.png:1280x800:/
   ```

2. **Manifest verification**: The independent multimodal reviewer first runs
   `scripts/ui_evidence.py verify` against the target PR head:

   ```sh
   python3 scripts/ui_evidence.py verify \
     --dir evidence/MO-<issue>/ui \
     --repo <owner/repo> \
     --head <40-hex-head>
   ```

   `verify` fails closed on missing/malformed `manifest.json`, head or repo
   mismatch, insufficient screenshots, path traversal (`..` or symlink escape),
   invalid image magic bytes, or byte-size / SHA-256 mismatch.

3. **Visual inspection & verdict**: After `UI_EVIDENCE: PASS <head>` succeeds,
   the reviewer visually inspects the verified PNG/JPEG/WebP files for layout,
   overlap, contrast, clipping, and state regressions, then emits outside code
   fences:

   - `UI_VISUAL: PASS <head>` on pass, or
   - `UI_VISUAL: FAIL <head>` with concrete findings on failure.

## Invalidation & Enabled Repos

- **Head & tamper invalidation**: Pushing a new commit changes `<head>` and
  invalidates both `manifest.json` (`head != expected_head`) and any prior
  `UI_VISUAL: PASS <old_head>` line. Modifying any image byte fails SHA-256 /
  size verification.
- **Enabled repositories**: `uiVisualGate: true` is enabled in
  [coordinator/config/tickets.json](../coordinator/config/tickets.json) for the
  7 UI repositories (`strategy-replay-workbench`, `scripture-scroll`, `CineJar`,
  `openscan`, `recoup`, `catalouge`, `tunerise`). On those repos, `type:ui`
  tickets require `UI_VISUAL: PASS <head>` in `coordinator/v2/gate.py`, `fix.py`,
  `land.py`, `tick.py`, and `ticket gate` briefs; non-UI tickets and non-UI repos
  keep `ui_visual=False`. Even when `ui_visual=False`, an explicit
  `UI_VISUAL: FAIL <head>` still triggers `CONFLICT`/`FAIL`.
