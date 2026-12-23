"""Small EDLs for cut_compare.py.

Run from the repo root:  python -m unittest tests.test_cut_compare -v
"""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cut_compare as cc  # noqa: E402
from qc_check import frames_to_tc, read_events  # noqa: E402

FPS = Fraction(24)
H = 3600 * 24
OLD = [("A", 100, 200), ("B", 100, 200), ("C", 100, 200), ("D", 100, 200)]


class CutCompare(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)

    def edl(self, name, shots, extra=None):
        rec, rows = H, ["TITLE: T", "FCM: NON-DROP FRAME"]
        for n, (clip, a, b) in enumerate(shots, 1):
            tcs = " ".join(frames_to_tc(x, FPS) for x in (a, b, rec, rec + b - a))
            rows += [f"{n:03d}  AX  V  C  {tcs}", f"* FROM CLIP NAME: {clip}.mov"]
            rows += (extra or {}).get(n, [])
            rec += b - a
        p = self.root / name
        p.write_text("\n".join(rows) + "\n")
        return p

    def run_it(self, new, extra=None, handles=24):
        old = cc.load(self.edl("old.edl", OLD), FPS)
        r = cc.compare(old, cc.load(self.edl("new.edl", new, extra), FPS), handles)
        return {k: [e["name"] for e in v] for k, v in r.items()}

    def test_same_cut(self):
        r = self.run_it(OLD)
        self.assertEqual(r["same"], ["A", "B", "C", "D"])
        self.assertFalse(any(v for k, v in r.items() if k != "same"))

    def test_each_kind_of_change(self):
        r = self.run_it([("A", 100, 225), ("B", 76, 224), ("C", 300, 400), ("X", 0, 50)])
        self.assertEqual(r["render"], ["A"])               # 25 frames past a 24-frame handle
        self.assertEqual(r["same"], ["B"])                 # exactly inside the handles
        self.assertEqual(r["grade"], ["C", "X"])
        self.assertEqual(r["removed"], ["C", "D"])

    def test_moved_trimmed_and_split_shots_need_no_grade(self):
        r = self.run_it([("D", 100, 200), ("A", 100, 150), ("A", 150, 200), ("B", 120, 180),
                         ("C", 100, 200)])
        self.assertEqual(r["moved"], ["D"])
        self.assertEqual(r["same"], ["A", "A", "B", "C"])
        self.assertFalse(r["grade"] or r["render"] or r["removed"])

    def test_speed(self):
        slow = {2: ["M2   AX       012.0       " + frames_to_tc(100, FPS)]}
        self.assertEqual(self.run_it(OLD, slow)["speed"], ["B"])
        normal = {2: ["M2   AX       024.0       " + frames_to_tc(100, FPS)]}
        self.assertEqual(self.run_it(OLD, normal)["speed"], [])

    def go(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cc.main([str(a) for a in args] + ["--out", str(self.root / "r")])
        return code, out.getvalue()

    def test_files_and_exit_codes(self):
        old, new = self.edl("old.edl", OLD), self.edl("new.edl", OLD + [("X", 0, 48)])
        self.assertEqual(self.go(old, old, "--fps", "24")[0], 0)
        self.assertFalse(list(self.root.glob("r/*.edl")))
        code, text = self.go(old, new, "--fps", "24")
        self.assertEqual(code, 1, text)
        self.assertIn("| 1 | 2.0 s |", text)
        mark = next(self.root.glob("r/*_MARKERS.edl"))
        self.assertIn("|C:ResolveColorRed |M:GRADE X : new clip |D:1", mark.read_text())
        self.assertEqual(read_events(mark)[0]["rec_in"], "01:00:16:16")
        self.assertEqual(self.go(old, self.root / "none.edl", "--fps", "24")[0], 2)

    def test_refuses_what_it_cannot_read(self):
        old = self.edl("old.edl", OLD)
        for name, text in {
                "df.edl": "001  AX  V  C  00:00:01;00 00:00:02;00 01:00:00;00 01:00:01;00\n"
                          "* FROM CLIP NAME: A.mov\n",
                "ax.edl": "001  AX  V  C  00:00:01:00 00:00:02:00 01:00:00:00 01:00:01:00\n",
                "25.edl": "001  AX  V  C  00:00:01:24 00:00:02:00 01:00:00:00 01:00:01:00\n"
                          "* FROM CLIP NAME: A.mov\n",
                "empty.edl": "TITLE: nothing\n"}.items():
            p = self.root / name
            p.write_text(text)
            self.assertEqual(self.go(old, p, "--fps", "24")[0], 2, name)


if __name__ == "__main__":
    unittest.main()
