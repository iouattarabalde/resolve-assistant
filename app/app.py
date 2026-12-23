#!/usr/bin/env python3
"""Colo Assistant : one window for the scripts of this repo. Needs PySide6.

It only builds a command, runs the script beside it, and shows the report. Every rule and every
check stays in the scripts.
"""
from __future__ import annotations

import ctypes
import re
import sys
from collections import deque
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QSettings, Qt, QUrl
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QFont, QFontDatabase, QIcon,
                           QTextCharFormat, QTextCursor, QTextDocument, QTextTable)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QStackedWidget,
                               QTextBrowser, QVBoxLayout, QWidget)

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
# python.exe rather than pythonw.exe : Qt hides its console, and ffmpeg inherits it. From
# pythonw, ffmpeg would flash a black window for every clip.
PYTHON = Path(sys.executable).with_name("python.exe" if sys.platform == "win32"
                                        else Path(sys.executable).name)
FPS = ["", "23.976", "24", "25", "29.97", "30", "50", "59.94", "60"]
CODECS = ["prores4444", "prores4444xq", "prores422hq", "dnxhr444", "dnxhrhqx", "dnxhrhq", "any"]


def folder(label, flag="", need=True):
    return {"kind": "folder", "label": label, "flag": flag, "need": need}


def edl(label, flag="", need=True):
    return {"kind": "edl", "label": label, "flag": flag, "need": need}


HANDLES = {"kind": "int", "label": "Handles", "flag": "--handles", "value": 24}

TOOLS = [
    {"id": "prep", "name": "Prép d'une livraison", "script": "prep_report.py", "args": [],
     "help": "Ce que le client a livré, comparé au montage. Rien n'est modifié.",
     "fields": [folder("Livraison"), edl("EDL du montage", "--edl", False), HANDLES],
     "status": ("Rien de bloquant", "Il manque quelque chose")},
    {"id": "qc", "name": "QC des rendus", "script": "qc_check.py", "args": [],
     "help": "Les rendus comparés aux sources, avant de livrer. Rien n'est modifié.",
     "fields": [folder("Rendus"), folder("Sources", "--sources", False),
                edl("EDL du montage", "--edl", False),
                {"kind": "choice", "label": "Codec", "flag": "--codec", "values": CODECS}, HANDLES,
                {"kind": "bool", "label": "L'audio est exigé", "flag": "--audio"}],
     "status": ("Aucun échec", "Ne pas livrer : au moins un échec")},
    {"id": "cut", "name": "Comparer deux montages", "script": "cut_compare.py", "args": [],
     "help": "Ce qu'un nouveau montage change pour la colo, avec des marqueurs pour Resolve.",
     "fields": [edl("Ancien EDL"), edl("Nouvel EDL"),
                {"kind": "choice", "label": "Cadence", "flag": "--fps", "values": FPS, "need": True},
                HANDLES],
     "status": ("Rien à refaire", "Il y a des plans à refaire"), "color": "#ffd60a"},
    {"id": "notes", "name": "Notes en marqueurs", "script": "notes_markers.py", "args": [],
     "help": "Colle les notes du client. Chaque timecode devient un marqueur à importer dans Resolve.",
     "fields": [{"kind": "notes", "label": "Notes", "flag": ""},
                {"kind": "line", "label": "Nom du fichier", "flag": "--name", "value": ""},
                {"kind": "choice", "label": "Cadence", "flag": "--fps", "need": True,
                 "values": ["", "23.976", "24", "25", "29.97", "29.97df", "30", "50", "60"]},
                {"kind": "line", "label": "Début de la timeline", "flag": "--start",
                 "value": "01:00:00:00"}],
     "status": ("Marqueurs prêts", "Problème")},
    {"id": "copy", "name": "Archiver un projet", "script": "archive_copy.py", "args": ["copy"],
     "help": "Copie vérifiée fichier par fichier. N'efface rien, n'écrase rien.",
     "fields": [folder("Projet"), folder("Dossier d'archives")],
     "status": ("Copie complète", "Copie incomplète")},
    {"id": "verify", "name": "Revérifier une archive", "script": "archive_copy.py",
     "args": ["verify"], "help": "Relit une archive et la compare à ses checksums.",
     "fields": [folder("Projet archivé")],
     "status": ("Archive intacte", "Archive endommagée ou incomplète")},
    {"id": "compare", "name": "Comparer deux dossiers", "script": "archive_copy.py",
     "args": ["compare"], "help": "Est-ce que tout le dossier A se trouve aussi dans B ?",
     "fields": [folder("Dossier A"), folder("Dossier B"),
                {"kind": "bool", "label": "Rapide : noms et tailles seulement", "flag": "--quick"}],
     "status": ("Tout A est dans B", "Des fichiers de A manquent ou diffèrent dans B")},
]


