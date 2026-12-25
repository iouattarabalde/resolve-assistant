"""Grade > Scenes, with the real shot_match.py in its own process and a fake Resolve.

Run from the repo root:  python -m unittest tests.test_scenes -v
"""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from desk import Desk, color  # noqa: E402

if color:
    import resolve_actions
    import ui
    from PySide6.QtCore import Qt
try:
    import tifffile  # noqa: F401
    import shot_match
except ImportError:
    shot_match = None

HERO = {"24": {"name": "Hero", "note": "", "color": "Cream", "duration": 1, "customData": "shot_match_hero"}}


def clip(n, light, flags=("Blue",), **more):
    """Linear is node 1 of layer 3. The second node there was switched off by hand."""
    return {"name": f"A{n:03}.mov", "a": n * 48, "b": n * 48 + 48, "light": light, "flags": list(flags),
            "graph": {"1": [["Input", True, []]], "2": [["", True, []]],
                      "3": [["Linear", True, []], ["Main", False, []]], "4": [["Scene", True, []]]},
            "cdl": {"4": cdl(1.1)}, **more}


def cdl(gain):
    return {"NodeIndex": "1", "Slope": f"{gain} {gain} {gain}", "Offset": "0 0 0", "Power": "1 1 1",
            "Saturation": "1"}


class Base(Desk):
    tool = "scenes"
    clips = [clip(0, 1.0, marks=HERO), clip(1, 1.3), clip(2, 0.8), clip(3, 1.0, ["Cyan"]),
             clip(4, 1.0, [])]

    def setUp(self):
        super().setUp()
        self.w.settings.setValue("scenes/frames", str(self.root / "frames"))
        self.put(clips=json.loads(json.dumps(self.clips)), markers={}, layers="4", page="color")
        self.wait(lambda: self.link.live, "live")
        self.link.tell({"refresh": True})
        self.wait(lambda: len(self.page.clips) == len(self.clips) and self.free(), "clips read")
        self.said, self.yes = [], True
        p = mock.patch.object(ui, "confirm", lambda _, text: self.said.append(text) or self.yes)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.page.shut)
        self.open("Blue")

    def free(self):
        return not self.page.busy and not self.page.active() and not self.link.waiting

    def open(self, scene):
        t = self.page.scenes
        row = next(t.topLevelItem(n) for n in range(t.topLevelItemCount())
                   if t.topLevelItem(n).data(0, Qt.UserRole) == scene)
        t.setCurrentItem(row)
        return row

    def states(self):
        t = self.page.scenes
        return {t.topLevelItem(n).data(0, Qt.UserRole): t.topLevelItem(n).text(2)
                for n in range(t.topLevelItemCount())}

    def select(self, *names):
        g = self.page.grid
        for n in range(g.count()):
            g.item(n).setSelected(g.item(n).data(Qt.UserRole)["name"] in names)

    def run_it(self, button, why=""):
        self.assertTrue(button.isEnabled(), f"{button.text()} is off : {self.page.state.text()}")
        button.click()
        self.settle(why or button.text())

    def settle(self, why):
        end = time.monotonic() + 60
        calm = 0
        while calm < 8:                       # some answers start the next question
            self.qt.processEvents()
            calm = calm + 1 if self.free() else 0
            self.assertLess(time.monotonic(), end, f"{why} : {self.page.state.text()}")
            time.sleep(0.01)

    def text(self):
        return self.page.state.text()

    def nodes(self):
        return [c["graph"] for c in self.get()["clips"]]

    def slopes(self, layer="3"):
        return [round(float(c["cdl"][layer]["Slope"].split()[1]), 2) if layer in c["cdl"] else None
                for c in self.get()["clips"]]


