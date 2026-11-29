from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TIT2, TPE1

from music_library_organizer.media import sha256
from music_library_organizer.version_compare import VERIFICATION_BOUNDARY, compare_candidate_against_library

FFMPEG = shutil.which("ffmpeg")


@unittest.skipUnless(FFMPEG, "ffmpeg is required to generate synthetic test media")
class VersionCompareTests(unittest.TestCase):
    def _gen_flac(self, path: Path, duration: float, title: str, artist: str, album: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                FFMPEG, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-t", str(duration), "-c:a", "flac", str(path),
            ],
            check=True,
        )
        fl = FLAC(path)
        fl["title"] = [title]
        fl["artist"] = [artist]
        fl["album"] = [album]
        fl.save()

    def _gen_mp3(self, path: Path, duration: float, title: str, artist: str, album: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                FFMPEG, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-t", str(duration), "-b:a", "128k", "-c:a", "libmp3lame", str(path),
            ],
            check=True,
        )
        tags = ID3()
        tags.add(TIT2(encoding=3, text=[title]))
        tags.add(TPE1(encoding=3, text=[artist]))
        tags.add(TALB(encoding=3, text=[album]))
        tags.save(path, v2_version=3)

    def test_read_only_per_track_comparison_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "library"
            cand = root / "candidate"

            # Library has: Track 1 (low-bitrate MP3), Track 2 (CD FLAC), Track 3 (Studio FLAC 1.0s)
            self._gen_mp3(lib / "Artist A/Album/01.mp3", 1.0, "Alpha", "Artist A", "Album")
            self._gen_flac(lib / "Artist A/Album/02.flac", 1.0, "Beta", "Artist A", "Album")
            self._gen_flac(lib / "Artist A/Album/03.flac", 1.0, "Gamma", "Artist A", "Album")

            # Candidate has:
            # 01 Alpha (FLAC upgrade over 128k MP3)
            # 02 Beta (FLAC same recording candidate)
            # 03 Gamma (Live) (different version marker)
            # 04 Delta (missing in library)
            c1 = cand / "01 Alpha.flac"
            self._gen_flac(c1, 1.0, "Alpha", "Artist A", "Album")
            self._gen_flac(cand / "02 Beta.flac", 1.0, "Beta", "Artist A", "Album")
            self._gen_flac(cand / "03 Gamma.flac", 1.0, "Gamma (Live)", "Artist A", "Live Album")
            self._gen_flac(cand / "04 Delta.flac", 1.0, "Delta", "Artist A", "Album")

            hash_before = sha256(c1)
            report = compare_candidate_against_library(cand, lib)

            self.assertTrue(report["read_only"])
            self.assertEqual(report["verification_boundary"], VERIFICATION_BOUNDARY)
            self.assertEqual(
                report["summary"],
                {
                    "lossless_upgrade_candidate": 1,
                    "same_recording_candidate": 1,
                    "possible_different_version": 1,
                    "missing_in_library": 1,
                },
            )
            # Guarantee strictly read-only
            self.assertEqual(sha256(c1), hash_before)