class PathEdit(QLineEdit):
    """A path that can be typed, pasted, browsed or dropped from Explorer."""

    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.setPlaceholderText("Glisse un dossier ici" if kind == "folder" else "Glisse un EDL ici")

    def fits(self, mime) -> str:
        path = mime.urls()[0].toLocalFile() if mime.hasUrls() else ""
        if not path:
            return ""
        ok = Path(path).is_dir() if self.kind == "folder" else path.lower().endswith(".edl")
        return str(Path(path)) if ok else ""

    def dragEnterEvent(self, e):  # noqa: N802
        if self.fits(e.mimeData()):
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent  # noqa: N815

    def dropEvent(self, e):  # noqa: N802
        if path := self.fits(e.mimeData()):
            self.setText(path)
            e.acceptProposedAction()

    def browse(self):
        start = self.text() or str(Path.home())
        if self.kind == "folder":
            path = QFileDialog.getExistingDirectory(self, "Choisir un dossier", start)
        else:
            path = QFileDialog.getOpenFileName(self, "Choisir un EDL", start, "EDL (*.edl)")[0]
        if path:
            self.setText(str(Path(path)))


class ToolPage(QWidget):
    """The form of one tool, built from its description above."""

    def __init__(self, tool: dict, settings: QSettings):
        super().__init__()
        self.tool, self.settings, self.inputs = tool, settings, []
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for n, f in enumerate(tool["fields"]):
            key = f"{tool['id']}/{n}"
            saved = settings.value(key)
            row = None
            if f["kind"] in ("folder", "edl"):
                w = PathEdit(f["kind"])
                w.setText(saved or "")
                button = QPushButton("Choisir…")
                button.clicked.connect(w.browse)
                row = QHBoxLayout()
                row.setSpacing(8)
                row.addWidget(w, 1)
                row.addWidget(button)
            elif f["kind"] == "int":
                w = QSpinBox()
                w.setRange(0, 999)
                w.setButtonSymbols(QSpinBox.NoButtons)
                w.setSuffix(" frames")
                w.setValue(int(saved or f["value"]))
                w.setFixedWidth(120)
            elif f["kind"] == "notes":            # client text : never saved in the settings
                w = QPlainTextEdit()
                w.setPlaceholderText("03:31 à 04:11  Noirs trop sombres")
                w.setTabChangesFocus(True)
                w.setFixedHeight(128)
            elif f["kind"] == "line":
                w = QLineEdit(saved or f["value"])
            elif f["kind"] == "choice":
                w = QComboBox()
                for v in f["values"]:
                    w.addItem(v or "Choisir…", v)
                w.setCurrentIndex(max(0, w.findData(saved)))
                w.setFixedWidth(160)
            else:
                w = QCheckBox(f["label"])
                w.setChecked(saved == "true")
            w.setAccessibleName(f["label"])
            self.inputs.append((key, f, w))
            name = "" if f["kind"] == "bool" else f["label"]
            if f["kind"] in ("folder", "edl") and not f["need"]:
                name += " (facultatif)"
            label = QLabel(name)
            label.setProperty("role", "label")
            label.setFixedWidth(160)
            label.setMinimumHeight(28)
            form.addRow(label, row or w)

    def command(self) -> tuple[list[str], str]:
        """The arguments, and what is missing if the tool cannot start."""
        args, paths = list(self.tool["args"]), []
        for key, f, w in self.inputs:
            if f["kind"] in ("folder", "edl"):
                text = w.text().strip().strip('"')
                if not text:
                    if f["need"]:
                        return [], f"Il manque : {f['label']}"
                    continue
                exists = Path(text).is_dir() if f["kind"] == "folder" else Path(text).is_file()
                if not exists:
                    return [], f"Introuvable : {text}"
                if f["flag"]:
                    args.append(f"{f['flag']}={text}")
                else:
                    paths.append(text)
            elif f["kind"] == "int":
                args.append(f"{f['flag']}={w.value()}")
            elif f["kind"] == "notes":
                if not w.toPlainText().strip():
                    return [], f"Il manque : {f['label']}"
                paths.append("-")
            elif f["kind"] == "line":
                args.append(f"{f['flag']}={w.text().strip()}")
            elif f["kind"] == "choice":
                if not w.currentData():
                    return [], f"Il manque : {f['label']}"
                args.append(f"{f['flag']}={w.currentData()}")
            elif w.isChecked():
                args.append(f["flag"])
        return args + ["--"] + paths, ""

    def remember(self):
        for key, f, w in self.inputs:
            if f["kind"] == "notes":
                continue
            if f["kind"] in ("folder", "edl", "line"):
                self.settings.setValue(key, w.text())
            elif f["kind"] == "int":
                self.settings.setValue(key, w.value())
            elif f["kind"] == "choice":
                self.settings.setValue(key, w.currentData())
            else:
                self.settings.setValue(key, "true" if w.isChecked() else "false")