@unittest.skipIf(shot_match is None, "shot_match needs numpy and tifffile")
class Group(Base):
    def test_same_names_as_shot_match(self):
        self.assertEqual(resolve_actions.LINEAR, (shot_match.LINEAR_LAYER, shot_match.LINEAR_LABEL))
        self.assertEqual((resolve_actions.HERO, resolve_actions.HERO_DATA),
                         (shot_match.HERO_MARKER, shot_match.HERO_MARKER_DATA))
        import clips_page
        self.assertEqual(tuple(clips_page.FLAGS), shot_match.FLAG_COLOURS)

        from scenes_page import scene_name
        for s in (*shot_match.FLAG_COLOURS, shot_match.NO_FLAG):
            self.assertEqual(scene_name(s), "Scene " + shot_match.scene_label(s))

    def test_says_so_before_resolve_moves(self):
        self.yes = False
        self.run_it(self.page.go)
        self.assertIn("Edit page", self.said[-1])
        self.assertIsNone(self.page.plan)                           # refused : nothing started
        self.yes = True
        self.run_it(self.page.go)
        self.assertIsNotNone(self.page.plan)
        asked = len(self.said)
        self.run_it(self.page.recheck)
        self.assertEqual((asked, len(self.said)), (2, 2))           # once a session is enough

    def test_list_and_pictures(self):
        self.assertEqual(self.states(), {"Blue": "Ready", "Cyan": "No hero", "No flag": "To sort"})
        self.wait(lambda: sum(bool(p) for p in self.page.pix.values()) >= 3, "pictures")
        self.assertIn("Hero", self.page.grid.item(0).text())
        self.assertNotIn("moves", self.get())                       # the playhead stayed
        self.shot("scenes")

    def test_move_and_undo(self):
        self.select("A002.mov")
        self.page.to.setCurrentIndex(self.page.to.findData("Cyan"))
        self.run_it(self.page.move_to)
        self.assertEqual(self.get()["clips"][2]["flags"], ["Cyan"])  # replaced, not added
        self.run_it(self.page.back)
        self.assertEqual(self.get()["clips"][2]["flags"], ["Blue"])

    def test_a_flag_that_follows_the_media_is_said(self):
        clips = self.get()["clips"]
        clips[2]["name"] = clips[4]["name"] = "SAME.mov"
        clips[2]["flags"] = []
        self.put(clips=clips, flags_shared=True)
        self.run_it(self.page.refresh)
        self.open("No flag")
        self.page.grid.item(0).setSelected(True)
        self.page.to.setCurrentIndex(self.page.to.findData("Red"))
        self.run_it(self.page.move_to)
        self.wait(lambda: "same media" in self.text(), "said")

    def test_choose_the_hero(self):
        self.select("A001.mov")
        self.run_it(self.page.pick)
        heroes = [bool(c.get("marks")) for c in self.get()["clips"]]
        self.assertEqual(heroes, [False, True, False, False, False])
        clips = self.get()["clips"]
        clips[1]["marks"]["24"]["customData"] = ""                  # as if placed by hand
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.select("A002.mov")
        self.run_it(self.page.pick)
        self.assertIn("placed by hand", self.text())
        self.assertFalse(self.get()["clips"][2].get("marks"))

    def test_several_flags_are_said_before_shot_match_starts(self):
        clips = self.get()["clips"]
        clips[3]["flags"] = ["Cyan", "Red"]
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.open("Blue")
        self.page.go.click()
        self.assertFalse(self.page.active())
        self.assertIn("several flags", self.text())


