"""Grade > Notes : the client's markers and your own notes, live beside Resolve."""
from __future__ import annotations

import base64
import datetime
import html
import uuid
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (QBrush, QColor, QImage, QKeySequence, QPageSize, QPdfWriter,
                           QPixmap, QShortcut, QTextDocument)
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPushButton, QTreeWidgetItem, QVBoxLayout)

import notes_markers
import ui
from link import Link, LivePage
from notebook import Notebook, find
from runner import RunPage


class NotesPage(LivePage):
    """It moves the playhead on a click, and changes nothing else in Resolve."""

    def __init__(self, link: Link, book: Notebook, thumbs: Path):
        super().__init__(link)
        self.book, self.thumbs = book, thumbs
        self.key = self.title = ""
        self.entries: list[dict] = []
        self.at, self.clip = 0, None
        self.filling = self.late = False
        self.asked: set = set()

        self.clock = QLabel("--:--:--:--")
        self.clock.setStyleSheet("font-size: 22px; font-weight: 600;")
        self.where = ui.caption()
        self.where.setWordWrap(False)
        self.where.setMinimumWidth(40)
        self.refresh = QPushButton("Refresh")
        self.refresh.setToolTip("Reads the edit again, for example after moving a clip")
        self.more = QPushButton("More")
        self.menu = QMenu(self)
        self.more.setMenu(self.menu)
        self.menu.aboutToShow.connect(self.fill_menu)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.clock)
        top.addSpacing(8)
        top.addWidget(self.where, 1)
        top.addWidget(self.refresh)
        top.addWidget(self.more)

        self.todo, self.all = QPushButton("To do"), QPushButton("All")
        group = QButtonGroup(self)
        for b in (self.todo, self.all):
            b.setCheckable(True)
            group.addButton(b)
            b.clicked.connect(self.fill)
        self.todo.setChecked(True)
        self.count = ui.caption()
        self.pictures = QCheckBox("Thumbnails")
        self.pictures.toggled.connect(self.fill)
        self.back, self.next = QPushButton("Previous"), QPushButton("Next")
        self.back.setShortcut("Alt+Up")
        self.next.setShortcut("Alt+Down")
        self.back.setToolTip("Previous note to do (Alt+Up)")
        self.next.setToolTip("Next note to do (Alt+Down)")
        bar = QHBoxLayout()
        bar.setSpacing(8)
        for w in (self.todo, self.all):
            bar.addWidget(w)
        bar.addWidget(self.count, 1)
        for w in (self.pictures, self.back, self.next):
            bar.addWidget(w)

        self.write = QLineEdit()
        self.write.setPlaceholderText("Note on the current clip, then Enter")
        self.list = ui.table(["", "Timecode", "Note"], [36, 136])
        self.list.setWordWrap(True)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.shot = QLabel()
        self.shot.setStyleSheet("font-size: 15px; font-weight: 500;")
        self.info = ui.caption()
        self.same = ui.table(["Same clip elsewhere", "Track"], [152])
        self.same.setVisible(False)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addLayout(top)
        box.addWidget(self.state)
        box.addWidget(self.write)
        box.addLayout(bar)
        box.addWidget(self.list, 1)
        box.addWidget(self.shot)
        box.addWidget(self.info)
        box.addWidget(self.same)

        self.list.itemClicked.connect(self.clicked)
        self.list.itemDoubleClicked.connect(lambda i, col: col == 2 and self.edit(i))
        self.list.itemChanged.connect(self.edited)
        self.list.customContextMenuRequested.connect(self.ask_row)
        self.list.itemDelegate().closeEditor.connect(lambda *_: QTimer.singleShot(0, self.fill))
        self.list.installEventFilter(self)
        self.same.itemClicked.connect(lambda i, _: self.link.go(i.data(0, Qt.UserRole)))
        self.refresh.clicked.connect(lambda: self.link.tell({"refresh": True}))
        self.back.clicked.connect(lambda: self.step(-1))
        self.next.clicked.connect(lambda: self.step(1))
        self.write.returnPressed.connect(self.add)
        undo = QShortcut(QKeySequence.Undo, self, self.undo)
        undo.setContext(Qt.WidgetWithChildrenShortcut)

        # the picture is taken once the playhead rests on a noted shot, never by moving it
        self.rest = QTimer(self, singleShot=True, interval=900)
        self.rest.timeout.connect(self.take_picture)
        self.show_state()

    def show_state(self):
        super().show_state()
        for w in (self.refresh, self.back, self.next, self.same, self.write):
            w.setEnabled(self.link.live)

    # ── from Resolve ──
    def take(self, m: dict):
        if "timeline" in m:
            self.key = f"{m['project']}/{m['timeline']}"
            self.title = f"{m['project_name']}  ·  {m['name']}"
            self.clip = None
            self.asked.clear()
            self.where.setText(f"{self.title}  ·  {m['clips']} clips")
            self.where.setToolTip(f"{self.title}\nEdit read in {m['seconds']} s")
            self.fill()
        elif "markers" in m:
            self.fill()
        elif "now" in m:
            now = m["now"]
            self.at = now["frame"]
            self.say("")
            self.clock.setText(now["tc"])
            self.clock.setToolTip(f"Last read of Resolve : {now['ms']} ms")
            if "clip" in now:
                self.clip = now["clip"]
                self.show_clip()
            self.point()
            self.rest.start()
        elif "refused" in m:
            self.say(f"Resolve did not go to {m['refused']}. Open the Color or Edit page.")

    def gather(self) -> list[dict]:
        """Markers and notes as one list, in timeline order. Lost shots come last."""
        t = self.link.timeline
        out = [{**m, "kind": "marker", "done": self.book.ticked(self.key, m)} for m in self.link.markers]
        for n in self.book.notes(self.key) if t else []:
            frame = find(t["places"], n["media"], n["src"], n["near"])
            out.append({"kind": "note", "id": n["id"], "frame": frame, "length": 1, "color": "",
                        "tc": "clip missing" if frame is None
                        else notes_markers.to_tc(t["start"] + frame, t["base"], t["drop"]),
                        "text": n["text"], "done": n["done"], "clip": n["clip"]})
        return sorted(out, key=lambda e: (e["frame"] is None, e["frame"] or 0))

    # ── the list ──
    def fill(self):
        if self.list.state() == QAbstractItemView.EditingState:
            return                                   # drawn again when the editor closes
        self.filling = True
        scroll = self.list.verticalScrollBar().value()
        self.entries = self.gather()
        self.list.clear()
        big = self.pictures.isChecked()
        self.list.setIconSize(QSize(96, 54) if big else QSize(16, 16))
        self.list.setColumnWidth(1, 216 if big else 136)
        for e in self.entries:
            if e["done"] and self.todo.isChecked():
                continue
            row = QTreeWidgetItem(["", e["tc"], e["text"] or "(marker without text)"])
            row.setData(0, Qt.UserRole, e)
            row.setCheckState(0, Qt.Checked if e["done"] else Qt.Unchecked)
            picture = self.picture(e) if big else None
            row.setIcon(1, ui.plain_icon(QPixmap(str(picture))) if picture else ui.dot(e["color"]))
            row.setToolTip(1, "Resolve marker" if e["kind"] == "marker" else f"Your note : {e['clip']}")
            row.setToolTip(2, e["text"])
            if e["done"] or e["frame"] is None:
                for c in (1, 2):
                    row.setForeground(c, QBrush(QColor(ui.GREY)))
            self.list.addTopLevelItem(row)
        self.list.verticalScrollBar().setValue(scroll)
        total = len(self.entries)
        self.count.setText(f"{sum(e['done'] for e in self.entries)} / {total} done" if total
                           else "No notes on this timeline")
        self.filling = False
        self.wrap()
        self.point()

    def wrap(self):
        """Give each note the height of its whole text. The stylesheet stops Qt doing it."""
        filling, self.filling = self.filling, True   # a new height is not an edit
        width = self.list.viewport().width() - self.list.columnWidth(0) - self.list.columnWidth(1)
        least = 62 if self.pictures.isChecked() else 28
        for i in range(self.list.topLevelItemCount()):
            row = self.list.topLevelItem(i)
            text = self.list.fontMetrics().boundingRect(0, 0, max(80, width - 24), 9999,
                                                        Qt.TextWordWrap, row.text(2))
            row.setSizeHint(2, QSize(0, max(least, text.height() + 12)))
        self.filling = filling

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        QTimer.singleShot(0, self.wrap)              # once the columns have their new width

    def clicked(self, row: QTreeWidgetItem, column: int):
        e = row.data(0, Qt.UserRole)
        if column and e["frame"] is not None:
            self.link.go(e["frame"])

    def edited(self, row: QTreeWidgetItem, column: int):
        """A tick, or the end of an edit."""
        if self.filling:
            return
        e = row.data(0, Qt.UserRole)
        if column == 0:
            on = row.checkState(0) == Qt.Checked
            ok = (self.book.tick(self.key, e, on) if e["kind"] == "marker"
                  else self.book.edit(self.key, e["id"], done=on))
        elif column == 2 and e["kind"] == "note":
            text = row.text(2).strip()
            if text == e["text"]:
                return
            ok = not text or self.book.edit(self.key, e["id"], text=text)
        else:
            return
        self.saved(ok)
        QTimer.singleShot(0, self.fill)              # not while Qt is still drawing this click

    def saved(self, ok) -> bool:
        if not ok:
            self.say(f"Not saved : {self.book.path} is unreadable or locked.")
        return bool(ok)

    def edit(self, row: QTreeWidgetItem):
        if row.data(0, Qt.UserRole)["kind"] == "note":
            self.filling = True
            row.setFlags(row.flags() | Qt.ItemIsEditable)
            self.filling = False
            self.list.editItem(row, 2)

    def delete(self, row: QTreeWidgetItem):
        e = row.data(0, Qt.UserRole)
        if e["kind"] == "note" and self.saved(self.book.delete(self.key, e["id"])):
            self.fill()
            self.say("Note deleted. Ctrl+Z brings it back.")

    def eventFilter(self, thing, event):  # noqa: N802
        if thing is self.list and event.type() == QEvent.KeyPress and self.list.currentItem():
            if event.key() == Qt.Key_Delete:
                self.delete(self.list.currentItem())
                return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.clicked(self.list.currentItem(), 1)
                return True
        return super().eventFilter(thing, event)

    def ask_row(self, where):
        row = self.list.itemAt(where)
        if row and row.data(0, Qt.UserRole)["kind"] == "note":
            menu = QMenu(self)
            menu.addAction("Edit", lambda: self.edit(row))
            menu.addAction("Delete", lambda: self.delete(row))
            menu.exec(self.list.viewport().mapToGlobal(where))

    def add(self):
        text = self.write.text().strip()
        if not text:
            return
        if not self.clip:
            self.say("No clip under the playhead.")
            return
        if self.saved(self.book.add(self.key, self.title, self.clip, self.at, text)):
            self.write.clear()
            self.fill()
            self.rest.start()

    def undo(self):
        if self.book.undo(self.key):
            self.fill()

    # ── where we are ──
    def current(self) -> dict | None:
        """The note under the playhead, else the first one in the shot under it."""
        placed = [e for e in self.entries if e["frame"] is not None]
        for e in placed:
            if e["frame"] <= self.at < e["frame"] + e["length"]:
                return e
        if self.clip:
            return next((e for e in placed if self.clip["a"] <= e["frame"] < self.clip["b"]), None)
        return None

    def point(self):
        if self.list.state() == QAbstractItemView.EditingState:
            return
        now = self.current()
        for i in range(self.list.topLevelItemCount()):
            row = self.list.topLevelItem(i)
            if now and row.data(0, Qt.UserRole) == now:
                if self.list.currentItem() is not row or not row.isSelected():
                    self.list.setCurrentItem(row)
                    self.list.scrollToItem(row)
                return
        self.list.clearSelection()

    def step(self, way: int):
        todo = [e["frame"] for e in self.entries if not e["done"] and e["frame"] is not None]
        ahead = [f for f in todo if (f > self.at if way > 0 else f < self.at)]
        if ahead:
            self.link.go(min(ahead) if way > 0 else max(ahead))

    def show_clip(self):
        self.same.clear()
        c = self.clip
        self.shot.setText(c["name"] if c else "No clip under the playhead")
        words = ([f"Group {c['group']}"] if c["group"] else []) + list(c["info"].values()) if c else []
        self.info.setText("  ·  ".join(words))
        self.info.setToolTip("\n".join(f"{k} : {v}" for k, v in c["info"].items()) if c else "")
        for s in c["same"] if c else []:
            row = QTreeWidgetItem([s["tc"] + ("   here" if s["here"] else ""), f"V{s['track']}"])
            row.setData(0, Qt.UserRole, s["frame"])
            self.same.addTopLevelItem(row)
        rows = self.same.topLevelItemCount()
        self.same.setVisible(rows > 1)               # a shot used once has nowhere else to go
        self.same.setFixedHeight(32 + 28 * min(rows, 4))

    # ── pictures ──
    def picture(self, e: dict) -> Path | None:
        name = e["id"] if e["kind"] == "note" else self.book.name(e)
        path = self.thumbs / self.key.replace("/", "_") / f"{name}.jpg"
        return path if path.exists() else None

    def take_picture(self):
        e = self.current()
        if not (e and self.clip and self.link.live) or self.picture(e):
            return
        name = e["id"] if e["kind"] == "note" else self.book.name(e)
        if (name, self.at) in self.asked:
            return
        self.asked.add((name, self.at))
        path = self.thumbs / self.key.replace("/", "_") / f"{name}.jpg"

        def done(result, error):
            if error or not result:
                return                               # not on the Color page : no picture, no fuss
            raw = base64.b64decode(result["data"])
            w, h = result["width"], result["height"]
            if len(raw) != w * h * 3:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            QImage(raw, w, h, w * 3, QImage.Format_RGB888).scaledToWidth(
                480, Qt.SmoothTransformation).save(str(path), quality=88)
            if self.pictures.isChecked():
                self.fill()
        self.link.ask("thumb", done, uid=self.clip["uid"])

    # ── menu ──
    def fill_menu(self):
        self.menu.clear()
        others = self.book.others(self.key) if self.key else []
        take = self.menu.addMenu("Bring notes from…")
        take.setEnabled(bool(others))
        for key, title, n in others:
            take.addAction(f"{title}  ({n})", lambda k=key: self.carry(k))
        self.menu.addAction("Export as PDF…", self.ask_pdf).setEnabled(bool(self.entries))
        act = self.menu.addAction("Undo the last change", self.undo)
        act.setShortcut("Ctrl+Z")
        act.setShortcutContext(Qt.WidgetShortcut)    # shown here, handled by the page
        act.setEnabled(bool(self.book.past.get(self.key)))

    def carry(self, source: str):
        n = self.book.carry(self.key, self.title, source)
        if self.saved(n >= 0):
            self.fill()
            lost = sum(e["frame"] is None for e in self.entries)
            self.say(f"{n} note(s) brought over." + (f" {lost} clip(s) missing here." if lost else ""))

    def ask_pdf(self):
        name = "Notes_" + self.title.replace("  ·  ", "_").replace("/", "_") + ".pdf"
        path, _ = QFileDialog.getSaveFileName(self, "Export notes", str(Path.home() / "Documents" / name),
                                              "PDF (*.pdf)")
        if path:
            self.say(f"PDF saved : {path}" if self.pdf(Path(path)) else f"PDF not saved : {path}")

    def pdf(self, path: Path) -> bool:
        doc = QTextDocument()
        doc.setDefaultStyleSheet("body { font-family: Inter, 'Segoe UI'; font-size: 9pt; color: #1d1d1f; }"
                                 "td { padding: 6px; } .g { color: #6e6e73; }")
        rows = []
        for n, e in enumerate(self.entries):
            picture = self.picture(e)
            if picture:
                doc.addResource(QTextDocument.ImageResource, QUrl(f"p{n}"), QPixmap(str(picture)))
            image = f'<img src="p{n}" width="120">' if picture else ""
            rows.append(f"<tr><td width='130'>{image}</td><td width='90'>{e['tc']}</td>"
                        f"<td>{html.escape(e['text'])}</td>"
                        f"<td width='50' class='g'>{'Done' if e['done'] else 'To do'}</td></tr>")
        done = sum(e["done"] for e in self.entries)
        doc.setHtml(f"<body><p style='font-size:14pt;font-weight:600'>{html.escape(self.title)}</p>"
                    f"<p class='g'>{datetime.date.today():%Y-%m-%d} · {done} / {len(self.entries)} done</p>"
                    f"<table width='100%' cellspacing='0'>{''.join(rows)}</table></body>")
        path.unlink(missing_ok=True)
        writer = QPdfWriter(str(path))
        writer.setPageSize(QPageSize(QPageSize.Letter))
        writer.setTitle(self.title)
        doc.print_(writer)
        del writer
        return path.is_file() and path.stat().st_size > 0


