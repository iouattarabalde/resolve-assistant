"""Grader > Notes, and the pasted notes sent to Resolve.

Run from the repo root:  python -m unittest tests.test_live_notes -v
"""
from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from desk import START, Desk, color  # noqa: E402

if color:
    from PySide6.QtCore import Qt
    from notebook import Notebook, find, source_frame


class LiveNotes(Desk):
    def rows(self):
        n = self.page.list
        return [n.topLevelItem(i).text(2) for i in range(n.topLevelItemCount())]

    def row(self, text):
        return self.page.list.topLevelItem(self.rows().index(text))

    def selected(self):
        return [i.text(2) for i in self.page.list.selectedItems()]

    def ready(self, n=3):
        self.wait(lambda: len(self.rows()) == n and self.page.clip and self.link.live, "notes")

    def write(self, text):
        self.page.write.setText(text)
        self.page.add()

    def go(self, tc):
        self.put(tc=tc)
        self.wait(lambda: self.page.clock.text() == tc, tc)

    def test_follow_click_and_tick(self):
        self.ready()
        self.assertEqual(self.rows()[1], "Noirs écrasés, é")
        self.assertEqual(self.selected(), ["Peau trop chaude"])           # the note in this clip
        self.assertEqual(self.page.same.topLevelItemCount(), 2)
        self.assertNotIn("moves", self.get())                             # looking moves nothing
        n = self.page.list
        n.itemClicked.emit(n.topLevelItem(1), 2)
        self.wait(lambda: self.page.clock.text() == "01:00:02:12", "jump")
        self.assertEqual(self.get()["moves"], ["01:00:02:12"])
        self.wait(lambda: self.selected() == ["Noirs écrasés, é"], "follow")
        n.topLevelItem(1).setCheckState(0, Qt.Checked)
        self.wait(lambda: len(self.rows()) == 2, "ticked row leaves the to-do list")
        self.assertEqual(self.get()["moves"], ["01:00:02:12"])            # a tick does not move
        self.assertEqual(self.page.count.text(), "1 / 3 done")
        self.assertNotIn("cras", (self.root / "home" / "notes.json").read_text("utf-8"))
        self.page.all.click()
        self.assertEqual(len(self.rows()), 3)
        self.page.next.click()
        self.wait(lambda: self.page.clock.text() == "01:00:05:10", "next to do")
        self.page.back.click()                                            # skips the one done
        self.wait(lambda: self.page.clock.text() == "01:00:00:10", "previous to do")
        self.page.same.itemClicked.emit(self.page.same.topLevelItem(1), 0)
        self.wait(lambda: self.page.clock.text() == "01:00:04:00", "same clip")
        self.w.close()
        self.assertEqual(self.link.process.state().value, 0)
        self.w = self.window()
        self.wait(lambda: self.page.count.text() == "1 / 3 done", "ticks kept")

    def test_changes_in_resolve(self):
        self.ready()
        self.page.list.topLevelItem(0).setCheckState(0, Qt.Checked)
        self.wait(lambda: len(self.rows()) == 2, "tick")
        self.put(timeline="t2")
        self.wait(lambda: self.link.timeline["timeline"] == "t2" and len(self.rows()) == 3, "new cut, no tick")
        self.link.tell({"goto": 60, "timeline": "t1"})                    # a late click
        answers = []
        self.link.count += 1
        self.link.waiting[self.link.count] = ("thumb", lambda r, e: answers.append(e))
        self.link.tell({"n": self.link.count, "do": "add_markers", "timeline": "t1", "markers": []})
        self.wait(lambda: answers, "a late action is refused")
        self.assertIn("changed in the meantime", answers[0])
        self.put(markers={"20": START["markers"]["10"]})
        self.wait(lambda: len(self.rows()) == 1, "markers read again")
        self.assertNotIn("moves", self.get())
        self.put(tc="01:00:06:04")
        self.wait(lambda: self.page.shot.text() == "Titre", "clip without media")
        self.assertEqual(self.page.same.topLevelItemCount(), 0)
        self.put(clips=START["clips"] + [{"name": "C.mov", "a": 160, "b": 200}], tc="01:00:07:00")
        self.wait(lambda: self.page.shot.text() == "C.mov", "edit read again")
        self.put(rendering=True)
        self.wait(lambda: "Rendering" in self.page.state.text(), "render")
        self.link.live = True                                             # a click just before we knew
        self.link.ask("remove_markers", lambda r, e: answers.append(e), token="x")
        self.wait(lambda: len(answers) == 2, "an answer comes even then")
        self.put(rendering=False, timeline=None)
        self.wait(lambda: "Open a timeline" in self.page.state.text(), "no timeline")

    def test_write_edit_delete_undo(self):
        self.ready()
        self.go("01:00:02:20")
        self.write("Vignette à gauche, é")
        self.assertEqual(self.rows()[2], "Vignette à gauche, é")
        self.assertEqual(self.selected(), ["Vignette à gauche, é"])
        self.assertEqual(len(self.get()["markers"]), 3)                   # nothing written in Resolve
        self.page.edit(self.row("Vignette à gauche, é"))
        self.page.fill()                                                  # must not kill the editor
        editor = self.page.list.findChild(color.QWidget, "qt_scrollarea_viewport").findChildren(
            type(self.page.write))[0]
        editor.setText("Vignette à droite")
        self.page.list.itemDelegate().commitData.emit(editor)
        self.page.list.itemDelegate().closeEditor.emit(editor)
        self.wait(lambda: "Vignette à droite" in self.rows(), "edited")
        self.page.edit(self.row("Peau trop chaude"))                      # the client's text stays
        self.assertNotEqual(self.page.list.state(), self.page.list.State.EditingState)
        self.page.delete(self.row("Vignette à droite"))
        self.assertEqual(len(self.rows()), 3)
        self.page.undo()
        self.assertIn("Vignette à droite", self.rows())
        self.page.undo()
        self.assertIn("Vignette à gauche, é", self.rows())
        self.page.undo()
        self.assertEqual(len(self.rows()), 3)
        self.page.undo()                                                  # nothing left : no harm
        self.assertEqual(len(self.rows()), 3)

    def test_a_note_follows_its_shot_and_can_be_carried(self):
        self.ready()
        self.go("01:00:02:12")
        self.write("Sur B")
        self.go("01:00:04:10")
        self.write("Sur le deuxième A")
        moved = [{"name": "B001.mov", "a": 0, "b": 48}, {"name": "A001.mov", "a": 48, "b": 96}]
        self.put(clips=moved, timeline="t2", tc="01:00:00:00")
        self.wait(lambda: self.link.timeline["timeline"] == "t2", "new cut")
        self.assertNotIn("Sur B", self.rows())
        self.assertEqual([o[2] for o in self.page.book.others(self.page.key)], [2])
        self.page.carry(self.page.book.others(self.page.key)[0][0])
        self.assertEqual(self.row("Sur B").text(1), "01:00:00:12")
        self.assertEqual(self.row("Sur le deuxième A").text(1), "clip missing")    # other source part
        self.assertIn("1 clip(s) missing", self.page.state.text())
        self.page.carry(self.page.book.others(self.page.key)[0][0])
        self.assertEqual(self.rows().count("Sur B"), 1)                   # twice does not double
        self.page.clicked(self.row("Sur le deuxième A"), 1)               # nowhere to go : no move
        self.assertNotIn("moves", self.get())

    def test_picture_and_pdf(self):
        self.ready()
        self.assertIsNone(self.page.picture(self.page.entries[0]))
        self.page.pictures.setChecked(True)
        self.put(page="color", tc="01:00:00:10")
        self.wait(lambda: self.page.picture(self.page.entries[0]), "picture")
        self.assertNotIn("moves", self.get())
        self.wait(lambda: self.page.list.topLevelItem(0).icon(1).actualSize(self.page.list.iconSize()).width() > 60)
        icon = self.page.list.topLevelItem(0).icon(1)
        seen = icon.pixmap(self.page.list.iconSize(), icon.Mode.Selected).toImage().pixelColor(20, 20)
        self.assertLess(max(seen.getRgb()[:3]) - min(seen.getRgb()[:3]), 3)   # grey stays grey
        self.write("Une note <b>à moi</b>")
        self.shot("notes_live")
        out = self.root / "n.pdf"
        self.assertTrue(self.page.pdf(out))
        self.assertEqual(out.read_bytes()[:5], b"%PDF-")
        if folder := os.environ.get("COLO_SHOTS"):
            (Path(folder) / "notes.pdf").write_bytes(out.read_bytes())

    def test_long_notes_in_a_small_window(self):
        long = "Dans toute cette séquence les noirs sont trop écrasés et on perd le détail du manteau, " * 2
        self.w.resize(760, 520)
        self.put(markers={"5": {**START["markers"]["10"], "name": long}, **START["markers"]})
        self.ready(4)
        self.shot("notes_small")
        self.assertGreater(self.page.list.visualItemRect(self.page.list.topLevelItem(0)).height(), 40)

    def test_a_quiet_page_stays_quiet(self):
        self.ready()
        self.write("Une note")
        self.page.resize(self.page.width() - 90, self.page.height())
        self.wait(lambda: len(self.rows()) == 4, "note")
        draws = []
        with mock.patch.object(self.page, "wrap", side_effect=lambda: draws.append(1)):
            end = time.monotonic() + 1
            self.wait(lambda: time.monotonic() > end)
        self.assertLess(len(draws), 4)                                    # no redraw on its own

    def test_resolve_opens_later(self):
        self.w.close()
        self.put(open=False)
        self.w = self.window()
        self.wait(lambda: "closed" in self.page.state.text() and self.link.process.state().value == 2, "closed")
        self.assertFalse(self.page.write.isEnabled())
        self.put(open=True)
        self.wait(lambda: len(self.rows()) == 3, "opened")
        self.w.open_tool("clips")                                         # the same reader goes on
        self.assertEqual(self.link.process.state().value, 2)
        self.w.open_tool("prep")
        self.wait(lambda: self.link.process.state().value == 0, "no reader off the live pages")

    def test_a_refused_jump_is_said_then_forgotten(self):
        self.ready()
        self.page.take({"refused": "01:00:02:12"})
        self.assertFalse(self.page.state.isHidden())
        self.go("01:00:01:00")
        self.assertTrue(self.page.state.isHidden())


