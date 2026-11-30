"""41-genre canonicalization and rogue-tag purge with dry-run preview and reversible rollback.

Every mutating write requires explicit ``execute=True`` and appends a full pre-change
tag snapshot plus SHA-256 hashes to an append-only JSONL journal so edits can be
reverted cleanly.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

from mutagen.dsf import DSF
from mutagen.flac import FLAC
from mutagen.id3 import COMM, ID3, TCON, TXXX, ID3NoHeaderError, TextFrame
from mutagen.mp4 import MP4, MP4FreeForm

from .audio_transaction import publish_edit, restore_entry
from .errors import OrganizerError
from .media import sha256

SUPPORTED_TAG_EXTS = frozenset({".flac", ".mp3", ".m4a", ".dsf"})

CANONICAL_41_GENRES: tuple[str, ...] = (
    "Classical",
    "Jazz",
    "Soundtrack",
    "Pop",
    "Rock",
    "Folk",
    "Blues",
    "Soul",
    "R&B",
    "Funk",
    "Hip-Hop",
    "Electronic",
    "Metal",
    "Country",
    "Reggae",
    "World",
    "New Age",
    "Vocal",
    "Instrumental",
    "Singer/Songwriter",
    "Mandopop",
    "Cantopop",
    "J-Pop",
    "J-Rock",
    "Alternative Rock",
    "Indie Rock",
    "Classic Rock",
    "Hard Rock",
    "Blues Rock",
    "BritPop",
    "Progressive Rock",
    "Folk Rock",
    "Video Game Music",
    "Vocal Jazz",
    "Jazz Fusion",
    "Symphony",
    "Orchestral",
    "Concerto",
    "Opera",
    "Chamber music",
    "Choral",
)

_CANONICAL_BY_LOWER: dict[str, str] = {g.lower(): g for g in CANONICAL_41_GENRES}

CLASSICAL_GENRES = frozenset(
    {"Classical", "Symphony", "Orchestral", "Concerto", "Opera", "Chamber music", "Choral"}
)

GENRE_ALIASES: dict[str, str] = {
    "古典": "Classical",
    "古典音乐": "Classical",
    "交响乐": "Symphony",
    "交响曲": "Symphony",
    "管弦乐": "Orchestral",
    "协奏曲": "Concerto",
    "歌剧": "Opera",
    "室内乐": "Chamber music",
    "chamber": "Chamber music",
    "合唱": "Choral",
    "爵士": "Jazz",
    "爵士乐": "Jazz",
    "人声爵士": "Vocal Jazz",
    "融合爵士": "Jazz Fusion",
    "fusion": "Jazz Fusion",
    "原声": "Soundtrack",
    "电影原声": "Soundtrack",
    "原声配乐": "Soundtrack",
    "ost": "Soundtrack",
    "film score": "Soundtrack",
    "score": "Soundtrack",
    "游戏原声": "Video Game Music",
    "game": "Video Game Music",
    "vgm": "Video Game Music",
    "流行": "Pop",
    "国语流行": "Mandopop",
    "华语流行": "Mandopop",
    "c-pop": "Mandopop",
    "cpop": "Mandopop",
    "chinese pop": "Mandopop",
    "粤语流行": "Cantopop",
    "港乐": "Cantopop",
    "jpop": "J-Pop",
    "日语流行": "J-Pop",
    "日系流行": "J-Pop",
    "japanese pop": "J-Pop",
    "jrock": "J-Rock",
    "日系摇滚": "J-Rock",
    "日语摇滚": "J-Rock",
    "摇滚": "Rock",
    "经典摇滚": "Classic Rock",
    "另类摇滚": "Alternative Rock",
    "alternative": "Alternative Rock",
    "alt-rock": "Alternative Rock",
    "alt rock": "Alternative Rock",
    "独立摇滚": "Indie Rock",
    "indie": "Indie Rock",
    "英伦摇滚": "BritPop",
    "brit-pop": "BritPop",
    "brit pop": "BritPop",
    "硬摇滚": "Hard Rock",
    "前卫摇滚": "Progressive Rock",
    "prog rock": "Progressive Rock",
    "民谣摇滚": "Folk Rock",
    "布鲁斯摇滚": "Blues Rock",
    "金属": "Metal",
    "heavy metal": "Metal",
    "民谣": "Folk",
    "布鲁斯": "Blues",
    "蓝调": "Blues",
    "灵魂乐": "Soul",
    "r&b/soul": "R&B",
    "rnb": "R&B",
    "rhythm and blues": "R&B",
    "节奏布鲁斯": "R&B",
    "放克": "Funk",
    "嘻哈": "Hip-Hop",
    "hip hop": "Hip-Hop",
    "hiphop": "Hip-Hop",
    "rap": "Hip-Hop",
    "rap/hip-hop": "Hip-Hop",
    "电子": "Electronic",
    "electronica": "Electronic",
    "ambient": "Electronic",
    "乡村": "Country",
    "雷鬼": "Reggae",
    "世界音乐": "World",
    "新世纪": "New Age",
    "发烧人声": "Vocal",
    "easy listening": "Vocal",
    "纯器乐": "Instrumental",
    "纯音乐": "Instrumental",
    "唱作人": "Singer/Songwriter",
    "singer-songwriter": "Singer/Songwriter",
}

UNIVERSAL_ROGUE_VORBIS = frozenset(
    {
        "style",
        "sub-genre",
        "subgenre",
        "ab:genre",
        "ab:mood",
        "003_information:genres",
        "genrenumber",
        "genre (1)",
        "style (1)",
        "grouping",
        "contentgroup",
        "groupheading",
        "encoder",
        "163key",
        "replaygain_track_gain",
        "replaygain_track_peak",
        "replaygain_album_gain",
        "replaygain_album_peak",
    }
)

NON_CLASSICAL_ROGUE_VORBIS = frozenset(
    {
        "work",
        "part",
        "movement",
        "movementname",
        "top_work",
        "stamp",
        "002_important_warning",
        "artists_options",
        "workparts_options",
    }
)

UNIVERSAL_ROGUE_ID3_EXACT = frozenset({"TIT1", "GRP1", "TENC", "TSSE"})
UNIVERSAL_ROGUE_TXXX_LOWER = frozenset(
    {
        "style",
        "sub-genre",
        "subgenre",
        "ab:genre",
        "ab:mood",
        "003_information:genres",
        "genrenumber",
        "genre (1)",
        "style (1)",
        "163key",
        "replaygain_track_gain",
        "replaygain_track_peak",
        "replaygain_album_gain",
        "replaygain_album_peak",
    }
)
NON_CLASSICAL_ROGUE_ID3_EXACT = frozenset({"MVNM", "TIT3"})
NON_CLASSICAL_ROGUE_TXXX_LOWER = frozenset(
    {
        "work",
        "part",
        "top_work",
        "stamp",
        "002_important_warning",
        "artists_options",
        "workparts_options",
    }
)

UNIVERSAL_ROGUE_MP4 = frozenset(
    {
        "\xa9grp",
        "\xa9too",
        "----:com.apple.iTunes:style",
        "----:com.apple.iTunes:sub-genre",
        "----:com.apple.iTunes:ab:genre",
        "----:com.apple.iTunes:ab:mood",
        "----:com.apple.iTunes:replaygain_track_gain",
        "----:com.apple.iTunes:replaygain_track_peak",
        "----:com.apple.iTunes:replaygain_album_gain",
        "----:com.apple.iTunes:replaygain_album_peak",
    }
)
NON_CLASSICAL_ROGUE_MP4 = frozenset(
    {
        "\xa9wrk",
        "\xa9mvn",
        "----:com.apple.iTunes:WORK",
        "----:com.apple.iTunes:PART",
    }
)

_SINGER_TOKEN = "__SINGER_SONGWRITER__"
_SPLIT_GENRE_RE = re.compile(r"[;,、|/\n]+")


def normalize_genres(raw_values: list[str], *, max_genres: int = 3) -> tuple[list[str], list[str]]:
    """Map raw genre strings into the canonical 41-genre list without dropping Singer/Songwriter.

    Returns ``(canonical_genres, unmapped_tokens)``.
    """
    canonical: list[str] = []
    unmapped: list[str] = []
    seen_canon: set[str] = set()
    seen_unmapped: set[str] = set()

    for raw in raw_values:
        text = unicodedata.normalize("NFC", str(raw or "")).strip()
        if not text:
            continue
        protected = re.sub(r"singer\s*/\s*songwriter", _SINGER_TOKEN, text, flags=re.I)
        for piece in _SPLIT_GENRE_RE.split(protected):
            token = piece.replace(_SINGER_TOKEN, "Singer/Songwriter").strip()
            if not token or token.isdigit() or token.lower() in {"other", "unknown", "misc", "none"}:
                continue
            key = token.lower()
            mapped = _CANONICAL_BY_LOWER.get(key) or GENRE_ALIASES.get(key)
            if mapped:
                if mapped not in seen_canon:
                    seen_canon.add(mapped)
                    canonical.append(mapped)
            elif token not in seen_unmapped:
                seen_unmapped.add(token)
                unmapped.append(token)

    return canonical[: max(1, int(max_genres))], unmapped


def _is_classical(genres: list[str]) -> bool:
    return any(g in CLASSICAL_GENRES for g in genres)


def _iter_audio_files(root: Path) -> list[Path]:
    root = root.expanduser().resolve()
    if root.is_file():
        if root.is_symlink() or root.suffix.lower() not in SUPPORTED_TAG_EXTS:
            return []
        return [root]
    if not root.is_dir():
        raise OrganizerError(f"path is not a directory or audio file: {root}")
    found: list[Path] = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fp = Path(cur) / fname
            if fp.is_symlink():
                continue
            if fp.suffix.lower() in SUPPORTED_TAG_EXTS:
                found.append(fp)
    return found


def _inspect_flac(path: Path, *, max_genres: int) -> dict[str, Any]:
    audio = FLAC(path)
    raw_genres = [str(x) for x in (audio.get("genre") or [])]
    canon, unmapped = normalize_genres(raw_genres, max_genres=max_genres)
    is_cls = _is_classical(canon)
    rogue_keys: list[str] = []
    rogue_snapshot: list[dict[str, Any]] = []
    for key in sorted(audio.keys()):
        low = key.lower()
        if low in UNIVERSAL_ROGUE_VORBIS or (not is_cls and low in NON_CLASSICAL_ROGUE_VORBIS):
            rogue_keys.append(key)
            rogue_snapshot.append({"kind": "vorbis", "key": key, "values": [str(v) for v in audio.get(key, [])]})

    new_genres = canon if canon else raw_genres
    genre_changed = bool(canon) and (raw_genres != canon)
    changed = genre_changed or bool(rogue_keys)
    return {
        "format": "flac",
        "before_genres": raw_genres,
        "after_genres": new_genres,
        "unmapped_genres": unmapped,
        "rogue_tags_to_remove": rogue_keys,
        "rogue_snapshot": rogue_snapshot,
        "changed": changed,
    }


def _load_id3(path: Path) -> ID3:
    if path.suffix.lower() == ".dsf":
        dsf = DSF(path)
        if dsf.tags is None:
            dsf.add_tags()
        return dsf.tags  # type: ignore[return-value]
    try:
        return ID3(path)
    except ID3NoHeaderError:
        return ID3()


def _inspect_id3(path: Path, *, max_genres: int) -> dict[str, Any]:
    tags = _load_id3(path)
    tcon_frames = tags.getall("TCON")
    raw_genres: list[str] = []
    for fr in tcon_frames:
        raw_genres.extend(str(x) for x in getattr(fr, "text", []))
    canon, unmapped = normalize_genres(raw_genres, max_genres=max_genres)
    is_cls = _is_classical(canon)

    rogue_keys: list[str] = []
    rogue_snapshot: list[dict[str, Any]] = []
    for frame_key in sorted(tags.keys()):
        frame = tags[frame_key]
        fid = frame.FrameID
        remove = False
        if fid in UNIVERSAL_ROGUE_ID3_EXACT or fid == "COMM":
            remove = True
        elif not is_cls and fid in NON_CLASSICAL_ROGUE_ID3_EXACT:
            remove = True
        elif fid == "TXXX":
            desc_l = str(getattr(frame, "desc", "") or "").strip().lower()
            if desc_l in UNIVERSAL_ROGUE_TXXX_LOWER or desc_l.startswith("replaygain_"):
                remove = True
            elif not is_cls and desc_l in NON_CLASSICAL_ROGUE_TXXX_LOWER:
                remove = True
        if remove:
            rogue_keys.append(frame_key)
            if fid == "TXXX":
                rogue_snapshot.append(
                    {
                        "kind": "id3_txxx",
                        "key": frame_key,
                        "desc": str(getattr(frame, "desc", "")),
                        "text": [str(x) for x in getattr(frame, "text", [])],
                    }
                )
            elif fid == "COMM":
                rogue_snapshot.append(
                    {
                        "kind": "id3_comm",
                        "key": frame_key,
                        "lang": str(getattr(frame, "lang", "eng")),
                        "desc": str(getattr(frame, "desc", "")),
                        "text": [str(x) for x in getattr(frame, "text", [])],
                    }
                )
            else:
                rogue_snapshot.append(
                    {
                        "kind": "id3_text",
                        "key": frame_key,
                        "frame_id": fid,
                        "text": [str(x) for x in getattr(frame, "text", [])],
                    }
                )

    serialized = ["; ".join(canon)] if canon else raw_genres
    genre_changed = bool(canon) and (raw_genres != serialized)
    return {
        "format": path.suffix.lower().lstrip("."),
        "before_genres": raw_genres,
        "after_genres": canon if canon else raw_genres,
        "serialized_genres": serialized,
        "unmapped_genres": unmapped,
        "rogue_tags_to_remove": rogue_keys,
        "rogue_snapshot": rogue_snapshot,
        "changed": genre_changed or bool(rogue_keys),
    }


def _inspect_mp4(path: Path, *, max_genres: int) -> dict[str, Any]:
    audio = MP4(path)
    tags = audio.tags or {}
    raw_genres = [str(x) for x in (tags.get("\xa9gen") or [])]
    canon, unmapped = normalize_genres(raw_genres, max_genres=max_genres)
    is_cls = _is_classical(canon)

    rogue_keys: list[str] = []
    rogue_snapshot: list[dict[str, Any]] = []
    for key in sorted(tags.keys()):
        if key in UNIVERSAL_ROGUE_MP4 or (not is_cls and key in NON_CLASSICAL_ROGUE_MP4):
            rogue_keys.append(key)
            vals = tags.get(key) or []
            if key.startswith("----:"):
                encoded = [base64.b64encode(bytes(v)).decode("ascii") for v in vals]
                rogue_snapshot.append({"kind": "mp4_freeform", "key": key, "b64": encoded})
            else:
                rogue_snapshot.append({"kind": "mp4_text", "key": key, "values": [str(v) for v in vals]})

    new_genres = canon if canon else raw_genres
    genre_changed = bool(canon) and (raw_genres != canon)
    return {
        "format": "m4a",
        "before_genres": raw_genres,
        "after_genres": new_genres,
        "unmapped_genres": unmapped,
        "rogue_tags_to_remove": rogue_keys,
        "rogue_snapshot": rogue_snapshot,
        "changed": genre_changed or bool(rogue_keys),
    }


def inspect_track_tags(path: Path, *, max_genres: int = 3) -> dict[str, Any]:
    """Read-only inspection of one audio file for canonical 41-genre and rogue-tag hygiene."""
    ext = path.suffix.lower()
    if ext == ".flac":
        return _inspect_flac(path, max_genres=max_genres)
    if ext in {".mp3", ".dsf"}:
        return _inspect_id3(path, max_genres=max_genres)
    if ext == ".m4a":
        return _inspect_mp4(path, max_genres=max_genres)
    raise OrganizerError(f"unsupported audio format for tag hygiene: {path.name}")


def plan_tag_hygiene(root: Path, *, max_genres: int = 3) -> dict[str, Any]:
    """Read-only preview of all 41-genre normalizations and rogue-tag removals under ``root``."""
    resolved = root.expanduser().resolve()
    files = _iter_audio_files(resolved)
    items: list[dict[str, Any]] = []
    changed_count = 0
    unmapped_count = 0
    for fp in files:
        info = inspect_track_tags(fp, max_genres=max_genres)
        rel = fp.name if resolved.is_file() else str(fp.relative_to(resolved))
        if info["changed"]:
            changed_count += 1
        if info["unmapped_genres"]:
            unmapped_count += 1
        items.append(
            {
                "path": rel,
                "format": info["format"],
                "before_genres": info["before_genres"],
                "after_genres": info["after_genres"],
                "unmapped_genres": info["unmapped_genres"],
                "rogue_tags_to_remove": info["rogue_tags_to_remove"],
                "changed": info["changed"],
            }
        )
    return {
        "schema_version": 1,
        "root": str(resolved),
        "scanned": len(files),
        "planned_changes": changed_count,
        "files_with_unmapped_genres": unmapped_count,
        "items": items,
    }


def _apply_one(path: Path, info: dict[str, Any]) -> None:
    ext = path.suffix.lower()
    if ext == ".flac":
        audio = FLAC(path)
        if info["after_genres"]:
            audio["genre"] = list(info["after_genres"])
        for key in info["rogue_tags_to_remove"]:
            audio.pop(key, None)
        audio.save()
        return

    if ext in {".mp3", ".dsf"}:
        if ext == ".dsf":
            dsf = DSF(path)
            if dsf.tags is None:
                dsf.add_tags()
            tags = dsf.tags
        else:
            tags = _load_id3(path)
        if info.get("serialized_genres"):
            tags.delall("TCON")
            tags.add(TCON(encoding=3, text=list(info["serialized_genres"])))
        for key in info["rogue_tags_to_remove"]:
            tags.pop(key, None)
        if ext == ".dsf":
            dsf.save()
        else:
            tags.save(path, v2_version=3)
        return

    if ext == ".m4a":
        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        if info["after_genres"]:
            audio["\xa9gen"] = list(info["after_genres"])
        for key in info["rogue_tags_to_remove"]:
            audio.tags.pop(key, None)
        audio.save()
        return

    raise OrganizerError(f"unsupported audio format: {path.name}")


def _append_journal_entry(journal: Path, entry: dict[str, Any]) -> None:
    journal.parent.mkdir(parents=True, exist_ok=True)
    with journal.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def apply_tag_hygiene(
    root: Path,
    *,
    journal: Path,
    execute: bool = False,
    max_genres: int = 3,
) -> dict[str, Any]:
    """Apply canonical 41-genre and rogue-tag cleanup. Defaults to dry-run unless ``execute=True``."""
    resolved = root.expanduser().resolve()
    journal_path = journal.expanduser().resolve()
    if journal_path.exists() and journal_path.is_symlink():
        raise OrganizerError("journal path must not be a symlink")

    files = _iter_audio_files(resolved)
    changed_paths: list[str] = []
    skipped = 0

    for fp in files:
        info = inspect_track_tags(fp, max_genres=max_genres)
        if not info["changed"]:
            skipped += 1
            continue
        rel = fp.name if resolved.is_file() else str(fp.relative_to(resolved))
        if not execute:
            changed_paths.append(rel)
            continue
        def edit(copy):
            current = inspect_track_tags(copy, max_genres=max_genres)
            if not current["changed"]:
                return None
            _apply_one(copy, current)
            return {
                "op": "tag_hygiene",
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "format": current["format"],
                "before_genres": current["before_genres"],
                "after_genres": current["after_genres"],
                "removed_rogue": current["rogue_snapshot"],
            }

        if not publish_edit(fp, edit, journal_path, lambda entry: _append_journal_entry(journal_path, entry)):
            skipped += 1
            continue
        changed_paths.append(rel)

    return {
        "status": "applied" if execute else "dry-run",
        "scanned": len(files),
        "changed": len(changed_paths),
        "unchanged": skipped,
        "journal": str(journal_path),
        "files": changed_paths,
    }


def _restore_one(entry: dict[str, Any]) -> None:
    fp = Path(str(entry["path"]))
    ext = fp.suffix.lower()
    before_genres = list(entry.get("before_genres") or [])
    removed = list(entry.get("removed_rogue") or [])

    if ext == ".flac":
        audio = FLAC(fp)
        if before_genres:
            audio["genre"] = before_genres
        else:
            audio.pop("genre", None)
        for item in removed:
            if item.get("kind") == "vorbis":
                audio[item["key"]] = list(item.get("values") or [])
        audio.save()
        return

    if ext in {".mp3", ".dsf"}:
        if ext == ".dsf":
            dsf = DSF(fp)
            if dsf.tags is None:
                dsf.add_tags()
            tags = dsf.tags
        else:
            tags = _load_id3(fp)
        tags.delall("TCON")
        if before_genres:
            tags.add(TCON(encoding=3, text=before_genres))
        for item in removed:
            kind = item.get("kind")
            if kind == "id3_txxx":
                tags.add(TXXX(encoding=3, desc=item.get("desc", ""), text=list(item.get("text") or [])))
            elif kind == "id3_comm":
                tags.add(
                    COMM(
                        encoding=3,
                        lang=item.get("lang", "eng"),
                        desc=item.get("desc", ""),
                        text=list(item.get("text") or []),
                    )
                )
            elif kind == "id3_text":
                fid = str(item.get("frame_id") or "")
                from mutagen import id3 as mutagen_id3

                cls = getattr(mutagen_id3, fid, None)
                if cls is not None and issubclass(cls, TextFrame):
                    tags.add(cls(encoding=3, text=list(item.get("text") or [])))
        if ext == ".dsf":
            dsf.save()
        else:
            tags.save(fp, v2_version=3)
        return

    if ext == ".m4a":
        audio = MP4(fp)
        if audio.tags is None:
            audio.add_tags()
        if before_genres:
            audio["\xa9gen"] = before_genres
        else:
            audio.tags.pop("\xa9gen", None)
        for item in removed:
            kind = item.get("kind")
            if kind == "mp4_freeform":
                audio.tags[item["key"]] = [
                    MP4FreeForm(base64.b64decode(b64.encode("ascii"))) for b64 in (item.get("b64") or [])
                ]
            elif kind == "mp4_text":
                audio.tags[item["key"]] = list(item.get("values") or [])
        audio.save()
        return

    raise OrganizerError(f"unsupported audio format in journal: {fp.name}")


def rollback_tag_hygiene(journal: Path, *, execute: bool = False) -> dict[str, Any]:
    """Revert tag-hygiene writes recorded in ``journal`` in reverse order."""
    journal_path = journal.expanduser().resolve()
    if not journal_path.is_file() or journal_path.is_symlink():
        raise OrganizerError("journal must be a regular JSONL file")

    entries: list[dict[str, Any]] = []
    for line in journal_path.read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if not clean:
            continue
        obj = json.loads(clean)
        if isinstance(obj, dict) and (
            obj.get("op") == "tag_hygiene" or (obj.get("op") == "lrc_embed" and obj.get("backup"))
        ):
            entries.append(obj)

    reverted: list[str] = []
    projected: dict[Path, str] = {}
    for entry in reversed(entries):
        fp = Path(str(entry["path"]))
        if not fp.is_file() or fp.is_symlink():
            raise OrganizerError(f"journal target missing or symlink: {fp}")
        if entry.get("backup"):
            try:
                if restore_entry(entry, execute, projected.get(fp)):
                    if not execute:
                        projected[fp] = entry["before_sha256"]
                    reverted.append(str(fp))
            except ValueError as exc:
                raise OrganizerError(str(exc)) from exc
            continue
        expected_after = entry.get("after_sha256")
        if expected_after and sha256(fp) != expected_after:
            raise OrganizerError(f"file changed since tag apply; refusing rollback: {fp.name}")
        if execute:
            _restore_one(entry)
        reverted.append(str(fp))

    if execute and entries and not reverted:
        raise OrganizerError("file changed since tag apply: already restored or edit was never published")

    return {
        "status": "rolled-back" if execute else "dry-run",
        "entries": len(reverted),
        "files": reverted,
    }
