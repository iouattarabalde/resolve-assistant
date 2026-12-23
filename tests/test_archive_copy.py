"""Synthetic projects for archive_copy.py, in a temp folder.

Run from the repo root:  python -m unittest tests.test_archive_copy -v
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import archive_copy as ac  # noqa: E402


class ArchiveCopy(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.src, self.arc = self.root / "2612_TEST", self.root / "archive"
        self.arc.mkdir()
        for rel, data in {"01_PROJET/é à.drp": b"drp", "02_MEDIAS/A001.mov": os.urandom(300_000),
                          "02_MEDIAS/empty.txt": b"", ".DS_Store": b"junk"}.items():
            p = self.src / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        self.dst = self.arc / "2612_TEST"

    def go(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = ac.main([str(a) for a in args])
        return code, out.getvalue()

    def state(self, folder):
        return {p.relative_to(folder): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in folder.rglob("*") if p.is_file()}

    def test_copy_verify_compare(self):
        before = self.state(self.src)
        code, text = self.go("copy", self.src, self.arc)
        self.assertEqual(code, 0, text)
        self.assertEqual(before, self.state(self.src))
        self.assertFalse((self.dst / ".DS_Store").exists())
        self.assertEqual(self.go("verify", self.dst)[0], 0)
        self.assertEqual(self.go("compare", self.src, self.dst)[0], 0)
        code, text = self.go("copy", self.src, self.arc)       # again : nothing to do
        self.assertEqual(code, 0, text)
        self.assertIn("0 copied, 3 already there", text)

    def test_silent_corruption_is_found(self):
        self.go("copy", self.src, self.arc)
        clip = self.dst / "02_MEDIAS/A001.mov"
        data = bytearray(clip.read_bytes())
        data[1000] ^= 1
        clip.write_bytes(data)
        self.assertEqual(self.go("compare", self.src, self.dst, "--quick")[0], 0)   # its limit
        for args in (("verify", self.dst), ("compare", self.src, self.dst)):
            code, text = self.go(*args)
            self.assertEqual(code, 1, text)
            self.assertIn("A001.mov", text)
        clip.unlink()
        self.assertIn("missing", self.go("verify", self.dst)[1])

    def test_compare_accepts_a_name_written_by_a_mac(self):
        mac = self.root / "mac"
        mac.mkdir()
        (mac / "e\u0301te\u0301.mov").write_bytes(b"1")
        (self.arc / "\u00e9t\u00e9.mov").write_bytes(b"1")
        self.assertEqual(self.go("compare", mac, self.arc)[0], 0)

    def test_verify_does_not_call_an_interrupted_copy_intact(self):
        self.go("copy", self.src, self.arc)
        (self.dst / "late.mov").write_bytes(b"1")
        code, text = self.go("verify", self.dst)
        self.assertEqual(code, 1, text)
        self.assertIn("late.mov : no checksum", text)
        (self.dst / "late.mov").rename(self.dst / ("late.mov" + ac.PART))
        code, text = self.go("verify", self.dst)
        self.assertEqual(code, 1, text)
        self.assertIn("interrupted copy", text)

    def test_never_overwrites(self):
        self.go("copy", self.src, self.arc)
        (self.src / "01_PROJET/é à.drp").write_bytes(b"newer version")
        code, text = self.go("copy", self.src, self.arc)
        self.assertEqual(code, 1, text)
        self.assertEqual((self.dst / "01_PROJET/é à.drp").read_bytes(), b"drp")

    def test_bad_copy_is_not_kept_under_the_real_name(self):
        real = ac.digest
        with mock.patch.object(ac, "digest",
                               lambda p: "0" * 128 if p.name.startswith("A001") else real(p)):
            code, text = self.go("copy", self.src, self.arc)
        self.assertEqual(code, 1, text)
        self.assertFalse((self.dst / "02_MEDIAS/A001.mov").exists())
        self.assertNotIn("02_MEDIAS/A001.mov", ac.read_manifest(self.dst))
        self.assertEqual(self.go("copy", self.src, self.arc)[0], 0)     # the next run repairs it
        self.assertEqual([], list(self.arc.rglob("*" + ac.PART)))

    def test_refusals(self):
        self.assertEqual(self.go("copy", self.src, self.src)[0], 2)
        self.assertEqual(self.go("copy", self.src, self.root)[0], 2)
        self.assertEqual(self.go("verify", self.src)[0], 2)
        self.assertEqual(self.go("compare", self.src, self.src)[0], 2)
        self.assertEqual(self.go("copy", self.root / "nope", self.arc)[0], 2)
        with mock.patch.object(ac.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            code, text = self.go("copy", self.src, self.arc)
        self.assertEqual(code, 2)
        self.assertIn("not enough space", text)
        self.assertFalse(self.dst.exists())


if __name__ == "__main__":
    unittest.main()
