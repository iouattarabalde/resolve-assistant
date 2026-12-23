"""Grade > Nodes on/off : up to five switches, by node label, with keys that work inside Resolve."""
from __future__ import annotations

import ctypes
import json
import sys
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QSettings, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QPushButton,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

import ui
from link import Link, LivePage

MAX = 5
WHERE = {"clip": "Clip", "pre": "Pre-Clip", "post": "Post-Clip", "timeline": "Timeline"}
SCOPES = {"current": "Current clip", "all": "Whole timeline"}


class Hotkeys(QAbstractNativeEventFilter):
    """Ctrl+Alt+F1 to F5, taken from Windows, so they work while Resolve has the focus.

    Not Ctrl+Alt+digits : on a Canadian French keyboard that is AltGr, and types @ or £.
    """

    WM_HOTKEY, MODS, F1 = 0x0312, 0x0001 | 0x0002 | 0x4000, 0x70    # Alt, Ctrl, no repeat
    BASE = 0x4341

    def __init__(self, press):
        super().__init__()
        self.press, self.held = press, []

    def nativeEventFilter(self, kind, message):  # noqa: N802
        if kind == b"windows_generic_MSG":
            m = ctypes.wintypes.MSG.from_address(int(message))
            if m.message == self.WM_HOTKEY and self.BASE <= m.wParam < self.BASE + MAX:
                self.press(m.wParam - self.BASE)
                return True, 0
        return False, 0

    def take(self, n: int) -> list[int]:
        """Reserve the first n keys. Returns the ones another program already has."""
        self.drop()
        refused = []
        for i in range(n):
            if ctypes.windll.user32.RegisterHotKey(None, self.BASE + i, self.MODS, self.F1 + i):
                self.held.append(i)
            else:
                refused.append(i)
        return refused

    def drop(self):
        for i in self.held:
            ctypes.windll.user32.UnregisterHotKey(None, self.BASE + i)
        self.held = []


if sys.platform == "win32":
    import ctypes.wintypes  # noqa: E402


