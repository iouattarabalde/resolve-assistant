"""Grader > Trouver des plans : filter the clips of the timeline, then act on the ones found."""
from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLineEdit, QPushButton,
                               QTreeWidgetItem, QVBoxLayout)

import ui
from link import Link, LivePage

COLORS = ["Orange", "Apricot", "Yellow", "Lime", "Olive", "Green", "Teal", "Navy", "Blue", "Purple",
          "Violet", "Pink", "Tan", "Beige", "Brown", "Chocolate"]
FLAGS = ["Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia", "Rose", "Lavender",
         "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream"]
FIELDS = [("codec", "Codec"), ("resolution", "Résolution"), ("fps", "Cadence"), ("bits", "Bits"),
          ("camera", "Caméra"), ("color", "Couleur"), ("flag", "Drapeau"), ("group", "Groupe")]
STATES = {"": "Actifs et désactivés", "on": "Actifs", "off": "Désactivés", "offline": "Média offline"}
NONE = "\0"                                     # "no value", not the same as "any value"
UNDO = 20


def values(clip: dict, field: str) -> list[str]:
    v = clip.get(field) or ""
    return v or [NONE] if isinstance(v, list) else [v or NONE]


def matches(clip: dict, words: list[str], want: dict, state: str, zone: tuple) -> bool:
    if any(w not in f"{clip['name']} {clip.get('reel', '')}".casefold() for w in words):
        return False
    if any(v is not None and v not in values(clip, f) for f, v in want.items()):
        return False
    if state == "offline" and not clip.get("offline") or state == "on" and not clip["enabled"] \
            or state == "off" and clip["enabled"]:
        return False
    start, end = zone
    return (start is None or clip["b"] > start) and (end is None or clip["a"] <= end)


def classes(clips: list[dict], field: str) -> list[tuple[str, list[str]]]:
    """Clips by value of a field, the largest class first. Clips without a value stay out."""
    found: dict[str, list[str]] = {}
    for c in clips:
        v = ("Offline" if c.get("offline") else "En ligne") if field == "offline" else c.get(field)
        if v:
            found.setdefault(v, []).append(c["uid"])
    return sorted(found.items(), key=lambda x: (-len(x[1]), x[0]))


