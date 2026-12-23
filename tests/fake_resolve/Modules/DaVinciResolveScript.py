"""Just enough of Resolve for resolve_watch.py, driven by the JSON file in FAKE_RESOLVE.

Any call that is not defined here raises, so a new call to the real API cannot slip in unseen.
"""
import json
import os
from pathlib import Path

FILE = Path(os.environ["FAKE_RESOLVE"])


def state():
    return json.loads(FILE.read_text(encoding="utf-8"))


class Media:
    def __init__(self, name): self.name = name
    def GetUniqueId(self): return "m-" + self.name
    def GetClipProperty(self): return {"Resolution": "3840x2160", "FPS": "24", "Reel Name": ""}


class Group:
    def GetName(self): return "INT nuit"


class Item:
    def __init__(self, n, c): self.n, self.c = n, c
    def GetUniqueId(self): return f"i{self.n}"
    def GetName(self): return self.c["name"]
    def GetStart(self): return self.c["a"] + 86400
    def GetEnd(self): return self.c["b"] + 86400
    def GetMediaPoolItem(self): return Media(self.c["name"]) if self.c.get("media", True) else None
    def GetColorGroup(self): return Group()


class Timeline:
    def GetUniqueId(self): return state()["timeline"]
    def GetName(self): return "TL_v2"
    def GetSetting(self, key): return {"timelineFrameRate": "24"}[key]
    def GetStartTimecode(self): return "01:00:00:00"
    def GetStartFrame(self): return 86400
    def GetCurrentTimecode(self): return state()["tc"]
    def GetTrackCount(self, kind): return 1
    def GetItemListInTrack(self, kind, n): return [Item(*x) for x in enumerate(state()["clips"])]
    def GetMarkers(self): return {float(k): v for k, v in state()["markers"].items()}

    def GetCurrentVideoItem(self):
        h, m, s, f = map(int, state()["tc"].split(":"))
        at = ((h * 60 + m) * 60 + s) * 24 + f - 86400
        return next((Item(n, c) for n, c in enumerate(state()["clips"]) if c["a"] <= at < c["b"]), None)

    def SetCurrentTimecode(self, tc):
        s = state()
        s["tc"] = tc
        s["moves"] = s.get("moves", []) + [tc]
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(s), encoding="utf-8")
        os.replace(tmp, FILE)
        return True


class Project:
    def GetUniqueId(self): return "p1"
    def GetName(self): return "PROJET_TEST"
    def IsRenderingInProgress(self): return state().get("rendering", False)
    def GetCurrentTimeline(self): return Timeline() if state()["timeline"] else None


class Resolve:
    def GetProjectManager(self): return self
    def GetCurrentProject(self): return Project()


def scriptapp(name):
    return Resolve() if state()["open"] else None