class Window(QMainWindow):
    def __init__(self, settings: QSettings):
        super().__init__()
        self.setWindowTitle("Colo Assistant")
        self.resize(980, 720)
        self.setMinimumSize(720, 480)
        self.report: Path | None = None
        self.stopped = False
        self.lines: deque[str] = deque(maxlen=400)
        self.problems: list[str] = []
        self.rest = ""
        self.crashed = self.warned = False

        self.menu = QListWidget()
        self.menu.setFixedWidth(208)
        self.menu.addItems([t["name"] for t in TOOLS])
        self.pages = QStackedWidget()
        for t in TOOLS:
            self.pages.addWidget(ToolPage(t, settings))
        self.title, self.help = QLabel(), QLabel()
        self.title.setStyleSheet("font-size: 17px; font-weight: 600;")
        self.help.setProperty("role", "label")
        self.help.setWordWrap(True)

        self.run = QPushButton("Lancer")
        self.run.setProperty("primary", True)
        self.run.setShortcut("Ctrl+Return")
        self.run.setToolTip("Ctrl+Entrée")
        self.stop = QPushButton("Arrêter")
        self.open = QPushButton("Ouvrir le dossier du rapport")
        self.status = QLabel()
        self.status.setWordWrap(True)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        for w in (self.run, self.stop):
            bar.addWidget(w)
        bar.addWidget(self.status, 1)
        bar.addWidget(self.open)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.setPlaceholderText("Le rapport s'affiche ici.")

        right = QVBoxLayout()
        right.setSpacing(12)
        for w in (self.title, self.help, self.pages):
            right.addWidget(w)
        right.addLayout(bar)
        right.addWidget(self.progress)
        right.addWidget(self.view, 1)
        root = QWidget()
        box = QHBoxLayout(root)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(16)
        box.addWidget(self.menu)
        box.addLayout(right, 1)
        self.setCentralWidget(root)

        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(REPO))
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        self.process.setProcessEnvironment(env)
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.finished.connect(self.done)
        self.process.errorOccurred.connect(self.failed)
        self.menu.currentRowChanged.connect(self.choose)
        self.run.clicked.connect(self.start)
        self.stop.clicked.connect(self.halt)
        self.open.clicked.connect(self.show_report)
        self.menu.setCurrentRow(0)
        self.busy(False)

    def choose(self, row: int):
        self.pages.setCurrentIndex(row)
        for i in range(self.pages.count()):       # the form takes only the height it needs
            page = self.pages.widget(i)
            page.setVisible(i == row)
        self.pages.setFixedHeight(self.pages.widget(row).sizeHint().height())
        self.title.setText(TOOLS[row]["name"])
        self.help.setText(TOOLS[row]["help"])
        self.blank()
        self.say("")
        self.report = None
        self.open.setVisible(False)

    def blank(self):
        self.view.clear()
        self.view.setCurrentCharFormat(QTextCharFormat())    # clear() keeps the last heading's bold

    def say(self, text: str, color: str = "#8e8e93"):
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color}; font-weight: 500;")

    def busy(self, on: bool):
        self.menu.setEnabled(not on)
        self.pages.setEnabled(not on)
        self.run.setEnabled(not on)
        self.stop.setVisible(on)
        self.progress.setVisible(on)

    def start(self):
        page = self.pages.currentWidget()
        script = REPO / page.tool["script"]
        args, missing = page.command()
        if not missing and not script.is_file():
            missing = f"Script introuvable : {script}"
        if missing:
            self.say(missing, "#ffd60a")
            return
        page.remember()
        self.lines.clear()
        self.problems, self.rest, self.report, self.stopped = [], "", None, False
        self.crashed = self.warned = False
        self.blank()
        self.open.setVisible(False)
        self.progress.setRange(0, 0)
        self.busy(True)
        self.say("En cours…")
        self.process.start(str(PYTHON), [str(script), *args])
        for _, f, w in page.inputs:
            if f["kind"] == "notes":
                self.process.write(w.toPlainText().encode("utf-8"))
        self.process.closeWriteChannel()

    def read(self):
        text = self.rest + bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        # keep a line, or half a character, that has not fully arrived
        *full, self.rest = text.replace("\r\n", "\n").split("\n")
        for line in full:
            self.line(line)

    def line(self, line: str):
        if m := re.match(r"\[(\d+)/(\d+)\] (.*)", line):
            self.progress.setRange(0, int(m[2]))
            self.progress.setValue(int(m[1]))
            self.say(f"{m[1]} / {m[2]}   {Path(m[3]).name}")
            return
        if line.startswith("PROBLEM  "):
            self.problems.append(line[9:])
            return
        if m := re.search(r"Report : (.+\.md)$", line):
            self.report = (Path(self.process.workingDirectory()) / m[1]).resolve()
        if line.startswith("Traceback (most recent call last)"):
            self.crashed = True                   # Python exits with 1, like "problems found"
        self.warned = self.warned or bool(re.match(r"Result : \W*WARN", line))
        self.lines.append(line)

    def done(self, code: int, how):
        self.read()
        if self.rest:
            self.line(self.rest)
        self.busy(False)
        tool = self.pages.currentWidget().tool
        good, bad = tool["status"]
        if self.stopped:
            again = " Relancer continue la copie." if tool["id"] == "copy" else ""
            self.say("Arrêté." + again, "#ffd60a")
        elif how != QProcess.NormalExit or code not in (0, 1) or self.crashed:
            self.say("N'a pas pu rouler. Ce n'est pas un résultat.", "#ff453a")
        elif code == 0 and self.warned:
            self.say(good + ", avec des avertissements à lire", "#ffd60a")
        else:
            self.say(good if code == 0 else bad, "#32d74b" if code == 0 else tool.get("color", "#ff453a"))
        if self.report and self.report.is_file() and not self.stopped and not self.crashed:
            self.view.document().setMarkdown(self.report.read_text(encoding="utf-8"),
                                             QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                                             | QTextDocument.MarkdownFeature.MarkdownNoHTML)
            self.tidy()
            self.open.setVisible(True)
        else:
            shown = self.problems[:500]
            if len(self.problems) > len(shown):
                shown.append(f"… et {len(self.problems) - 500} autres")
            self.view.setPlainText("\n".join(shown + [""] * bool(shown) + list(self.lines)))

    def tidy(self):
        """Give the Markdown report the sizes and the thin lines of the house style."""
        doc = self.view.document()
        block = doc.begin()
        while block.isValid():
            level = block.blockFormat().headingLevel()
            cursor = QTextCursor(block)
            shape = block.blockFormat()
            if level:
                look = QTextCharFormat()
                look.setProperty(QTextCharFormat.Property.FontSizeAdjustment, 0)
                look.setFontPointSize(13 if level == 1 else 11)
                look.setFontWeight(QFont.DemiBold)
                cursor.select(QTextCursor.BlockUnderCursor)
                cursor.mergeCharFormat(look)
                shape.setTopMargin(0 if level == 1 else 16)
            if not cursor.currentTable():
                shape.setBottomMargin(6)
                cursor.setBlockFormat(shape)
            block = block.next()
        for frame in doc.rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                grid = frame.format()
                grid.setBorderBrush(QBrush(QColor("#3a3a3c")))
                grid.setCellPadding(5)
                frame.setFormat(grid)
        self.view.moveCursor(QTextCursor.Start)

    def failed(self, error):
        if error == QProcess.FailedToStart:       # no finished signal in this case
            self.busy(False)
            self.say("Python n'a pas démarré.", "#ff453a")

    def halt(self):
        self.stopped = True
        self.process.kill()

    def show_report(self):
        if self.report:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.report.parent)))

    def closeEvent(self, e):  # noqa: N802
        if self.process.state() != QProcess.NotRunning:
            if QMessageBox.question(self, "Colo Assistant", "Un outil roule encore. L'arrêter ?") \
                    != QMessageBox.Yes:
                e.ignore()
                return
            self.halt()
            self.process.waitForFinished(3000)
        e.accept()


