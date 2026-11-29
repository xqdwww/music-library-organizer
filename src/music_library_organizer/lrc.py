"""Pure functional, reversible LRC parser/formatter and embedded lyrics helpers.

Core conversion functions (``decode_lrc_bytes``, ``parse_lrc``, ``format_lrc``,
``convert_lrc_bytes``) perform zero filesystem I/O and are deterministic:
``parse_lrc(format_lrc(parse_lrc(text))) == parse_lrc(text)``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mutagen.dsf import DSF
from mutagen.flac import FLAC
from mutagen.id3 import ID3, USLT, ID3NoHeaderError
from mutagen.mp4 import MP4

from .errors import OrganizerError
from .media import sha256

_TS_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")
_META_RE = re.compile(r"^\[([a-zA-Z]{2,8}):(.*)\]$")
_OFFSET_RE = re.compile(r"^\s*\[offset:\s*([+-]?\d+)\s*\]\s*$", re.I)
_AD_RE = re.compile(r"\[Add by Kebot\.me\]|kebot\.me|www\.lrcgc\.com", re.I)
_CORRUPT_RE = re.compile(
    r"<\?xml|<result\b|errcode=|errmsg=|<html\b|<!doctype|404\s+not\s+found|502\s+bad\s+gateway",
    re.I,
)
_SUPPORTED_LYRICS_EXTS = frozenset({".flac", ".mp3", ".m4a", ".dsf"})


@dataclass(frozen=True)
class LrcLine:
    time_seconds: float | None
    text: str
    translation: str | None = None


@dataclass(frozen=True)
class LrcDocument:
    synced: bool
    metadata: dict[str, str]
    lines: tuple[LrcLine, ...]


def decode_lrc_bytes(raw: bytes) -> tuple[str, str]:
    """Pure decoder detecting UTF-8-SIG, UTF-8, UTF-16, and GB18030 cleanly."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def _split_inline_bilingual(text: str) -> tuple[str, str | None]:
    match = re.match(r"^(.+?)\s*（([^（）]{2,})）\s*$", text)
    if not match:
        return text, None
    orig, zh = match.group(1).strip(), match.group(2).strip()
    zh_han = len(re.findall(r"[\u4e00-\u9fff]", zh))
    if zh_han < 2:
        return text, None
    orig_han = len(re.findall(r"[\u4e00-\u9fff]", orig))
    orig_foreign = len(re.findall(r"[A-Za-z\u00c0-\u024f\u3040-\u30ff\uac00-\ud7af]", orig))
    if orig_foreign >= 3 and orig_han <= max(2, orig_foreign // 4):
        return orig, zh
    return text, None


def _is_bilingual_pair(first: str, second: str) -> bool:
    a, b = first.strip(), second.strip()
    if not a or not b or a == b:
        return False
    a_han = len(re.findall(r"[\u4e00-\u9fff]", a))
    b_han = len(re.findall(r"[\u4e00-\u9fff]", b))
    a_foreign = len(re.findall(r"[A-Za-z\u00c0-\u024f\u3040-\u30ff\uac00-\ud7af]", a))
    b_foreign = len(re.findall(r"[A-Za-z\u00c0-\u024f\u3040-\u30ff\uac00-\ud7af]", b))
    if a_foreign >= 2 and b_han >= 2 and b_han >= b_foreign:
        return True
    if a_han >= 2 and a_han >= a_foreign and b_foreign >= 3 and b_han <= max(1, b_foreign // 4):
        return True
    return False


def parse_lrc(raw_text: str) -> LrcDocument:
    """Pure LRC parser supporting timestamps, offsets, bilingual pairs, and corrupt rejection."""
    if not raw_text or not raw_text.strip() or _CORRUPT_RE.search(raw_text):
        return LrcDocument(synced=False, metadata={}, lines=())

    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    offset_ms = 0
    metadata: dict[str, str] = {}
    for ln in normalized.split("\n"):
        mo = _OFFSET_RE.match(ln)
        if mo:
            offset_ms = int(mo.group(1))

    raw_timed: list[tuple[float, str, str | None]] = []
    plain_lines: list[LrcLine] = []

    for ln in normalized.split("\n"):
        s = ln.strip()
        if not s or _AD_RE.search(s):
            continue
        matches = list(_TS_RE.finditer(s))
        if matches:
            lyric = _TS_RE.sub("", s).strip()
            if not lyric:
                continue
            orig, trans = _split_inline_bilingual(lyric)
            for m in matches:
                mm = int(m.group(1))
                ss = int(m.group(2))
                frac = (m.group(3) or "0").ljust(3, "0")[:3]
                t_val = round(max(0.0, mm * 60 + ss + int(frac) / 1000.0 - offset_ms / 1000.0), 2)
                raw_timed.append((t_val, orig, trans))
            continue
        meta_m = _META_RE.match(s)
        if meta_m:
            tag_k = meta_m.group(1).lower()
            tag_v = meta_m.group(2).strip()
            if tag_k != "offset" and tag_v:
                metadata[tag_k] = tag_v
            continue
        orig, trans = _split_inline_bilingual(s)
        plain_lines.append(LrcLine(time_seconds=None, text=orig, translation=trans))

    if raw_timed:
        raw_timed.sort(key=lambda row: row[0])
        merged: list[LrcLine] = []
        for t_val, text, trans in raw_timed:
            if (
                merged
                and merged[-1].time_seconds is not None
                and abs(merged[-1].time_seconds - t_val) < 0.02
                and merged[-1].translation is None
                and trans is None
                and _is_bilingual_pair(merged[-1].text, text)
            ):
                merged[-1] = LrcLine(
                    time_seconds=merged[-1].time_seconds,
                    text=merged[-1].text,
                    translation=text,
                )
            else:
                merged.append(LrcLine(time_seconds=t_val, text=text, translation=trans))
        return LrcDocument(synced=True, metadata=metadata, lines=tuple(merged))

    return LrcDocument(synced=False, metadata=metadata, lines=tuple(plain_lines))


def _format_timestamp(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    mins, rem_cs = divmod(total_cs, 6000)
    secs, cs = divmod(rem_cs, 100)
    return f"[{mins:02d}:{secs:02d}.{cs:02d}]"


def format_lrc(doc: LrcDocument, *, include_metadata: bool = False) -> str:
    """Pure deterministic formatter whose output round-trips cleanly through ``parse_lrc``."""
    out: list[str] = []
    if include_metadata:
        for key in sorted(doc.metadata):
            out.append(f"[{key}:{doc.metadata[key]}]")
    for line in doc.lines:
        if doc.synced and line.time_seconds is not None:
            ts = _format_timestamp(line.time_seconds)
            out.append(f"{ts}{line.text}")
            if line.translation:
                out.append(f"{ts}{line.translation}")
        else:
            out.append(f"{line.text}（{line.translation}）" if line.translation else line.text)
    return "\n".join(out) + ("\n" if out else "")


def convert_lrc_bytes(raw: bytes, *, include_metadata: bool = False) -> dict[str, Any]:
    """Pure bytes -> normalized UTF-8 LRC conversion with round-trip verification."""
    text, encoding = decode_lrc_bytes(raw)
    doc = parse_lrc(text)
    formatted = format_lrc(doc, include_metadata=include_metadata)
    reparsed = parse_lrc(formatted)
    return {
        "source_encoding": encoding,
        "synced": doc.synced,
        "line_count": len(doc.lines),
        "bilingual_lines": sum(1 for ln in doc.lines if ln.translation),
        "roundtrip_exact": reparsed.lines == doc.lines,
        "lrc_text": formatted,
    }


def read_embedded_lyrics(audio_path: Path) -> str:
    """Read embedded lyrics from FLAC, MP3, M4A, or DSF without modifying the file."""
    path = audio_path.expanduser().resolve()
    ext = path.suffix.lower()
    if ext not in _SUPPORTED_LYRICS_EXTS or not path.is_file() or path.is_symlink():
        raise OrganizerError("audio must be a regular FLAC, MP3, M4A, or DSF file")
    if ext == ".flac":
        vals = FLAC(path).get("lyrics") or FLAC(path).get("unsyncedlyrics") or []
        return str(vals[0]) if vals else ""
    if ext == ".m4a":
        vals = (MP4(path).tags or {}).get("\xa9lyr") or []
        return str(vals[0]) if vals else ""
    if ext == ".dsf":
        tags = DSF(path).tags
        if not tags:
            return ""
        uslts = tags.getall("USLT")
        return str(uslts[0].text) if uslts else ""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return ""
    uslts = tags.getall("USLT")
    return str(uslts[0].text) if uslts else ""


def _write_embedded_lyrics(audio_path: Path, lyrics_text: str) -> None:
    ext = audio_path.suffix.lower()
    if ext == ".flac":
        audio = FLAC(audio_path)
        if lyrics_text:
            audio["lyrics"] = [lyrics_text]
        else:
            audio.pop("lyrics", None)
        audio.save()
        return
    if ext == ".m4a":
        audio = MP4(audio_path)
        if audio.tags is None:
            audio.add_tags()
        if lyrics_text:
            audio.tags["\xa9lyr"] = [lyrics_text]
        else:
            audio.tags.pop("\xa9lyr", None)
        audio.save()
        return
    if ext == ".dsf":
        dsf = DSF(audio_path)
        if dsf.tags is None:
            dsf.add_tags()
        dsf.tags.delall("USLT")
        if lyrics_text:
            dsf.tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics_text))
        dsf.save()
        return
    try:
        tags = ID3(audio_path)
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("USLT")
    if lyrics_text:
        tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics_text))
    tags.save(audio_path, v2_version=3)


