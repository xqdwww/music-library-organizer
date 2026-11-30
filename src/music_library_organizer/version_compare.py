"""Read-only per-track audio quality and version comparison against a local library.

This module never modifies, copies, or deletes audio files. All recording comparisons
rely on metadata tags, version keywords, and duration deltas; they provide heuristic
review evidence and cannot cryptographically prove two files share the same master.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Any

from mutagen import File as MutagenFile

from .errors import OrganizerError

COMPARE_EXTS = frozenset({".flac", ".mp3", ".m4a", ".dsf", ".wav", ".alac", ".aiff", ".ogg"})
LOSSLESS_EXTS = frozenset({".flac", ".dsf", ".wav", ".alac", ".aiff"})

_VERSION_MARKER_RE = re.compile(
    r"\b(live|acoustic|unplugged|remix|demo|instrumental|karaoke|radio\s*edit|dub|mono|orchestral)\b|"
    r"(现场|演唱會|演唱会|伴奏|纯音乐|重混)",
    re.I,
)
_BRACKET_RE = re.compile(r"\([^)]*\)|\[[^\]]*\]|（[^）]*）|【[^】]*】")

VERIFICATION_BOUNDARY = (
    "Metadata, codec, and duration comparisons are heuristic review evidence only "
    "and cannot prove two audio files originate from the same master recording."
)


def _norm_key(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    s = "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")
    s = _BRACKET_RE.sub("", s)
    return re.sub(r"[\W_]+", "", s)


def _version_markers(title: str, album: str) -> frozenset[str]:
    found: set[str] = set()
    for match in _VERSION_MARKER_RE.finditer(f"{title} {album}"):
        token = match.group(0).lower().strip()
        if token in {"现场", "演唱會", "演唱会", "unplugged"}:
            token = "live"
        elif token in {"伴奏", "纯音乐", "karaoke"}:
            token = "instrumental"
        elif token == "重混":
            token = "remix"
        found.add(token)
    return frozenset(found)


def _quality_tier(
    codec: str,
    lossless: bool,
    bits: int | None,
    sample_rate: int | None,
    bitrate_kbps: int | None,
) -> tuple[int, str]:
    if lossless:
        if codec == "DSD" or (bits and bits >= 24) or (sample_rate and sample_rate > 48000):
            return 5, "Hi-Res Lossless"
        return 4, "CD Lossless"
    br = bitrate_kbps or 0
    if br >= 256:
        return 3, "High Lossy"
    if br >= 160:
        return 2, "Standard Lossy"
    return 1, "Low Lossy"


def inspect_audio_track(path: Path, *, root: Path | None = None) -> dict[str, Any]:
    """Read-only audio forensics and basic tags for a single track."""
    resolved = path.expanduser().resolve()
    ext = resolved.suffix.lower()
    if ext not in COMPARE_EXTS or not resolved.is_file() or resolved.is_symlink():
        raise OrganizerError(f"unsupported or non-regular audio file: {path.name}")

    codec = ext.lstrip(".").upper()
    lossless = ext in LOSSLESS_EXTS
    bits: int | None = None
    sample_rate: int | None = None
    bitrate_kbps: int | None = None
    duration_sec = 0.0
    title = re.sub(r"^\d{1,3}[\s._-]+", "", resolved.stem).strip() or resolved.stem
    artist = ""
    album = resolved.parent.name

    try:
        mf_raw = MutagenFile(resolved)
        if mf_raw is not None and getattr(mf_raw, "info", None) is not None:
            mi = mf_raw.info
            duration_sec = round(float(getattr(mi, "length", 0.0) or 0.0), 2)
            sr = getattr(mi, "sample_rate", None)
            if sr:
                sample_rate = int(sr)
            bp = getattr(mi, "bits_per_sample", None)
            if bp:
                bits = int(bp)
            br = getattr(mi, "bitrate", None)
            if br:
                bitrate_kbps = int(round(float(br) / 1000.0))
            if ext == ".dsf":
                codec = "DSD"
                bits = 1
                lossless = True
            elif ext == ".m4a":
                c_name = str(getattr(mi, "codec", "") or "").lower()
                if "alac" in c_name:
                    codec = "ALAC"
                    lossless = True
                else:
                    codec = "AAC"
                    lossless = False
    except Exception:
        pass

    try:
        mf_easy = MutagenFile(resolved, easy=True)
        if mf_easy is not None and getattr(mf_easy, "tags", None):
            tags = mf_easy.tags
            if tags.get("title"):
                title = str(tags["title"][0]).strip() or title
            art_val = tags.get("artist") or tags.get("albumartist")
            if art_val:
                artist = str(art_val[0]).strip()
            if tags.get("album"):
                album = str(tags["album"][0]).strip() or album
    except Exception:
        pass

    tier_rank, tier_label = _quality_tier(codec, lossless, bits, sample_rate, bitrate_kbps)
    readable = duration_sec > 0
    if not readable:
        lossless, tier_rank, tier_label = False, 0, "Unreadable"
    rel = str(resolved.relative_to(root.resolve())) if root else resolved.name
    return {
        "rel_path": rel,
        "readable": readable,
        "title": title,
        "artist": artist,
        "album": album,
        "norm_title": _norm_key(title),
        "norm_artist": _norm_key(artist),
        "codec": codec,
        "lossless": lossless,
        "bits": bits,
        "sample_rate": sample_rate,
        "bitrate_kbps": bitrate_kbps,
        "duration_sec": duration_sec,
        "tier_rank": tier_rank,
        "tier_label": tier_label,
        "version_markers": sorted(_version_markers(title, album)),
    }


def _scan_tracks(directory: Path) -> list[dict[str, Any]]:
    resolved = directory.expanduser().resolve()
    if not resolved.is_dir():
        raise OrganizerError(f"not a directory: {directory}")
    tracks: list[dict[str, Any]] = []
    for cur, dirs, files in os.walk(resolved):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fp = Path(cur) / fname
            if fp.is_symlink() or fp.suffix.lower() not in COMPARE_EXTS:
                continue
            tracks.append(inspect_audio_track(fp, root=resolved))
    return tracks


def compare_candidate_against_library(
    candidate_dir: Path,
    library_root: Path,
    *,
    duration_tolerance_sec: float = 4.0,
) -> dict[str, Any]:
    """Read-only per-track quality and version comparison of ``candidate_dir`` vs ``library_root``."""
    candidates = _scan_tracks(candidate_dir)
    library_tracks = _scan_tracks(library_root)

    by_title: dict[str, list[dict[str, Any]]] = {}
    for row in library_tracks:
        if row["norm_title"]:
            by_title.setdefault(row["norm_title"], []).append(row)

    results: list[dict[str, Any]] = []
    counts = {
        "same_recording_candidate": 0,
        "lossless_upgrade_candidate": 0,
        "possible_different_version": 0,
        "missing_in_library": 0,
    }

    for cand in candidates:
        pool = by_title.get(cand["norm_title"], [])
        artist_matched = []
        for lib in pool:
            ca, la = cand["norm_artist"], lib["norm_artist"]
            if ca and la and not (ca == la or ca in la or la in ca):
                continue
            artist_matched.append(lib)

        if not cand["readable"] or (artist_matched and not any(row["readable"] for row in artist_matched)):
            counts["needs_inspection"] = counts.get("needs_inspection", 0) + 1
            results.append({
                "candidate": cand, "status": "needs_inspection", "matched_library_track": None,
                "duration_delta_sec": None, "evidence": "Audio duration could not be verified.",
            })
            continue

        artist_matched = [row for row in artist_matched if row["readable"]]
        if not artist_matched:
            counts["missing_in_library"] += 1
            results.append(
                {
                    "candidate": cand,
                    "status": "missing_in_library",
                    "matched_library_track": None,
                    "duration_delta_sec": None,
                    "evidence": "No matching track title/artist found in library.",
                }
            )
            continue

        # Pick closest duration match (breaking ties by highest existing quality tier)
        best = min(
            artist_matched,
            key=lambda lib: (abs(cand["duration_sec"] - lib["duration_sec"]), -lib["tier_rank"]),
        )
        delta = round(abs(cand["duration_sec"] - best["duration_sec"]), 2)
        markers_match = set(cand["version_markers"]) == set(best["version_markers"])

        if not markers_match or (
            cand["duration_sec"] > 0 and best["duration_sec"] > 0 and delta > duration_tolerance_sec
        ):
            status = "possible_different_version"
            reason = (
                f"Version markers differ ({cand['version_markers']} vs {best['version_markers']})"
                if not markers_match
                else f"Duration differs by {delta}s (> {duration_tolerance_sec}s tolerance)"
            )
        elif cand["tier_rank"] > best["tier_rank"]:
            status = "lossless_upgrade_candidate"
            reason = (
                f"Candidate ({cand['tier_label']}, {cand['codec']}) outranks library "
                f"({best['tier_label']}, {best['codec']}) with {delta}s duration delta."
            )
        else:
            status = "same_recording_candidate"
            reason = (
                f"Title/artist matched within {delta}s; library already holds "
                f"{best['tier_label']} ({best['codec']})."
            )

        counts[status] += 1
        results.append(
            {
                "candidate": cand,
                "status": status,
                "matched_library_track": {
                    "rel_path": best["rel_path"],
                    "title": best["title"],
                    "artist": best["artist"],
                    "album": best["album"],
                    "codec": best["codec"],
                    "tier_label": best["tier_label"],
                    "duration_sec": best["duration_sec"],
                },
                "duration_delta_sec": delta,
                "evidence": reason,
            }
        )

    return {
        "schema_version": 1,
        "read_only": True,
        "verification_boundary": VERIFICATION_BOUNDARY,
        "candidate_count": len(candidates),
        "library_count": len(library_tracks),
        "summary": counts,
        "tracks": results,
    }