@unittest.skipIf(shot_match is None, "shot_match needs numpy and tifffile")
class Preview(Base):
    def test_preview_writes_nothing(self):
        before = self.get()
        self.run_it(self.page.go)
        after = self.get()
        self.assertIn("Nothing was written", self.text())
        for k in ("clips", "tc", "page"):                           # nodes, wheels, versions, playhead
            self.assertEqual(before[k], after[k], k)
        self.assertEqual(self.states()["Blue"], "Previewed")
        self.assertEqual(self.page.stack.currentIndex(), 1)
        self.assertEqual(self.page.go.text(), "Write 2 shots")
        gains = {r["name"]: r["gain"][1] for r in self.page.plan["rows"] if not r["hero"]}
        self.assertAlmostEqual(gains["A001.mov"], 1 / 1.3, delta=0.05)
        self.assertAlmostEqual(gains["A002.mov"], 1 / 0.8, delta=0.08)
        for r in self.page.plan["rows"]:
            self.assertTrue((self.page.folder() / r["after"]).is_file())
        self.assertEqual({p.name for p in (self.root / "home" / "scenes" / "t1").iterdir()}, {"Blue"})
        self.shot("apercu")
        # a scene that changed says so, and offers the preview again
        clips = self.get()["clips"]
        clips[4]["flags"] = ["Blue"]
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.assertEqual(self.states()["Blue"], "To redo")
        self.assertEqual(self.page.go.text(), "Redo preview")

    def test_stop_puts_every_node_back(self):
        before = self.nodes()
        self.put(slow=0.15)
        self.page.go.click()
        self.wait(lambda: self.get()["clips"][1]["graph"]["4"][0][1] is False
                  or "Frames" in self.text(), "capture")
        self.assertTrue(self.link.locked)
        said = []
        self.link.ask("switch", lambda r, e: said.append(e))        # nothing else may touch the nodes
        self.assertIn("ShotMatch is working", said[0])
        self.page.stop.click()
        self.settle("stop")
        self.assertIn("Stopped", self.text())
        self.assertEqual(self.nodes(), before)
        self.assertEqual(self.states()["Blue"], "Ready")
        self.assertFalse(self.link.locked)

    def test_closing_the_window_stops_it_first(self):
        before = self.nodes()
        self.put(slow=0.1)
        self.page.go.click()
        self.wait(lambda: "Frames" in self.text(), "capture")
        self.yes = False
        self.assertFalse(self.w.close())
        self.yes = True
        self.assertTrue(self.w.close())
        self.assertFalse(self.page.active())
        self.assertEqual(self.nodes(), before)

    def test_propose_scenes(self):
        self.page.warned = True                                     # that question has its own test
        self.yes = False
        self.run_it(self.page.map)
        self.assertIn("4 shots with a flag", self.said[-1])
        self.assertEqual([c["flags"] for c in self.get()["clips"]], [c["flags"] for c in self.clips])
        self.yes = True
        self.run_it(self.page.map)
        flags = [c["flags"] for c in self.get()["clips"]]
        self.assertTrue(all(len(f) <= 1 for f in flags), flags)
        self.assertIn("moved", self.text())

    def test_propose_a_hero(self):
        clips = self.get()["clips"]
        clips[0]["marks"] = {}
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.assertEqual(self.states()["Blue"], "No hero")
        self.run_it(self.page.offer)
        self.assertEqual(sum(bool(c.get("marks")) for c in self.get()["clips"]), 1)
        self.assertEqual(self.states()["Blue"], "Ready")


