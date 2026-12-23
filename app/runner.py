"""Pages that run one of the repo's scripts and show its report.

They only build a command. Every rule and every check stays in the scripts.
"""
from __future__ import annotations

import re
from collections import deque
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QFont, QTextCharFormat, QTextCursor,
                           QTextDocument, QTextTable)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox,
                               QTextBrowser, QVBoxLayout, QWidget)

import ui
from ui import BAD, GOOD, GREY, PYTHON, WARN

FPS = ["", "23.976", "24", "25", "29.97", "30", "50", "59.94", "60"]
CODECS = ["prores4444", "prores4444xq", "prores422hq", "dnxhr444", "dnxhrhqx", "dnxhrhq", "any"]


def folder(label, flag="", need=True):
    return {"kind": "folder", "label": label, "flag": flag, "need": need}


def edl(label, flag="", need=True):
    return {"kind": "edl", "label": label, "flag": flag, "need": need}


HANDLES = {"kind": "int", "label": "Handles", "flag": "--handles", "value": 24}

TOOLS = [
    {"id": "prep", "name": "Check a delivery", "script": "prep_report.py", "args": [],
     "help": "What the client delivered, compared with the edit. Nothing is changed.",
     "fields": [folder("Delivery"), edl("EDL of the edit", "--edl", False), HANDLES],
     "status": ("Nothing blocking", "Something is missing")},
    {"id": "qc", "name": "QC renders", "script": "qc_check.py", "args": [],
     "help": "The renders compared with the sources, before delivery. Nothing is changed.",
     "fields": [folder("Renders"), folder("Sources", "--sources", False),
                edl("EDL of the edit", "--edl", False),
                {"kind": "choice", "label": "Codec", "flag": "--codec", "values": CODECS}, HANDLES,
                {"kind": "bool", "label": "Audio is required", "flag": "--audio"}],
     "status": ("No failures", "Do not deliver : at least one failure")},
    {"id": "cut", "name": "Compare two edits", "script": "cut_compare.py", "args": [],
     "help": "What a new edit changes for the grade, with markers for Resolve.",
     "fields": [edl("Old EDL"), edl("New EDL"),
                {"kind": "choice", "label": "Frame rate", "flag": "--fps", "values": FPS, "need": True},
                HANDLES],
     "status": ("Nothing to redo", "Some shots need work"), "color": WARN},
    {"id": "notes", "name": "Notes to markers", "script": "notes_markers.py", "args": [],
     "help": "Paste the client's notes. Each timecode becomes a marker to import in Resolve.",
     "fields": [{"kind": "notes", "label": "Notes", "flag": ""},
                {"kind": "line", "label": "File name", "flag": "--name", "value": ""},
                {"kind": "choice", "label": "Frame rate", "flag": "--fps", "need": True,
                 "values": ["", "23.976", "24", "25", "29.97", "29.97df", "30", "50", "60"]},
                {"kind": "line", "label": "Timeline start", "flag": "--start",
                 "value": "01:00:00:00"}],
     "status": ("Markers ready", "Problem")},
    {"id": "copy", "name": "Archive a project", "script": "archive_copy.py", "args": ["copy"],
     "help": "A copy verified file by file. Deletes nothing, overwrites nothing.",
     "fields": [folder("Project"), folder("Archive folder")],
     "status": ("Copy complete", "Copy incomplete")},
    {"id": "verify", "name": "Verify an archive", "script": "archive_copy.py",
     "args": ["verify"], "help": "Reads an archive again and compares it with its checksums.",
     "fields": [folder("Archived project")],
     "status": ("Archive intact", "Archive damaged or incomplete")},
    {"id": "compare", "name": "Compare two folders", "script": "archive_copy.py",
     "args": ["compare"], "help": "Is everything in folder A also in B ?",
     "fields": [folder("Folder A"), folder("Folder B"),
                {"kind": "bool", "label": "Quick : names and sizes only", "flag": "--quick"}],
     "status": ("All of A is in B", "Files of A are missing or different in B")},
]


