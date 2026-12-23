"""Grader > Scènes : group the clips by flag, pick a hero, match the scene to it with ShotMatch.

The matching runs in scene_match.py, in its own process. While it works in Resolve the rest of the
window may not ask Resolve for anything (Link.locked).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView,
                               QLabel, QListView, QListWidget, QListWidgetItem, QProgressBar,
                               QPushButton, QStackedWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import ui
from clips_page import FLAGS
from link import Link, LivePage

NONE = "No flag"                   # shot_match's name for the clips without a flag
MIXED = ""                         # clips with several flags : no scene until one is chosen
THUMB = QSize(160, 90)
SMALL = QSize(144, 81)
FACE = QSize(80, 80)
AT_ONCE = 4                        # pictures a request, so the reader stays quick to answer
KEEP = 600                         # pictures in memory
UNDO = 20


def scene_of(clip: dict) -> str:
    return NONE if not clip["flag"] else clip["flag"][0] if len(clip["flag"]) == 1 else MIXED


def scene_name(scene: str) -> str:
    """The numbers of shot_match : the order of Resolve's flag menu, then the clips without a flag."""
    if scene == MIXED:
        return "Plusieurs flags"
    return f"Scène {(*FLAGS, NONE).index(scene) + 1} ({scene})"


def plural(n: int, word: str = "plan") -> str:
    return f"{n} {word}{'s' * (n > 1)}"


def read_json(path: Path, empty):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty


