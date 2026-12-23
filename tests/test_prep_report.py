"""Synthetic deliveries for prep_report.py.

Run from the repo root:  python -m unittest tests.test_prep_report -v
"""
from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prep_report  # noqa: E402


def clip(path: Path, tc: str | None = "01:00:00:00", rate: int = 24) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            f"testsrc2=s=160x90:r={rate}:d=5", "-c:v", "prores_ks", "-profile:v", "3"]
    subprocess.run(args + (["-timecode", tc] if tc else []) + [str(path)], check=True)


def edl(path: Path, events: list[tuple[str, str, str, str]], extra: str = "") -> Path:
    rows = ["TITLE: T", "FCM: NON-DROP FRAME"]
    for n, (name, kind, a, b) in enumerate(events, 1):
        rows += [f"{n:03d}  AX       V     {kind} {a} {b} 01:00:00:00 01:00:01:00",
                 f"* FROM CLIP NAME: {name}.mov"]
    path.write_text("\n".join(rows) + "\n" + extra)
    return path


class PrepReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.delivery = self.root / "delivery"

    def go(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = prep_report.main([str(self.delivery), "--out", str(self.root / "r"), *args])
        return code, out.getvalue() + err.getvalue()

    def test_clean_delivery_passes_and_is_untouched(self):
        clip(self.delivery / "A001.mov")
        clip(self.delivery / "REF" / "cut_v3.mov")
        cut = edl(self.delivery / "cut.edl", [("A001", "C", "01:00:01:00", "01:00:04:00")])
        before = sorted((p, p.stat().st_mtime_ns) for p in self.delivery.rglob("*"))
        code, text = self.go("--edl", str(cut))
        self.assertEqual(code, 0, text)
        self.assertIn("Result : **PASS** · 1 clip(s)", text)
        self.assertEqual(before, sorted((p, p.stat().st_mtime_ns) for p in self.delivery.rglob("*")))

    def test_faults_are_caught(self):
        clip(self.delivery / "SHORT.mov")
        clip(self.delivery / "OUTSIDE.mov")
        clip(self.delivery / "EXTRA.mov", rate=30)
        clip(self.delivery / "cam_b" / "EXTRA.mov", tc=None)
        (self.delivery / "BAD.mov").write_bytes(b"not a movie")
        (self.delivery / "RAW.braw").write_bytes(b"raw")
        cut = edl(self.root / "cut.edl", [
            ("SHORT", "C       ", "01:00:00:10", "01:00:03:00"),
            ("OUTSIDE", "D    024", "01:00:02:00", "01:00:05:06"),
            ("GONE", "C       ", "01:00:00:00", "01:00:01:00")],
            "M2   AX       048.0                01:00:00:00\n")
        code, text = self.go("--edl", str(cut))
        self.assertEqual(code, 1, text)
        for expected in ("short : 10 frame(s) of handle, 24 expected",
                         "outside : the cut runs 6 frame(s) outside the media",
                         "gone : in the cut, not in the delivery",
                         "BAD.mov : unreadable", "1 RAW clip(s)", "mixed frame rates : 24.000, 30.000",
                         "same clip name twice", "no timecode", "no offline reference",
                         "| transitions | 1 |", "| retimes (M2) | 1 |"):
            self.assertIn(expected, text)

    def test_two_line_dissolve_names_both_clips(self):
        clip(self.delivery / "A001.mov")
        clip(self.delivery / "B001.mov", tc="02:00:00:00")
        cut = self.root / "cut.edl"
        cut.write_text(
            "001  AX  V  C      01:00:01:00 01:00:02:00 01:00:00:00 01:00:01:00\n"
            "* FROM CLIP NAME: A001.mov\n"
            "002  AX  V  C      01:00:02:00 01:00:02:00 01:00:01:00 01:00:01:00\n"
            "002  AX  V  D 024  02:00:01:00 02:00:03:00 01:00:01:00 01:00:03:00\n"
            "* FROM CLIP NAME: A001.mov\n* TO CLIP NAME: B001.mov\n")
        code, text = self.go("--edl", str(cut))
        self.assertEqual(code, 0, text)
        self.assertIn("| video events | 2 |", text)
        self.assertIn("| clips delivered but not in the cut | 0 |", text)

    def test_cannot_run_is_not_a_pass(self):
        self.delivery.mkdir()
        self.assertEqual(self.go()[0], 2)                       # nothing to check
        with mock.patch("prep_report.shutil.which", return_value=None):
            self.assertEqual(self.go()[0], 2)
        clip(self.delivery / "A001.mov")
        with contextlib.redirect_stderr(io.StringIO()):         # never write into the delivery
            self.assertEqual(prep_report.main(
                [str(self.delivery), "--out", str(self.delivery / "r")]), 2)
        self.assertFalse((self.delivery / "r").exists())


if __name__ == "__main__":
    unittest.main()
