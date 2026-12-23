"""The script pages of Color Assistant, driven without showing a window. Needs PySide6.

Run from the repo root:  python -m unittest tests.test_app -v
Set COLO_SHOTS to a folder to keep a picture of each state.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "app")]
try:
    from PySide6.QtCore import QEventLoop, QTimer
    import app as colo
    import runner
    import ui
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
        self.qt = ui.make_app()
        self.win = colo.Window(self.root / "home")
        self.addCleanup(setattr, ui, "REPO", ui.REPO)

    def shot(self, name):
        if folder := os.environ.get("COLO_SHOTS"):
            self.win.ensurePolished()
            self.win.grab().save(str(Path(folder) / f"{name}.png"))

    def run_tool(self, tool, *values):
        self.w = self.win.open_tool(tool)
        self.w.process.setWorkingDirectory(str(self.root))    # reports go to the temp folder
        for (_, f, w), v in zip(self.w.form.inputs, values):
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
        self.assertEqual(self.run_tool("copy", src, arc), "Copy complete")
        self.assertEqual(self.run_tool("verify", arc / src.name), "Archive intact")
        (arc / src.name / "a.mov").write_bytes(b"y" * 1000)
        self.assertEqual(self.run_tool("verify", arc / src.name), "Archive damaged or incomplete")
        self.assertIn("a.mov", self.w.view.toPlainText())
        self.assertIn("missing or different", self.run_tool("compare", src, arc / src.name))

    def test_cut_report_is_shown(self):
        old, new = self.root / "v1.edl", self.root / "v2.edl"
        old.write_text(EDL)
        new.write_text(EDL + "002  AX  V  C  00:00:01:00 00:00:02:00 01:00:02:00 01:00:03:00\n"
                             "* FROM CLIP NAME: NEW.mov\n")
        self.assertEqual(self.run_tool("cut", old, new, ""), "Missing : Frame rate")
        self.assertEqual(self.run_tool("cut", old, new, "24"), "Some shots need work")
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
                         "Nothing blocking, with warnings to read")      # no reference
        self.assertEqual(self.run_tool("qc", out, src, cut), "No failures")
        self.assertIn("A001", self.w.view.toPlainText())
        self.assertIsNotNone(self.w.report)                       # the full report, not the log

    def test_pasted_notes(self):
        text = "00:10 à 00:12 La forêt est trop sombre\n\n00:31 Peau trop chaude"
        self.assertEqual(self.run_tool("notes", text, "T_Notes", "24"), "Markers ready")
        self.assertIn("La forêt est trop sombre", self.w.view.toPlainText())
        self.assertTrue((self.root / "marker_edls" / "T_Notes_markers.edl").is_file())
        self.win.settings.sync()
        saved = (self.root / "home" / "settings.ini").read_text()
        self.assertIn("T_Notes", saved)
        self.assertNotIn("sombre", saved)
        self.assertIn("Could not run", self.run_tool("notes", "00:99 x", "T", "24"))

    def test_failures_never_look_like_results(self):
        self.assertEqual(self.run_tool("prep", ""), "Missing : Delivery")
        self.assertIn("Not found", self.run_tool("prep", self.root / "nope"))
        empty = self.root / "empty"
        empty.mkdir()
        self.assertIn("Could not run", self.run_tool("prep", empty))

    def test_a_crash_is_not_a_result(self):
        ui.REPO = self.root
        (self.root / "prep_report.py").write_text("raise KeyError('x')\n")      # Python exits with 1
        self.assertIn("Could not run", self.run_tool("prep", self.root))

    def test_the_interface_is_in_english(self):
        """Every text of the window and of its workers. Comments and docstrings do not count."""
        french = re.compile(r"[àâçéèêëîïôùûœ«»]|\b(le|la|les|des|une?|du|est|dans|avec|pour|aucune?|rien|pas)\b", re.I)
        workers = ("resolve_actions.py", "resolve_watch.py", "scene_match.py", "face_match.py")
        for path in [*(REPO / "app").glob("*.py"), *(REPO / w for w in workers)]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            notes = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in notes:
                    self.assertIsNone(french.search(n.value), f"{path.name}:{n.lineno} {n.value!r}")

    def test_every_page_has_a_place(self):
        placed = [i for _, ids in colo.PLACES for i in ids]
        self.assertEqual(sorted(placed), sorted(self.win.pages))
        for uid in placed:
            self.assertIs(self.win.open_tool(uid), self.win.stack.currentWidget())
        self.assertIs(colo.Window(self.root / "home").stack.currentWidget().__class__,
                      self.win.stack.currentWidget().__class__)      # opens where it was left

    def test_two_tools_at_once(self):
        src = self.root / "p"
        src.mkdir()
        (src / "a").write_bytes(b"1")
        page = self.win.open_tool("copy")
        page.process.setWorkingDirectory(str(self.root))
        for (_, _, w), v in zip(page.form.inputs, (src, self.root)):
            w.setText(str(v))
        page.start()
        self.assertIn("running", self.win.menu.item(0).text())
        self.win.open_tool("prep")
        page.process.waitForFinished(20000)
        self.qt.processEvents()
        self.win.open_tool("copy")
        self.assertNotIn("running", self.win.menu.item(0).text())
        self.assertEqual(self.win.pages["prep"].status.text(), "")

    def test_every_option_exists_in_its_script(self):
        for t in runner.TOOLS:
            code = (REPO / t["script"]).read_text(encoding="utf-8")
            for f in t["fields"]:
                self.assertIn(f'"{f.get("flag", "")}', code, (t["id"], f["label"]))


if __name__ == "__main__":
    unittest.main()
