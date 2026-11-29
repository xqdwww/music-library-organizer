from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from music_library_organizer.lrc import (
    convert_lrc_bytes,
    decode_lrc_bytes,
    embed_lrc_file,
    extract_lrc_file,
    format_lrc,
    parse_lrc,
    read_embedded_lyrics,
)

FFMPEG = shutil.which("ffmpeg")


class PureLrcTests(unittest.TestCase):
    def test_pure_roundtrip_bilingual_and_offset(self) -> None:
        raw = (
            "[ti:Demo Track]\n"
            "[ar:Demo Artist]\n"
            "[offset:500]\n"
            "[00:10.50]Hello world\n"
            "[00:10.50]你好世界\n"
            "[00:22.00]Second line（第二行）\n"
            "[00:25.00][Add by Kebot.me]\n"
        )
        doc = parse_lrc(raw)
        self.assertTrue(doc.synced)
        self.assertEqual(len(doc.lines), 2)
        self.assertEqual(doc.lines[0].time_seconds, 10.0)
        self.assertEqual(doc.lines[0].text, "Hello world")
        self.assertEqual(doc.lines[0].translation, "你好世界")
        self.assertEqual(doc.lines[1].text, "Second line")
        self.assertEqual(doc.lines[1].translation, "第二行")

        rendered = format_lrc(doc)
        reparsed = parse_lrc(rendered)
        self.assertEqual(reparsed.lines, doc.lines)

    def test_gb18030_decoding_and_corrupt_rejection(self) -> None:
        gb_bytes = "[00:01.00]夜空中最亮的星\n".encode("gb18030")
        text, enc = decode_lrc_bytes(gb_bytes)
        self.assertEqual(enc, "gb18030")
        self.assertIn("夜空中最亮的星", text)

        conv = convert_lrc_bytes(gb_bytes)
        self.assertTrue(conv["synced"])
        self.assertTrue(conv["roundtrip_exact"])
        self.assertEqual(conv["line_count"], 1)

        corrupt = parse_lrc("<!doctype html><html>404 Not Found</html>")
        self.assertFalse(corrupt.synced)
        self.assertEqual(corrupt.lines, ())


@unittest.skipUnless(FFMPEG, "ffmpeg is required to generate synthetic test media")
class EmbeddedLrcTests(unittest.TestCase):
    def test_embed_and_extract_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flac_path = root / "track.flac"
            subprocess.run(
                [
                    FFMPEG, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-t", "0.2", "-c:a", "flac", str(flac_path),
                ],
                check=True,
            )
            lrc_in = root / "track.lrc"
            lrc_in.write_text("[00:05.00]Line one\n[00:10.00]Line two\n", encoding="utf-8")
            journal = root / "lrc_ops.jsonl"

            dry = embed_lrc_file(flac_path, lrc_in, journal=journal, execute=False)
            self.assertEqual(dry["status"], "dry-run")
            self.assertEqual(read_embedded_lyrics(flac_path), "")

            applied = embed_lrc_file(flac_path, lrc_in, journal=journal, execute=True)
            self.assertEqual(applied["status"], "applied")
            self.assertTrue(journal.is_file())
            self.assertIn("[00:05.00]Line one", read_embedded_lyrics(flac_path))

            lrc_out = root / "extracted.lrc"
            extracted = extract_lrc_file(flac_path, lrc_out)
            self.assertEqual(extracted["status"], "extracted")
            self.assertEqual(
                parse_lrc(lrc_out.read_text(encoding="utf-8")).lines,
                parse_lrc(lrc_in.read_text(encoding="utf-8")).lines,
            )