class PathEdit(QLineEdit):
    """A path that can be typed, pasted, browsed or dropped from Explorer."""

    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.setPlaceholderText("Drop a folder here" if kind == "folder" else "Drop an EDL here")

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
            path = QFileDialog.getExistingDirectory(self, "Choose a folder", start)
        else:
            path = QFileDialog.getOpenFileName(self, "Choose an EDL", start, "EDL (*.edl)")[0]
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
                button = QPushButton("Choose…")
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
                w.setPlaceholderText("03:31 to 04:11  Blacks too dark")
                w.setTabChangesFocus(True)
                w.setFixedHeight(128)
            elif f["kind"] == "line":
                w = QLineEdit(saved or f["value"])
            elif f["kind"] == "choice":
                w = QComboBox()
                for v in f["values"]:
                    w.addItem(v or "Choose…", v)
                w.setCurrentIndex(max(0, w.findData(saved)))
                w.setFixedWidth(160)
            else:
                w = QCheckBox(f["label"])
                w.setChecked(saved == "true")
            w.setAccessibleName(f["label"])
            self.inputs.append((key, f, w))
            name = "" if f["kind"] == "bool" else f["label"]
            if f["kind"] in ("folder", "edl") and not f["need"]:
                name += " (optional)"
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
                        return [], f"Missing : {f['label']}"
                    continue
                exists = Path(text).is_dir() if f["kind"] == "folder" else Path(text).is_file()
                if not exists:
                    return [], f"Not found : {text}"
                if f["flag"]:
                    args.append(f"{f['flag']}={text}")
                else:
                    paths.append(text)
            elif f["kind"] == "int":
                args.append(f"{f['flag']}={w.value()}")
            elif f["kind"] == "notes":
                if not w.toPlainText().strip():
                    return [], f"Missing : {f['label']}"
                paths.append("-")
            elif f["kind"] == "line":
                args.append(f"{f['flag']}={w.text().strip()}")
            elif f["kind"] == "choice":
                if not w.currentData():
                    return [], f"Missing : {f['label']}"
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


class RunPage(QWidget):
    """One tool : its form, its Run button, its report."""

    running = Signal(bool)

    def __init__(self, tool: dict, settings: QSettings):
        super().__init__()
        self.report: Path | None = None
        self.stopped = False
        self.lines: deque[str] = deque(maxlen=400)
        self.problems: list[str] = []
        self.rest = ""
        self.crashed = self.warned = False
        self.form = ToolPage(tool, settings)
        title = QLabel(tool["name"])
        title.setStyleSheet("font-size: 17px; font-weight: 600;")

        self.run = QPushButton("Run")
        self.run.setProperty("primary", True)
        self.run.setShortcut("Ctrl+Return")
        self.run.setToolTip("Ctrl+Enter")
        self.stop = QPushButton("Stop")
        self.open = QPushButton("Open report folder")
        self.open.setVisible(False)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.bar = QHBoxLayout()
        self.bar.setSpacing(8)
        for w in (self.run, self.stop):
            self.bar.addWidget(w)
        self.bar.addWidget(self.status, 1)
        self.bar.addWidget(self.open)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.setPlaceholderText("The report shows here.")
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        for w in (title, ui.caption(tool["help"]), self.form):
            box.addWidget(w)
        box.addLayout(self.bar)
        box.addWidget(self.progress)
        box.addWidget(self.view, 1)

        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ui.REPO))
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        self.process.setProcessEnvironment(env)
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.finished.connect(self.done)
        self.process.errorOccurred.connect(self.failed)
        self.run.clicked.connect(self.start)
        self.stop.clicked.connect(self.halt)
        self.open.clicked.connect(self.show_report)
        self.busy(False)

    def active(self) -> bool:
        return self.process.state() != QProcess.NotRunning

    def shut(self):
        if self.active():
            self.halt()
            self.process.waitForFinished(3000)

    def blank(self):
        self.view.clear()
        self.view.setCurrentCharFormat(QTextCharFormat())    # clear() keeps the last heading's bold

    def say(self, text: str, color: str = GREY):
        ui.say(self.status, text, color)

    def busy(self, on: bool):
        self.form.setEnabled(not on)
        self.run.setEnabled(not on)
        self.stop.setVisible(on)
        self.progress.setVisible(on)
        self.running.emit(on)

    def start(self):
        page = self.form
        script = ui.REPO / page.tool["script"]
        args, missing = page.command()
        if not missing and not script.is_file():
            missing = f"Script not found : {script}"
        if missing:
            self.say(missing, WARN)
            return
        page.remember()
        self.lines.clear()
        self.problems, self.rest, self.report, self.stopped = [], "", None, False
        self.crashed = self.warned = False
        self.blank()
        self.open.setVisible(False)
        self.progress.setRange(0, 0)
        self.busy(True)
        self.say("Running…")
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
        tool = self.form.tool
        good, bad = tool["status"]
        if self.stopped:
            again = " Run again to continue the copy." if tool["id"] == "copy" else ""
            self.say("Stopped." + again, WARN)
        elif how != QProcess.NormalExit or code not in (0, 1) or self.crashed:
            self.say("Could not run. This is not a result.", BAD)
        elif code == 0 and self.warned:
            self.say(good + ", with warnings to read", WARN)
        else:
            self.say(good if code == 0 else bad, GOOD if code == 0 else tool.get("color", BAD))
        if self.report and self.report.is_file() and not self.stopped and not self.crashed:
            self.view.document().setMarkdown(self.report.read_text(encoding="utf-8"),
                                             QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                                             | QTextDocument.MarkdownFeature.MarkdownNoHTML)
            self.tidy()
            self.open.setVisible(True)
        else:
            shown = self.problems[:500]
            if len(self.problems) > len(shown):
                shown.append(f"… and {len(self.problems) - 500} more")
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
            self.say("Python did not start.", BAD)

    def halt(self):
        self.stopped = True
        self.process.kill()

    def show_report(self):
        if self.report:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.report.parent)))