class ClipsPage(LivePage):
    def __init__(self, link: Link):
        super().__init__(link)
        self.clips: list[dict] = []
        self.found: list[dict] = []
        self.timeline = None
        self.busy = self.filling = False
        self.zone = [None, None]
        self.past: list[dict] = []

        self.search = QLineEdit()
        self.search.setPlaceholderText("Nom ou reel")
        self.search.setClearButtonEnabled(True)
        self.status = QComboBox()
        for k, v in STATES.items():
            self.status.addItem(v, k)
        self.start, self.end = QPushButton("Début ici"), QPushButton("Fin ici")
        for n, b in enumerate((self.start, self.end)):
            b.setToolTip("Limite la recherche à partir de la tête de lecture" if n == 0
                         else "Limite la recherche jusqu'à la tête de lecture")
            b.clicked.connect(lambda _=0, n=n: self.set_zone(n))
        self.clear = QPushButton("Effacer")
        self.refresh = QPushButton("Actualiser")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search, 1)
        for w in (self.start, self.end, self.clear, self.refresh):
            top.addWidget(w)
        grid = QGridLayout()
        grid.setSpacing(8)
        self.boxes: dict[str, QComboBox] = {}
        for n, (field, name) in enumerate(FIELDS):
            box = self.boxes[field] = QComboBox()
            box.setMinimumWidth(60)
            box.setToolTip(name)
            box.currentIndexChanged.connect(self.show_found)
            grid.addWidget(box, n // 4, n % 4)
        for n in range(4):
            grid.setColumnStretch(n, 1)
        self.count = ui.caption()
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.status)
        row.addWidget(self.count, 1)
        self.regroup = QCheckBox("Même les plans déjà groupés")
        row.addWidget(self.regroup)

        self.list = ui.table(["Timecode", "Plan", "Codec", "Résolution", "Groupe", "Drapeaux"],
                             [120, 200, 150, 90, 110], many=True)
        self.list.setUniformRowHeights(True)

        self.what = QComboBox()
        for name, data in (("Couleur", "color"), ("Drapeau", "flag"), ("Groupe", "group"),
                           ("Activer", "on"), ("Désactiver", "off"),
                           ("Classer par couleur", "by_color"), ("Classer en groupes", "by_group")):
            self.what.addItem(name, data)
        self.value = QComboBox()
        self.value.setMinimumWidth(110)
        self.run = QPushButton("Appliquer")
        self.run.setProperty("primary", True)
        self.back = QPushButton("Annuler")
        self.back.setToolTip("Remet ce que la dernière action a remplacé")
        self.back.setEnabled(False)
        act = QHBoxLayout()
        act.setSpacing(8)
        for w in (self.what, self.value):
            act.addWidget(w)
        act.addStretch(1)
        act.addWidget(self.back)
        act.addWidget(self.run)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addLayout(top)
        box.addLayout(grid)
        box.addLayout(row)
        box.addWidget(self.list, 1)
        box.addWidget(self.state)
        box.addLayout(act)

        self.typing = QTimer(self, singleShot=True, interval=150)
        self.typing.timeout.connect(self.show_found)
        self.search.textChanged.connect(self.typing.start)
        self.status.currentIndexChanged.connect(self.show_found)
        self.clear.clicked.connect(self.reset)
        self.refresh.clicked.connect(lambda: self.link.tell({"refresh": True}))
        self.list.itemClicked.connect(self.clicked)
        self.list.itemSelectionChanged.connect(self.name_button)
        self.what.currentIndexChanged.connect(self.choices)
        self.run.clicked.connect(self.act)
        self.back.clicked.connect(self.undo)
        self.fill_boxes()
        self.choices()
        self.show_state()

    # ── reading ──
    def shown(self):
        if self.link.live and self.link.timeline:
            self.load()

    def take(self, m: dict):
        if "progress" in m and self.busy:
            self.say(f"{m['progress'][0]} / {m['progress'][1]}")
        elif "timeline" in m:
            if m["timeline"] != self.timeline:
                self.past, self.zone = [], [None, None]
            if self.isVisible():
                self.load()

    def show_state(self):
        super().show_state()
        self.enable()

    def enable(self):
        on = self.link.live and not self.busy
        self.run.setEnabled(on and bool(self.targets()))
        self.back.setEnabled(on and bool(self.past))
        for w in (self.refresh, self.start, self.end):
            w.setEnabled(on)

    def load(self, after: str = "", color: str = ui.GREY):
        """Read every clip again. `after` is what to say once it is done."""
        asked = self.link.timeline.get("timeline")
        self.busy = True
        self.enable()

        def done(result, error):
            self.busy = False
            if error:
                self.say(error, ui.BAD)
            else:
                self.clips, self.timeline = result, asked
                self.fill_boxes()
                self.show_found()
                self.say(after, color)
            self.enable()
        self.link.ask("list_clips", done)

    # ── filters ──
    def fill_boxes(self):
        self.filling = True
        for field, name in FIELDS:
            box, old = self.boxes[field], self.boxes[field].currentData()
            tally = Counter(v for c in self.clips for v in values(c, field))
            box.clear()
            box.addItem(name, None)
            for v, n in sorted(tally.items(), key=lambda x: (x[0] == NONE, x[0].casefold())):
                box.addItem(f"{'Sans' if v == NONE else v}  ({n})", v)
            if old is not None and box.findData(old) < 0:
                box.addItem(f"{'Sans' if old == NONE else old}  (0)", old)    # keep the filter on
            box.setCurrentIndex(max(0, box.findData(old)))
        self.filling = False

    def set_zone(self, n: int):
        at = self.link.now.get("frame")
        self.zone[n] = at
        other = self.zone[1 - n]
        if other is not None and (at > other if n == 0 else at < other):
            self.zone[1 - n] = None                  # crossed : the new mark wins
        self.show_found()

    def reset(self):
        self.filling = True
        self.search.clear()
        self.status.setCurrentIndex(0)
        for b in self.boxes.values():
            b.setCurrentIndex(0)
        self.zone = [None, None]
        self.filling = False
        self.show_found()

    def show_found(self, *_):
        if self.filling:
            return
        want = {f: b.currentData() for f, b in self.boxes.items()}
        words = self.search.text().casefold().split()
        self.found = [c for c in self.clips
                      if matches(c, words, want, self.status.currentData(), tuple(self.zone))]
        rows = []
        for c in self.found:
            row = QTreeWidgetItem([c["tc"], c["name"], c.get("codec", ""), c.get("resolution", ""),
                                   c["group"], ", ".join(c["flag"])])
            row.setData(0, Qt.UserRole, c)
            if c["color"]:
                row.setIcon(1, ui.dot(c["color"]))
                row.setToolTip(1, c["color"])
            if not c["enabled"] or c.get("offline"):
                for n in range(6):
                    row.setForeground(n, ui.QColor(ui.GREY))
                row.setToolTip(0, "Média offline" if c.get("offline") else "Désactivé")
            rows.append(row)
        self.list.blockSignals(True)
        self.list.clear()
        self.list.addTopLevelItems(rows)
        self.list.blockSignals(False)
        zone = "" if self.zone == [None, None] else "  ·  zone limitée"
        self.count.setText(f"{len(self.found)} / {len(self.clips)} plans{zone}")
        self.name_button()

    def clicked(self, row: QTreeWidgetItem, _column: int):
        if len(self.list.selectedItems()) == 1:
            self.link.go(row.data(0, Qt.UserRole)["a"])

    # ── acting ──
    def targets(self) -> list[dict]:
        """Every clip found, or only the selected ones when there are several."""
        picked = self.list.selectedItems()
        return [i.data(0, Qt.UserRole) for i in picked] if len(picked) > 1 else self.found

    def name_button(self):
        n = len(self.targets())
        self.run.setText(f"Appliquer à {n} plan{'s' * (n > 1)}")
        self.enable()

    def choices(self):
        what = self.what.currentData()
        self.value.clear()
        self.value.setEditable(what == "group")
        if what in ("color", "flag"):
            for c in COLORS if what == "color" else FLAGS:
                self.value.addItem(ui.dot(c), c, c)
            self.value.addItem("Aucune couleur" if what == "color" else "Aucun drapeau", "")
        elif what == "group":
            for g in sorted({c["group"] for c in self.clips if c["group"]}):
                self.value.addItem(g, g)
            self.value.addItem("Aucun groupe", "")
            self.value.setCurrentText("")
            self.value.lineEdit().setPlaceholderText("Nom du groupe")
        elif what.startswith("by_"):
            for f, name in FIELDS[:5]:
                self.value.addItem(name, f)
            if what == "by_color":
                self.value.addItem("Média offline", "offline")
        self.value.setVisible(what not in ("on", "off"))
        self.regroup.setVisible("group" in what)

    def plan(self) -> tuple[str, list[dict], str] | None:
        """What a click would do : the kind of change, the jobs, and the sentence to confirm."""
        clips, what = self.targets(), self.what.currentData()
        uids = [c["uid"] for c in clips]
        n = f"{len(uids)} plan{'s' * (len(uids) > 1)}"
        if what in ("on", "off"):
            return "enabled", [{"uids": uids, "value": what == "on"}], f"{self.what.currentText()} {n}"
        if what in ("color", "flag"):
            v = self.value.currentData()
            word = self.what.currentText().lower()
            return what, [{"uids": uids, "value": v}], (f"{n}, {word} {v}" if v
                                                        else f"{n}, retirer : {word}")
        if what == "group":
            name = self.value.currentText().strip()
            if name == "Aucun groupe":
                return "group", [{"uids": uids, "value": ""}], f"{n}, sortir du groupe"
            if not name:
                self.say("Écris le nom du groupe.", ui.WARN)
                return None
            return "group", [{"uids": uids, "value": name}], f"{n}, groupe {name}"
        field = self.value.currentData()
        found = classes(clips, field)
        if not found:
            self.say(f"Aucun de ces plans n'a de valeur pour « {self.value.currentText()} ».", ui.WARN)
            return None
        if what == "by_color" and len(found) > len(COLORS):
            self.say(f"{len(found)} valeurs pour {len(COLORS)} couleurs. Filtre d'abord.", ui.WARN)
            return None
        # colors far apart first, so two classes never look alike
        order = [COLORS[i * 5 % 16] for i in range(16)]
        names = order if what == "by_color" else [k for k, _ in found]
        jobs = [{"uids": u, "value": names[i]} for i, (_, u) in enumerate(found)]
        lines = [f"{len(u)} : {k}" + (f", {names[i]}" if what == "by_color" else "")
                 for i, (k, u) in enumerate(found)]
        left = len(clips) - sum(len(u) for _, u in found)
        return ("color" if what == "by_color" else "group"), jobs, "\n".join(
            lines[:16] + ([f"et {len(lines) - 16} autres classes"] if len(lines) > 16 else [])
            + ([f"{left} sans valeur, laissés tels quels"] if left else []))

    def act(self):
        plan = self.plan()
        if not plan:
            return
        what, jobs, text = plan
        if what == "group":
            text += "\n\nChanger de groupe change le Pre-Clip et le Post-Clip, donc l'image."
        if not ui.confirm(self, text + "\n\nAppliquer dans Resolve ?"):
            return
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            if error:
                self.load(error, ui.BAD)
                return
            if r["undo"]["items"]:
                self.past.append(r["undo"])
                del self.past[:-UNDO]
            said = [f"{r['done']} plan(s) changé(s)"]
            if r["same"]:
                said.append(f"{r['same']} l'étaient déjà")
            if r["skipped"]:
                said.append(f"{r['skipped']} déjà dans un autre groupe, non touchés")
            if r["failed"]:
                said.append(f"{len(r['failed'])} refusé(s) par Resolve ({', '.join(r['failed'][:3])})")
            self.load(", ".join(said) + ".", ui.BAD if r["failed"] else ui.GOOD)
        self.link.ask("apply", done, what=what, jobs=jobs, regroup=self.regroup.isChecked())

    def undo(self):
        if not self.past:
            return
        last = self.past[-1]
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            if error:
                self.load(error, ui.BAD)
                return
            self.past.pop()
            said = [f"{r['done']} plan(s) remis comme avant"]
            if r["changed"]:
                said.append(f"{r['changed']} modifié(s) depuis, laissé(s) tels quels")
            if r["failed"]:
                said.append(f"{len(r['failed'])} refusé(s) par Resolve")
            self.load(", ".join(said) + ".", ui.BAD if r["failed"] else ui.GOOD)
        self.link.ask("undo", done, **last)
