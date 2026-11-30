import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3, USLT

from music_library_organizer import lrc, tag_hygiene, version_compare

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required for real audio fixtures")


def audio(tmp, ext):
    path = tmp / ("song" + ext)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100", "-t", "0.15", str(path)],
        check=True,
    )
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_multilingual_lyrics_restore_and_journal_failure(tmp_path):
    p = audio(tmp_path, ".mp3")
    t = ID3(p)
    for lang, value in [("eng", "old"), ("zho", "译文")]:
        t.add(USLT(encoding=3, lang=lang, desc="", text=value))
    t.save(p)
    original = digest(p)
    source = tmp_path / "song.lrc"
    source.write_text("[00:01.00]New")
    journal = tmp_path / "journal"
    with pytest.raises(OSError):
        lrc.embed_lrc_file(p, source, journal=source / "bad", execute=True)
    assert digest(p) == original
    lrc.embed_lrc_file(p, source, journal=journal, execute=True)
    assert ID3(p)["USLT::zho"].text == "译文" and "New" in lrc.read_embedded_lyrics(p)
    assert tag_hygiene.rollback_tag_hygiene(journal, execute=True)["entries"] == 1
    assert digest(p) == original


def test_corrupt_track_excluded_and_failed_hygiene_leaves_bytes(tmp_path):
    c = tmp_path / "candidate"
    c.mkdir()
    b = tmp_path / "library"
    b.mkdir()
    (c / "song.flac").write_bytes(b"invalid")
    original = audio(b, ".flac")
    f = FLAC(original)
    f["genre"] = ["华语流行"]
    f.save()
    before = digest(original)
    with pytest.raises(OSError):
        tag_hygiene.apply_tag_hygiene(original, journal=original / "bad", execute=True)
    assert digest(original) == before
    data = version_compare.inspect_audio_track(c / "song.flac")
    assert not data["lossless"] and data["tier_label"] == "Unreadable"
    result = version_compare.compare_candidate_against_library(c, b)
    assert result["summary"]["needs_inspection"] == 1 and not result["summary"]["lossless_upgrade_candidate"]


def test_default_lyrics_journal_and_repeated_dry_run(tmp_path):
    p = audio(tmp_path, ".mp3")
    original = digest(p)
    source = tmp_path / "song.lrc"
    for text in ("One", "Two"):
        source.write_text("[00:00.10]" + text)
        result = lrc.embed_lrc_file(p, source, execute=True)
    journal = Path(result["journal"])
    assert tag_hygiene.rollback_tag_hygiene(journal)["entries"] == 2
    assert tag_hygiene.rollback_tag_hygiene(journal, execute=True)["entries"] == 2
    assert digest(p) == original