def embed_lrc_file(
    audio_path: Path,
    lrc_path: Path,
    *,
    journal: Path | None = None,
    execute: bool = False,
    include_metadata: bool = False,
) -> dict[str, Any]:
    """Normalize and embed an LRC file into an audio file (dry-run by default)."""
    audio = audio_path.expanduser().resolve()
    lrc = lrc_path.expanduser().resolve()
    if not lrc.is_file() or lrc.is_symlink():
        raise OrganizerError("LRC input must be a regular local file")
    before_lyrics = read_embedded_lyrics(audio)
    conv = convert_lrc_bytes(lrc.read_bytes(), include_metadata=include_metadata)
    if not conv["lrc_text"].strip():
        raise OrganizerError("LRC input contains no valid lyric lines")

    result = {
        "status": "applied" if execute else "dry-run",
        "audio": str(audio),
        "source_encoding": conv["source_encoding"],
        "synced": conv["synced"],
        "line_count": conv["line_count"],
        "roundtrip_exact": conv["roundtrip_exact"],
        "had_existing_lyrics": bool(before_lyrics.strip()),
    }
    if not execute:
        return result

    before_hash = sha256(audio)
    _write_embedded_lyrics(audio, conv["lrc_text"])
    after_hash = sha256(audio)
    if journal is not None:
        jpath = journal.expanduser().resolve()
        if jpath.exists() and jpath.is_symlink():
            raise OrganizerError("journal path must not be a symlink")
        jpath.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "op": "lrc_embed",
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "path": str(audio),
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "before_lyrics": before_lyrics,
        }
        with jpath.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        result["journal"] = str(jpath)
    return result


def extract_lrc_file(audio_path: Path, output_path: Path, *, force: bool = False) -> dict[str, Any]:
    """Extract embedded lyrics from an audio file to a clean UTF-8 .lrc file atomically."""
    raw_lyrics = read_embedded_lyrics(audio_path)
    if not raw_lyrics.strip():
        raise OrganizerError("audio file has no embedded lyrics")
    doc = parse_lrc(raw_lyrics)
    formatted = format_lrc(doc)
    out = output_path.expanduser()
    if out.exists() and not force:
        raise OrganizerError("output exists; use --force to replace it")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(formatted)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return {
        "status": "extracted",
        "output": str(out),
        "synced": doc.synced,
        "line_count": len(doc.lines),
    }