class NodesPage(LivePage):
    def __init__(self, link: Link, settings: QSettings, journal: Path):
        super().__init__(link)
        self.settings, self.journal = settings, journal
        self.switches: list[dict] = []
        try:
            self.switches = [s for s in json.loads(settings.value("nodes/switches") or "[]")
                             if s["where"] in WHERE and s["scope"] in SCOPES and s["label"]][:MAX]
        except (ValueError, TypeError, KeyError):
            pass
        self.agreed: set = set()                     # (switch, timeline) already confirmed
        self.busy = False
        self.nodes: list[dict] = []

        self.keys = QCheckBox("Shortcuts work in Resolve")
        self.keys.setToolTip("Ctrl+Alt+F1 to F5, as long as Color Assistant is open")
        self.restore = QPushButton("Turn all back on")
        self.restore.setToolTip("Turns back on what the switches turned off in this timeline")
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.keys)
        head.addStretch(1)
        head.addWidget(self.restore)
        self.board = QWidget()
        self.grid = QGridLayout(self.board)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.grid.setColumnStretch(0, 1)
        self.add = QPushButton("Create a switch")
        self.refresh = QPushButton("Refresh")
        line = QHBoxLayout()
        line.setSpacing(8)
        self.where = ui.caption()
        line.addWidget(self.where, 1)
        line.addWidget(self.refresh)
        line.addWidget(self.add)
        self.list = ui.table(["Node", "Where", "State", "Tools"], [180, 110, 70])

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        box.addLayout(head)
        box.addWidget(self.board)
        box.addWidget(self.state)
        box.addLayout(line)
        box.addWidget(self.list, 1)

        self.hotkeys = Hotkeys(self.press) if sys.platform == "win32" else None
        if self.hotkeys:
            QCoreApplication.instance().installNativeEventFilter(self.hotkeys)
        self.keys.setEnabled(bool(self.hotkeys))
        self.keys.toggled.connect(self.use_keys)
        self.restore.clicked.connect(self.light_all)
        self.refresh.clicked.connect(self.load)
        self.add.clicked.connect(self.create)
        self.list.itemSelectionChanged.connect(self.enable)
        self.list.itemDoubleClicked.connect(lambda *_: self.create())
        self.draw()
        self.show_state()

    # ── the node list ──
    def shown(self):
        if self.link.live:
            self.load()

    def take(self, m: dict):
        if "progress" in m and self.busy:
            self.say(f"{m['progress'][0]} / {m['progress'][1]}")
        elif self.isVisible() and "clip" in m.get("now", {}):
            self.load()

    def show_state(self):
        super().show_state()
        self.enable()

    def enable(self):
        on = self.link.live and not self.busy
        for w in (self.restore, self.refresh):
            w.setEnabled(on)
        for b in self.board.findChildren(QPushButton):
            b.setEnabled(on or b.property("always") is True)
        row = self.list.currentItem()
        self.add.setEnabled(bool(row and row.isSelected() and row.data(0, Qt.UserRole)["label"])
                            and len(self.switches) < MAX)

    def load(self):
        def done(result, error):
            if error:
                return
            self.nodes = result
            clip = self.link.clip
            self.where.setText(f"Nodes acting on {clip['name']}" if clip else "Timeline nodes")
            self.list.clear()
            for n in result:
                layer = f", L{n['key'].rsplit('|', 1)[1]}" if n["where"] == "clip" else ""
                row = QTreeWidgetItem([n["label"] or f"(node {n['index']}, no name)",
                                       WHERE[n["where"]] + layer, "On" if n["on"] else "Off",
                                       ", ".join(n["tools"])])
                row.setData(0, Qt.UserRole, n)
                row.setToolTip(3, "\n".join(n["tools"]))
                if not n["on"]:
                    for c in range(4):
                        row.setForeground(c, QColor(ui.GREY))
                self.list.addTopLevelItem(row)
            self.enable()
        self.link.ask("list_nodes", done)

    # ── switches ──
    def draw(self):
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            w.setParent(None)
            w.deleteLater()
        for i, s in enumerate(self.switches):
            b = QPushButton(s["label"])
            b.setToolTip(f"Turns the “{s['label']}” nodes off or back on")
            b.clicked.connect(lambda _=0, i=i: self.press(i))
            scope = QComboBox()
            for k, v in SCOPES.items():
                scope.addItem(v, k)
            scope.setCurrentIndex(scope.findData(s["scope"]))
            scope.setEnabled(s["where"] != "timeline")
            scope.currentIndexChanged.connect(lambda _, i=i, w=scope: self.rescope(i, w.currentData()))
            gone = QPushButton("Remove")
            gone.setProperty("always", True)
            gone.setToolTip("Removes the switch. What it turned off stays in “Turn all back on”.")
            gone.clicked.connect(lambda _=0, i=i: self.drop(i))
            for c, w in enumerate((b, ui.caption(WHERE[s["where"]]), scope,
                                   ui.caption(f"Ctrl+Alt+F{i + 1}"), gone)):
                self.grid.addWidget(w, i, c)
        if not self.switches:
            self.grid.addWidget(ui.caption("Pick a node in the list, then “Create a switch”."), 0, 0)
        self.enable()

    def save(self):
        self.settings.setValue("nodes/switches", json.dumps(self.switches, ensure_ascii=False))
        self.agreed.clear()
        if self.keys.isChecked():
            self.use_keys(True)
        self.draw()

    def create(self):
        row = self.list.currentItem()
        n = row.data(0, Qt.UserRole) if row else None
        if not n or not n["label"] or len(self.switches) >= MAX:
            return
        if any(s["label"].casefold() == n["label"].casefold() and s["where"] == n["where"]
               for s in self.switches):
            self.say(f"“{n['label']}” already has its switch.", ui.WARN)
            return
        self.switches.append({"label": n["label"], "where": n["where"], "scope": "current"})
        self.save()

    def rescope(self, i: int, scope: str):
        self.switches[i]["scope"] = scope
        self.settings.setValue("nodes/switches", json.dumps(self.switches, ensure_ascii=False))
        self.agreed.clear()

    def drop(self, i: int):
        del self.switches[i]
        self.save()

    def press(self, i: int):
        """A click or its key. The first wide one in a timeline shows its count and asks."""
        if i >= len(self.switches) or self.busy:
            return
        s = self.switches[i]
        args = {**s, "journal": str(self.journal)}
        wide = s["scope"] == "all" and s["where"] != "timeline"
        mark = (i, self.link.timeline.get("timeline"))
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            self.enable()
            if error:
                self.say(error, ui.BAD)
                return
            text = f"“{s['label']}” turned {'back on' if r['on'] else 'off'} : {r['nodes']} node(s)"
            if r["failed"]:
                text += f", {r['failed']} not found or refused. See “Pre-render check”"
            self.say(text, ui.BAD if r["failed"] else ui.GREY if r["on"] else ui.WARN)
            if self.isVisible():
                self.load()

        def counted(r, error):
            if error:
                done(r, error)
                return
            self.window().raise_()                   # the key may have been pressed inside Resolve
            self.window().activateWindow()
            if not ui.confirm(self, f"Turn {'back on' if r['on'] else 'off'} {r['nodes']} "
                                    f"“{s['label']}” node(s) in {r['places']} place(s) ?\n\nThis is asked "
                                    "only once for this timeline."):
                self.busy = False
                self.enable()
                self.say("Nothing changed.")
                return
            self.agreed.add(mark)
            self.link.ask("switch", done, **args)

        if wide and mark not in self.agreed:
            self.link.ask("switch", counted, dry=True, **args)
        else:
            self.link.ask("switch", done, **args)

    def light_all(self):
        def done(r, error):
            if error or r["failed"]:
                self.say(error or f"{r['done']} turned back on, {r['failed']} refused.", ui.BAD)
            else:
                self.say(f"{r['done']} node(s) turned back on." if r["done"] else "Nothing to turn back on.")
            self.load()
        self.link.ask("pending", done, restore=True, journal=str(self.journal))

    def use_keys(self, on: bool):
        """The keys need the reader to stay on, even with this page closed."""
        if not on:
            self.hotkeys.drop()
        elif refused := self.hotkeys.take(len(self.switches)):
            self.say("Already taken by another program : "
                     + ", ".join(f"Ctrl+Alt+F{i + 1}" for i in refused), ui.WARN)
        self.link.hold("keys", on)

    def shut(self):
        if self.hotkeys:
            self.hotkeys.drop()
            QCoreApplication.instance().removeNativeEventFilter(self.hotkeys)
