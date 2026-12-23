"""Colo Assistant, driven without showing a window. Skipped when PySide6 is not installed.

Run from the repo root:  python -m unittest tests.test_app -v
Set COLO_SHOTS to a folder to keep a picture of each state.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "app")]
try:
    from PySide6.QtCore import QEventLoop, QSettings, QTimer
    import app as colo
except ImportError:
    colo = None

EDL = """TITLE: T
001  AX  V  C  00:00:01:00 00:00:03:00 01:00:00:00 01:00:02:00
* FROM CLIP NAME: A001.mov
"""


@unittest.skipIf(colo is None, "PySide6 is not installed")
class App(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.qt = colo.make_app()
        self.w = colo.Window(QSettings(str(self.root / "s.ini"), QSettings.IniFormat))
        self.w.process.setWorkingDirectory(str(self.root))    # reports go to the temp folder
        self.addCleanup(setattr, colo, "REPO", colo.REPO)

    def shot(self, name):
        if folder := os.environ.get("COLO_SHOTS"):
            self.w.ensurePolished()
            self.w.grab().save(str(Path(folder) / f"{name}.png"))

    def run_tool(self, tool, *values):
        self.w.menu.setCurrentRow([t["id"] for t in colo.TOOLS].index(tool))
        for (_, f, w), v in zip(self.w.pages.currentWidget().inputs, values):
            w.setCurrentIndex(w.findData(v)) if f["kind"] == "choice" else (
                w.setPlainText if f["kind"] == "notes" else w.setText)(str(v))
        loop = QEventLoop()
        self.w.process.finished.connect(loop.quit)
        QTimer.singleShot(30000, loop.quit)
        self.w.start()
        if self.w.process.state() != self.w.process.ProcessState.NotRunning:
            loop.exec()
        self.shot(tool)
        return self.w.status.text()

    def test_archive_then_verify_then_damage(self):
        src, arc = self.root / "-- projet é", self.root / "arc"      # a hostile name on purpose
        src.mkdir(), arc.mkdir()
        (src / "a.mov").write_bytes(b"x" * 1000)
        self.assertEqual(self.run_tool("copy", src, arc), "Copie complète")
        self.assertEqual(self.run_tool("verify", arc / src.name), "Archive intacte")
        (arc / src.name / "a.mov").write_bytes(b"y" * 1000)
        self.assertEqual(self.run_tool("verify", arc / src.name), "Archive endommagée ou incomplète")
        self.assertIn("a.mov", self.w.view.toPlainText())
        self.assertIn("manquent ou diffèrent", self.run_tool("compare", src, arc / src.name))

    def test_cut_report_is_shown(self):
        old, new = self.root / "v1.edl", self.root / "v2.edl"
        old.write_text(EDL)
        new.write_text(EDL + "002  AX  V  C  00:00:01:00 00:00:02:00 01:00:02:00 01:00:03:00\n"
                             "* FROM CLIP NAME: NEW.mov\n")
        self.assertEqual(self.run_tool("cut", old, new, ""), "Il manque : Cadence")
        self.assertEqual(self.run_tool("cut", old, new, "24"), "Il y a des plans à refaire")
        self.assertIn("NEW : new clip", self.w.view.toPlainText())
        self.assertFalse(self.w.open.isHidden())

    def test_qc_and_prep_on_real_clips(self):
        src, out = self.root / "src", self.root / "renders"
        src.mkdir(), out.mkdir()
        for f in (src / "A001.mov", out / "A001.mov"):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=160x90:r=24:d=5", "-c:v", "prores_ks", "-profile:v", "4",
                            "-pix_fmt", "yuv444p10le", "-timecode", "00:00:00:00", str(f)], check=True)
        cut = self.root / "cut.edl"
        cut.write_text(EDL)
        self.assertEqual(self.run_tool("prep", src, cut),
                         "Rien de bloquant, avec des avertissements à lire")      # no reference
        self.assertEqual(self.run_tool("qc", out, src, cut), "Aucun échec")
        self.assertIn("A001", self.w.view.toPlainText())
        self.assertIsNotNone(self.w.report)                       # the full report, not the log

    def test_pasted_notes(self):
        text = "00:10 à 00:12 La forêt est trop sombre\n\n00:31 Peau trop chaude"
        self.assertEqual(self.run_tool("notes", text, "T_Notes", "24"), "Marqueurs prêts")
        self.assertIn("La forêt est trop sombre", self.w.view.toPlainText())
        self.assertTrue((self.root / "marker_edls" / "T_Notes_markers.edl").is_file())
        self.assertNotIn("sombre", (self.root / "s.ini").read_text() if (self.root / "s.ini").exists()
                         else "")
        self.assertIn("N'a pas pu rouler", self.run_tool("notes", "00:99 x", "T", "24"))

    def test_failures_never_look_like_results(self):
        self.assertEqual(self.run_tool("prep", ""), "Il manque : Livraison")
        self.assertIn("Introuvable", self.run_tool("prep", self.root / "nope"))
        empty = self.root / "empty"
        empty.mkdir()
        self.assertIn("N'a pas pu rouler", self.run_tool("prep", empty))

    def test_a_crash_is_not_a_result(self):
        colo.REPO = self.root
        (self.root / "prep_report.py").write_text("raise KeyError('x')\n")      # Python exits with 1
        self.assertIn("N'a pas pu rouler", self.run_tool("prep", self.root))

    def test_every_option_exists_in_its_script(self):
        for t in colo.TOOLS:
            code = (REPO / t["script"]).read_text(encoding="utf-8")
            for f in t["fields"]:
                self.assertIn(f'"{f.get("flag", "")}', code, (t["id"], f["label"]))


if __name__ == "__main__":
    unittest.main()
