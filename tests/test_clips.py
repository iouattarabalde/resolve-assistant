"""Grade > Find clips, against a fake Resolve.

Run from the repo root:  python -m unittest tests.test_clips -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from desk import Desk, color  # noqa: E402

if color:
    import ui
    from clips_page import classes

CLIPS = [{"name": "A001.mov", "a": 0, "b": 48, "color": "Teal", "flags": ["Red"]},
         {"name": "B001.mov", "a": 48, "b": 96, "group": "INT"},
         {"name": "A001.mov", "a": 96, "b": 144, "on": False},
         {"name": "C001.mxf", "a": 144, "b": 200},
         {"name": "Titre", "a": 200, "b": 220, "media": False}]
MORE = {"clips": CLIPS, "groups": {"INT": {}, "EXT": {}},
        "media": {"A001.mov": {"Video Codec": "ProRes", "Reel Name": "R12"},
                  "B001.mov": {"Video Codec": "ProRes", "Resolution": "1920x1080"},
                  "C001.mxf": {"Video Codec": "XAVC", "Online Status": "Offline"}},
        "metadata": {"C001.mxf": {"Camera Manufacturer": "Sony", "Camera Type": "FX6"}}}


class Clips(Desk):
    tool = "clips"

    def setUp(self):
        super().setUp()
        self.put(**MORE)
        self.wait(lambda: self.link.live, "live")
        again = []                                   # the read asked for here, not the one before it
        self.link.message.connect(lambda m: "timeline" in m and again.append(m))
        self.link.tell({"refresh": True})
        self.wait(lambda: again and len(self.page.clips) == 5 and not self.page.busy, "clips read")
        self.said = []
        self.yes = True
        p = mock.patch.object(ui, "confirm", lambda _, text: self.said.append(text) or self.yes)
        p.start()
        self.addCleanup(p.stop)

    def names(self):
        return [c["name"] for c in self.page.found]

    def pick(self, field, value):
        box = self.page.boxes[field]
        box.setCurrentIndex(box.findData(value))

    def do(self, what, value=None):
        self.page.what.setCurrentIndex(self.page.what.findData(what))
        if what == "group":
            self.page.value.setCurrentText(value)
        elif value is not None:
            self.page.value.setCurrentIndex(self.page.value.findData(value))
        self.page.act()
        self.wait(lambda: not self.page.busy, what)

    def field(self, name):
        return [c.get(name) for c in self.get()["clips"]]

    def test_filters(self):
        before = self.get()
        self.pick("codec", "ProRes")
        self.assertEqual(self.names(), ["A001.mov", "B001.mov", "A001.mov"])
        self.pick("resolution", "1920x1080")                              # filters add up
        self.assertEqual(self.names(), ["B001.mov"])
        self.page.reset()
        self.assertEqual(len(self.names()), 5)
        for field, value, n in (("camera", "Sony FX6", 1), ("color", "Teal", 1), ("flag", "Red", 1),
                                ("group", "INT", 1), ("group", "\0", 4), ("codec", "\0", 1)):
            self.page.reset()
            self.pick(field, value)
            self.assertEqual(len(self.names()), n, (field, value))
        for state, n in (("on", 4), ("off", 1), ("offline", 1)):
            self.page.reset()
            self.page.status.setCurrentIndex(self.page.status.findData(state))
            self.assertEqual(len(self.names()), n, state)
        self.page.reset()
        self.page.search.setText("a001 r12")                              # name and reel
        self.page.show_found()
        self.assertEqual(len(self.names()), 2)
        self.page.reset()
        self.put(tc="01:00:02:00")
        self.wait(lambda: self.link.now.get("frame") == 48, "playhead")
        self.page.start.click()
        self.assertEqual(self.names()[0], "B001.mov")                     # the clip before ends here
        self.page.end.click()
        self.assertEqual(self.names(), ["B001.mov"])
        self.assertEqual(self.get()["clips"], before["clips"])            # looking writes nothing
        self.page.clicked(self.page.list.topLevelItem(0), 0)              # nothing selected : no move
        self.page.list.setCurrentItem(self.page.list.topLevelItem(0))
        self.page.clicked(self.page.list.topLevelItem(0), 0)
        self.wait(lambda: self.get().get("moves") == ["01:00:02:00"], "a click moves")

    def test_color_and_undo(self):
        self.pick("codec", "ProRes")
        self.yes = False
        self.do("color", "Orange")
        self.assertEqual(self.said[-1].splitlines()[0], "3 clips, color Orange")
        self.assertEqual(self.field("color"), ["Teal", None, None, None, None])      # said no
        self.yes = True
        self.do("color", "Orange")
        self.assertEqual(self.field("color")[:3], ["Orange"] * 3)
        self.shot("clips")
        clips = self.get()["clips"]
        clips[1]["color"] = "Pink"                                        # changed by hand since
        self.put(clips=clips)
        self.page.undo()
        self.wait(lambda: not self.page.busy, "undo")
        self.assertEqual(self.field("color")[:3], ["Teal", "Pink", ""])
        self.assertIn("1 changed since", self.page.state.text())
        self.assertFalse(self.page.back.isEnabled())

    def test_flags_shared_by_the_media_or_not(self):
        for shared in (False, True):
            self.put(clips=CLIPS, flags_shared=shared)
            self.pick("codec", "ProRes")
            self.do("flag", "Blue")
            self.assertEqual(sorted(self.field("flags")[0]), ["Blue", "Red"])        # keeps his flag
            self.assertIn("3 clip(s) changed", self.page.state.text())
            self.page.undo()
            self.wait(lambda: not self.page.busy, "undo")
            self.assertEqual(self.field("flags")[0], ["Red"])
            self.assertFalse(self.field("flags")[1])

    def test_enable_and_locked(self):
        self.put(locked=["B001.mov"])
        self.do("off")
        self.assertEqual(self.field("on"), [False, None, False, False, False])
        self.assertIn("1 refused", self.page.state.text())
        self.assertIn("1 already set", self.page.state.text())
        self.page.undo()
        self.wait(lambda: not self.page.busy, "undo")
        self.assertEqual(self.field("on"), [True, None, False, True, True])          # his stays off

    def test_group_leaves_grouped_clips_alone(self):
        self.do("group", "Nuit")
        self.assertIn("changes the Pre-Clip", self.said[-1])
        self.assertEqual(self.field("group"), ["Nuit", "INT", "Nuit", "Nuit", "Nuit"])
        self.assertIn("1 already in another group", self.page.state.text())
        self.page.undo()
        self.wait(lambda: not self.page.busy, "undo")
        self.assertEqual([g or "" for g in self.field("group")], ["", "INT", "", "", ""])
        self.page.regroup.setChecked(True)
        self.do("group", "EXT")
        self.assertEqual(self.field("group"), ["EXT"] * 5)
        self.page.undo()
        self.wait(lambda: not self.page.busy, "undo")
        self.assertEqual(self.field("group")[1], "INT")
        n = len(self.said)
        self.do("group", "  ")
        self.assertEqual(len(self.said), n)                               # no name, no question

    def test_classify(self):
        self.do("by_color", "codec")
        self.assertIn("1 without a value", self.said[-1])
        got = self.field("color")
        self.assertEqual(got[0], got[2])
        self.assertNotEqual(got[0], got[3])
        self.assertIsNone(got[4])                                         # a title has no codec
        self.do("by_color", "offline")
        self.assertNotEqual(self.field("color")[3], self.field("color")[0])
        self.do("by_group", "resolution")
        self.assertEqual(self.field("group"), ["3840x2160", "INT", "3840x2160", "3840x2160", None])

    def test_only_the_selected(self):
        for i in (0, 3):
            self.page.list.topLevelItem(i).setSelected(True)
        self.assertEqual(self.page.run.text(), "Apply to 2 clips")
        self.do("color", "Navy")
        self.assertEqual(self.field("color"), ["Navy", None, None, "Navy", None])

    def test_another_timeline_forgets_the_undo(self):
        self.do("color", "Navy")
        self.assertTrue(self.page.back.isEnabled())
        self.put(timeline="t2")
        self.wait(lambda: self.page.timeline == "t2" and not self.page.busy, "other timeline")
        self.assertFalse(self.page.back.isEnabled())

    def test_leaving_the_page_does_not_cut_the_action(self):
        clips = [{"name": f"P{n}.mov", "a": n * 24, "b": n * 24 + 24} for n in range(150)]
        self.put(clips=clips, slow=0.02)
        self.link.tell({"refresh": True})
        self.wait(lambda: len(self.page.clips) == 150 and not self.page.busy, "read")
        self.page.act()
        self.yes = False
        self.w.close()                                                    # asked, and answered no
        self.assertIn("cuts it off halfway", self.said[-1])
        self.assertTrue(self.w.isVisible())
        self.w.open_tool("prep")
        self.wait(lambda: self.link.process.state().value == 0, "reader rests once done")
        self.assertEqual(set(self.field("color")), {"Orange"})
        self.assertEqual(len(self.page.past), 1)                          # and can be undone

    def test_small_window(self):
        self.w.resize(760, 520)
        self.page.what.setCurrentIndex(self.page.what.findData("group"))
        self.shot("clips_small")
        self.assertGreater(self.page.list.height(), 120)


@unittest.skipIf(color is None, "PySide6 is not installed")
class Pure(unittest.TestCase):
    def test_classes(self):
        clips = [{"uid": 1, "codec": "a"}, {"uid": 2, "codec": "b"}, {"uid": 3, "codec": "b"}, {"uid": 4}]
        self.assertEqual(classes(clips, "codec"), [("b", [2, 3]), ("a", [1])])


if __name__ == "__main__":
    unittest.main()
