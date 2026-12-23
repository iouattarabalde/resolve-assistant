#!/usr/bin/env python3
"""Color Assistant : one window for a grading job, from the delivery to the archive. Needs PySide6.

A page is one file. To add one : write a QWidget, add it to PLACES. A page that talks to Resolve
goes through `Link` ; one that runs a script of this repo is a RunPage.
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QSettings
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QListWidget, QMainWindow, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE), str(HERE.parent)) if p not in sys.path]

import ui  # noqa: E402
from clips_page import ClipsPage  # noqa: E402
from link import Link  # noqa: E402
from nodes_page import NodesPage  # noqa: E402
from notebook import Notebook  # noqa: E402
from notes_page import NotesPage, PastePage  # noqa: E402
from render_page import CheckPage, RenderPage  # noqa: E402
from runner import TOOLS, RunPage  # noqa: E402
from scenes_page import ScenesPage  # noqa: E402

# the order of a job. The ids are those of runner.TOOLS and of Window.build
PLACES = [("Préparer", ["prep", "cut"]),
          ("Grader", ["live", "notes", "clips", "scenes", "nodes"]),
          ("Livrer", ["check", "render", "qc"]),
          ("Archiver", ["copy", "verify", "compare"])]


class Window(QMainWindow):
    def __init__(self, home: Path):
        super().__init__()
        self.home = home
        self.home.mkdir(parents=True, exist_ok=True)
        self.settings = QSettings(str(self.home / "settings.ini"), QSettings.IniFormat)
        self.setWindowTitle("Color Assistant")
        self.resize(1040, 760)
        self.setMinimumSize(760, 520)
        self.link = Link(self)
        self.names: dict[str, str] = {}
        self.pages: dict[str, QWidget] = {}
        self.busy: set[str] = set()
        self.build()

        self.tabs = QButtonGroup(self)
        row = QHBoxLayout()
        row.setSpacing(4)
        for n, (name, _) in enumerate(PLACES):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setProperty("tab", True)
            b.setShortcut(f"Ctrl+{n + 1}")
            b.setToolTip(f"Ctrl+{n + 1}")
            self.tabs.addButton(b, n)
            row.addWidget(b)
        row.addStretch(1)
        self.menu = QListWidget()
        self.menu.setFixedWidth(192)
        self.stack = QStackedWidget()
        for page in self.pages.values():
            self.stack.addWidget(page)
        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self.menu)
        body.addWidget(self.stack, 1)
        root = QWidget()
        box = QVBoxLayout(root)
        box.setContentsMargins(16, 12, 16, 16)
        box.setSpacing(12)
        box.addLayout(row)
        box.addLayout(body, 1)
        self.setCentralWidget(root)

        self.tabs.idClicked.connect(lambda n: self.open_tool(
            self.settings.value(f"last/{n}") or PLACES[n][1][0]))
        self.menu.currentRowChanged.connect(lambda r: r >= 0 and self.show_page(self.shown()[r]))
        last = self.settings.value("last/tool")
        self.open_tool(last if last in self.pages else "prep")

    def build(self):
        for tool in TOOLS:
            page = (PastePage(tool, self.settings, self.link) if tool["id"] == "notes"
                    else RunPage(tool, self.settings))
            page.running.connect(lambda on, i=tool["id"]: self.mark(i, on))
            self.add(tool["id"], tool["name"], page)
        self.add("live", "Notes", NotesPage(self.link, Notebook(self.home / "notes.json"),
                                            self.home / "thumbs"))
        self.add("clips", "Trouver des plans", ClipsPage(self.link))
        scenes = ScenesPage(self.link, self.settings, self.home / "scenes")
        scenes.running.connect(lambda on: self.mark("scenes", on))
        self.add("scenes", "Scènes", scenes)
        self.add("nodes", "Nodes on/off", NodesPage(self.link, self.settings,
                                                    self.home / "switched_off.json"))
        self.add("check", "Vérification avant rendu", CheckPage(self.link, self.settings,
                                                                self.home / "switched_off.json"))
        self.add("render", "Rendus par marqueurs", RenderPage(self.link, self.settings))

    def add(self, uid: str, name: str, page: QWidget):
        self.names[uid], self.pages[uid] = name, page

    def shown(self) -> list[str]:
        return PLACES[self.tabs.checkedId()][1]

    def open_tool(self, uid: str) -> QWidget:
        n = next((n for n, (_, ids) in enumerate(PLACES) if uid in ids), 0)
        uid = uid if uid in PLACES[n][1] else PLACES[n][1][0]
        self.tabs.button(n).setChecked(True)
        self.menu.blockSignals(True)
        self.menu.clear()
        self.menu.addItems([self.label(i) for i in PLACES[n][1]])
        self.menu.setCurrentRow(PLACES[n][1].index(uid))
        self.menu.blockSignals(False)
        self.show_page(uid)
        return self.pages[uid]

    def show_page(self, uid: str):
        self.stack.setCurrentWidget(self.pages[uid])
        self.settings.setValue("last/tool", uid)
        self.settings.setValue(f"last/{self.tabs.checkedId()}", uid)

    def label(self, uid: str) -> str:
        return self.names[uid] + ("   en cours" if uid in self.busy else "")

    def mark(self, uid: str, on: bool):
        (self.busy.add if on else self.busy.discard)(uid)
        if uid in self.shown():
            self.menu.item(self.shown().index(uid)).setText(self.label(uid))

    def closeEvent(self, e):  # noqa: N802
        busy = [i for i, p in self.pages.items() if isinstance(p, RunPage) and p.active()]
        if busy and not ui.confirm(self, "Encore en cours : " + ", ".join(self.names[i] for i in busy)
                                   + ". Tout arrêter ?"):
            e.ignore()
            return
        if self.link.writing() and not ui.confirm(self, "Resolve n'a pas fini la dernière action. Fermer "
                                                "maintenant la coupe en plein milieu. Fermer quand même ?"):
            e.ignore()
            return
        scenes = self.pages["scenes"]
        if scenes.active():
            if not ui.confirm(self, "ShotMatch travaille dans Resolve. L'arrêter et fermer ?"):
                e.ignore()
                return
            if not scenes.shut():
                ui.tell("ShotMatch n'a pas fini de rallumer les nodes. Attends un peu, puis referme.")
                e.ignore()
                return
        for i in busy:
            self.pages[i].shut()
        self.pages["nodes"].shut()
        self.link.users.clear()
        self.link.shut()
        e.accept()


def main() -> int:
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("IsmaelOB.ColorAssistant")
    app = ui.make_app()
    home = Path.home() / ".color-assistant"
    home.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(home / "open.lock"))        # two windows would overwrite each other's notes
    lock.setStaleLockTime(0)
    if not lock.tryLock(200):
        ui.tell("Color Assistant est déjà ouvert.")
        return 0
    window = Window(home)
    if sys.platform == "win32":
        ui.mac_chrome(int(window.winId()))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
