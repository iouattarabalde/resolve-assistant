"""Grader > Nodes on/off, against a fake Resolve.

Run from the repo root:  python -m unittest tests.test_nodes -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from desk import Desk, color  # noqa: E402

if color:
    import ui


def clip(a, group="", skin=True):
    return {"name": f"C{a}.mov", "a": a, "b": a + 24, "group": group,
            "graph": {"1": [["NR", True, ["Noise Reduction"]]],
                      "2": [["Linear", True, []], ["Peau", skin, ["HSL Qualifier"]], ["", True, []]]}}


GRADE = {"clips": [clip(0, "INT"), clip(24, "INT", skin=False), clip(48)],
         "groups": {"INT": {"pre": [["CST", True, []]], "post": [["Look", True, ["LUT: Kodak"]]]},
                    "Vide": {"pre": [], "post": [["Look", True, []]]}},
         "timeline_graph": [["Checker", False, ["OFX: DCTL"]]]}


class Nodes(Desk):
    tool = "nodes"

    def setUp(self):
        super().setUp()
        self.put(**GRADE)
        self.wait(lambda: self.link.live, "live")
        self.link.tell({"refresh": True})
        self.wait(lambda: len(self.page.nodes) == 7, "nodes read")
        self.said = []
        p = mock.patch.object(ui, "confirm", lambda _, text: self.said.append(text) or True)
        p.start()
        self.addCleanup(p.stop)
        self.journal = self.root / "home" / "switched_off.json"

    def make(self, label, scope="current"):
        rows = [self.page.list.topLevelItem(i) for i in range(self.page.list.topLevelItemCount())]
        self.page.list.setCurrentItem(next(r for r in rows if r.text(0) == label))
        self.page.add.click()
        i = len(self.page.switches) - 1
        self.page.rescope(i, scope)
        return i

    def press(self, i):
        self.page.press(i)
        self.wait(lambda: not self.page.busy, "switch")
        return self.page.state.text()

    def skins(self):
        return [c["graph"]["2"][1][1] for c in self.get()["clips"]]

    def test_current_clip(self):
        i = self.make("Peau")
        self.shot("nodes")
        self.assertIn("éteint : 1", self.press(i))
        self.assertEqual(self.skins(), [False, False, True])
        self.assertEqual(len(json.loads(self.journal.read_text("utf-8"))["t1"]), 1)
        self.assertIn("rallumé : 1", self.press(i))
        self.assertEqual(self.skins(), [True, False, True])
        self.assertEqual(json.loads(self.journal.read_text("utf-8")), {})
        self.assertEqual(self.said, [])
        self.put(tc="01:00:01:04")                                        # he had it off : he asks, it lights
        self.wait(lambda: self.link.clip["name"] == "C24.mov", "next clip")
        self.press(i)
        self.assertEqual(self.skins(), [True, True, True])

    def test_whole_timeline_leaves_his_off_nodes_off(self):
        i = self.make("Peau", "all")
        self.press(i)
        self.assertIn("Éteindre 2 node(s)", self.said[0])
        self.assertIn("2 endroit(s)", self.said[0])
        self.assertEqual(self.skins(), [False, False, False])
        self.press(i)
        self.assertEqual(self.skins(), [True, False, True])               # the one he had off stays off
        self.assertEqual(len(self.said), 1)                               # asked once
        self.page.light_all()
        self.wait(lambda: "Rien à rallumer" in self.page.state.text(), "nothing left")

    def test_saying_no_changes_nothing(self):
        i = self.make("Peau", "all")
        with mock.patch.object(ui, "confirm", lambda *_: False):
            self.press(i)
        self.assertNotIn("switched", self.get())
        self.assertFalse(self.journal.exists())

    def test_all_off_by_hand_is_not_touched(self):
        i = self.make("Peau", "all")
        clips = self.get()["clips"]
        for c in clips:
            c["graph"]["2"][1][1] = False
        self.put(clips=clips)
        self.assertIn("pas par Color Assistant", self.press(i))
        self.assertNotIn("switched", self.get())

    def test_group_and_timeline(self):
        look, check = self.make("Look", "all"), self.make("Checker")
        self.press(look)
        g = self.get()["groups"]
        self.assertEqual((g["INT"]["post"][0][1], g["Vide"]["post"][0][1]), (False, True))    # only used groups
        self.press(check)
        self.assertTrue(self.get()["timeline_graph"][0][1])
        self.press(check)
        self.assertFalse(self.get()["timeline_graph"][0][1])
        self.put(tc="01:00:02:04")
        self.wait(lambda: self.link.clip["name"] == "C48.mov", "clip without group")
        self.page.rescope(look, "current")
        self.assertIn("aucun groupe", self.press(look))

    def test_moved_node_is_not_mistaken(self):
        i = self.make("Peau")
        self.press(i)
        clips = self.get()["clips"]
        clips[0]["graph"]["2"].insert(1, ["Ciel", False, []])             # Peau is node 3 now
        self.put(clips=clips)
        self.assertIn("1 introuvable", self.press(i))
        self.assertFalse(self.get()["clips"][0]["graph"]["2"][1][1])      # Ciel stays off
        self.assertEqual(len(json.loads(self.journal.read_text("utf-8"))["t1"]), 1)

    def test_a_blink_of_resolve_does_not_erase_the_answer(self):
        i = self.make("Peau")
        said = self.press(i)
        self.link.set_live(False, "Resolve ne répond pas")
        self.assertIn("ne répond pas", self.page.state.text())
        self.link.set_live(True)
        self.assertEqual(self.page.state.text(), "")
        self.page.say(said)
        self.link.set_live(True)
        self.assertEqual(self.page.state.text(), said)

    def test_refused_by_resolve(self):
        i = self.make("Peau", "all")
        self.put(stuck=["Peau"])
        self.assertIn("2 introuvable(s) ou refusé(s)", self.press(i))
        self.assertEqual(json.loads(self.journal.read_text("utf-8")), {})

    def test_unreadable_journal_stops_everything(self):
        self.journal.write_text("{oops")
        i = self.make("Peau")
        self.assertIn("Je ne touche à aucun node", self.press(i))
        self.assertNotIn("switched", self.get())
        self.assertEqual(self.journal.read_text(), "{oops")

    def test_switches_are_kept_and_limited(self):
        for name in ("NR", "Linear", "Peau", "CST", "Look", "Checker"):
            self.make(name) if len(self.page.switches) < 5 else self.make_refused(name)
        self.assertEqual(len(self.page.switches), 5)
        self.page.create()
        self.w.close()
        self.w = self.window()
        self.assertEqual([s["label"] for s in self.page.switches], ["NR", "Linear", "Peau", "CST", "Look"])
        self.w.resize(760, 520)
        self.wait(lambda: self.page.nodes, "nodes")
        self.shot("nodes_small")

    def make_refused(self, label):
        self.assertFalse(self.page.add.isEnabled())

    @unittest.skipUnless(sys.platform == "win32", "Windows hot keys")
    def test_keys(self):
        import ctypes
        self.make("Peau")
        took, gave = [], []
        user = mock.Mock(RegisterHotKey=lambda h, n, m, k: took.append((n, m, k)) or n % 2,
                         UnregisterHotKey=lambda h, n: gave.append(n))
        with mock.patch.object(ctypes.windll, "user32", user):            # never take real keys in a test
            self.page.keys.setChecked(True)
            self.assertEqual(took, [(0x4341, 0x4003, 0x70)])
            self.w.open_tool("prep")
            self.assertEqual(self.link.process.state().value, 2)          # stays on for the keys
            msg = ctypes.wintypes.MSG()
            msg.message, msg.wParam = 0x0312, 0x4341
            self.assertEqual(self.page.hotkeys.nativeEventFilter(b"windows_generic_MSG",
                                                                 ctypes.addressof(msg)), (True, 0))
            self.wait(lambda: self.skins()[0] is False, "key works")
            self.wait(lambda: not self.page.busy, "done")
            self.page.keys.setChecked(False)
            self.assertEqual(gave, [0x4341])
            self.wait(lambda: self.link.process.state().value == 0, "reader rests")


if __name__ == "__main__":
    unittest.main()
