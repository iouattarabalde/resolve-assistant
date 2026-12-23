"""Deliver > Renders from markers and Pre-render check, against a fake Resolve.

Run from the repo root:  python -m unittest tests.test_render -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from desk import START, Desk, color  # noqa: E402

import render_names  # noqa: E402

if color:
    from PySide6.QtCore import QSettings
    from render_page import RenderPage
    import ui

OPTIONS = {"search": "", "color": "", "skip": 0, "limit": 0, "name": "{num}_{nom}", "start": 1, "pad": 2,
           "step": 1, "length": "marker", "frames": 48, "timeline": "TL"}


def mark(frame, name="", note="", duration=24, color="Blue"):
    return {"frame": frame, "tc": f"01:00:00:{frame:02}", "name": name, "note": note,
            "duration": duration, "color": color}


class Names(unittest.TestCase):
    def plan(self, markers, taken=(), queued=(), length=1000, **options):
        return render_names.plan(markers, length, {**OPTIONS, **options}, set(taken), set(queued))

    def names(self, *a, **k):
        return [x["name"] for x in self.plan(*a, **k)]

    def test_tokens_and_numbers(self):
        m = [mark(20, "B"), mark(5, "A")]
        self.assertEqual(self.names(m), ["01_A", "02_B"])                 # timeline order
        self.assertEqual(self.names(m, start=10, step=10, pad=4), ["0010_A", "0020_B"])
        self.assertEqual(self.names(m, name="{timeline} {tc} {duree} {autre}")[0], "TL 01-00-00-05 24 {autre}")
        self.assertEqual(self.names([mark(0, "{num}")], name="{nom}"), ["{num}"])     # not twice

    def test_names_windows_accepts(self):
        for bad, good in (('a/b:c*?"<>|d', "a-b-c-d"), ("v1.2 ", "v1_2"), (" x \n y ", "x y"), ("é", "é")):
            self.assertEqual(self.names([mark(0, bad)], name="{nom}"), [good])
        for bad in ("", "???", "CON", "x" * 181):
            self.assertTrue(self.plan([mark(0, bad)], name="{name}")[0]["stop"], bad)

    def test_duplicates(self):
        p = self.plan([mark(0, "Plan"), mark(5, "plan"), mark(9, "c"), mark(12, "D")], name="{nom}", taken={"c"}, queued={"d"})
        self.assertEqual([x["stop"] for x in p], ["duplicate name", "duplicate name",
                                                  "already exists in the folder", "already queued"])

    def test_choice(self):
        m = [mark(n, f"p{n}", color="Red" if n % 2 else "Blue") for n in range(6)]
        self.assertEqual(self.names(m, color="Red", name="{nom}"), ["p1", "p3", "p5"])
        self.assertEqual(self.names(m, skip=1, limit=2), ["01_p1", "02_p2"])
        self.assertEqual(self.names(m, search="P4", name="{nom}"), ["p4"])

    def test_lengths(self):
        for note, n in ((" 48 frames ", 48), ("48", 48), ("48f", 48), ("0", None), ("prendre 48", None), ("", None)):
            self.assertEqual(render_names.note_frames(note), n, note)
        go = lambda m, total, how: render_names.plan([m], total, {**OPTIONS, "length": how}, set())[0]  # noqa: E731
        self.assertTrue(go(mark(0, "a", "bonjour"), 1000, "note")["stop"])
        self.assertEqual(go(mark(0, "a"), 1000, "fixed")["frames"], 48)
        end = go(mark(90, "a"), 100, "marker")
        self.assertEqual((end["frames"], end["warn"]), (10, "cut at the end of the timeline"))
        self.assertTrue(go(mark(0, "a", duration=1), 100, "marker")["warn"])


class Render(Desk):
    tool = "render"

    def setUp(self):
        super().setUp()
        self.out = self.root / "sortie"
        self.out.mkdir()
        self.said = []
        p = mock.patch.object(ui, "confirm", lambda _, text: self.said.append(text) or True)
        p.start()
        self.addCleanup(p.stop)
        self.wait(lambda: len(self.page.jobs) == 3, "markers read")

    def test_a_name_saved_in_french_still_works(self):
        old = QSettings(str(self.root / "old.ini"), QSettings.IniFormat)
        old.setValue("render/name", "{num}_{nom}_{duree}")
        page = RenderPage(self.link, old)
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.name.text(), "{num}_{name}_{frames}")

    def ready(self):
        self.page.preset.setCurrentIndex(self.page.preset.findData("ProRes 4444 XQ"))
        self.page.folder.setText(str(self.out))
        self.page.length.setCurrentIndex(self.page.length.findData("fixed"))
        self.page.frames.setValue(12)
        self.page.preview()

    def add(self):
        self.page.run.click()
        self.wait(lambda: not self.page.busy and self.page.state.text(), "added")

    def test_add_and_remove(self):
        self.assertFalse(self.page.run.isEnabled())                       # no preset, no folder
        self.put(jobs=[{"JobId": "his", "TargetDir": "D:/x", "OutputFilename": "his.mov"}])
        self.ready()
        self.assertTrue(self.page.run.isEnabled())
        self.assertNotIn("preset", self.get())                            # planning touches nothing
        self.add()
        self.assertIn("none is started", self.said[0])
        jobs = self.get()["jobs"]
        self.assertEqual(len(jobs), 4)
        self.assertEqual((jobs[1]["MarkIn"], jobs[1]["MarkOut"]), (86410, 86421))     # 12 frames, inclusive
        self.assertEqual((jobs[1]["preset"], jobs[1]["mode"], jobs[1]["OutputFilename"]),
                         ("ProRes 4444 XQ", 1, "TL_v2_01_Peau trop chaude.mov"))
        self.wait(lambda: self.page.jobs[0]["stop"], "names now taken by the queue")
        self.assertFalse(self.page.run.isEnabled())                       # no double add
        self.shot("render")
        self.page.back.click()
        self.wait(lambda: "removed" in self.page.state.text(), "removed")
        self.assertEqual([j["JobId"] for j in self.get()["jobs"]], ["his"])

    def test_all_or_none(self):
        self.ready()
        for trouble in ({"refuse": "TL_v2_03_Il manque un plan"}, {"refuse": None, "shift": 1}):
            self.put(jobs=[], **trouble)
            self.page.say("")
            self.add()
            self.wait(lambda: "The queue is as it was" in self.page.state.text(), "all taken back")
            self.assertEqual(self.get()["jobs"], [])

    def test_trimmed_since(self):
        self.ready()
        self.put(clips=START["clips"][:2])                                # the end moved, same clip shown
        self.add()
        self.wait(lambda: "shorter than before" in self.page.state.text(), "refused")
        self.assertNotIn("preset", self.get())
        self.wait(lambda: "after the end" in self.page.jobs[-1]["stop"], "seen")
        self.assertFalse(self.page.run.isEnabled())

    def test_existing_file_and_missing_folder(self):
        self.ready()
        (self.out / "tl_v2_02_.mov").touch()
        (self.out / "TL_v2_01_peau trop chaude.mov").touch()
        self.page.run.click()                                             # read again at the click
        self.assertEqual(self.said, [])
        self.assertIn("already exists", self.page.jobs[0]["stop"])
        self.page.folder.setText(str(self.root / "nulle part"))
        self.page.run.setEnabled(True)
        self.page.add()
        self.assertIn("does not exist", self.page.state.text())
        self.assertNotIn("jobs", self.get())

    def test_choices_are_kept(self):
        self.ready()
        self.page.name.setText("X_{num}")
        self.page.preview()
        self.add()
        self.w.close()
        self.w = self.window()
        self.wait(lambda: self.page.preset.currentData() == "ProRes 4444 XQ", "preset")
        self.assertEqual((self.page.name.text(), self.page.frames.value(), self.page.folder.text()),
                         ("X_{num}", 12, str(self.out)))
        self.w.resize(760, 520)
        self.shot("render_small")
        self.assertGreater(self.page.list.height(), 80)


class Check(Desk):
    tool = "check"

    def grade(self, checker=False, tool=False):
        self.put(clips=[{**START["clips"][0], "group": "INT",
                         "graph": {"1": [["Peau", True, []], ["fx", tool, ["OFX: Face-Off 1.2"]]]}},
                        START["clips"][1]],
                 groups={"INT": {"pre": [["CST", True, []]], "post": []}},
                 timeline_graph=[["Checker", checker, ["OFX: DCTL"]]])
        self.wait(lambda: self.link.live, "live")
        self.link.tell({"refresh": True})
        self.wait(lambda: self.link.timeline["clips"] == 2, "read")

    def check(self):
        self.page.run.click()
        self.wait(lambda: not self.page.busy, "check")
        return self.page.state.text()

    def test_clean(self):
        self.grade()
        self.assertEqual(self.check(), "Nothing found, 4 nodes read")
        self.assertNotIn("switched", self.get())

    def test_lit_tools(self):
        self.grade(checker=True, tool=True)
        self.assertIn("2 thing(s)", self.check())
        self.shot("check")
        rows = [self.page.list.topLevelItem(i) for i in range(2)]
        self.assertEqual([r.text(0) for r in rows], ["Checker", "OFX: Face-Off 1.2"])
        self.page.clicked(rows[0], 0)                                     # the timeline has no place to go
        self.page.words.setText("Grain")
        self.assertIn("Nothing found", self.check())
        self.page.words.setText(" , ")
        self.assertIn("at least one name", self.check())

    def test_nothing_read_is_not_a_pass(self):
        self.put(clips=START["clips"][:1])
        self.wait(lambda: self.link.live, "live")
        self.assertIn("Not checked", self.check())

    def test_forgotten_switch(self):
        self.grade()
        s = self.get()
        s["clips"][0]["graph"]["1"][0][1] = False
        self.put(**s)
        journal = self.root / "home" / "switched_off.json"
        journal.write_text(json.dumps({"t1": [["clip|i0|1", 1, "Peau"], ["clip|gone|1", 1, "Peau"]],
                                       "t9": [["timeline", 1, "x"]]}), encoding="utf-8")
        self.assertIn("2 thing(s)", self.check())
        self.page.light.click()
        self.wait(lambda: self.get()["clips"][0]["graph"]["1"][0][1], "lit again")
        self.wait(lambda: not self.page.busy and "1 thing(s)" in self.page.state.text(), "checked again")
        self.page.forget.click()
        self.wait(lambda: "Nothing found" in self.page.state.text(), "forgotten")
        self.assertEqual(list(json.loads(journal.read_text("utf-8"))), ["t9"])       # other timelines stay


if __name__ == "__main__":
    unittest.main()