@unittest.skipIf(shot_match is None, "shot_match needs numpy and tifffile")
class Faces(Base):
    """The set says one thing, the faces another : same set light everywhere, faces apart."""
    clips = [clip(0, 1.0, marks=HERO, face=1.0), clip(1, 1.0, face=1.4), clip(2, 1.0, face=1.4),
             clip(3, 1.3, []), clip(4, 1.0, [])]

    def gains(self):
        return {r["name"]: r["gain"][1] for r in self.page.plan["rows"]}

    def test_the_faces_lead(self):
        self.run_it(self.page.go)
        self.assertAlmostEqual(self.gains()["A001.mov"], 1 / 1.4, delta=0.04)    # darker, set or not
        rows = self.page.rows
        self.assertFalse(rows.isColumnHidden(1))
        for r in self.page.plan["rows"]:
            for name in r["face"]:
                self.assertTrue((self.page.folder() / name).is_file())
        self.shot("visages")
        self.page.view.click()
        for width, frame in ((1600, 144), (820, 96)):                 # the hero beside each frame too
            self.page.resize(width, 700)
            self.assertEqual(rows.iconSize().width(), frame)
            self.assertGreaterEqual(rows.columnWidth(1), frame)
            self.assertFalse(rows.topLevelItem(0).icon(1).isNull())
        self.shot("visages_plans")
        self.run_it(self.page.go, "write")
        self.assertIn("2 shots written", self.text())
        self.page.stack.setCurrentIndex(0)
        self.page.by.setCurrentIndex(self.page.by.findData("set"))
        self.page.enable()
        self.run_it(self.page.go)
        self.assertAlmostEqual(self.gains()["A001.mov"], 1.0, delta=0.12)

    def test_one_value_a_recording(self):
        clips = self.get()["clips"]
        clips[1].update(file="REC", face=1.4)
        clips[2].update(file="REC", face=1.0)                        # the head turned, not the light
        clips[3].update(file="REC", face=None, flags=["Blue"], light=1.0)      # and one without a face
        clips[4]["flags"] = ["Blue"]
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.run_it(self.page.go)
        g = self.gains()
        self.assertEqual(g["A001.mov"], g["A002.mov"])
        self.assertEqual(g["A001.mov"], g["A003.mov"])
        row = next(r for r in self.page.plan["rows"] if r["name"] == "A004.mov")
        self.assertIn("no face", row["doubt"][0])

    def test_a_finished_edit_is_not_one_recording(self):
        """Every shot from one file, each starting in it where the one before ends."""
        clips = self.get()["clips"] + [clip(5, 1.0), clip(6, 1.0)]
        for n, c in enumerate(clips):
            c.update(file="EDIT", flags=["Blue"], src=n * 48, light=1.0, face=(1.0, 1.4, .8, None, None, 1.0, 1.0)[n])
        clips[3]["light"] = 1.3
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.run_it(self.page.go)
        g = self.gains()
        self.assertAlmostEqual(g["A001.mov"], 1 / 1.4, delta=0.05)
        self.assertAlmostEqual(g["A002.mov"], 1 / .8, delta=0.08)
        self.assertLess(g["A003.mov"], .9)                            # no face : the set, not the hero's Gain
        for n, c in enumerate(clips):
            c["src"] = n * 500                                        # the same file, now a camera's
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.page.stack.setCurrentIndex(0)
        self.run_it(self.page.go)
        self.assertEqual(self.gains()["A001.mov"], self.gains()["A005.mov"])

    def test_light_that_changes_in_a_recording(self):
        clips = self.get()["clips"]
        clips[1].update(file="REC", face=1.0)
        clips[2].update(file="REC", face=.5, light=.5)               # face and set both : the light did
        clips[3].update(file="REC", face=1.0, light=1.0, flags=["Blue"])
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.run_it(self.page.go)
        self.assertGreater(self.gains()["A002.mov"], self.gains()["A001.mov"] * 1.3)

    def test_a_preview_of_before_the_faces_is_not_offered(self):
        self.run_it(self.page.go)
        path = self.page.folder() / "plan.json"
        plan = json.loads(path.read_text(encoding="utf-8"))
        del plan["by"]
        path.write_text(json.dumps(plan), encoding="utf-8")
        self.page.show_plan()
        self.assertIsNone(self.page.plan)
        self.assertEqual(self.page.stack.currentIndex(), 0)
        self.assertEqual(self.page.chosen(), [])

    def test_a_hero_without_a_face(self):
        clips = self.get()["clips"]
        clips[0]["face"] = None
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.run_it(self.page.go)
        self.assertEqual(self.page.plan["by"], "set")
        self.assertIn("hero's face", self.page.lead_text.text())


