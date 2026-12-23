"""Just enough of Resolve for resolve_watch.py, driven by the JSON file in FAKE_RESOLVE.

Any call that is not defined here raises, so a new call to the real API cannot slip in unseen.
"""
import base64
import json
import os
import time
from pathlib import Path

FILE = Path(os.environ["FAKE_RESOLVE"])


def state():
    for _ in range(100):                  # Windows refuses while the test replaces it
        try:
            return json.loads(FILE.read_text(encoding="utf-8"))
        except PermissionError:
            time.sleep(0.01)
    raise OSError("fake state is locked")


def change(work):
    s = state()
    answer = work(s)
    save(s)
    return True if answer is None else answer


def save(s):
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s), encoding="utf-8")
    for _ in range(100):                  # Windows refuses while the test has it open
        try:
            return os.replace(tmp, FILE)
        except PermissionError:
            time.sleep(0.01)
    raise OSError("fake state is locked")


class Media:
    def __init__(self, name): self.name = name
    def GetUniqueId(self): return "m-" + self.name
    def GetClipProperty(self):
        return {"Resolution": "3840x2160", "FPS": "24", "Reel Name": "", "Online Status": "Online",
                "Bit Depth": "10", **state().get("media", {}).get(self.name, {})}
    def GetMetadata(self): return state().get("metadata", {}).get(self.name, {})


class Graph:
    """Nodes are [label, enabled, [tools]], found by a path in the state."""
    def __init__(self, *path): self.path = path

    def nodes(self, s):
        for k in self.path:
            s = s[k] if isinstance(s, list) else s.get(k, {})
        return s or []

    def GetNumNodes(self): return len(self.nodes(state()))
    def GetNodeLabel(self, i): return self.nodes(state())[self.at(i)][0]
    def GetNodeEnabled(self, i): return self.nodes(state())[self.at(i)][1]
    def GetToolsInNode(self, i): return self.nodes(state())[self.at(i)][2]

    def at(self, i):
        assert 1 <= i <= self.GetNumNodes(), "node index is 1-based"
        return i - 1

    def SetNodeEnabled(self, i, on):
        def work(s):
            node = self.nodes(s)[self.at(i)]
            if node[0] in s.get("stuck", []):
                return False
            node[1] = on
            s["switched"] = s.get("switched", 0) + 1
        return change(work)


class Group:
    def __init__(self, name): self.name = name
    def GetName(self): return self.name
    def GetClipsInTimeline(self, tl): return [i for i in tl.GetItemListInTrack("video", 1)
                                              if i.c.get("group") == self.name]
    def GetPreClipNodeGraph(self): return Graph("groups", self.name, "pre")
    def GetPostClipNodeGraph(self): return Graph("groups", self.name, "post")


class Item:
    def __init__(self, n, c): self.n, self.c = n, c
    def GetUniqueId(self): return f"i{self.n}"
    def GetName(self): return self.c["name"]
    def GetStart(self): return self.c["a"] + 86400
    def GetEnd(self): return self.c["b"] + 86400
    def GetSourceStartFrame(self): return self.c.get("src", 0)
    def GetSourceEndFrame(self): return self.c.get("src", 0) + (self.c["b"] - self.c["a"]) * self.c.get("speed", 1)
    def GetMediaPoolItem(self): return Media(self.c["name"]) if self.c.get("media", True) else None
    def now(self): return state()["clips"][self.n]
    def GetColorGroup(self): return Group(self.now()["group"]) if self.now().get("group") else None
    def GetClipColor(self): return self.now().get("color", "")
    def GetFlagList(self): return self.now().get("flags", [])
    def GetClipEnabled(self): return self.now().get("on", True)
    def GetNodeGraph(self, layer=1): return Graph("clips", self.n, "graph", str(layer))

    def set(self, **values):
        time.sleep(state().get("slow", 0))
        def work(s):
            if self.c["name"] in s.get("locked", []):
                return False
            s["clips"][self.n].update(values)
        return change(work)

    def SetClipColor(self, color): return self.set(color=color)
    def ClearClipColor(self): return self.set(color="")
    def SetClipEnabled(self, on): return self.set(on=on)
    def AssignToColorGroup(self, group): return self.set(group=group.name)
    def RemoveFromColorGroup(self): return self.set(group="")

    def flags(self, work):
        """In Resolve a flag may belong to the media, so to every use of it. Both ways are tried."""
        def everywhere(s):
            for n, c in enumerate(s["clips"]):
                if n == self.n or s.get("flags_shared") and c["name"] == self.c["name"]:
                    c["flags"] = work(c.get("flags", []))
        return change(everywhere)

    def AddFlag(self, color):
        return color not in self.GetFlagList() and self.flags(lambda f: [*f, color])
    def ClearFlags(self, color):
        return self.flags(lambda f: [] if color == "All" else [x for x in f if x != color])