class Paste(Desk):
    tool = "notes"

    def prepare(self, text, start="01:00:00:00", fps="24"):
        self.page.process.setWorkingDirectory(str(self.root))
        for (_, f, w), v in zip(self.page.form.inputs, (text, "T", fps, start)):
            w.setCurrentIndex(w.findData(v)) if f["kind"] == "choice" else (
                w.setPlainText if f["kind"] == "notes" else w.setText)(v)
        self.page.start()
        self.wait(lambda: not self.page.active() and self.page.status.text() != "Running…", "script")
        self.wait(lambda: self.link.live, "live")

    def test_send_and_take_back(self):
        self.prepare("Très beau\n\n00:00 à 00:02 Noirs\n00:02 Peau\n00:03 Grain")
        self.assertFalse(self.page.send.isHidden())
        self.assertEqual(len(self.get()["markers"]), 3)                   # nothing before the click
        self.shot("paste")
        self.page.send.click()
        self.wait(lambda: "added" in self.page.status.text(), "sent")
        m = self.get()["markers"]
        self.assertEqual(len(m), 7)
        self.assertEqual((m["0"]["name"], m["1"]["name"], m["1"]["duration"]), ("Très beau", "Noirs", 48))
        self.assertIn("1 moved", self.page.status.text())
        self.page.back.click()
        self.wait(lambda: "removed" in self.page.status.text(), "taken back")
        self.assertEqual(self.get()["markers"], START["markers"])         # the client's are intact

    def test_refusals_write_nothing(self):
        for args, why in ((("00:30 x",), "after the end"), (("00:01 x", "00:00:00:00"), "starts at"),
                          (("00:01 x", "01:00:00:00", "25"), "frame rate")):
            self.prepare(*args)
            self.page.send.click()
            self.wait(lambda: why in self.page.status.text(), why)
        self.assertEqual(self.get()["markers"], START["markers"])


