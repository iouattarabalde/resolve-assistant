"""Synthetic checks for shot_match.py's solver: a shot that is the hero with a known
exposure and white-balance change, re-framed, must come back with the inverse gain.

Run from the repo root:  python3 -m unittest tests.test_shot_match -v
Writes 16-bit DaVinci Intermediate TIFFs to a temp folder, then deletes them.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np
import tifffile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import face_match  # noqa: E402
import shot_match  # noqa: E402

# Surfaces of a scene: linear DWG reflectances, some neutral, some coloured
MATERIALS = np.array([[0.18, 0.18, 0.18], [0.05, 0.05, 0.05], [0.40, 0.36, 0.30],
                      [0.08, 0.14, 0.04], [0.30, 0.20, 0.12], [0.10, 0.12, 0.20]])


def encode(lin):
    return np.where(lin <= 0.00262409, lin * shot_match.DI_M,
                    shot_match.DI_C * (np.log2(np.maximum(lin + shot_match.DI_A, 1e-10)) + shot_match.DI_B))


def scene(seed, light, shares):
    """1080p frame of material patches with texture, in proportions `shares`, under `light`."""
    rng = np.random.default_rng(seed)
    labels = rng.choice(len(MATERIALS), size=(54, 96), p=shares)
    img = MATERIALS[labels].repeat(20, 0).repeat(20, 1)
    img = img * rng.lognormal(0, 0.15, img.shape[:2])[..., None] * light
    return (np.clip(encode(img), 0, 1) * 65535).astype(np.uint16)


class SolverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # the synthetic shots differ by exposure only: correct all of it
        cls.keep = mock.patch.object(shot_match, "KEEP_LIGHT_FROM", float("inf"))
        cls.keep.start()
        cls.tmp = tempfile.TemporaryDirectory()
        folder = Path(cls.tmp.name)
        even = np.full(len(MATERIALS), 1 / len(MATERIALS))
        tifffile.imwrite(folder / "A_HERO.tif", scene(1, np.array([1.0, 1.0, 1.0]), even))
        # Shot B: one stop brighter, a little warmer, framed on different proportions. A strong
        # cast would be ambiguous: grey under warm light has the chromaticity of beige stone.
        cls.light = np.array([2.1, 2.0, 1.85])
        tifffile.imwrite(folder / "B.tif", scene(2, cls.light, [0.1, 0.3, 0.1, 0.3, 0.1, 0.1]))
        cls.folder = folder
        cls.skin_finder = shot_match.SkinFinder
        shot_match.SkinFinder = NoSkin   # the synthetic frames have no people

    @classmethod
    def tearDownClass(cls):
        shot_match.SkinFinder = cls.skin_finder
        cls.keep.stop()
        cls.tmp.cleanup()

    def test_recovers_exposure_and_white_balance(self):
        rows = shot_match.match_stills([("A", self.folder / "A_HERO.tif"), ("B", self.folder / "B.tif")],
                                       "A", self.folder / "out")
        gain = rows[1]["gain"]
        expected = 1 / self.light
        exposure_error = np.log2(shot_match.luma(gain) / shot_match.luma(expected))
        self.assertLess(abs(exposure_error), 0.1, f"gain {gain}, expected {expected}")
        wb_error = np.log2((gain[2] / gain[0]) / (expected[2] / expected[0]))
        self.assertLess(abs(wb_error), 0.15, f"gain {gain}, expected {expected}")
        self.assertTrue((self.folder / "out" / "match_values.csv").exists())
        self.assertTrue((self.folder / "out" / "contact_sheet.jpg").exists())

    def test_half_the_balance_shift_from_the_heros_gain(self):
        stills = [("A", self.folder / "A_HERO.tif"), ("B", self.folder / "B.tif")]
        own = np.array([1.3, 1.0, 0.8])
        node = {"gain": own, "power": np.ones(3), "offset": np.full(3, 25.0)}
        with mock.patch.object(shot_match, "WB_SHARE", 1.0):
            whole = shot_match.match_stills(stills, "A", self.folder / "whole", node)[1]["gain"]
        half = shot_match.match_stills(stills, "A", self.folder / "half", node)[1]["gain"]
        self.assertAlmostEqual(shot_match.luma(half), shot_match.luma(whole), 6)      # exposure untouched
        for a, b in ((2, 0), (1, 0)):
            tilt = [np.log2(g[a] / g[b]) for g in (own, half, whole)]
            self.assertAlmostEqual(tilt[1], (tilt[0] + tilt[2]) / 2, 6)
            self.assertGreater(abs(tilt[2] - tilt[0]), 0.02)                          # there was a shift to halve

    def test_half_the_balance_shift_of_a_face(self):
        own = np.array([1.3, 1.0, 0.8])
        faces = {"A": {"level": 0.5, "hue": np.array([1.4, 0.95, 0.7]), "share": 0.1, "uneven": False},
                 "B": {"level": 0.1, "hue": np.array([1.1, 0.98, 0.9]), "share": 0.1, "uneven": False}}

        def gains(share, recording):
            rows = [{"clip": c, "gain": np.ones(3), "surfaces": 0.0, "note": ""} for c in "AB"]
            with mock.patch.object(shot_match, "WB_SHARE", share):
                face_match.lead(shot_match, rows, faces, recording, "A", {"gain": own})
            return rows[1]["gain"]
        whole, half = (gains(share, {"A": 1, "B": 2}) for share in (1.0, 0.5))
        self.assertAlmostEqual(shot_match.luma(half), shot_match.luma(whole), 6)      # the face's level untouched
        for a, b in ((2, 0), (1, 0)):
            tilt = [np.log2(g[a] / g[b]) for g in (own, half, whole)]
            self.assertAlmostEqual(tilt[1], (tilt[0] + tilt[2]) / 2, 6)
            self.assertGreater(abs(tilt[2] - tilt[0]), 0.02)
        np.testing.assert_allclose(gains(0.5, {"A": 1, "B": 1}), own)                 # the hero's recording : its Gain

    def test_long_scenes_split_the_contact_sheet(self):
        with mock.patch.object(shot_match, "SHEET_ROWS", 1):
            shot_match.match_stills([("A", self.folder / "A_HERO.tif"), ("B", self.folder / "B.tif")],
                                    "A", self.folder / "pages")
        self.assertTrue((self.folder / "pages" / "contact_sheet.jpg").exists())
        self.assertTrue((self.folder / "pages" / "contact_sheet_2.jpg").exists())

    def test_assign_heroes_by_signature_neighbours_and_colour(self):
        a, b = np.array([1.0, 0, 0, 0]), np.array([0, 0, 0, 1.0])
        sigs = {"HA": a, "s1": a * 0.9 + b * 0.1, "s2": b * 0.8 + a * 0.2, "HB": b, "s3": (a + b) / 2}
        order = ["HA", "s1", "s2", "HB", "s3"]
        got = shot_match.assign_heroes(order, sigs, ["HA", "HB"], {})
        self.assertEqual(got["s1"][0], "HA")
        self.assertEqual(got["s2"][0], "HB")
        self.assertEqual(got["s3"][0], "HB")   # a tie on the image, its neighbour HB decides
        got = shot_match.assign_heroes(order, sigs, ["HA", "HB"], {"HA": "Teal", "s2": "Teal"})
        self.assertEqual(got["s2"], ("HA", "hero by clip colour"))

    def test_take_name_drops_numbering_subclip_and_extension(self):
        self.assertEqual(shot_match.take_name("51_AGRI_camA_20260924_0004_S007.MXF"), "AGRI_camA_20260924_0004")
        self.assertEqual(shot_match.take_name("18_DJI_20260924_110032.mov"), "DJI_20260924_110032")

    def test_hero_is_neutral(self):
        rows = shot_match.match_stills([("A", self.folder / "A_HERO.tif"), ("B", self.folder / "B.tif")],
                                       "A", self.folder / "out")
        np.testing.assert_allclose(rows[0]["gain"], [1, 1, 1])

    def test_timecode(self):
        self.assertEqual(shot_match.frames_to_tc(86400 + 25, 24), "01:00:01:01")

    def test_drop_frame_timecode(self):
        with mock.patch.object(shot_match, "DROP_FRAME", True):
            self.assertEqual(shot_match.frames_to_tc(1799, 30), "00:00:59;29")
            self.assertEqual(shot_match.frames_to_tc(1800, 30), "00:01:00;02")
            self.assertEqual(shot_match.frames_to_tc(17982, 30), "00:10:00;00")
            self.assertEqual(shot_match.frames_to_tc(54142, 30), "00:30:06;16")
            self.assertEqual(shot_match.frames_to_tc(3600, 60), "00:01:00;04")

    def test_flat_frame_is_not_measured(self):
        flat = np.full((400, 400, 3), 0.3) + np.random.default_rng(0).integers(0, 2, (400, 400, 3)) * 0.001
        self.assertIsNone(shot_match.measure_node(flat, flat))

    def test_measures_gain_gamma_and_offset_of_a_node(self):
        off = scene(3, np.ones(3), np.full(len(MATERIALS), 1 / len(MATERIALS))) / 65535.0
        lin = shot_match.decode_intermediate(off)
        gain = np.array([0.72, 0.75, 0.81])

        def node(offset, power):   # calibrated wheel law: 0.0073 linear per Offset unit
            out = np.maximum(lin * gain + (offset - 25) * 0.0073, 1e-6) ** power
            return np.round(np.clip(encode(out), 0, 1) * 65535) / 65535
        for offset, power, gamma in ((25, 1, 0), (25, 1.2, -0.05), (24, 1, 0), (25.5, 1.2, -0.05)):
            m = shot_match.measure_node(off, node(offset, power))
            np.testing.assert_allclose(m["gain"], gain, atol=0.01)
            np.testing.assert_allclose(m["gamma"], gamma, atol=0.003)
            np.testing.assert_allclose(m["offset"], offset, atol=0.06)
            self.assertEqual(m["offset_used"], offset != 25)
            self.assertLess(m["misfit_stops"], 0.05)

    def test_black_bars_do_not_make_two_shots_alike(self):
        rng = np.random.default_rng(3)
        for axis in (0, 1):
            shots = []
            for _ in range(2):
                size = (135, 240, 1)
                enc = np.repeat(rng.uniform(.3, .6, (9, 16, 1)).repeat(15, 0).repeat(15, 1), 3, 2)
                edge = size[axis] // 8
                for part in (slice(0, edge), slice(-edge, None)):
                    enc[(part, slice(None)) if axis == 0 else (slice(None), part)] = 0
                shots.append(enc.repeat(8, 0).repeat(8, 1).astype(np.float32))
            a, b = (shot_match.fingerprint(s) for s in shots)
            self.assertLess(a @ b, .5)
            self.assertGreater(a @ shot_match.fingerprint(shots[0] * 1.02), shot_match.SAME_ANGLE)
        plain = rng.uniform(.3, .6, (135, 240, 3))
        self.assertEqual(shot_match.without_bars(plain).shape, plain.shape)
        plain[:, :40] = 0                                             # a black door on one side is picture
        self.assertEqual(shot_match.without_bars(plain).shape, plain.shape)
        black = np.zeros((135, 240, 3))
        self.assertEqual(shot_match.without_bars(black).shape, black.shape)

    def test_same_angle_shots_share_one_gain_unless_the_light_moved(self):
        a, b = np.zeros(48 * 27), np.zeros(48 * 27)
        a[0], b[1] = 1, 1
        rows = [{"clip": "hero", "gain": np.ones(3), "note": "hero"},
                {"clip": "A1", "gain": np.full(3, 0.80), "note": ""},
                {"clip": "A2", "gain": np.full(3, 0.70), "note": ""},
                {"clip": "A3", "gain": np.full(3, 0.30), "note": ""},   # same angle, light moved
                {"clip": "H1", "gain": np.full(3, 0.65), "note": ""}]
        prints = {"hero": b, "A1": a, "A2": a, "A3": a, "H1": b}
        shot_match.group_by_angle(rows, prints, hero_gain=[0.6, 0.6, 0.6])
        gains = {r["clip"]: r["gain"][0] for r in rows}
        self.assertAlmostEqual(gains["A1"], gains["A2"])
        self.assertAlmostEqual(gains["A3"], 0.30)
        self.assertAlmostEqual(gains["H1"], 0.6)   # the hero's angle takes the hero's own Gain
        self.assertEqual(gains["hero"], 1.0)

    def test_progress_prints_on_a_stream_without_flush(self):
        class ResolveConsole:   # fu_stdout: write only
            def __init__(self):
                self.text = ""

            def write(self, text):
                self.text += text
        console = ResolveConsole()
        with mock.patch("sys.stdout", console):
            progress = shot_match.Progress("Capture", 4)
            progress.last -= 60
            progress.step(1)
            progress.step(4)
        self.assertIn("Capture: 1/4, about", console.text)
        self.assertIn("Capture: 4/4 done in", console.text)

    def test_mediapipe_extras_are_stubbed_when_absent(self):
        # As in MagicScript's pydeps: no cv2, matplotlib or sounddevice installed. Stubbing
        # matplotlib first once made find_spec("matplotlib") raise for matplotlib.pyplot.
        import importlib.util
        names = ("cv2", "matplotlib", "matplotlib.pyplot", "sounddevice")
        real = importlib.util.find_spec
        with mock.patch.dict(sys.modules, {n: None for n in names}), \
                mock.patch.object(importlib.util, "find_spec",
                                  # not installed, but a module already in sys.modules is looked up
                                  # for real: a stub without __spec__ raises, as on Shark
                                  lambda n, *a: None if n in names and n not in sys.modules else real(n, *a)):
            for n in names:
                del sys.modules[n]
            shot_match.stub_unused_mediapipe_deps()
            self.assertTrue(all(n in sys.modules for n in names))
            self.assertIs(sys.modules["matplotlib"].pyplot, sys.modules["matplotlib.pyplot"])

    @mock.patch.object(shot_match, "KEEP_LIGHT_FROM", 0.5)
    def test_far_light_is_only_partly_corrected(self):
        self.assertEqual(shot_match.keep_light(0.4), 0.4)
        self.assertAlmostEqual(shot_match.keep_light(-1.5), -0.8)
        self.assertAlmostEqual(shot_match.keep_light(1.0), 0.65)

    def test_two_named_cameras_are_never_one_angle(self):
        a = np.ones(4) / 2
        rows = [{"clip": "03_CAM_B0030_S001.MXF", "gain": np.full(3, 0.86), "note": ""},
                {"clip": "04_CAMC_0003_S001.MP4", "gain": np.full(3, 2.25), "note": ""},
                {"clip": "06_CAMC_0003_S002.MP4", "gain": np.full(3, 2.0), "note": ""}]
        shot_match.group_by_angle(rows, {r["clip"]: a for r in rows})
        notes = {r["clip"][:2]: r["note"] for r in rows}
        self.assertEqual(notes["03"], "")
        self.assertEqual(notes["04"], "angle 04, 06")


class NoSkin:
    reason = "disabled in tests"

    def pixels(self, encoded, step=4):
        return np.empty((0, 3))

    def close(self):
        pass


if __name__ == "__main__":
    unittest.main()