class Timeline:
    def GetUniqueId(self): return state()["timeline"]
    def GetNodeGraph(self): return Graph("timeline_graph")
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

    def GetEndFrame(self): return 86400 + max(c["b"] for c in state()["clips"])

    def SetCurrentTimecode(self, tc):
        s = state()
        s["tc"] = tc
        s["moves"] = s.get("moves", []) + [tc]
        save(s)
        return True

    def AddMarker(self, frame, color, name, note, duration, data=""):
        s = state()
        if str(frame) in s["markers"] or not name:
            return False
        s["markers"][str(frame)] = {"name": name, "note": note, "color": color, "duration": duration,
                                    "customData": data}
        save(s)
        return True

    def DeleteMarkerAtFrame(self, frame):
        s = state()
        ok = s["markers"].pop(str(frame), None) is not None
        save(s)
        return ok

    def GetCurrentClipThumbnailImage(self):
        if state().get("page") != "color":
            return {}
        return {"width": 64, "height": 36, "format": "RGB 8 bit",
                "data": base64.b64encode(bytes([90, 90, 90]) * 64 * 36).decode()}


class Project:
    def GetUniqueId(self): return "p1"
    def GetName(self): return "PROJET_TEST"
    def GetSetting(self, key): return {"nodeStackLayers": "2"}[key]
    def GetRenderPresetList(self): return ["ProRes 4444 XQ", "H264 review"]
    def GetCurrentRenderMode(self): return state().get("mode", 0)
    def GetRenderJobList(self): return state().get("jobs", [])

    def LoadRenderPreset(self, name):
        return name in self.GetRenderPresetList() and change(lambda s: s.update(preset=name, mode=0))

    def SetCurrentRenderMode(self, mode): return change(lambda s: s.update(mode=mode))

    def SetRenderSettings(self, settings):
        assert set(settings) <= {"SelectAllFrames", "MarkIn", "MarkOut", "TargetDir", "CustomName"}
        if settings["CustomName"] == state().get("refuse"):
            return False
        return change(lambda s: s.update(settings=settings))

    def AddRenderJob(self):
        def work(s):
            uid = f"job{s.get('made', 0) + 1}"
            s["made"] = s.get("made", 0) + 1
            shift = s.get("shift", 0)
            s.setdefault("jobs", []).append(
                {"JobId": uid, "MarkIn": s["settings"]["MarkIn"] + shift, "MarkOut": s["settings"]["MarkOut"],
                 "TargetDir": s["settings"]["TargetDir"], "preset": s["preset"], "mode": s["mode"],
                 "OutputFilename": s["settings"]["CustomName"] + ".mov"})
            return uid
        return change(work)

    def DeleteRenderJob(self, uid):
        def work(s):
            n = len(s["jobs"])
            s["jobs"] = [j for j in s["jobs"] if j["JobId"] != uid]
            return len(s["jobs"]) < n
        return change(work)

    def GetColorGroupsList(self): return [Group(n) for n in state().get("groups", {})]

    def AddColorGroup(self, name):
        change(lambda s: s.setdefault("groups", {}).setdefault(name, {"pre": [], "post": []}) and None)
        return Group(name)
    def IsRenderingInProgress(self): return state().get("rendering", False)
    def GetCurrentTimeline(self): return Timeline() if state()["timeline"] else None


class Resolve:
    def GetProjectManager(self): return self
    def GetCurrentProject(self): return Project()


def scriptapp(name):
    return Resolve() if state()["open"] else None
