from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import COMM, ID3, TCON, TIT1, TXXX
from mutagen.mp4 import MP4, MP4FreeForm

from music_library_organizer.errors import OrganizerError
from music_library_organizer.tag_hygiene import (
    CANONICAL_41_GENRES,
    apply_tag_hygiene,
    normalize_genres,
    plan_tag_hygiene,
    rollback_tag_hygiene,
)

FFMPEG = shutil.which("ffmpeg")


class GenreNormalizationTests(unittest.TestCase):
    def test_canonical_41_count_and_exact_casing(self) -> None:
        self.assertEqual(len(CANONICAL_41_GENRES), 41)
        self.assertIn("BritPop", CANONICAL_41_GENRES)
        self.assertIn("Chamber music", CANONICAL_41_GENRES)
        self.assertIn("Singer/Songwriter", CANONICAL_41_GENRES)

    def test_preserves_singer_songwriter_and_maps_aliases(self) -> None:
        canon, unmapped = normalize_genres(["Singer/Songwriter; 华语流行; brit-pop; MysteryTag"])
        self.assertEqual(canon, ["Singer/Songwriter", "Mandopop", "BritPop"])
        self.assertEqual(unmapped, ["MysteryTag"])


@unittest.skipUnless(FFMPEG, "ffmpeg is required to generate synthetic test media")
class TagHygieneWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.lib = self.root / "lib"
        self.lib.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _make_media(self, name: str) -> Path:
        path = self.lib / name
        codec = {".mp3": "libmp3lame", ".flac": "flac", ".m4a": "aac"}[path.suffix]
        subprocess.run(
            [
                FFMPEG, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-t", "0.2", "-c:a", codec, str(path),
            ],
            check=True,
        )
        return path

    def test_flac_mp3_m4a_plan_apply_and_exact_rollback(self) -> None:
        flac_p = self._make_media("01_pop.flac")
        fl = FLAC(flac_p)
        fl["genre"] = ["华语流行", "Singer/Songwriter"]
        fl["style"] = ["RogueStyle"]
        fl["work"] = ["AccidentalWork"]
        fl.save()

        cls_p = self._make_media("02_symphony.flac")
        cl = FLAC(cls_p)
        cl["genre"] = ["交响乐"]
        cl["style"] = ["RogueStyle"]
        cl["work"] = ["Symphony No. 9"]
        cl.save()

        mp3_p = self._make_media("03_rock.mp3")
        tags = ID3()
        tags.add(TCON(encoding=3, text=["日系摇滚", "日系流行"]))
        tags.add(TIT1(encoding=3, text=["JunkGroup"]))
        tags.add(TXXX(encoding=3, desc="style", text=["BadStyle"]))
        tags.add(COMM(encoding=3, lang="eng", desc="", text=["RipComment"]))
        tags.save(mp3_p, v2_version=3)

        m4a_p = self._make_media("04_jazz.m4a")
        mp4 = MP4(m4a_p)
        mp4["\xa9gen"] = ["爵士乐"]
        mp4["\xa9grp"] = ["JunkGrp"]
        mp4["----:com.apple.iTunes:style"] = [MP4FreeForm(b"BadStyle")]
        mp4.save()

        # Preview is strictly read-only
        plan = plan_tag_hygiene(self.lib)
        self.assertEqual(plan["scanned"], 4)
        self.assertEqual(plan["planned_changes"], 4)

        journal = self.root / "ops_journal.jsonl"
        dry = apply_tag_hygiene(self.lib, journal=journal, execute=False)
        self.assertEqual(dry["status"], "dry-run")
        self.assertFalse(journal.exists())

        # Execute writes and logs snapshots
        applied = apply_tag_hygiene(self.lib, journal=journal, execute=True)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["changed"], 4)
        self.assertTrue(journal.is_file())

        # Verify normalized genres & rogue purge (Classical preserves WORK, non-Classical purges WORK)
        fl_after = FLAC(flac_p)
        self.assertEqual(fl_after["genre"], ["Mandopop", "Singer/Songwriter"])
        self.assertNotIn("style", fl_after)
        self.assertNotIn("work", fl_after)

        cl_after = FLAC(cls_p)
        self.assertEqual(cl_after["genre"], ["Symphony"])
        self.assertNotIn("style", cl_after)
        self.assertEqual(cl_after["work"], ["Symphony No. 9"])

        mp3_after = ID3(mp3_p)
        self.assertEqual(mp3_after.getall("TCON")[0].text, ["J-Rock; J-Pop"])
        self.assertEqual(mp3_after.getall("TIT1"), [])
        self.assertEqual(mp3_after.getall("COMM"), [])

        mp4_after = MP4(m4a_p)
        self.assertEqual(mp4_after["\xa9gen"], ["Jazz"])
        self.assertNotIn("\xa9grp", mp4_after)
        self.assertNotIn("----:com.apple.iTunes:style", mp4_after)

        # Rollback restores exact original genres and removed rogue frames
        rb_dry = rollback_tag_hygiene(journal, execute=False)
        self.assertEqual(rb_dry["status"], "dry-run")
        rb = rollback_tag_hygiene(journal, execute=True)
        self.assertEqual(rb["status"], "rolled-back")
        self.assertEqual(rb["entries"], 4)

        fl_restored = FLAC(flac_p)
        self.assertEqual(fl_restored["genre"], ["华语流行", "Singer/Songwriter"])
        self.assertEqual(fl_restored["style"], ["RogueStyle"])
        self.assertEqual(fl_restored["work"], ["AccidentalWork"])

        mp4_restored = MP4(m4a_p)
        self.assertEqual(mp4_restored["\xa9gen"], ["爵士乐"])
        self.assertEqual(mp4_restored["\xa9grp"], ["JunkGrp"])

        # Refuses rollback if a file was modified after apply
        with self.assertRaisesRegex(OrganizerError, "changed since tag apply"):
            rollback_tag_hygiene(journal, execute=True)
