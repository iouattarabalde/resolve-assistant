"""The MagicScript wrapper: its MANIFEST, and how it starts the engine and relays its lines."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ms_shot_match", ROOT / "magicscript" / "shot_match.py")
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)

FAKE_ENGINE = r'''
import json, sys
print("args " + json.dumps(sys.argv[1:]))
print("deps first " + str(sys.path[0].endswith("pydeps")))
print("\n  Values and contact sheet: somewhere")
'''


class Ctx:
    def __init__(self, kit, **values):
        self.kit_dir, self.logs = kit, []
        self.vars = {"mode": "First Pass Preview", "layer": 3, "node_label": "Linear", "out_dir": "~/Code/ShotMatch",
                     "all_scenes": True, "recapture": False, "replace_flags": False, **values}
        self.lib = mock.Mock(expand=lambda p: p.replace("~", "HOME"))

    def log(self, text):
        self.logs.append(text)

    def progress(self, msg=None):
        pass

    def report(self, name, text):
        pass


class WrapperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.kit = Path(self.tmp.name)
        (self.kit / "Colour").mkdir()
        self.script = self.kit / "Colour" / "shot_match.py"
        (self.kit / "Colour" / ms.ENGINE).write_text(FAKE_ENGINE)
        self.patches = [mock.patch.object(ms, "__file__", str(self.script)),
                        mock.patch.object(ms, "_resolve_python", lambda: sys.executable),
                        mock.patch.object(ms, "_ensure_packages", lambda *a: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def args(self, ctx):
        line = next(l for l in ctx.logs if l.startswith("args "))
        return __import__("json").loads(line[5:])

    def test_preview_passes_the_dialog_settings_and_relays_lines(self):
        ctx = Ctx(str(self.kit), layer=4, node_label="Lin", all_scenes=False, scene_cyan=True,
                  scene_lavender=True, recapture=True)
        self.assertEqual(ms.run(ctx), "Values and contact sheet: somewhere")
        self.assertEqual(self.args(ctx), ["--resolve", "first_pass_preview", "--layer", "4", "--label", "Lin",
                                          "--out", "HOME/Code/ShotMatch", "--scenes", "Cyan,Lavender",
                                          "--recapture"])
        self.assertIn("deps first True", ctx.logs)

    def test_no_scene_ticked_is_refused_before_the_engine_runs(self):
        with self.assertRaises(ValueError):
            ms.run(Ctx(str(self.kit), all_scenes=False))

    def test_only_the_writing_modes_skip_the_engine_window_because_magicscript_asked(self):
        apply, collect = Ctx(str(self.kit), mode="First Pass Apply"), Ctx(str(self.kit), mode="Collect")
        scene_map = Ctx(str(self.kit), mode="Scene Map", replace_flags=True)
        for ctx in (apply, collect, scene_map):
            ms.run(ctx)
        self.assertIn("--confirmed", self.args(apply))
        self.assertEqual(self.args(scene_map)[:2], ["--resolve", "scene_map"])
        self.assertIn("--replace-flags", self.args(scene_map))
        self.assertIn("--confirmed", self.args(scene_map))
        self.assertEqual(self.args(collect)[:2], ["--resolve", "collect"])
        self.assertNotIn("--confirmed", self.args(collect))
        final = Ctx(str(self.kit), mode="Collect Final")
        ms.run(final)
        self.assertEqual(self.args(final)[:2], ["--resolve", "collect_final"])

    def test_engine_failure_is_raised_with_its_last_line(self):
        (self.kit / "Colour" / ms.ENGINE).write_text('print("Select the clips of the scene."); raise SystemExit(2)')
        with self.assertRaises(RuntimeError) as err:
            ms.run(Ctx(str(self.kit)))
        self.assertEqual(str(err.exception), "Select the clips of the scene.")

    def test_stream_deck_run_shows_the_lines_in_a_window_inside_resolve(self):
        # magicscript_run.py gives no pump and writes the log only at the end
        box, shown = [], []
        win = mock.Mock(GetItems=lambda: {"log": mock.Mock(Append=box.append)},
                        Show=lambda: shown.append(True), Hide=lambda: shown.append(False))
        bmd = mock.Mock(UIDispatcher=lambda ui: mock.Mock(AddWindow=lambda *a: win))
        ctx = Ctx(str(self.kit))
        ctx.fusion = mock.Mock()
        with mock.patch.dict(sys.modules, {"DaVinciResolveScript": bmd}):
            ms.run(ctx)
        self.assertIn("  Values and contact sheet: somewhere", box)
        self.assertEqual(shown, [True, False])

    def test_window_run_opens_no_extra_window(self):
        bmd = mock.Mock()
        ctx = Ctx(str(self.kit))
        ctx._pump = lambda: None
        with mock.patch.dict(sys.modules, {"DaVinciResolveScript": bmd}):
            ms.run(ctx)
        bmd.UIDispatcher.assert_not_called()

    def test_manifest_has_a_mode_choice_and_declares_its_packages(self):
        mode = next(v for v in ms.MANIFEST["variables"] if v["id"] == "mode")
        self.assertEqual(mode["choices"], ["Scene Map", "First Pass Preview", "First Pass Apply", "Collect", "Collect Final"])
        self.assertTrue(ms.MANIFEST["destructive"])
        names = {t["name"] for t in ms.MANIFEST["third_party"]}
        self.assertTrue({"numpy", "tifffile", "pillow", "mediapipe"} <= names)


if __name__ == "__main__":
    unittest.main()