@unittest.skipIf(shot_match is None, "shot_match needs numpy and tifffile")
class Write(Base):
    def setUp(self):
        super().setUp()
        self.run_it(self.page.go, "preview")
        self.clean = self.get()

    def same_grades(self, *skip):
        for n, (a, b) in enumerate(zip(self.clean["clips"], self.get()["clips"])):
            if n not in skip:
                for k in ("graph", "cdl"):
                    self.assertEqual(a.get(k), b.get(k), f"clip {n} {k}")
            self.assertEqual(b.get("version", "Version 1"), "Version 1")
            self.assertFalse(b.get("versions"), f"clip {n} kept a version")

    def test_write_then_go_back(self):
        self.run_it(self.page.go)
        self.assertIn("layer 3", self.said[-1])
        self.assertIn("2 shots written and checked", self.text())
        self.assertAlmostEqual(self.slopes()[1], 1 / 1.3, delta=0.05)
        self.assertAlmostEqual(self.slopes()[2], 1 / 0.8, delta=0.08)
        self.assertEqual(self.slopes("4"), [1.1] * 5)
        self.same_grades(1, 2)                                       # and no version left behind
        self.assertEqual(self.states()["Blue"], "Matched")
        self.assertEqual(self.get()["page"], "color")
        self.shot("ecrit")
        self.run_it(self.page.restore)
        self.assertIn("2 shots put back", self.text())
        self.same_grades(1, 2)
        for n in (1, 2):
            self.assertEqual(self.get()["clips"][n]["cdl"]["3"]["Slope"], "1.0000 1.0000 1.0000")
        self.assertEqual(self.states()["Blue"], "Previewed")
        self.assertFalse(self.page.batch())

    def test_goes_back_to_his_own_gain_even_after_two_matches(self):
        clips = self.get()["clips"]
        clips[1]["cdl"]["3"] = cdl(1.4)
        self.put(clips=clips)
        self.run_it(self.page.go)
        self.page.stack.setCurrentIndex(0)
        self.page.enable()
        self.run_it(self.page.go, "preview again")
        self.run_it(self.page.go, "write again")
        self.assertIn("2 shots written", self.text())
        self.assertAlmostEqual(self.slopes()[1], 1 / 1.3, delta=0.05)
        self.run_it(self.page.restore)
        self.assertAlmostEqual(self.slopes()[1], 1.4, delta=0.02)
        self.assertFalse(self.page.written())

    def test_a_node_that_holds_more_than_a_gain_is_left_alone(self):
        clips = self.get()["clips"]
        clips[1]["cdl"]["3"] = {**cdl(1.2), "Power": "0.8 0.8 0.8"}
        self.put(clips=clips)
        self.clean = self.get()
        self.run_it(self.page.go)
        self.assertIn("more than a Gain", self.text())
        self.assertIn("1 shot written", self.text())
        self.same_grades(2)

    def test_undo_in_the_wrong_layer(self):
        self.run_it(self.page.go)
        self.clean = self.get()
        self.put(shown=4)
        self.run_it(self.page.restore)
        self.assertIn("Show layer 3", self.text())
        self.same_grades()
        self.put(shown=3)
        self.run_it(self.page.restore)
        self.assertIn("2 shots put back", self.text())

    def test_a_run_cut_short_can_still_go_back(self):
        """Power cut after the write : the copy is still there, and the journal names it."""
        self.run_it(self.page.go)
        clips, written = self.get()["clips"], self.page.written()
        clips[1]["versions"] = {"Before ShotMatch": {k: self.clean["clips"][1][k] for k in ("graph", "cdl")}}
        next(e for e in written[0]["items"] if e["uid"] == "i1")["spare"] = "Before ShotMatch"
        self.put(clips=clips)
        self.page.keep(written)
        self.run_it(self.page.restore)
        self.assertIn("2 shots put back", self.text())
        self.same_grades(2)

    def test_a_copy_resolve_will_not_rename_is_named(self):
        self.put(shown_until=3, no_rename=True)
        self.run_it(self.page.go)
        self.assertIn("Before ShotMatch", self.text())
        n, = [n for n, c in enumerate(self.get()["clips"]) if c.get("version") == "Before ShotMatch"]
        for key in ("graph", "cdl"):                                 # on the good grade, under that name
            self.assertEqual(self.get()["clips"][n].get(key), self.clean["clips"][n].get(key))

    def test_an_older_match_in_its_own_version(self):
        clips = self.get()["clips"]
        clips[1].update(version="ShotMatch", versions={"Version 1": {k: clips[1][k] for k in ("graph", "cdl")}})
        self.put(clips=clips)
        self.page.keep([{"scene": "Blue", "plan": "x", "made": "y", "items": [
            {"uid": "i1", "before": "Version 1", "after": "ShotMatch"}]}])
        self.page.enable()
        self.run_it(self.page.restore)
        self.assertEqual(self.get()["clips"][1]["version"], "Version 1")

    def test_only_the_ticked_shots(self):
        rows = self.page.rows
        row = next(rows.topLevelItem(n) for n in range(2)
                   if rows.topLevelItem(n).data(0, Qt.UserRole)["name"] == "A001.mov")
        row.setCheckState(0, Qt.Unchecked)
        self.assertEqual(self.page.go.text(), "Write 1 shot")
        self.run_it(self.page.go)
        self.assertIsNotNone(self.slopes()[2])
        self.same_grades(2)

    def test_wrong_layer_stops_at_the_first_shot(self):
        self.put(shown=4)
        self.run_it(self.page.go)
        self.assertIn("Show layer 3", self.text())
        self.assertEqual(self.get()["writes"], 1)
        self.same_grades()
        self.assertFalse(self.page.batch())

    def test_wrong_layer_is_seen_even_when_the_value_is_already_there(self):
        clips = self.get()["clips"]
        for r in self.page.plan["rows"]:
            if not r["hero"]:
                n = int(r["name"][1:4])
                clips[n]["cdl"]["3"] = {**cdl(1), "Slope": " ".join(map(str, r["gain"]))}
        self.put(clips=clips, shown=4)
        self.clean = self.get()
        self.run_it(self.page.go)
        self.assertIn("Show layer 3", self.text())
        self.same_grades()
        self.put(shown=3)                                            # and it still can be written
        self.run_it(self.page.go)
        self.assertIn("2 shots written", self.text())
        self.assertAlmostEqual(self.slopes()[1], 1 / 1.3, delta=0.05)

    def test_layer_changed_on_the_way(self):
        self.put(shown_until=3)                                      # rehearsal, first shot, then astray
        self.run_it(self.page.go)
        self.assertIn("put back", self.text())
        self.assertIn("1 shot written", self.text())
        self.same_grades(1, 2)
        self.assertEqual(sum(s is not None for s in self.slopes()), 1)
        self.assertEqual(self.slopes("4"), [1.1] * 5)                # the stray write is gone

    def test_a_version_that_is_not_a_copy(self):
        for flaw in ("blank_versions", "dull_versions"):
            with self.subTest(flaw):
                self.put(**{flaw: True})
                self.run_it(self.page.go)
                self.assertIn("safety copy", self.text())
                self.assertNotIn("writes", self.get())
                self.same_grades()
                self.put(**{flaw: False})

    def test_no_version_or_a_shared_one_is_left_alone(self):
        clips = self.get()["clips"]
        clips[1]["remote"] = 1
        self.put(clips=clips)
        self.run_it(self.page.go)
        self.assertIn("remote version", self.text())
        self.same_grades(2)

    def test_regraded_hero(self):
        self.run_it(self.page.recheck)
        self.assertIn("did not change", self.text())
        clips = self.get()["clips"]
        clips[0]["cdl"]["3"] = cdl(1.2)
        self.put(clips=clips)
        self.clean = self.get()
        self.run_it(self.page.go)                                    # writing looks for itself
        self.assertIn("regraded", self.text())
        self.assertNotIn("writes", self.get())
        self.same_grades()
        self.run_it(self.page.recheck)
        self.assertEqual(self.states()["Blue"], "To redo")

    def test_a_shot_graded_since_is_not_taken_back(self):
        self.run_it(self.page.go)
        clips = self.get()["clips"]
        clips[1]["cdl"]["3"] = cdl(2)
        self.put(clips=clips)
        self.run_it(self.page.restore)
        self.assertIn("regraded since", self.text())
        self.assertIn("1 shot put back", self.text())
        self.assertEqual(self.slopes()[1], 2)

    def test_refused_versions(self):
        self.put(no_version=["A001.mov", "A002.mov"])
        self.run_it(self.page.go)
        self.assertIn("refused the safety copy", self.text())
        self.assertNotIn("writes", self.get())
        self.same_grades()
        self.assertFalse(self.page.batch())

    def test_stop_while_writing(self):
        clips = self.get()["clips"]
        for n in (3, 4):
            clips[n]["flags"] = ["Blue"]
        self.put(clips=clips)
        self.run_it(self.page.refresh)
        self.run_it(self.page.go, "preview again")
        self.put(slow=0.05)
        self.page.go.click()
        self.wait(lambda: "Trial" in self.text() or self.page.bar.maximum() == 1, "first shot")
        self.page.stop.click()
        self.settle("stop")
        self.assertIn("Stopped along the way", self.text())
        done = sum(s is not None for s in self.slopes())
        self.assertLess(done, 4)
        self.assertEqual(len((self.page.batch() or {"items": []})["items"]), done)     # so it can be undone
        for c in self.get()["clips"]:
            self.assertEqual([n[1] for n in c["graph"]["3"]], [True, False])

    def test_no_means_no(self):
        self.yes = False
        self.page.go.click()
        self.assertFalse(self.page.active())
        self.assertEqual(self.get(), self.clean)


if __name__ == "__main__":
    unittest.main()