def mac_chrome(hwnd: int):
    for attr, value in ((20, 1), (33, 2), (35, 0x001E1C1C), (36, 0x00E7E5E5)):
        v = ctypes.c_int(value)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))


def make_app() -> QApplication:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    # Inter is not shipped here : use a sibling tool's copy, else the stylesheet's fallback
    for place in (HERE / "fonts", REPO.parent / "camdesk" / "fonts"):
        for f in place.glob("Inter-*.ttf"):
            QFontDatabase.addApplicationFont(str(f))
    font = QFont("Inter", 10)
    font.setFeature(QFont.Tag("tnum"), 1)
    app.setFont(font)
    app.setStyleSheet((HERE / "pro-mac.qss").read_text(encoding="utf-8")
                      + "\nQListWidget { background: transparent; border: 0; }"
                        "\nQTextBrowser { background: #2c2c2e; }"
                        "\nQListView::item { border-radius: 6px; }"
                        "\nQComboBox::down-arrow { width: 10px; height: 10px; image: url(%s); }"
                      % (HERE / "branding" / "chevron.svg").as_posix())
    app.setWindowIcon(QIcon(str(HERE / "branding" / "colo-assistant-icon.ico")))
    return app


def main() -> int:
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("IsmaelOB.ColoAssistant")
    app = make_app()
    window = Window(QSettings(str(Path.home() / ".colo-assistant.ini"), QSettings.IniFormat))
    if sys.platform == "win32":
        mac_chrome(int(window.winId()))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