@unittest.skipIf(color is None, "PySide6 is not installed")
class Book(unittest.TestCase):
    def test_source_frames(self):
        clip = {"a": 100, "b": 200, "src_a": 1000, "src_b": 1200}         # 59.94 in a 29.97 timeline
        place = [["m", "x", 1000, 1200, 300, 400]]
        for f in range(100, 200):
            self.assertEqual(find(place, "m", source_frame(clip, f)), f + 200)
        back = {"a": 0, "b": 10, "src_a": 50, "src_b": 40}                # reversed
        self.assertEqual(find([["m", "x", 50, 40, 0, 10]], "m", source_frame(back, 3)), 3)
        self.assertEqual(find([["m", "x", 0, 9, 0, 9], ["m", "x", 0, 9, 50, 59]], "m", 4, near=52), 54)

    def test_unreadable_file_is_never_overwritten(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "bad.json"
            for text in ("{oops", "[]"):
                path.write_text(text)
                self.assertFalse(Notebook(path).tick("t", {"frame": 1, "text": "x"}, True))
                self.assertEqual(path.read_text(), text)

    def test_a_failed_save_changes_nothing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            book = Notebook(Path(t) / "n.json")
            clip = {"a": 0, "b": 9, "src_a": 0, "src_b": 9, "media": "m", "name": "x"}
            self.assertTrue(book.add("p/t", "T", clip, 3, "un"))
            with mock.patch("notebook.os.replace", side_effect=PermissionError):
                self.assertIsNone(book.add("p/t", "T", clip, 3, "deux"))
                self.assertFalse(book.undo("p/t"))
            self.assertEqual([n["text"] for n in book.notes("p/t")], ["un"])
            self.assertEqual(json.loads(book.path.read_text("utf-8"))["timelines"]["p/t"]["title"], "T")


if __name__ == "__main__":
    unittest.main()
