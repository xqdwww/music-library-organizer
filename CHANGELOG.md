# Changelog

## 1.0.0 · 2026-11-30

First stable release of the organizer and local review tools.

- Tag and lyric edits stage changes, save a byte-for-byte original, and record its checksum before replacing audio. Rollback verifies the current file and restores the original bytes.
- Track comparisons report unreadable files so damaged audio cannot become an upgrade candidate.
- On first use, the review page explains how to enable a personal policy and keeps existing batch history available. Filters and selection controls appear when candidates exist.
- Added an illustrated English introduction and a Chinese quick start.

## 0.3.0 - 2026-11-29

- Add `music-organizer tags` (`plan` / `apply` / `rollback`) for canonical 41-genre normalization (preserving `Singer/Songwriter` and ID3v2.3 `"; "` multi-genre serialization) and rogue-tag purging with SHA-256 verified JSONL rollback.
- Add `music-organizer lrc` (`normalize` / `embed` / `extract`) providing pure functional, encoding-aware, round-trip reversible LRC conversion and embedded lyrics workflows.
- Add `music-organizer compare` for strictly read-only per-track audio quality tier and heuristic version comparison against an existing library root.
- Pin GitHub Actions checkout and Python setup steps to verified commits and add monthly Dependabot maintenance.

## 0.2.0 - 2026-07-19

- Add the read-only Personal Library Curator with Apple library imports, optional
  NetEase community signals, collector protection, and conservative duplicate grouping.
- Add a non-destructive curator review UI with personal-value and library-category filters.
- Add a read-only personal library calibration mode with reproducible stratified samples.
- Add independent human decisions, match/rating feedback, threshold analysis, and a disabled policy template.
- Add a calibration-only local UI with no quarantine or purge endpoints.
- Add public album rating adapters with reproducible local caches.
- Add controlled release-group matching and transparent `music_score` aggregation.
- Add integrated local candidate review control with protection and explicit selections.
- Add hashed quarantine plans, verified moves, batch rollback, and separately confirmed purge.
- Harden loopback review controls, signed cleanup-plan handling, bounded network responses, and no-overwrite quarantine moves.
- Limit professional evidence to licensed open government data and enforce Discogs attribution and six-hour cache expiry.

## 0.1.0 - 2026-07-16

- Add local MP3, FLAC, and M4A metadata scanning.
- Add deterministic JSON planning with JSON/CSV metadata overrides.
- Add dry-run-by-default transactional copying with conflict and path checks.
- Add local JPEG/PNG artwork embedding and extraction.
