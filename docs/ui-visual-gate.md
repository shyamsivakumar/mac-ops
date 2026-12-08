# Layer 3 Multimodal UI Visual Gate (`type:ui`)

This document defines the Layer 3 visual evidence contract for `type:ui` PRs.
It pairs SHA-pinned screenshot manifests (`scripts/ui_evidence.py`) with an
independent multimodal reviewer verdict (`UI_VISUAL: PASS|FAIL <head>`).

## Flow

1. **Builder capture**: On the PR branch head, the builder captures UI
   screenshots (PNG, JPEG, or WebP) into a bounded evidence directory and
   records a SHA-pinned `manifest.json`:

   ```sh
   python3 scripts/ui_evidence.py record \
     --dir evidence/MO-<issue>/ui \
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

## Invalidation & Opt-In Status

- **Head & tamper invalidation**: Pushing a new commit changes `<head>` and
  invalidates both `manifest.json` (`head != expected_head`) and any prior
  `UI_VISUAL: PASS <old_head>` line. Modifying any image byte fails SHA-256 /
  size verification.
- **Opt-in status**: `coordinator/v2/gate.py` defaults to `ui_visual=False` so
  non-UI PRs and existing replay proofs behave identically. Callers handling
  `type:ui` PRs opt in via `parse_reply(..., ui_visual=True)` or
  `decide(..., ui_visual=True)`. Even when `ui_visual=False`, an explicit
  `UI_VISUAL: FAIL <head>` still triggers `CONFLICT`/`FAIL`.