class ScenesPage(LivePage):
    running = Signal(bool)

    def __init__(self, link: Link, settings: QSettings, home: Path):
        super().__init__(link)
        self.settings, self.home = settings, home
        self.clips: list[dict] = []
        self.timeline = None
        self.scene = NONE
        self.warned = False            # told once a session that Resolve will change page
        self.busy = False
        self.past: list[dict] = []                   # flag changes, to take back
        self.moved: dict[str, str] = {}              # scene -> why its preview no longer holds
        self.off: dict[str, set] = {}                # plan -> shots unticked in its preview
        self.pix: dict[str, QPixmap | None] = {}
        self.asking = False
        self.whole = False             # the preview shows whole shots, not faces
        self.plan: dict | None = None
        self.job = ""
        self.after = None
        self.rest = b""
        self.result = self.error = None

        self.map = QPushButton("Proposer un découpage")
        self.map.setToolTip("ShotMatch cherche les scènes de toute la timeline. Rien n'est écrit sans ton accord.")
        self.refresh = QPushButton("Actualiser")
        self.count = ui.caption()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.count, 1)
        top.addWidget(self.map)
        top.addWidget(self.refresh)

        self.scenes = ui.table(["Scène", "Plans", "État"], [144, 44])
        self.scenes.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # the shots of the scene
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.grid.setWordWrap(True)
        self.to = QComboBox()
        for c in FLAGS:
            self.to.addItem(ui.dot(c), scene_name(c), c)
        self.to.addItem(scene_name(NONE), "")
        self.move_to = QPushButton("Ranger")
        self.move_to.setToolTip("Met les plans choisis dans cette scène, à la place de leur flag")
        self.back = QPushButton("Annuler")
        self.back.setToolTip("Remet les flags d'avant le dernier changement")
        self.pick = QPushButton("Héros")
        self.pick.setToolTip("Fait du plan choisi le héros de la scène, avec un marqueur sur le clip")
        self.offer = QPushButton("Proposer un héros")
        self.offer.setToolTip("ShotMatch choisit un héros dans la scène, puis te demande")
        sort = QHBoxLayout()
        sort.setSpacing(8)
        sort.addWidget(self.to)
        sort.addWidget(self.move_to)
        sort.addWidget(self.back)
        sort.addStretch(1)
        lead = QHBoxLayout()
        lead.setSpacing(8)
        lead.addWidget(self.pick)
        lead.addWidget(self.offer)
        lead.addStretch(1)
        self.fresh = QCheckBox("Images neuves")
        self.fresh.setToolTip("Reprend toutes les images. Coche si tu as changé les layers 1 ou 2 depuis le dernier aperçu")
        lead.addWidget(self.fresh)
        shots = QWidget()
        box = QVBoxLayout(shots)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addWidget(self.grid, 1)
        box.addLayout(sort)
        box.addLayout(lead)

        # the preview
        self.lead = QLabel()
        self.lead.setFixedSize(SMALL)
        self.lead_text = ui.caption()
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(self.lead)
        head.addWidget(self.lead_text, 1)
        self.rows = ui.table(["", "Héros", "Avant", "Après", "Stops", "Plan"], [28, 90, 90, 90, 60])
        self.rows.setWordWrap(True)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)     # the last column takes what is left
        self.rows.header().setSectionResizeMode(0, QHeaderView.Fixed)
        self.rows.setUniformRowHeights(True)
        self.recheck = QPushButton("Revérifier")
        self.recheck.setToolTip("Regarde si le héros a été regradé depuis cet aperçu")
        self.restore = QPushButton("Remettre comme avant")
        self.restore.setToolTip("Remet le Gain que chaque plan avait avant ShotMatch")
        look = QHBoxLayout()
        look.setSpacing(8)
        self.view = QPushButton("Images entières")
        look.addWidget(self.view)
        look.addWidget(self.recheck)
        look.addWidget(self.restore)
        look.addStretch(1)
        seen = QWidget()
        box = QVBoxLayout(seen)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addLayout(head)
        box.addWidget(self.rows, 1)
        box.addLayout(look)

        self.stack = QStackedWidget()
        self.stack.addWidget(shots)
        self.stack.addWidget(seen)
        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self.scenes)
        body.addWidget(self.stack, 1)

        self.bar = QProgressBar()
        self.bar.setVisible(False)
        self.turn = QPushButton("Voir l'aperçu")
        self.stop = QPushButton("Arrêter")
        self.stop.setVisible(False)
        self.go = QPushButton("Matcher la scène")
        self.go.setProperty("primary", True)
        self.by = QComboBox()
        self.by.addItem("Visages", "faces")
        self.by.addItem("Décor", "set")
        self.by.setCurrentIndex(max(0, self.by.findData(settings.value("scenes/by"))))
        self.by.setToolTip("Ce qui guide le match. Visages : la peau d'abord, le décor pour les plans sans visage.\n"
                           "Décor : les surfaces que les plans partagent.")
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(self.state, 1)
        foot.addStretch(0)
        foot.addWidget(self.stop)
        foot.addWidget(self.turn)
        foot.addWidget(self.by)
        foot.addWidget(self.go)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addLayout(top)
        box.addLayout(body, 1)
        box.addWidget(self.bar)
        box.addLayout(foot)

        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ui.REPO))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        self.process.setProcessEnvironment(env)
        self.process.setStandardErrorFile(QProcess.nullDevice())     # MediaPipe talks a lot there
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed)
        self.later = QTimer(self, singleShot=True, interval=60)
        self.later.timeout.connect(self.ask_pictures)

        self.refresh.clicked.connect(self.reread)
        self.map.clicked.connect(self.propose_map)
        self.scenes.currentItemChanged.connect(self.choose)
        self.grid.itemSelectionChanged.connect(self.enable)
        self.grid.itemDoubleClicked.connect(lambda i: self.link.go(i.data(Qt.UserRole)["a"]))
        self.grid.verticalScrollBar().valueChanged.connect(lambda *_: self.later.start())
        self.move_to.clicked.connect(self.move)
        self.back.clicked.connect(self.undo)
        self.pick.clicked.connect(self.choose_hero)
        self.offer.clicked.connect(self.propose_hero)
        self.rows.itemChanged.connect(self.ticked)
        self.rows.itemDoubleClicked.connect(self.visit)
        self.recheck.clicked.connect(self.check_hero)
        self.restore.clicked.connect(self.undo_match)
        self.turn.clicked.connect(self.flip)
        self.view.clicked.connect(self.other_view)
        self.by.currentIndexChanged.connect(lambda *_: settings.setValue("scenes/by", self.by.currentData()))
        self.stop.clicked.connect(self.halt)
        self.go.clicked.connect(self.act)
        self.fit()
        self.show_state()

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self.fit()

    def fit(self):
        """A narrow window keeps every button whole, and gives the preview the full width."""
        narrow = self.width() < 640
        self.scenes.setVisible(not (narrow and self.stack.currentIndex() == 1))
        self.scenes.setFixedWidth(148 if narrow else 288)
        self.scenes.setColumnHidden(1, narrow)
        self.scenes.setColumnHidden(2, narrow)      # then in the tooltip of the name
        self.offer.setText("Proposer" if narrow else "Proposer un héros")
        self.scenes.setColumnWidth(0, 146 if narrow else 144)
        thumb = QSize(128, 72) if narrow else THUMB
        if self.grid.iconSize() != thumb:
            self.grid.setIconSize(thumb)
            self.grid.setGridSize(thumb + QSize(20, 52))
        self.later.start()

    # ── where things are ──
    def base(self) -> Path:
        return self.home / (self.timeline or "none")

    def folder(self, scene: str | None = None) -> Path:
        return self.base() / (self.scene if scene is None else scene).replace(" ", "_")

    def members(self, scene: str | None = None) -> list[dict]:
        scene = self.scene if scene is None else scene
        return [c for c in self.clips if scene_of(c) == scene]

    def written(self) -> list[dict]:
        return read_json(self.base() / "written.json", [])

    def batch(self, scene: str | None = None) -> dict | None:
        """The last match written in this scene."""
        scene = self.scene if scene is None else scene
        return next((b for b in reversed(self.written()) if b["scene"] == scene), None)

    def status(self, scene: str) -> str:
        """matched, stale, seen, ready, lone or nothing, as the list shows it."""
        if scene == MIXED:
            return "À trier"
        clips = [c for c in self.members(scene) if c["linear"]]
        heroes = [c for c in clips if c["hero"]]
        plan = self.kept_plan(scene)
        if len(heroes) > 1:
            return f"{len(heroes)} héros"
        if plan:
            if (scene in self.moved or {r["uid"] for r in plan["rows"]} - {c["uid"] for c in clips}
                    or len(clips) != len(plan["rows"]) + plan.get("missing", 0)
                    or heroes and heroes[0]["uid"] != plan["hero"]):
                return "À refaire"
            b = self.batch(scene)
            return "Matchée" if b and b["plan"] == plan["made"] else "Aperçu fait"
        if scene == NONE and not heroes:
            return "À trier"
        return "Prête" if heroes and len(clips) > 1 else "Sans héros"

    # ── reading ──
    def shown(self):
        if self.link.live and self.link.timeline and not self.active():
            self.load()

    def take(self, m: dict):
        if "timeline" in m:
            if m["timeline"] != self.timeline:
                self.past, self.moved = [], {}
            if self.isVisible() and not self.active():
                self.load()

    def show_state(self):
        super().show_state()
        self.enable()

    def reread(self):
        self.pix.clear()
        self.moved.clear()
        self.link.tell({"refresh": True})

    def load(self, after: str = "", color: str = ui.GREY):
        asked = self.link.timeline.get("timeline")
        self.busy = True
        self.enable()

        def done(result, error):
            self.busy = False
            if error:
                self.say(error, ui.BAD)
            else:
                if asked != self.timeline:
                    self.pix.clear()
                    self.stack.setCurrentIndex(0)
                self.clips, self.timeline = result, asked
                self.draw()
                self.say(after, color)
            self.enable()
        self.link.ask("list_scenes", done)

    def draw(self):
        tally: dict[str, int] = {}
        for c in self.clips:
            tally[scene_of(c)] = tally.get(scene_of(c), 0) + 1
        found = [s for s in (*FLAGS, NONE, MIXED) if s in tally]
        if self.scene not in found:
            self.scene = found[0] if found else NONE
        flagged = sum(n for s, n in tally.items() if s in FLAGS)
        without = sum(not c["linear"] for c in self.clips)
        self.count.setText(f"{plural(len([s for s in found if s in FLAGS]), 'scène')}  ·  {flagged} / "
                           f"{plural(len(self.clips))} avec un flag"
                           + (f"  ·  {without} sans node « Linear » au layer 3, laissés de côté" if without else ""))
        self.scenes.blockSignals(True)
        self.scenes.clear()
        for s in found:
            row = QTreeWidgetItem([scene_name(s).removeprefix("Scène "), str(tally[s]), self.status(s)])
            row.setIcon(0, ui.dot(s))
            row.setToolTip(0, f"{plural(tally[s])}  ·  {self.status(s)}")
            row.setData(0, Qt.UserRole, s)
            row.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            if row.text(2) == "À refaire":
                row.setForeground(2, QColor(ui.WARN))
                row.setToolTip(2, self.moved.get(s, "La scène ou son héros a changé depuis l'aperçu."))
            self.scenes.addTopLevelItem(row)
            if s == self.scene:
                self.scenes.setCurrentItem(row)
        self.scenes.blockSignals(False)
        self.show_scene()

    def choose(self, row, _old=None):
        if row:
            self.scene = row.data(0, Qt.UserRole)
            self.stack.setCurrentIndex(0)
            self.show_scene()
            self.say("")

    def show_scene(self):
        picked = {i.data(Qt.UserRole)["uid"] for i in self.grid.selectedItems()}
        at = self.grid.verticalScrollBar().value()
        self.grid.blockSignals(True)
        self.grid.clear()
        for c in self.members():
            item = QListWidgetItem(("Héros  " if c["hero"] else "") + f"{c['tc']}\n{c['name']}")
            item.setData(Qt.UserRole, c)
            item.setToolTip(c["name"] + ("" if c["linear"] else "\nPas de node « Linear » au layer 3"))
            if not c["linear"]:
                item.setForeground(QColor(ui.GREY))
            self.dress(item)
            self.grid.addItem(item)
            item.setSelected(c["uid"] in picked)
        self.grid.blockSignals(False)
        self.grid.verticalScrollBar().setValue(at)
        self.show_plan()
        self.later.start()
        self.enable()

    # ── pictures : only the ones on screen ──
    def dress(self, item: QListWidgetItem):
        pix = self.pix.get(item.data(Qt.UserRole)["uid"])
        if not pix:
            pix = QPixmap(THUMB)
            pix.fill(QColor("#1c1c1e"))
        item.setIcon(ui.plain_icon(pix))

    def ask_pictures(self):
        if self.asking or self.active() or self.busy or not self.link.live or not self.isVisible() \
                or self.stack.currentIndex():
            return
        view = self.grid.viewport().rect()
        want = []
        for n in range(self.grid.count()):
            item = self.grid.item(n)
            uid = item.data(Qt.UserRole)["uid"]
            if uid not in self.pix and self.grid.visualItemRect(item).intersects(view):
                want.append(uid)
                if len(want) == AT_ONCE:
                    break
        if not want:
            return
        self.asking = True

        def done(result, error):
            self.asking = False
            if error:
                return
            while len(self.pix) > KEEP:
                self.pix.pop(next(iter(self.pix)))
            for uid, data in result.items():
                pix = QPixmap()
                if data and pix.loadFromData(base64.b64decode(data)):
                    self.pix[uid] = pix.scaled(THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                else:
                    self.pix[uid] = None             # do not ask again until « Actualiser »
            for n in range(self.grid.count()):
                if self.grid.item(n).data(Qt.UserRole)["uid"] in result:
                    self.dress(self.grid.item(n))
            self.later.start()
        self.link.ask("pictures", done, uids=want)

    # ── grouping ──
    def picked(self) -> list[dict]:
        return [i.data(Qt.UserRole) for i in self.grid.selectedItems()]

    def move(self):
        clips, value = self.picked(), self.to.currentData()
        if clips:
            self.set_flags([{"uids": [c["uid"] for c in clips], "value": value}])

    def set_flags(self, jobs: list[dict]):
        before = {c["uid"]: c["flag"] for c in self.clips}
        asked = {u for j in jobs for u in j["uids"]}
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
            text = f"{plural(r['done'])} rangé{'s' * (r['done'] > 1)}."
            if r["failed"]:
                text += f" {len(r['failed'])} refusé(s) par Resolve."

            def look():                              # a flag may follow the media to its other uses
                if self.busy:
                    return
                also = sum(c["uid"] not in asked and before.get(c["uid"], c["flag"]) != c["flag"]
                           for c in self.clips)
                if also:
                    self.say(f"{text} {plural(also)} de plus {'ont' if also > 1 else 'a'} changé : même "
                             "média, donc même flag dans Resolve.", ui.WARN)
            self.load(text, ui.BAD if r["failed"] else ui.GOOD)
            self.when_free(look)
        self.link.ask("apply", done, what="flag", jobs=jobs, replace=True)

    def when_free(self, then):
        if self.busy:
            QTimer.singleShot(30, lambda: self.when_free(then))
        else:
            then()

    def undo(self):
        if not self.past:
            return
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            if error:
                self.load(error, ui.BAD)
                return
            self.past.pop()
            self.load(f"{plural(r['done'])} remis comme avant."
                      + (f" {r['changed']} modifié(s) depuis, laissé(s) tels quels." if r["changed"] else ""),
                      ui.BAD if r["failed"] else ui.GOOD)
        self.link.ask("undo", done, **self.past[-1])

    def propose_map(self):
        flagged = sum(bool(c["flag"]) for c in self.clips)

        def done(r):
            flags = r["flags"]
            named = {k: v for k, v in flags.items() if k}
            text = "\n".join(f"{scene_name(k)} : {plural(len(named[k]))}" for k in FLAGS if k in named)
            if flags.get(""):
                text += f"\n{scene_name(NONE)} : {plural(len(flags['']))}"
            if flagged:
                text += f"\n\n{plural(flagged)} avec un flag en ce moment. Ces flags seront remplacés."
            if ui.confirm(self, text + "\n\nPoser ces flags dans Resolve ?"):
                self.set_flags([{"uids": v, "value": k} for k, v in flags.items()])
            else:
                self.load("Rien n'a changé.")
        self.start("map", done)

    # ── the hero ──
    def choose_hero(self):
        if len(self.picked()) == 1:
            self.set_hero(self.picked()[0]["uid"])

    def set_hero(self, uid: str):
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            self.load(error or f"Héros : {r['name']}. Grade son node « Linear », puis « Matcher la scène ».",
                      ui.BAD if error else ui.GOOD)
        self.link.ask("set_hero", done, uid=uid, scene=[c["uid"] for c in self.members()])

    def propose_hero(self):
        def done(r):
            if ui.confirm(self, f"ShotMatch propose {r['name']}.\n\nEn faire le héros de la scène ?"):
                self.set_hero(r["uid"])
            else:
                self.load("Rien n'a changé.")
        self.start("hero", done)

    def check_hero(self):
        def done(r):
            if r["moved"]:
                self.moved[self.scene] = r["moved"]
                self.load(r["moved"] + " Refais l'aperçu.", ui.WARN)
            else:
                self.load("Le héros n'a pas changé. L'aperçu tient toujours.", ui.GOOD)
        self.start("check", done)

    # ── the preview ──
    def show_plan(self):
        self.plan = plan = self.kept_plan()
        self.rows.blockSignals(True)
        self.rows.clear()
        if plan:
            with_faces = plan.get("by") == "faces"
            self.view.setVisible(with_faces)
            faces = with_faces and not self.whole
            self.view.setText("Images entières" if faces else "Visages")
            size = FACE if faces else SMALL
            self.rows.setColumnHidden(1, not faces)
            for n in (2, 3):
                self.rows.setColumnWidth(n, 90 if faces else 156)
            self.rows.header().setStretchLastSection(False)      # else the last column keeps its old width
            self.rows.setColumnWidth(5, 40)
            self.rows.header().setStretchLastSection(True)
            off = self.off.setdefault(plan["made"], set())
            hero, *shots = plan["rows"]
            self.lead.setPixmap(self.picture(hero["after"]))
            hero_face = ui.plain_icon(self.picture(hero["face"][0], FACE)) if faces else None
            unsure = sum(bool(r["doubt"]) for r in shots)
            text = [f"Héros{' proposé par ShotMatch' if plan['picked'] else ''} : {hero['name']}",
                    plural(len(shots)) + (f", dont {unsure} à regarder d'abord" if unsure else "")
                    + ". Images approximatives, pour comparer."]
            if plan.get("asked") == "faces" and not with_faces:
                text.append("Le visage du héros est trop petit ou caché. Match fait sur le décor.")
            if plan.get("missing"):
                text.append(f"{plural(plan['missing'])} sans image, laissé(s) de côté.")
            self.lead_text.setText("\n".join(text))
            for r in sorted(shots, key=lambda r: (not r["doubt"], -len(r["doubt"]))):
                row = QTreeWidgetItem(["", "", "", "", f"{r['stops']:+.2f}" if r["gain"] else "",
                                       r["name"] + ("\n" + ", ".join(r["doubt"]) if r["doubt"] else "")])
                row.setData(0, Qt.UserRole, r)
                row.setTextAlignment(4, Qt.AlignRight | Qt.AlignVCenter)
                row.setToolTip(5, "\n".join([r["clip"], *r["doubt"], *([r["note"]] if r["note"] else [])]))
                before, after = r["face"] if faces and r.get("face") else (r["before"], r["after"])
                if faces and r.get("face"):
                    row.setIcon(1, hero_face)
                row.setIcon(2, ui.plain_icon(self.picture(before, size)))
                row.setSizeHint(2, size + QSize(0, 8))
                if r["gain"]:
                    row.setIcon(3, ui.plain_icon(self.picture(after, size)))
                    row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
                    row.setCheckState(0, Qt.Unchecked if r["uid"] in off else Qt.Checked)
                if r["doubt"]:
                    row.setForeground(5, QColor(ui.WARN))
                self.rows.addTopLevelItem(row)
            self.rows.setIconSize(size)
        else:
            self.stack.setCurrentIndex(0)
        self.rows.blockSignals(False)

    def kept_plan(self, scene: str | None = None) -> dict | None:
        """The last preview. One of before the faces led has no « by » : it is not offered again."""
        plan = read_json(self.folder(scene) / "plan.json", None)
        return plan if plan and "by" in plan else None

    def other_view(self):
        self.whole = not self.whole
        self.show_plan()
        self.enable()

    def picture(self, name: str, size: QSize = SMALL) -> QPixmap:
        pix = QPixmap(str(self.folder() / name))
        return pix if pix.isNull() else pix.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def ticked(self, row: QTreeWidgetItem, column: int):
        if column == 0 and self.plan:
            off = self.off[self.plan["made"]]
            (off.discard if row.checkState(0) == Qt.Checked else off.add)(row.data(0, Qt.UserRole)["uid"])
            self.enable()

    def visit(self, row: QTreeWidgetItem, _column: int):
        uid = row.data(0, Qt.UserRole)["uid"]
        clip = next((c for c in self.clips if c["uid"] == uid), None)
        if clip:
            self.link.go(clip["a"])

    def chosen(self) -> list[str]:
        if not self.plan:
            return []
        off = self.off.get(self.plan["made"], set())
        return [r["uid"] for r in self.plan["rows"] if r["gain"] and not r["hero"] and r["uid"] not in off]

    def flip(self):
        self.stack.setCurrentIndex(1 - self.stack.currentIndex())
        self.say("")
        self.later.start()
        self.enable()

    # ── buttons ──
    def enable(self):
        self.fit()
        on = self.link.live and not self.busy and not self.active()
        clips = [c for c in self.members() if c["linear"]]
        seeing = self.stack.currentIndex() == 1
        picked = self.picked()
        real = self.scene != MIXED
        self.stop.setVisible(self.active())
        self.bar.setVisible(self.active())
        self.scenes.setEnabled(not self.active())
        for w in (self.refresh, self.map):
            w.setEnabled(on)
        self.map.setEnabled(on and bool(self.clips))
        self.move_to.setEnabled(on and bool(picked))
        self.back.setEnabled(on and bool(self.past))
        self.pick.setEnabled(on and real and len(picked) == 1 and picked[0]["linear"])
        self.offer.setEnabled(on and real and len(clips) > 1)
        self.turn.setText("Voir les plans" if seeing else "Voir l'aperçu")
        self.by.setVisible(not seeing and not self.active())
        self.turn.setVisible(bool(self.plan) and not self.active())
        self.recheck.setEnabled(on and bool(self.plan))
        self.restore.setEnabled(on and bool(self.batch()))
        if seeing:
            stale = self.status(self.scene) == "À refaire"
            n = len(self.chosen())
            self.go.setText("Refaire l'aperçu" if stale else f"Écrire {plural(n)}")
            self.go.setEnabled(on and (stale or n > 0))
        else:
            self.go.setText("Matcher la scène")
            self.go.setEnabled(on and real and len(clips) > 1)

    def act(self):
        if self.stack.currentIndex() == 1 and self.status(self.scene) != "À refaire":
            self.write()
        else:
            self.preview()

    # ── ShotMatch ──
    def ready(self) -> bool:
        """What would stop ShotMatch, said here in plain words."""
        mixed = self.members(MIXED)
        if mixed:
            self.say(f"{plural(len(mixed))} avec plusieurs flags. Ouvre « Plusieurs flags » et donne-leur une "
                     "seule scène.", ui.WARN)
            return False
        double = {}
        for c in self.clips:
            if c["hero"] and c["linear"]:
                double.setdefault(scene_of(c), []).append(c)
        for s, found in double.items():
            if len(found) > 1:
                self.say(f"{scene_name(s)} a {len(found)} héros. Choisis-en un seul.", ui.WARN)
                return False
        return True

    def preview(self):
        if not self.ready():
            return
        scene = self.scene

        def done(_):
            self.moved.pop(scene, None)
            self.fresh.setChecked(False)
            self.load("Aperçu prêt. Rien n'a été écrit.", ui.GOOD)
            self.when_free(lambda: (self.stack.setCurrentIndex(1), self.enable()))
        self.start("preview", done, "--by", self.by.currentData(), *(["--recapture"] if self.fresh.isChecked() else []))

    def write(self):
        ids = self.chosen()
        if not ui.confirm(self, f"Écrire le match de {plural(len(ids))}, {scene_name(self.scene)} ?\n\n"
                                "1. Dans la page Color, affiche le layer 3 dans l'éditeur de nodes.\n"
                                "2. Laisse Resolve tranquille jusqu'à la fin. Il change de page et éteint des nodes "
                                "un moment, puis remet tout.\n\n"
                                "Le Gain du node « Linear » est remplacé dans la version actuelle de chaque plan. "
                                "L'app note le Gain d'avant, pour « Remettre comme avant »."):
            return
        path = self.base() / "ids.json"
        path.write_text(json.dumps(ids), encoding="utf-8")

        def done(r):
            text = f"{plural(r['done'])} écrit{'s' * (r['done'] > 1)} et contrôlé{'s' * (r['done'] > 1)} sur l'image."
            if r["halted"]:
                text = r["halted"] + " " + text
            if r["left"]:
                name, why = r["left"][0]
                text += (f" {plural(len(r['left']))} laissé{'s' * (len(r['left']) > 1)} tel quel : "
                         f"{name}, {why}" + ("…" if len(r["left"]) > 1 else "."))
            self.pix.clear()
            self.load(text, ui.WARN if r["left"] or r["halted"] else ui.GOOD)
        self.start("apply", done, "--ids", str(path))

    def undo_match(self):
        last = self.batch()
        if not last:
            return
        if any("after" in x for x in last["items"]):
            self.undo_version(last)
            return
        if not ui.confirm(self, f"Remettre le Gain d'avant sur {plural(len(last['items']))}, "
                                f"{scene_name(self.scene)} ?\n\n"
                                "1. Dans la page Color, affiche le layer 3 dans l'éditeur de nodes.\n"
                                "2. Laisse Resolve tranquille jusqu'à la fin.\n\n"
                                "Un plan regradé depuis est laissé tel quel."):
            return

        def done(r):
            text = f"{plural(r['done'])} remis comme avant."
            if r["halted"]:
                text = r["halted"] + " " + text
            if r["left"]:
                name, why = r["left"][0]
                text += f" {plural(len(r['left']))} laissé(s) tel(s) quel(s) : {name}, {why}."
            self.pix.clear()
            self.load(text, ui.WARN if r["left"] or r["halted"] else ui.GOOD)
        self.start("undo", done)

    def undo_version(self, last: dict):
        """A match of before 2026-12-23 : it sits in a version of its own."""
        if not ui.confirm(self, f"Recharger la version d'avant sur {plural(len(last['items']))} ?\n\n"
                                "La version « ShotMatch » reste dans Resolve, rien n'est supprimé."):
            return
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            if error:
                self.load(error, ui.BAD)
                return
            names = set(r["failed"])
            batches = self.written()
            for b in batches:
                if b["made"] == last["made"] and b["scene"] == last["scene"]:
                    b["items"] = [x for x in b["items"] if names and x["uid"] not in r["done"]]
            self.keep([b for b in batches if b["items"]])
            self.pix.clear()
            text = f"{plural(len(r['done']))} remis comme avant."
            if r["changed"]:
                text += f" {plural(r['changed'])} sur une autre version, laissé(s) tels quels."
            if names:
                text += f" Refusé par Resolve : {', '.join(sorted(names)[:3])}."
            self.load(text, ui.BAD if names else ui.GOOD)
        self.link.ask("load_versions", done, items=last["items"])

    def keep(self, batches: list[dict]):
        path = self.base() / "written.json"
        tmp = path.with_name("written.tmp")
        tmp.write_text(json.dumps(batches, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    # ── the process ──
    def active(self) -> bool:
        return self.process.state() != QProcess.NotRunning

    def start(self, job: str, after, *more: str):
        if self.active() or self.link.writing():
            self.say("Resolve finit une autre action. Réessaie dans un instant.", ui.WARN)
            return
        if job not in ("apply", "undo") and not self.warned:       # those ask for themselves, every time
            if not ui.confirm(self, "ShotMatch va travailler dans Resolve. Tu vas voir la page Edit s'ouvrir et "
                                    "des nodes s'éteindre, le temps de prendre les images. Ensuite les nodes se "
                                    "rallument et ta page revient.\n\nCompte environ une seconde par plan la "
                                    "première fois. Aucun grade n'est modifié.\n\nCommencer ?"):
                return
            self.warned = True
        self.job, self.after = job, after
        self.rest, self.result, self.error = b"", None, None
        self.base().mkdir(parents=True, exist_ok=True)
        args = [str(ui.REPO / "scene_match.py"), job, "--scene", self.scene, "--timeline", self.timeline,
                "--folder", str(self.folder(scene="map") if job == "map" else self.folder()), *more]
        if frames := self.settings.value("scenes/frames"):
            args += ["--frames", frames]
        self.link.locked = "ShotMatch travaille dans Resolve. Attends qu'il ait fini."
        self.bar.setRange(0, 0)
        self.running.emit(True)
        self.say("ShotMatch démarre. Resolve passe sur la page Edit, laisse-le tranquille.")
        self.process.start(str(ui.PYTHON), args)
        self.enable()

    def halt(self):
        """Ask, never kill : the nodes ShotMatch turned off must come back on first."""
        self.stop.setEnabled(False)
        self.say("J'arrête après ce plan…")
        self.process.closeWriteChannel()

    def shut(self) -> bool:
        """Closing the window. False if ShotMatch still has nodes to turn back on."""
        if not self.active():
            return True
        self.halt()
        return self.process.waitForFinished(20000)

    def read(self):
        *lines, self.rest = (self.rest + bytes(self.process.readAllStandardOutput())).split(b"\n")
        for line in lines:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "progress" in m:
                what, n, total = m["progress"]
                self.bar.setRange(0, total)
                self.bar.setValue(n)
                if self.stop.isEnabled():
                    self.say(f"{what} {n} / {total}. Laisse Resolve tranquille.")
            elif "done" in m:
                self.result = m["done"]
            elif "error" in m:
                self.error = m["error"]

    def failed(self, error):
        if error == QProcess.FailedToStart:
            self.error = "Python n'a pas démarré."
            self.finished()

    def finished(self, *_):
        self.read()
        self.link.locked = ""
        self.stop.setEnabled(True)
        self.running.emit(False)
        shutil.rmtree(self.folder(scene="map"), ignore_errors=True)
        after, self.after = self.after, None
        if self.result is not None and after:
            after(self.result)
            return
        self.load(self.error or "ShotMatch s'est arrêté sans réponse. Regarde dans Resolve si des nodes sont "
                  "restés éteints, et si des plans ont gardé une version « Avant ShotMatch ».", ui.BAD)
