"""Livrer > Rendus par marqueurs, and Livrer > Vérification avant rendu."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QPushButton, QSpinBox, QTreeWidgetItem, QVBoxLayout, QWidget)

import render_names
import ui
from link import Link, LivePage
from runner import PathEdit

LENGTHS = {"marker": "Durée du marqueur", "note": "Frames dans la note", "fixed": "Durée fixe"}


def spin(least: int, most: int, value: int, tip: str) -> QSpinBox:
    s = QSpinBox()
    s.setRange(least, most)
    s.setValue(value)
    s.setToolTip(tip)
    s.setFixedWidth(64)
    s.setButtonSymbols(QSpinBox.NoButtons)       # wheel and arrow keys still work
    return s


def line(*widgets, stretch: int | None = None) -> QWidget:
    w = QWidget()
    box = QHBoxLayout(w)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)
    for n, x in enumerate(widgets):
        box.addWidget(ui.caption(x) if isinstance(x, str) else x, 1 if n == stretch else 0)
    if stretch is None:
        box.addStretch(1)
    return w


class RenderPage(LivePage):
    def __init__(self, link: Link, settings: QSettings):
        super().__init__(link)
        self.settings = settings
        self.info: dict = {"presets": [], "markers": [], "queue": []}
        self.jobs: list[dict] = []
        self.batch: list[str] = []
        self.read_folder: tuple[str, set] | None = None
        self.busy = self.filling = False

        self.preset = QComboBox()
        self.color = QComboBox()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Texte du marqueur")
        self.skip = spin(0, 9999, 0, "Marqueurs à sauter au début")
        self.limit = spin(0, 9999, 0, "Nombre maximum de rendus, 0 pour tous")
        self.limit.setSpecialValueText("tous")
        self.folder = PathEdit("folder")
        self.browse = QPushButton("Choisir…")
        self.browse.clicked.connect(self.folder.browse)
        self.name = QLineEdit("{timeline}_{num}_{nom}")
        insert = QPushButton("Insérer")
        menu = QMenu(insert)
        for token, label in render_names.TOKENS.items():
            menu.addAction(f"{label}   {token}", lambda t=token: self.name.insert(t))
        insert.setMenu(menu)
        self.start = spin(0, 99999, 1, "Premier numéro")
        self.pad = spin(1, 6, 2, "Nombre de chiffres")
        self.step = spin(1, 1000, 1, "Écart entre deux numéros")
        self.length = QComboBox()
        for k, v in LENGTHS.items():
            self.length.addItem(v, k)
        self.frames = spin(1, 999999, 48, "Durée en frames")

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignLeft)
        for label, w in (("Préréglage", self.preset),
                         ("Marqueurs", line(self.color, self.search, "Sauter", self.skip, "Au plus",
                                            self.limit, stretch=1)),
                         ("Durée", line(self.length, self.frames)),
                         ("Nom", line(self.name, insert, stretch=0)),
                         ("Numéros", line("À partir de", self.start, "Chiffres", self.pad, "Écart", self.step)),
                         ("Dossier", line(self.folder, self.browse, stretch=0))):
            form.addRow(ui.row_name(label), w)
        self.list = ui.table(["Timecode", "Fichier", "Frames", "Remarque"], [104, 230, 56])
        self.list.setUniformRowHeights(True)
        self.refresh = QPushButton("Actualiser")
        self.back = QPushButton("Retirer de la file")
        self.back.setToolTip("Retire les rendus que cette page vient d'ajouter")
        self.back.setEnabled(False)
        self.run = QPushButton("Ajouter à la file")
        self.run.setProperty("primary", True)
        act = QHBoxLayout()
        act.setSpacing(8)
        act.addStretch(1)
        for w in (self.refresh, self.back, self.run):
            act.addWidget(w)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        box.addLayout(form)
        box.addWidget(self.list, 1)
        box.addWidget(self.state)
        box.addLayout(act)

        self.fields = {"name": self.name, "start": self.start, "pad": self.pad, "step": self.step,
                       "frames": self.frames, "folder": self.folder}
        for k, w in self.fields.items():
            if (v := settings.value(f"render/{k}")) not in (None, ""):
                w.setValue(int(v)) if isinstance(w, QSpinBox) else w.setText(v)
        self.length.setCurrentIndex(max(0, self.length.findData(settings.value("render/length"))))
        self.typing = QTimer(self, singleShot=True, interval=200)
        self.typing.timeout.connect(self.preview)
        for w in (self.search, self.name, self.folder):
            w.textChanged.connect(lambda *_: self.typing.start())
        for w in (self.skip, self.limit, self.start, self.pad, self.step, self.frames):
            w.valueChanged.connect(lambda *_: self.typing.start())
        for w in (self.preset, self.color, self.length):
            w.currentIndexChanged.connect(self.preview)
        self.list.itemClicked.connect(lambda r, _: self.link.go(r.data(0, Qt.UserRole)["frame"]))
        self.refresh.clicked.connect(lambda: self.load())
        self.run.clicked.connect(self.add)
        self.back.clicked.connect(self.remove)
        self.preview()
        self.show_state()

    def shown(self):
        if self.link.live and self.link.timeline:
            self.load()

    def take(self, m: dict):
        if "progress" in m and self.busy:
            self.say(f"{m['progress'][0]} / {m['progress'][1]}")
        elif "markers" in m and self.isVisible() and not self.busy:
            self.load()

    def show_state(self):
        super().show_state()
        self.enable()

    def enable(self):
        on = self.link.live and not self.busy
        self.refresh.setEnabled(on)
        self.back.setEnabled(on and bool(self.batch))
        self.run.setEnabled(on and bool(self.jobs) and not any(j["stop"] for j in self.jobs)
                            and self.preset.currentData() is not None and bool(self.folder.text().strip()))

    def load(self, after: str = "", color: str = ui.GREY):
        def done(result, error):
            if error:
                self.say(error, ui.BAD)
                return
            self.info, self.read_folder = result, None
            self.filling = True
            wanted = self.preset.currentData() or self.settings.value("render/preset")
            self.preset.clear()
            self.preset.addItem("Choisir un préréglage", None)
            for p in result["presets"]:
                self.preset.addItem(p, p)
            self.preset.setCurrentIndex(max(0, self.preset.findData(wanted)))
            old = self.color.currentData()
            tally = Counter(m["color"] for m in result["markers"])
            self.color.clear()
            self.color.addItem(f"Toutes  ({len(result['markers'])})", "")
            for c, n in tally.most_common():
                self.color.addItem(ui.dot(c), f"{c}  ({n})", c)
            self.color.setCurrentIndex(max(0, self.color.findData(old)))
            self.filling = False
            self.preview()
            self.say(after, color)
        self.link.ask("render_info", done)

    def taken(self, folder: str) -> tuple[set[str], set[str]]:
        """Names already in the folder, and those on their way there."""
        if self.read_folder is None or self.read_folder[0] != folder:
            try:
                found = {p.stem.casefold() for p in Path(folder).iterdir()} if folder else set()
            except OSError:
                found = set()                        # a folder to come : nothing in it yet
            self.read_folder = (folder, found)       # not again at every key typed
        names = self.read_folder[1]
        same = {Path(n).stem.casefold() for d, n in self.info["queue"]
                if d and folder and Path(d) == Path(folder)}
        return names, same

    def preview(self, *_):
        if self.filling:
            return
        self.frames.setVisible(self.length.currentData() == "fixed")
        t = self.link.timeline
        options = {"search": self.search.text(), "color": self.color.currentData() or "",
                   "skip": self.skip.value(), "limit": self.limit.value(), "name": self.name.text(),
                   "start": self.start.value(), "pad": self.pad.value(), "step": self.step.value(),
                   "length": self.length.currentData(), "frames": self.frames.value(),
                   "timeline": t.get("name", "")}
        self.jobs = render_names.plan(self.info["markers"], self.info.get("length", 0), options,
                                      *self.taken(self.folder.text().strip()))
        self.list.clear()
        for j in self.jobs:
            row = QTreeWidgetItem([j["tc"], j["name"], str(j["frames"]), j["stop"] or j["warn"]])
            row.setData(0, Qt.UserRole, j)
            row.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            row.setToolTip(1, j["name"])
            row.setToolTip(3, j["stop"] or j["warn"])
            if j["stop"] or j["warn"]:
                row.setForeground(3, QColor(ui.GREY if j["stop"] == render_names.IN_QUEUE
                                            else ui.BAD if j["stop"] else ui.WARN))
            self.list.addTopLevelItem(row)
        n = len(self.jobs)
        self.run.setText(f"Ajouter {n} rendu{'s' * (n > 1)} à la file")
        self.enable()

    def remember(self):
        for k, w in self.fields.items():
            self.settings.setValue(f"render/{k}", w.value() if isinstance(w, QSpinBox) else w.text())
        self.settings.setValue("render/length", self.length.currentData())
        self.settings.setValue("render/preset", self.preset.currentData())

    def add(self):
        self.read_folder = None                      # it may have changed since
        self.preview()
        if not self.run.isEnabled():
            return
        folder, preset = Path(self.folder.text().strip()), self.preset.currentData()
        if not folder.is_dir():
            self.say("Ce dossier n'existe pas.", ui.WARN)
            return
        n, warned = len(self.jobs), sum(bool(j["warn"]) for j in self.jobs)
        text = (f"{n} rendu{'s' * (n > 1)}, préréglage {preset}\n{folder}\n"
                + (f"{warned} avec un avertissement\n" if warned else "")
                + "\nLe préréglage remplace les réglages actuels de la page Deliver. "
                  "Les rendus vont dans la file, je n'en lance aucun.\n\nAjouter ?")
        if not ui.confirm(self, text):
            return
        self.remember()
        self.busy = True
        self.enable()

        def done(r, error):
            self.busy = False
            if error:
                self.load(error, ui.BAD)
                return
            self.batch = r["ids"]
            self.load(f"{len(r['ids'])} rendu(s) dans la file. Lance-les dans Resolve.", ui.GOOD)
        self.link.ask("add_jobs", done, preset=preset, folder=str(folder),
                      jobs=[{k: j[k] for k in ("frame", "frames", "name")} for j in self.jobs])

    def remove(self):
        def done(r, error):
            if error:
                self.say(error, ui.BAD)
                return
            ok = r["done"] == r["found"]
            if ok:
                self.batch = []
            self.load(f"{r['done']} rendu(s) retiré(s) de la file.", ui.GOOD if ok else ui.BAD)
        self.link.ask("remove_jobs", done, ids=self.batch)


class CheckPage(LivePage):
    """Reads every node, and says what should not reach a render."""

    def __init__(self, link: Link, settings: QSettings, journal: Path):
        super().__init__(link)
        self.settings, self.journal = settings, str(journal)
        self.busy = False
        self.words = QLineEdit(settings.value("check/words") or "Checker, Face-Off")
        self.words.setToolTip("Noms de nodes, d'OFX ou de LUT, séparés par des virgules")
        self.run = QPushButton("Vérifier")
        self.run.setProperty("primary", True)
        self.light = QPushButton("Tout rallumer")
        self.light.setToolTip("Rallume ce que les bascules ont éteint")
        self.forget = QPushButton("Oublier les introuvables")
        title = QLabel("Vérification avant rendu")
        title.setStyleSheet("font-size: 17px; font-weight: 600;")
        form = QFormLayout()
        form.addRow(ui.row_name("Doivent être éteints"), self.words)
        self.list = ui.table(["Node", "Problème", "Où"], [180, 200])
        act = QHBoxLayout()
        act.setSpacing(8)
        act.addWidget(self.run)
        act.addWidget(self.state, 1)
        act.addWidget(self.forget)
        act.addWidget(self.light)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        box.addWidget(title)
        box.addWidget(ui.caption("Lit tous les nodes de la timeline, des groupes et des plans. "
                                 "Rien n'est modifié tant que tu ne rallumes rien."))
        box.addLayout(form)
        box.addLayout(act)
        box.addWidget(self.list, 1)
        self.run.clicked.connect(self.check)
        self.light.clicked.connect(lambda: self.fix(restore=True))
        self.forget.clicked.connect(lambda: self.fix(forget=True))
        self.list.itemClicked.connect(self.clicked)
        self.clean()
        self.show_state()

    def clean(self):
        """A result is only true for the timeline it was read from."""
        self.list.clear()
        self.light.setVisible(False)
        self.forget.setVisible(False)

    def take(self, m: dict):
        if "progress" in m and self.busy:
            self.say(f"Plans lus : {m['progress'][0]} / {m['progress'][1]}")
        elif "timeline" in m and not self.busy:
            self.clean()
            self.say("")

    def show_state(self):
        super().show_state()
        for w in (self.run, self.light, self.forget):
            w.setEnabled(self.link.live and not self.busy)

    def clicked(self, row: QTreeWidgetItem, _column: int):
        if (frame := row.data(0, Qt.UserRole)) is not None:
            self.link.go(frame)

    def check(self):
        words = [w.strip() for w in self.words.text().split(",") if w.strip()]
        if not words:
            self.say("Écris au moins un nom à surveiller.", ui.WARN)
            return
        self.settings.setValue("check/words", self.words.text())
        self.clean()
        self.busy = True
        self.show_state()

        def done(r, error):
            self.busy = False
            self.show_state()
            if error:
                self.say(f"Pas vérifié. {error}", ui.BAD)
                return
            for kind, items in (("allumé", r["lit"]), ("éteint par une bascule", r["off"]),
                                ("éteint, puis introuvable", r["lost"])):
                for x in items:
                    row = QTreeWidgetItem([x["label"], kind, x["where"]])
                    row.setData(0, Qt.UserRole, x["frame"])
                    self.list.addTopLevelItem(row)
            self.light.setVisible(bool(r["off"]))
            self.forget.setVisible(bool(r["lost"]))
            n = len(r["lit"]) + len(r["off"]) + len(r["lost"])
            if not r["nodes"]:
                self.say("Pas vérifié : Resolve n'a donné aucun node.", ui.BAD)
            elif n:
                self.say(f"{n} point(s) à régler, {r['nodes']} nodes lus", ui.WARN)
            else:
                self.say(f"Rien trouvé, {r['nodes']} nodes lus", ui.GOOD)
        self.link.ask("check", done, words=words, journal=self.journal)

    def fix(self, **how):
        def done(r, error):
            if error or r["failed"]:
                self.say(error or f"{r['failed']} node(s) refusé(s) par Resolve.", ui.BAD)
                return
            self.check()
        self.link.ask("pending", done, journal=self.journal, **how)
