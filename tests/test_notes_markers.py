"""Notes as clients write them, for notes_markers.py.

Run from the repo root:  python -m unittest tests.test_notes_markers -v
"""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notes_markers as nm  # noqa: E402
from qc_check import read_events  # noqa: E402

NOTES = """Merci, c'est très beau dans l'ensemble!

03:31 à 04:11 - Noirs trop sombres
1. 05.02 La peau est trop magenta
[00:07:10] Il manque un plan ici
08:00
Le raccord avec 07:10 saute
et le grain aussi

2.5 stops de plus partout
"""


class Notes(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)

    def go(self, text, *args):
        src = self.root / "n.txt"
        src.write_text(text, encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = nm.main([str(src), "--name", "T", "--out", str(self.root / "o"), *args])
        return code, out.getvalue()

    def test_real_looking_notes(self):
        code, text = self.go(NOTES, "--fps", "24")
        self.assertEqual(code, 0, text)
        raw = (self.root / "o" / "T_markers.edl").read_bytes().decode("utf-8")
        self.assertIn("\r\n", raw)
        for line in ("|C:ResolveColorYellow |M:Noirs trop sombres |D:960",
                     "|C:ResolveColorCyan |M:La peau est trop magenta |D:1",
                     "|C:ResolveColorRed |M:Il manque un plan ici |D:1",
                     "|C:ResolveColorPurple |M:Le raccord avec 07:10 saute et le grain aussi |D:1",
                     "|C:ResolveColorGreen |M:2.5 stops de plus partout |D:1",
                     "|C:ResolveColorGreen |M:Merci, c'est très beau dans l'ensemble! |D:1"):
            self.assertIn(line, raw)
        self.assertEqual([e["rec_in"] for e in read_events(self.root / "o" / "T_markers.edl")],
                         ["01:00:00:00", "01:00:00:00", "01:03:31:00", "01:05:02:00",
                          "01:07:10:00", "01:08:00:00"])
        self.assertIn("another timecode", text)

    def test_drop_frame(self):
        for n in range(0, 200000, 7):
            tc = nm.to_tc(n, 30, True)
            self.assertEqual(nm.to_frames(*map(int, tc.replace(";", ":").split(":")), 30, True), n)
        self.assertEqual(nm.to_tc(107892, 30, True), "01:00:00;00")
        code, text = self.go("03:31 à 04:11 noirs", "--fps", "29.97df", "--start", "00:00:00:00")
        self.assertEqual(code, 0, text)
        self.assertIn("| 1198 |", text)
        self.assertIn("01:01:00;02", self.go("01:00 x", "--fps", "29.97df")[1])

    def test_timeline_timecode_is_kept(self):
        code, text = self.go("01:02:03:04 noir\n01:10:00 noir", "--fps", "25")
        self.assertEqual(code, 0, text)
        self.assertIn("| 01:02:03:04 |", text)
        self.assertIn("| 01:10:00:00 |", text)

    def test_refuses_to_guess(self):
        for text in ("03:75 noir", "04:11 à 03:31 noir", "aucun timecode", "03:31",
                     "00:10 noir\n01:10:00 noir", "01:00:00:29 noir", ""):
            code, out = self.go(text, "--fps", "24")
            self.assertEqual(code, 2, (text, out))
        self.assertFalse((self.root / "o").exists())
        self.assertEqual(self.go("00:10 a\n01:10:00 b", "--fps", "24", "--counted", "zero")[0], 0)

    def test_colors_and_quoted_lines(self):
        notes = nm.parse("> 00:10 Le plan ouvert saute\n> 00:20 Il manque de contraste", 24, False)
        self.assertEqual([(x["a"], x["color"]) for x in notes], [(240, "Purple"), (480, "Yellow")])

    def test_never_overwrites(self):
        self.go("00:10 a", "--fps", "24")
        self.go("00:20 b", "--fps", "24")
        self.assertEqual(len(list((self.root / "o").glob("*.edl"))), 2)


if __name__ == "__main__":
    unittest.main()
