"""One connection to Resolve for the whole window, through resolve_watch.py in its own process."""
from __future__ import annotations

import json

from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtWidgets import QLabel, QWidget

import ui

STATES = {"closed": "Resolve est fermé. J'attends qu'il s'ouvre.",
          "no_timeline": "Ouvre une timeline dans Resolve.",
          "rendering": "Rendu en cours. Je reprends après.",
          "no_api": "L'API de Resolve est introuvable.",
          "error": "Resolve ne répond pas comme prévu. Je réessaie."}


READS = {"thumb", "list_clips", "list_nodes", "check", "render_info", "list_scenes",
         "pictures"}    # safe to cut short


class Link(QObject):
    message = Signal(dict)
    changed = Signal()                 # live or not, and why

    def __init__(self, parent=None):
        super().__init__(parent)
        self.users: set = set()
        self.live = False
        self.why = STATES["closed"]
        self.timeline: dict = {}       # last description of the timeline
        self.now: dict = {}
        self.clip: dict | None = None
        self.markers: list[dict] = []
        self.rest = b""
        self.closing = False
        self.count = 0
        self.waiting: dict = {}
        self.locked = ""               # why nothing may be asked : another process works in Resolve
        self.idle = QTimer(self, singleShot=True, interval=1500)
        self.idle.timeout.connect(self.rest_if_idle)
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ui.REPO))
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.finished.connect(self.ended)

    def hold(self, who, on: bool):
        """The reader runs only while someone needs it."""
        (self.users.add if on else self.users.discard)(who)
        if self.users:
            self.idle.stop()
            self.start()
        else:
            self.idle.start()          # going from one live page to the next keeps it running

    def writing(self) -> bool:
        """An action that changes Resolve is under way."""
        return any(do not in READS for do, _ in self.waiting.values())

    def rest_if_idle(self):
        """Closing the reader would cut an action in half, so wait for its answer."""
        if self.writing():
            self.idle.start()
        elif not self.users:
            self.shut()

    def start(self):
        if self.process.state() == QProcess.NotRunning:
            self.closing, self.rest = False, b""
            self.process.start(str(ui.PYTHON), [str(ui.REPO / "resolve_watch.py")])

    def shut(self):
        self.idle.stop()
        self.closing = True
        self.process.closeWriteChannel()        # its signal to leave
        if self.process.state() != QProcess.NotRunning and not self.process.waitForFinished(1000):
            self.process.kill()
            self.process.waitForFinished(1000)

    def ended(self, *_):
        self.set_live(False, STATES["closed"] if self.closing
                      else "Le lecteur de Resolve s'est arrêté. Je le relance.")
        waiting, self.waiting = self.waiting, {}
        for _, done in waiting.values():
            done(None, "La connexion à Resolve s'est coupée. Vérifie dans Resolve ce qui a été fait.")
        if not self.closing:
            QTimer.singleShot(2000, lambda: self.users and self.start())

    def set_live(self, on: bool, why: str = ""):
        self.live, self.why = on, why
        self.changed.emit()

    def tell(self, message: dict):
        if self.process.state() == QProcess.Running:
            self.process.write((json.dumps(message) + "\n").encode())

    def go(self, frame: int):
        self.tell({"goto": frame, "timeline": self.timeline.get("timeline")})

    def ask(self, do: str, done, **args):
        """Ask resolve_actions for something. done(result, error) is always called once."""
        if self.locked:
            done(None, self.locked)
            return
        if not self.live or self.process.state() != QProcess.Running:
            done(None, self.why or STATES["closed"])
            return
        self.count += 1
        self.waiting[self.count] = (do, done)
        self.tell({"n": self.count, "do": do, "timeline": self.timeline.get("timeline"), **args})

    def read(self):
        text = self.rest + bytes(self.process.readAllStandardOutput())
        *lines, self.rest = text.split(b"\n")
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            self.take(message)

    def take(self, m: dict):
        if "reply" in m:
            _, done = self.waiting.pop(m["reply"], (None, None))
            if done:
                done(m.get("result"), m.get("error"))
            return
        if "state" in m:
            on = m["state"] == "live"
            detail = f"  ({m['detail']})" if m.get("detail") else ""
            self.set_live(on, "" if on else STATES.get(m["state"], "") + detail)
            return
        if "timeline" in m:
            self.timeline, self.markers, self.clip = m, [], None
            if not self.live:                    # the reader says "live" only after this first read
                self.set_live(True)
        elif "markers" in m:
            self.markers = m["markers"]
        elif "now" in m:
            self.now = m["now"]
            if "clip" in self.now:
                self.clip = self.now["clip"]
        self.message.emit(m)


class LivePage(QWidget):
    """A page that keeps the link alive while it is on screen, and says when it is not."""

    def __init__(self, link: Link):
        super().__init__()
        self.link = link
        self.lost = link.why
        self.state = QLabel(link.why)
        self.state.setWordWrap(True)
        link.message.connect(self.take)
        link.changed.connect(self.show_state)

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self.link.hold(self, True)
        self.shown()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        if not self.window().isMinimized():
            self.link.hold(self, False)

    def say(self, text: str, color: str = ui.GREY):
        ui.say(self.state, text, color)
        self.state.setVisible(bool(text))

    def shown(self):
        pass

    def take(self, m: dict):
        pass

    def show_state(self):
        if not self.link.live:
            self.lost = self.link.why
            self.say(self.lost)
        elif self.state.text() == self.lost:         # back : keep the result of an action on screen
            self.say("")
