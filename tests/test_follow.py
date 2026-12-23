"""The page "Suivi des notes" with the real reader process and a fake Resolve.

Run from the repo root:  python -m unittest tests.test_follow -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "app")]
try:
    from PySide6.QtCore import QSettings, Qt
    import app as colo
except ImportError:
    colo = None

START = {"open": True, "timeline": "t1", "tc": "01:00:00:00",
         "clips": [{"name": "A001.mov", "a": 0, "b": 48}, {"name": "B001.mov", "a": 48, "b": 96},
                   {"name": "A001.mov", "a": 96, "b": 144}, {"name": "Titre", "a": 144, "b": 160,
                                                              "media": False}],
         "markers": {"10": {"name": "Peau trop chaude", "note": "", "color": "Cyan", "duration": 1},
                     "60": {"name": "", "note": "Noirs écrasés, é", "color": "Yellow", "duration": 5},
                     "130": {"name": "Il manque un plan", "note": "", "color": "Red", "duration": 1}}}


@unittest.skipIf(colo is None, "PySide6 is not installed")
class Follow(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.file = self.root / "resolve.json"
        self.put(**START)
        env = mock.patch.dict(os.environ, {"FAKE_RESOLVE": str(self.file),
                                           "RESOLVE_SCRIPT_API": str(REPO / "tests" / "fake_resolve")})
        env.start()
        self.addCleanup(env.stop)
        self.qt = colo.make_app()
        self.w = self.window()

    def window(self):
        w = colo.Window(QSettings(str(self.root / "s.ini"), QSettings.IniFormat), self.root / "t.json")
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.menu.setCurrentRow(len(colo.TOOLS))
        w.show()
        self.page = w.follow
        return w

    def get(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def put(self, **changes):
        now = self.get() if self.file.exists() else {}
        tmp = self.root / "x.tmp"
        tmp.write_text(json.dumps({**now, **changes}), encoding="utf-8")
        for _ in range(50):                   # Windows refuses while the reader has it open
            try:
                return os.replace(tmp, self.file)
            except PermissionError:
                time.sleep(0.02)
        self.fail("could not write the fake state")

    def wait(self, test, why=""):
        end = time.monotonic() + 12
        while time.monotonic() < end:
            self.qt.processEvents()
            if test():
                return
            time.sleep(0.01)
        self.fail(f"never happened : {why} | {self.page.state.text()} | {self.page.clock.text()}")

    def rows(self):
        n = self.page.notes
        return [n.topLevelItem(i).text(2) for i in range(n.topLevelItemCount())]

    def selected(self):
        return [i.text(2) for i in self.page.notes.selectedItems()]

    def shot(self, name):
        if folder := os.environ.get("COLO_SHOTS"):
            self.w.grab().save(str(Path(folder) / f"{name}.png"))

    def test_follow_click_and_tick(self):
        self.wait(lambda: len(self.rows()) == 3 and self.page.clip, "notes")
        self.assertEqual(self.rows()[1], "Noirs écrasés, é")
        self.assertEqual(self.selected(), ["Peau trop chaude"])           # the note in this clip
        self.assertEqual(self.page.same.topLevelItemCount(), 2)
        self.assertNotIn("moves", self.get())                             # looking moves nothing
        self.shot("follow")

        n = self.page.notes
        n.itemClicked.emit(n.topLevelItem(1), 2)
        self.wait(lambda: self.page.clock.text() == "01:00:02:12", "jump")
        self.assertEqual(self.get()["moves"], ["01:00:02:12"])
        self.wait(lambda: self.selected() == ["Noirs écrasés, é"], "follow")

        n.topLevelItem(1).setCheckState(0, Qt.Checked)
        self.wait(lambda: len(self.rows()) == 2, "ticked row leaves the to-do list")
        self.assertEqual(self.get()["moves"], ["01:00:02:12"])            # a tick does not move
        self.assertEqual(self.page.count.text(), "1 / 3 faites")
        self.assertNotIn("cras", (self.root / "t.json").read_text())
        self.page.all.click()
        self.assertEqual(len(self.rows()), 3)
        self.page.next.click()
        self.wait(lambda: self.page.clock.text() == "01:00:05:10", "next to do")
        self.page.back.click()                                            # skips the one done
        self.wait(lambda: self.page.clock.text() == "01:00:00:10", "previous to do")
        self.page.same.itemClicked.emit(self.page.same.topLevelItem(1), 0)
        self.wait(lambda: self.page.clock.text() == "01:00:04:00", "same clip")

        self.w.close()
        self.assertEqual(self.page.process.state(), self.page.process.ProcessState.NotRunning)
        self.w = self.window()
        self.wait(lambda: self.page.count.text() == "1 / 3 faites", "ticks kept")

    def test_changes_in_resolve(self):
        self.wait(lambda: len(self.rows()) == 3 and self.page.clip, "notes")
        self.page.notes.topLevelItem(0).setCheckState(0, Qt.Checked)
        self.wait(lambda: len(self.rows()) == 2, "tick")
        old = self.page.uid
        self.put(timeline="t2")
        self.wait(lambda: self.page.uid == "t2" and len(self.rows()) == 3, "a new cut starts unticked")
        self.page.tell({"goto": 60, "timeline": old})                     # a late click
        self.put(markers={"20": START["markers"]["10"]})
        self.wait(lambda: len(self.rows()) == 1, "markers read again")
        self.assertNotIn("moves", self.get())
        self.put(tc="01:00:06:04")
        self.wait(lambda: self.page.shot.text() == "Titre", "clip without media")
        self.assertEqual(self.page.same.topLevelItemCount(), 0)
        self.put(clips=START["clips"] + [{"name": "C.mov", "a": 160, "b": 200}], tc="01:00:07:00")
        self.wait(lambda: self.page.shot.text() == "C.mov", "edit read again")
        self.put(rendering=True)
        self.wait(lambda: "Rendu" in self.page.state.text(), "render")
        self.put(rendering=False, timeline=None)
        self.wait(lambda: "Ouvre une timeline" in self.page.state.text(), "no timeline")

    def test_a_refused_jump_is_said_then_forgotten(self):
        self.wait(lambda: self.page.clip, "live")
        self.page.take({"refused": "01:00:02:12"})
        self.assertFalse(self.page.state.isHidden())
        self.put(tc="01:00:01:00")
        self.wait(lambda: self.page.state.isHidden(), "message gone")

    def test_long_notes_in_a_small_window(self):
        long = "Dans toute cette séquence les noirs sont trop écrasés et on perd le détail du manteau, " * 2
        self.w.resize(720, 480)
        self.put(markers={"5": {**START["markers"]["10"], "name": long}, **START["markers"]})
        self.wait(lambda: len(self.rows()) == 4, "notes")
        self.shot("follow_small")
        row = self.page.notes.visualItemRect(self.page.notes.topLevelItem(0))
        self.assertGreater(row.height(), 40)                              # wrapped, not cut

    def test_resolve_opens_later(self):
        self.w.close()
        self.put(open=False)
        self.w = self.window()
        self.wait(lambda: "fermé" in self.page.state.text() and self.page.process.state().value == 2, "closed")
        self.shot("follow_closed")
        self.put(open=True)
        self.wait(lambda: len(self.rows()) == 3, "opened")
        self.w.menu.setCurrentRow(0)                                      # no reader off the page
        self.assertEqual(self.page.process.state().value, 0)

    def test_unreadable_ticks_are_never_overwritten(self):
        path = self.root / "bad.json"
        path.write_text("{oops")
        self.assertFalse(colo.Ticks(path).set("t", {"frame": 1, "text": "x"}, True))
        self.assertEqual(path.read_text(), "{oops")


if __name__ == "__main__":
    unittest.main()
