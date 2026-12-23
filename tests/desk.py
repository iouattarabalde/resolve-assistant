"""A window, the real reader process and a fake Resolve, for the tests of the live pages."""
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
    from PySide6.QtCore import Qt
    import app as color
    import ui
except ImportError:
    color = None

START = {"open": True, "timeline": "t1", "tc": "01:00:00:00",
         "clips": [{"name": "A001.mov", "a": 0, "b": 48}, {"name": "B001.mov", "a": 48, "b": 96},
                   {"name": "A001.mov", "a": 96, "b": 144, "src": 500},
                   {"name": "Titre", "a": 144, "b": 160, "media": False}],
         "markers": {"10": {"name": "Peau trop chaude", "note": "", "color": "Cyan", "duration": 1},
                     "60": {"name": "", "note": "Noirs écrasés, é", "color": "Yellow", "duration": 5},
                     "130": {"name": "Il manque un plan", "note": "", "color": "Red", "duration": 1}}}


@unittest.skipIf(color is None, "PySide6 is not installed")
class Desk(unittest.TestCase):
    tool = "live"

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.file = self.root / "resolve.json"
        self.put(**START)
        env = mock.patch.dict(os.environ, {"FAKE_RESOLVE": str(self.file),
                                           "RESOLVE_SCRIPT_API": str(REPO / "tests" / "fake_resolve")})
        env.start()
        self.addCleanup(env.stop)
        self.qt = ui.make_app()
        self.w = self.window()

    def window(self):
        w = color.Window(self.root / "home")
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        self.page = w.open_tool(self.tool)
        self.link = w.link
        w.show()
        return w

    def get(self):
        for _ in range(50):
            try:
                return json.loads(self.file.read_text(encoding="utf-8"))
            except PermissionError:
                time.sleep(0.02)
        self.fail("could not read the fake state")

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
        end = time.monotonic() + 15
        while time.monotonic() < end:
            self.qt.processEvents()
            if test():
                return
            time.sleep(0.01)
        self.fail(f"never happened : {why} | live {self.link.live} | {self.link.why}")

    def shot(self, name):
        if folder := os.environ.get("COLO_SHOTS"):
            self.qt.processEvents()
            self.w.grab().save(str(Path(folder) / f"{name}.png"))
