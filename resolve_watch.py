#!/usr/bin/env python3
"""Tell another program, live, where Resolve is : timeline, markers, clip under the playhead.

Writes one JSON object per line on standard output and reads commands the same way on standard
input : {"goto": frame, "timeline": id} moves the playhead, {"refresh": true} reads everything
again, {"n": 1, "do": name, "timeline": id, ...} runs one action of resolve_actions.py and gets
{"reply": 1, "result": ...} or {"reply": 1, "error": ...}. Without a command it only reads.
It stops when its standard input closes.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time

import resolve_actions
from notes_markers import to_frames, to_tc

MODULES = r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules"
PROPERTIES = ("Reel Name", "Format", "Video Codec", "Resolution", "FPS", "Start TC",
              "Input Color Space", "Camera #")
POLL = 0.4                    # seconds between two readings of the playhead
MARKERS = 3.0                 # seconds between two readings of the markers


def connect():
    path = os.environ.get("RESOLVE_SCRIPT_API")
    sys.path.append(os.path.join(path, "Modules") if path else MODULES)
    import DaVinciResolveScript as dvr
    return dvr.scriptapp("Resolve")


class Watch:
    def __init__(self, resolve, send):
        self.resolve, self.send = resolve, send
        self.key = self.timeline = None
        self.markers = self.now = None
        self.clips: dict[str, dict] = {}
        self.items: dict = {}
        self.read_markers_at = 0.0

    def rate(self, tl) -> tuple[int, bool]:
        # Resolve may write "29.97 DF" ; its own timecodes say for sure, with a semicolon
        base = round(float(str(tl.GetSetting("timelineFrameRate")).upper().replace("DF", "")))
        drop = ";" in tl.GetStartTimecode() + tl.GetCurrentTimecode()
        if drop and base != 30:
            raise ValueError("drop-frame is only read at 29.97")
        return base, drop

    def frame(self, tc: str) -> int:
        return to_frames(*(int(x) for x in tc.replace(";", ":").split(":")), *self.fps) - self.start

    def load(self, project, tl, key) -> None:
        """Everything that only changes with the edit."""
        began = time.monotonic()
        self.key, self.timeline, self.markers, self.now = None, tl, None, None
        self.fps = self.rate(tl)
        self.start = 0
        self.start = self.frame(tl.GetStartTimecode())
        first = tl.GetStartFrame()
        self.length = round(tl.GetEndFrame() - first)
        self.first = round(first)
        self.clips, self.items = {}, {}
        for track in range(1, tl.GetTrackCount("video") + 1):
            for item in tl.GetItemListInTrack("video", track) or []:
                media = item.GetMediaPoolItem()
                uid = item.GetUniqueId()
                self.items[uid] = item
                self.clips[uid] = {
                    "src_a": round(item.GetSourceStartFrame() or 0),
                    "src_b": round(item.GetSourceEndFrame() or 0),
                    "name": item.GetName(), "track": track,
                    "a": round(item.GetStart() - first), "b": round(item.GetEnd() - first),
                    "media": media.GetUniqueId() if media else None}
        self.key, self.fresh = key, True
        self.send({"timeline": key[1], "project": key[0], "name": tl.GetName(),
                   "project_name": project.GetName(), "clips": len(self.clips),
                   "base": self.fps[0], "drop": self.fps[1], "start": self.start,
                   "length": self.length,
                   "places": [[c["media"], c["name"], c["src_a"], c["src_b"], c["a"], c["b"]]
                              for c in self.clips.values()],
                   "seconds": round(time.monotonic() - began, 2)})

    def tc(self, frame: int) -> str:
        return to_tc(self.start + frame, *self.fps)

    def read_markers(self) -> None:
        self.read_markers_at = time.monotonic()
        found = [{"frame": round(f), "length": max(1, round(m.get("duration") or 1)),
                  "color": m.get("color", ""), "tc": self.tc(round(f)),
                  "text": " · ".join(t for t in (m.get("name", ""), m.get("note", "")) if t)}
                 for f, m in sorted((self.timeline.GetMarkers() or {}).items())]
        if found != self.markers:
            self.markers = found
            self.send({"markers": found})

    def read_playhead(self) -> None:
        began = time.monotonic()
        tc = self.timeline.GetCurrentTimecode()
        item = self.timeline.GetCurrentVideoItem()
        uid = item.GetUniqueId() if item else None
        if uid and uid not in self.clips:
            if not self.fresh:                  # the edit changed under us : read it again
                self.key = None
                return
            item = uid = None
        now = {"tc": tc, "frame": self.frame(tc)}
        if self.now is None or uid != self.now[1]:
            now["clip"] = self.describe(item, uid) if item else None
        if self.now is None or (tc, uid) != self.now:
            now["ms"] = round((time.monotonic() - began) * 1000)
            self.send({"now": now})
        self.now, self.fresh = (tc, uid), False

    def describe(self, item, uid: str) -> dict:
        clip = self.clips[uid]
        media = item.GetMediaPoolItem()
        info = (media.GetClipProperty() if media else None) or {}
        group = item.GetColorGroup()
        return {"uid": uid, "name": clip["name"], "a": clip["a"], "b": clip["b"],
                "media": clip["media"], "src_a": clip["src_a"], "src_b": clip["src_b"],
                "group": group.GetName() if group else "",
                "info": {k: str(info[k]) for k in PROPERTIES if info.get(k)},
                "same": [{"frame": c["a"], "tc": self.tc(c["a"]), "track": c["track"],
                          "here": u == uid}
                         for u, c in sorted(self.clips.items(), key=lambda x: x[1]["a"])
                         if c["media"] and c["media"] == clip["media"]]}

    def act(self, project, tl, c: dict) -> None:
        try:
            if c.get("timeline") != self.key[1]:
                raise resolve_actions.Refused("La timeline a changé entre-temps. Rien n'a été fait.")
            result = resolve_actions.ACTIONS[c["do"]](self, project, tl, c)
            self.send({"reply": c["n"], "result": result})
        except resolve_actions.Refused as e:
            self.send({"reply": c["n"], "error": str(e)})
        except Exception as e:
            self.send({"reply": c["n"], "error": f"{type(e).__name__} : {e}. "
                       "Vérifie dans Resolve ce qui a été fait."})
        self.read_markers()

    def step(self, commands: list[dict]) -> None:
        project = self.resolve.GetProjectManager().GetCurrentProject()
        tl = project.GetCurrentTimeline() if project else None
        if not tl:
            self.key = None
            self.send({"state": "no_timeline"})
            return
        if project.IsRenderingInProgress():
            self.send({"state": "rendering"})
            return
        key = (project.GetUniqueId(), tl.GetUniqueId())
        if key != self.key or any(c.get("refresh") for c in commands):
            self.load(project, tl, key)
            self.read_markers()
        self.timeline = tl
        for c in commands:
            # a click made on the list of another timeline must not move this one
            if "goto" in c and c.get("timeline") == key[1]:
                if not tl.SetCurrentTimecode(self.tc(int(c["goto"]))):
                    self.send({"refused": self.tc(int(c["goto"]))})
        while commands:
            c = commands.pop(0)
            if "do" in c:
                self.act(project, tl, c)
        if time.monotonic() - self.read_markers_at > MARKERS:
            self.read_markers()
        self.read_playhead()
        self.send({"state": "live"})


def main() -> int:
    for s in (sys.stdin, sys.stdout):
        s.reconfigure(encoding="utf-8")
    inbox: queue.Queue = queue.Queue()
    last_state = None

    def listen() -> None:
        for line in sys.stdin:
            try:
                inbox.put(json.loads(line))
            except ValueError:
                pass
        os._exit(0)                  # the window is gone, even if Resolve is not answering

    def send(message: dict) -> None:
        nonlocal last_state
        if "state" in message:
            if message == last_state:
                return
            last_state = message
        print(json.dumps(message, ensure_ascii=False), flush=True)

    def refuse(commands: list[dict], why: str) -> None:
        """Every request gets an answer, even the ones that could not start."""
        for c in commands:
            if "n" in c:
                send({"reply": c["n"], "error": why})

    threading.Thread(target=listen, daemon=True).start()
    watch = None
    while True:
        commands = []
        try:
            commands.append(inbox.get(timeout=POLL))      # a click does not wait for the next poll
            while True:
                commands.append(inbox.get_nowait())
        except queue.Empty:
            pass
        try:
            if watch is None:
                resolve = connect()
                if resolve is None:
                    send({"state": "closed"})
                    refuse(commands, "Resolve est fermé.")
                    time.sleep(2)
                    continue
                watch = Watch(resolve, send)
            watch.step(commands)
            refuse(commands, "Resolve n'est pas prêt : pas de timeline, ou un rendu en cours.")
        except ImportError as e:
            send({"state": "no_api", "detail": str(e)})
            time.sleep(5)
        except Exception as e:       # Resolve closed or changed project between two calls
            watch = None
            refuse(commands, "Resolve n'a pas répondu.")
            send({"state": "error", "detail": f"{type(e).__name__}: {e}"})
            time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())