class PastePage(RunPage):
    """Notes to markers, plus a button that puts them straight into the open timeline."""

    def __init__(self, tool: dict, settings, link: Link):
        super().__init__(tool, settings)
        self.link = link
        self.batch: dict | None = None
        self.send = QPushButton()
        self.back = QPushButton("Remove from Resolve")
        for w in (self.send, self.back):
            w.setVisible(False)
            self.bar.insertWidget(self.bar.count() - 1, w)
        self.send.clicked.connect(self.put)
        self.back.clicked.connect(self.remove)
        link.changed.connect(lambda: self.send.setEnabled(link.live))

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self.link.hold(self, True)

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        if not self.window().isMinimized():
            self.link.hold(self, False)

    def start(self):
        for w in (self.send, self.back):
            w.setVisible(False)
        self.batch = None
        super().start()

    def done(self, code, how):
        super().done(code, how)
        if code or self.stopped or self.crashed:
            return
        text, _, fps, start = [w for _, _, w in self.form.inputs]
        try:
            notes, _ = notes_markers.build(text.toPlainText(), fps.currentData(), start.text().strip())
        except ValueError:
            return                                   # the form changed while it ran
        base, drop = notes_markers.RATES[fps.currentData()]
        self.batch = {"token": uuid.uuid4().hex[:8], "base": base, "drop": drop,
                      "start": notes_markers.read_tc(start.text().strip(), base, drop),
                      "markers": [{k: x[k] for k in ("frame", "length", "color", "text")} for x in notes]}
        self.send.setText(f"Add {len(notes)} marker(s) in Resolve")
        self.send.setEnabled(self.link.live)
        self.send.setToolTip("In the open timeline. Resolve must be open.")
        self.send.setVisible(True)

    def put(self):
        self.send.setEnabled(False)

        def done(r, error):
            self.send.setEnabled(self.link.live)
            if error:
                self.say(error, ui.BAD)
                return
            text = f"{r['added']} marker(s) added"
            if r["moved"]:
                text += f", {r['moved']} moved to the next free frame"
            if r["failed"]:
                text += f". Refused by Resolve : {', '.join(r['failed'][:5])}"
            self.say(text, ui.WARN if r["failed"] else ui.GOOD)
            self.send.setVisible(False)
            self.back.setVisible(r["added"] > 0)
        self.link.ask("add_markers", done, **self.batch)

    def remove(self):
        def done(r, error):
            if error:
                self.say(error, ui.BAD)
                return
            self.say(f"{r['removed']} of {r['found']} marker(s) removed",
                     ui.GOOD if r["removed"] == r["found"] else ui.BAD)
            self.back.setVisible(r["removed"] != r["found"])
            self.send.setVisible(r["removed"] == r["found"])
        self.link.ask("remove_markers", done, token=self.batch["token"])
