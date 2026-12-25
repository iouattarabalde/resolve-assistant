#!/usr/bin/env python3
"""Match one flagged scene to its hero with shot_match.py, for Color Assistant.

  python scene_match.py preview --scene Blue --timeline ID --folder DIR
  python scene_match.py apply   --scene Blue --timeline ID --folder DIR --ids FILE
  python scene_match.py undo    --scene Blue --timeline ID --folder DIR
  python scene_match.py hero | check | map ...

shot_match.py does the matching, unchanged. This adds what a window needs : one scene at a time,
a picture before and after for each shot, the faces leading the match (face_match.py), only the
ticked shots written, in the version they are on, each checked on the image and able to go back.

Writes one JSON object per line : {"progress": [what, n, total]}, {"log": text}, then {"done": ...}
or {"error": text}. When its standard input closes it stops between two clips, with every node
back on. Needs what shot_match.py needs.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
import threading
import time
import warnings
from pathlib import Path

PLAN, WRITTEN = "plan.json", "written.json"
SPARE = "Before ShotMatch"      # a copy of the grade, there only while a shot is written and checked
GAP = 0.05                    # stops between the image and what was asked : same limit as shot_match
SAME = 0.002                  # mean code value between two renders of one grade : 0.03 stop
TELLS = 0.15                  # the node already gives nearly this image : a write would prove nothing
# Which shots to look at first. Checked against 140 hand-graded shots on 2026-12-23 : these two
# signals found more bad matches than chance, "light differs" and skin did not.
UNSTEADY, FAR = 0.4, 1.5

# A file is a finished edit, not a recording, when it gives this many shots and over half of them
# start where another one ends. Three real episodes, 225 files with 3 shots or more : never over 3 such.
EDIT = 6

stop = threading.Event()


class Refused(Exception):
    pass


class Lost(Exception):
    """A clip is not in the state it should be in : stop everything and say where its grade is."""


def send(message: dict) -> None:
    print(json.dumps(message, ensure_ascii=False), flush=True)


class Steps:
    """Stands in for shot_match.Progress. Its step() falls between two clips, nodes restored."""

    names = {"Capture": "Frames", "Solve": "Solving", "Grabbing each clip": "Frames"}

    def __init__(self, label: str, total: int):
        self.label, self.total = self.names.get(label, label), total

    def step(self, done: int) -> None:
        send({"progress": [self.label, done, self.total]})
        if stop.is_set():
            raise Refused("Stopped. Nothing was written.")


def wait_for_stop() -> None:
    """Set `stop` once standard input closes. On Windows it looks without reading : a read left
    waiting there freezes the import of numpy for good."""
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        try:
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
        except (OSError, ValueError):
            return                                   # started without a standard input
        peek = ctypes.windll.kernel32.PeekNamedPipe
        if not peek(handle, None, 0, None, None, None):
            return                                   # a console, not a pipe : Ctrl+C is there for that
        while peek(handle, None, 0, None, None, None):
            time.sleep(0.1)
    else:
        while sys.stdin.buffer.read(1):
            pass
    stop.set()


def save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def load(path: Path, empty):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty


def doubts(row: dict) -> list[str]:
    if row["gain"] is None:
        return ["no surface in common with the hero"]
    out = []
    if row.get("by") == "face":
        if row.get("moved"):
            out.append("the light changes in this clip")
        if row.get("odd"):
            out.append("face turned or hidden")
        if row.get("uneven"):
            out.append("several faces, not in the same light")
        if abs(row["far"]) > FAR:
            out.append(f"far from the hero ({row['far']:+.1f} stop)")
        return out
    if row.get("by") == "set":
        out.append("no face, matched on the set")
    if row["spread"] > UNSTEADY:
        out.append("unsteady measure")
    if abs(row["surfaces"]) > FAR:
        out.append(f"far from the hero ({row['surfaces']:+.1f} stop)")
    return out


def edited(clips: list) -> set:
    """The media that hold a finished edit, cut back into shots : one file, many recordings."""
    used: dict = {}
    for c in clips:
        if media := c.GetMediaPoolItem():
            used.setdefault(media.GetUniqueId(), []).append((c.GetSourceStartFrame(), c.GetSourceEndFrame()))
    out = set()
    for media, cuts in used.items():
        cuts = [(a, b) for a, b in cuts if a is not None and b is not None]
        starts = {round(a) for a, _ in cuts}
        joined = sum(bool({round(b), round(b) + 1} & starts) for _, b in cuts)
        if len(cuts) >= EDIT and joined > len(cuts) / 2:
            out.add(media)
    return out


class Scene:
    def __init__(self, sm, args):
        self.sm, self.args = sm, args
        self.folder = Path(args.folder)
        self.project = self.timeline = None

    def same_timeline(self) -> None:
        tl = self.project.GetCurrentTimeline()
        if not tl or tl.GetUniqueId() != self.args.timeline:
            raise Refused("The timeline changed in Resolve. Stopping here.")

    # ── reading ──
    def capture(self, stills: Path, ask_hero: bool = False):
        sm = self.sm
        sm.ONLY_SCENES = (self.args.scene,)
        _, self.project, self.timeline, self.fps, marked, clips, scene, order = sm.open_first_pass()
        self.same_timeline()
        if len(clips) < 2:
            raise Refused("At least two shots need a “Linear” node on layer "
                          f"{sm.LINEAR_LAYER} in this scene.")
        stills.mkdir(parents=True, exist_ok=True)
        report: list = []
        got = sm.capture_first_pass(self.project, self.timeline, self.fps, clips, scene, order,
                                    {} if ask_hero else marked, stills, report)
        self.missing = len(clips) - len(got[0])
        for line in report:
            send({"log": line})
            if "BACK ON" in line:
                raise Refused("A node could not be turned back on in Resolve :" + line)
        hero = next((name for name, _, is_hero in got[0] if is_hero), None)
        if not hero:
            raise Refused("Resolve did not give the hero's image.")
        return (*got, hero, bool(marked))

    def hero(self) -> dict:
        """The shot shot_match would pick, for a scene without a hero yet."""
        stills, targets, _, _, hero, _ = self.capture(self.folder / "stills", ask_hero=True)
        return {"uid": targets[hero][0].GetUniqueId(), "name": targets[hero][0].GetName()}

    def preview(self) -> dict:
        sm = self.sm
        new = self.folder.with_name(self.folder.name + ".new")
        shutil.rmtree(new, ignore_errors=True)
        stills, targets, _, hero_off, hero, marked = self.capture(new / "stills")
        paths = {name: path for name, path, _ in stills}
        graded = sm.load_still(paths[hero])
        node = sm.measure_hero_node(self.project, self.timeline, targets[hero][0], self.fps,
                                    targets[hero][1], graded, new / "stills" / "_off.tif",
                                    sm.CAPTURE_SIZE, off=hero_off.get(hero))
        order = [(hero, paths[hero])] + [(n, p) for n, p, _ in stills if n != hero]
        rows = sm.match_stills(order, hero, new / "sheet", node)
        faces = self.faces(rows, paths, targets, hero, node) if self.args.by == "faces" else {}
        out = []
        for n, r in enumerate(rows):
            item = targets[r["clip"]][0]
            row = {"uid": item.GetUniqueId(), "clip": r["clip"], "name": item.GetName(),
                   "hero": r["note"] == "hero", "note": r["note"], "gain": None, "doubt": [],
                   "before": f"{n}_a.jpg", "after": f"{n}_b.jpg"}
            if not row["hero"]:
                row["doubt"] = doubts(r)
            if r["gain"] is not None:
                row["gain"] = [round(float(g), 5) for g in r["gain"]]
                row["stops"] = round(float(sm.np.log2(sm.luma(r["gain"]))), 3)
            self.pictures(new, row, paths[r["clip"]], node)
            if faces.get(r["clip"]):
                row["face"] = [f"{n}_c.jpg", f"{n}_d.jpg"]
                enc = face_match.cut(sm.load_still(faces[r["clip"]]["path"]), faces[r["clip"]]["box"])
                self.pair(new, row["face"], sm.decode_intermediate(enc), row, node, face_match.SIDE)
            out.append(row)
        plan = {"made": datetime.datetime.now().isoformat(timespec="seconds"), "scene": self.args.scene,
                "project": self.project.GetName(), "timeline": self.args.timeline,
                "layer": sm.LINEAR_LAYER, "label": sm.LINEAR_LABEL, "hero": out[0]["uid"],
                "picked": not marked, "node": node, "missing": self.missing, "rows": out,
                "by": "faces" if faces else "set", "asked": self.args.by}
        save(new / PLAN, plan)
        shutil.rmtree(new / "stills", ignore_errors=True)
        shutil.rmtree(self.folder, ignore_errors=True)
        os.replace(new, self.folder)
        return {"rows": len(out)}

    def faces(self, rows: list, paths: dict, targets: dict, hero: str, node) -> dict:
        """Lets the faces lead. {} when the hero has none : then the set decides, as in shot_match."""
        sm = self.sm
        finder = sm.SkinFinder()
        try:
            if finder.segmenter is None:
                raise Refused(f"Cannot look for faces : {finder.reason}. Choose “Set”.")
            power, lift = sm.node_parts(node)
            seen = {hero: face_match.read(sm, finder, paths[hero],
                                          lambda px: sm.np.maximum(px ** (1 / power) - lift, 1e-6))}
            if not seen[hero]:
                return {}
            for n, r in enumerate(rows, 1):
                if r["clip"] != hero:
                    seen[r["clip"]] = face_match.read(sm, finder, paths[r["clip"]])
                    r["by"] = "set"
                send({"progress": ["Faces", n, len(rows)]})
                if stop.is_set():
                    raise Refused("Stopped. Nothing was written.")
        finally:
            finder.close()
        recording, edits = {}, edited(sm.timeline_clips(self.timeline))
        for r in rows:
            media = targets[r["clip"]][0].GetMediaPoolItem()
            key = media.GetUniqueId() if media else r["clip"]
            # In a finished edit only the shots of one camera angle are taken as one recording
            recording[r["clip"]] = (key, r["angle"]) if key in edits else key
        if edits:
            send({"log": "One file holds a finished edit : each camera angle in it is matched on its own."})
        face_match.lead(sm, rows, seen, recording, hero, node)
        return seen

    def pictures(self, folder: Path, row: dict, still: Path, node) -> None:
        """Rough Rec.709 views, enough to compare shots, not to judge a grade."""
        sm = self.sm
        enc = sm.load_still(still)
        step = max(1, round(enc.shape[1] / 480))
        self.pair(folder, [row["before"], row["after"]], sm.decode_intermediate(enc[::step, ::step]), row, node)

    def pair(self, folder: Path, names: list, lin, row: dict, node, side: int = 0) -> None:
        sm = self.sm
        power, lift = sm.node_parts(node)
        after = lin                                  # the hero's still already has its node on
        if row["gain"] and not row["hero"]:
            after = sm.np.maximum(lin * sm.np.array(row["gain"]) + lift, 0) ** power
        for name, picture in zip(names, (lin, after)):
            image = sm.Image.fromarray((sm.preview(picture) * 255).astype("uint8"))
            (image.resize((side, side)) if side else image).save(folder / name, quality=90)

    # ── the plan and Resolve, still the same ? ──
    def reopen(self) -> tuple[dict, dict]:
        sm = self.sm
        plan = load(self.folder / PLAN, None)
        if not plan:
            raise Refused("No preview for this scene.")
        if (plan["layer"], plan["label"]) != (sm.LINEAR_LAYER, sm.LINEAR_LABEL):
            raise Refused("The preview was for another node. Redo it.")
        _, self.project, self.timeline, self.fps = sm.open_timeline()
        self.same_timeline()
        return plan, {c.GetUniqueId(): c for c in sm.timeline_clips(self.timeline)}

    def flag(self, item) -> str:
        flags = item.GetFlagList() or []
        return self.sm.NO_FLAG if not flags else flags[0] if len(flags) == 1 else ""

    def hero_moved(self, plan: dict, items: dict) -> str:
        """Why the hero no longer is the one of the preview, or nothing."""
        sm, np = self.sm, self.sm.np
        item = items.get(plan["hero"])
        node = sm.linear_node(item) if item else None
        if node is None or self.flag(item) != plan["scene"]:
            return "The hero is no longer in the scene."
        if not plan["node"]:
            return ""
        work = self.folder / "check"
        work.mkdir(exist_ok=True)
        try:
            problems = sm.export_ungraded_still(self.project, self.timeline, item, self.fps,
                                                work / "on.tif", node, size=sm.CAPTURE_SIZE)
            now = (sm.measure_hero_node(self.project, self.timeline, item, self.fps, node,
                                        sm.load_still(work / "on.tif"), work / "off.tif", sm.CAPTURE_SIZE)
                   if (work / "on.tif").exists() else None)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if now is None:
            raise Refused("Could not read the hero again. " + "; ".join(problems))
        was = plan["node"]
        if (np.abs(np.log2(np.array(now["gain"]) / np.array(was["gain"]))).max() > sm.PLAN_HERO_DRIFT
                or np.abs(np.array(now["power"]) - np.array(was["power"])).max() > 0.02
                or np.abs(sm.node_lift(now.get("offset")) - sm.node_lift(was.get("offset"))).max()
                > sm.OFFSET_USED * sm.OFFSET_STEP):
            return "The hero was regraded since the preview."
        return ""

    def check(self) -> dict:
        plan, items = self.reopen()
        return {"moved": self.hero_moved(plan, items)}

    # ── writing ──
    def shape(self, item) -> list:
        """What a copied version must have : the same nodes, on every layer."""
        out = []
        for layer in range(1, max(self.sm.LINEAR_LAYER, 4) + 1):
            g = item.GetNodeGraph(layer)
            out.append([[g.GetNodeLabel(i), g.GetNodeEnabled(i), g.GetToolsInNode(i)]
                        for i in range(1, (g.GetNumNodes() or 0) + 1)] if g else None)
        return out

    @staticmethod
    def on_version(item, name: str) -> bool:
        now = item.GetCurrentVersion() or {}
        return now.get("versionName") == name and now.get("versionType") == 0

    def spare(self, item) -> str:
        """A copy of the current grade, beside it. The clip ends on the version it was on."""
        now = item.GetCurrentVersion() or {}
        if now.get("versionType") != 0:
            raise Refused("remote version, shared with other shots")
        taken = set(item.GetVersionNameList(0) or [])
        name = next(n for n in (SPARE if k == 1 else f"{SPARE} {k}" for k in range(1, 1000)) if n not in taken)
        shape = self.shape(item)
        if item.AddVersion(name, 0) is not True:
            raise Refused("Resolve refused the safety copy")
        if not self.on_version(item, name):
            item.LoadVersionByName(name, 0)
        good = self.on_version(item, name) and self.shape(item) == shape
        self.home(item, now["versionName"])
        if not good:
            item.DeleteVersionByName(name, 0)
            raise Refused("the safety copy is not a copy of the grade")
        return name

    def home(self, item, name: str) -> None:
        if not self.on_version(item, name):
            item.LoadVersionByName(name, 0)
        if not self.on_version(item, name):
            raise Lost(f"{item.GetName()} is no longer on version “{name}”. Load it again in Resolve.")

    def swap(self, item, name: str, spare: str) -> None:
        """The copy takes the place, and the name, of the version that was written."""
        item.LoadVersionByName(spare, 0)
        if not self.on_version(item, spare):
            raise Lost(f"{item.GetName()} : the previous grade is in version “{spare}”. Load it in Resolve.")
        item.DeleteVersionByName(name, 0)
        item.RenameVersionByName(spare, name, 0)
        if not self.on_version(item, name):
            raise Lost(f"{item.GetName()} : the previous grade is in version “{spare}”, which Resolve "
                       "would not rename.")

    def write(self, item, node: int, row: dict, hero_node) -> bool:
        return bool(self.sm.write_gains([row], {row["clip"]: (item, node)}, self.folder / "log", hero_node))

    def gap(self, item, node: int, gain, hero_node, off: Path | None = None) -> float:
        """Stops between what the Linear node does on the image and what it should do."""
        sm, np = self.sm, self.sm.np
        work = self.folder / "check"
        work.mkdir(exist_ok=True)
        on = self.frame(item, work / "on.tif", node)
        off = off or self.frame(item, work / "off.tif", None)
        if not on or not off:
            return float("inf")
        a, b = (sm.load_still(p)[::sm.ANALYSIS_STEP, ::sm.ANALYSIS_STEP].reshape(-1, 3)
                for p in (off, on))
        if a.shape != b.shape:
            return float("inf")
        power, lift = sm.node_parts(hero_node)
        ok = ((a < a.max(0) - sm.CLIP_MARGIN_DI).all(1) & (b < b.max(0) - sm.CLIP_MARGIN_DI).all(1)
              & (a.min(1) > 2 * sm.DI_LOG_CUT))
        if ok.sum() < sm.MIN_BIN_PIXELS:
            return float("inf")                      # nothing to measure on : not proven, so not kept
        want = np.maximum(sm.decode_intermediate(a[ok]) * np.asarray(gain) + lift, 1e-6) ** power
        have = np.maximum(sm.decode_intermediate(b[ok]), 1e-6)
        return float(np.median(np.abs(np.log2(np.maximum(sm.luma(have), 1e-6)
                                              / np.maximum(sm.luma(want), 1e-6)))))

    def whole(self, item, path: Path):
        self.sm.export_ungraded_still(self.project, self.timeline, item, self.fps, path,
                                      whole_grade=True, size=self.sm.CAPTURE_SIZE)
        return self.sm.load_still(path) if path.exists() else None

    def held(self, item, node: int, off: Path | None) -> list:
        """The Gain in the Linear node now, to put back later. Refuses a node it could not put back."""
        sm = self.sm
        uid, version = item.GetUniqueId(), item.GetCurrentVersion()["versionName"]
        for e in (e for b in reversed(self.batches) for e in b["items"] if e["uid"] == uid):
            if e.get("version") == version and self.gap(item, node, e["now"], e["node"], off) <= GAP:
                return e["was"]                      # still our own match : go back to what was before it
            break
        work = self.folder / "check"
        work.mkdir(exist_ok=True)
        on = self.frame(item, work / "on.tif", node)
        off = off or self.frame(item, work / "off.tif", None)
        m = sm.measure_node(sm.load_still(off), sm.load_still(on)) if on and off else None
        if m is None:
            raise Refused("its “Linear” node could not be read")
        if m["offset_used"] or max(abs(p - 1) for p in m["power"]) > 0.02 or m["misfit_stops"] > 0.1:
            raise Refused("its “Linear” node holds more than a Gain, which could not be put back")
        return [1.0 if abs(g - 1) < 0.003 else g for g in m["gain"]]

    def frame(self, item, path: Path, keep: int | None) -> Path | None:
        path.unlink(missing_ok=True)
        problems = self.sm.export_ungraded_still(self.project, self.timeline, item, self.fps, path, keep,
                                                 size=self.sm.CAPTURE_SIZE)
        if lost := [p for p in problems if "BACK ON" in p]:
            raise Lost("A node could not be turned back on in Resolve : " + lost[0])
        return path if path.exists() else None

    def rehearse(self, item, node: int, row: dict, hero_node) -> None:
        """Write one shot in a copy of its grade and look at it, then drop the copy. Resolve writes
        into the layer on screen and cannot say which one that is, so this is the only way to know
        before touching a grade."""
        sm, np = self.sm, self.sm.np
        work = self.folder / "check"
        work.mkdir(exist_ok=True)
        telling = self.gap(item, node, row["gain"], hero_node) > TELLS
        was = self.whole(item, work / "was.tif")
        version = item.GetCurrentVersion()["versionName"]
        with sm.write_on_color_page():
            copy = self.spare(item)
        try:
            with sm.write_on_color_page():
                self.home(item, copy)
            now = self.whole(item, work / "now.tif")
            if was is None or now is None or was.shape != now.shape or np.abs(was - now).mean() > SAME:
                raise Refused("The safety copy does not give the same image as your grade. Nothing changed.")
            # a node that already gives this image would pass even with the write in the wrong layer
            for gain in ([] if telling else [[g * 1.5 for g in row["gain"]]]) + [row["gain"]]:
                with sm.write_on_color_page():
                    ok = self.write(item, node, {**row, "gain": gain}, hero_node)
                if not ok or self.gap(item, node, gain, hero_node) > GAP:
                    raise Refused(f"The trial did not land in the right node. Show layer {sm.LINEAR_LAYER} "
                                  "in the node editor, then try again. No grade changed.")
        finally:
            with sm.write_on_color_page():
                self.home(item, version)
                item.DeleteVersionByName(copy, 0)

    def apply(self) -> dict:
        sm = self.sm
        ids = json.loads(Path(self.args.ids).read_text(encoding="utf-8"))
        plan, items = self.reopen()
        if moved := self.hero_moved(plan, items):
            raise Refused(moved + " Redo the preview. Nothing was written.")
        self.journal()
        self.batch = {"scene": plan["scene"], "plan": plan["made"], "items": [],
                      "made": datetime.datetime.now().isoformat(timespec="seconds")}
        jobs, left = [], []
        rows = [r for r in plan["rows"] if r["uid"] in ids and not r["hero"] and r["gain"]]
        cache = sm.FrameCache(self.project, self.timeline)
        try:
            for n, row in enumerate(rows, 1):
                send({"progress": ["Reading", n, len(rows)]})
                if stop.is_set():
                    raise Refused("Stopped. Nothing was written.")
                item = items.get(row["uid"])
                node = sm.linear_node(item) if item else None
                if node is None or self.flag(item) != plan["scene"]:
                    left.append([row["name"], "is no longer in the scene"])
                elif (item.GetCurrentVersion() or {}).get("versionType") != 0:
                    left.append([row["name"], "remote version, shared with other shots"])
                else:
                    try:
                        was = self.held(item, node, cache.get(item))
                    except Refused as e:
                        left.append([row["name"], str(e)])
                        continue
                    jobs.append((item, node, row, {"uid": row["uid"], "was": was, "now": row["gain"],
                                                   "node": plan["node"],
                                                   "version": item.GetCurrentVersion()["versionName"]}))
        finally:
            cache.save()
        if not jobs:
            raise Refused("No shot to write. " + "; ".join(f"{n} : {why}" for n, why in left[:3]))
        self.batches.append(self.batch)

        def begin(entry):
            self.batch["items"].append(entry)

        def good(entry):                             # one way back a shot : to what was before ShotMatch
            for b in self.batches:
                if b is not self.batch:
                    b["items"] = [e for e in b["items"] if e["uid"] != entry["uid"] or e.get("version") != entry["version"]]

        halted, done = self.write_all(jobs, left, plan["node"], begin, good, self.batch["items"].remove)
        return {"done": done, "left": left, "halted": halted}

    def undo(self) -> dict:
        """Puts back the Gain each shot of the last match had."""
        sm = self.sm
        _, self.project, self.timeline, self.fps = sm.open_timeline()
        self.same_timeline()
        items = {c.GetUniqueId(): c for c in sm.timeline_clips(self.timeline)}
        self.journal()
        self.batch = next((b for b in reversed(self.batches) if b["scene"] == self.args.scene), None)
        if not self.batch:
            raise Refused("Nothing to restore in this scene.")
        jobs, left, back = [], [], 0
        entries = list(self.batch["items"])
        for n, e in enumerate(entries, 1):
            send({"progress": ["Reading", n, len(entries)]})
            if stop.is_set():
                raise Refused("Stopped.")
            item = items.get(e["uid"])
            node = sm.linear_node(item) if item else None
            if node is None:
                left.append(["A shot" if not item else item.GetName(), "is gone, or its “Linear” node is"])
            elif not self.on_version(item, e["version"]):
                left.append([item.GetName(), "is on another version"])
            elif e.get("spare") in (item.GetVersionNameList(0) or []):       # a run that was cut short
                with sm.write_on_color_page():
                    self.swap(item, e["version"], e["spare"])
                del e["spare"]
                if e.pop("undoing", None):
                    left.append([item.GetName(), "had been cut off halfway, try again"])
                else:
                    self.batch["items"].remove(e)
                    back += 1
                self.keep()
            elif self.gap(item, node, e["now"], e["node"]) > GAP:
                left.append([item.GetName(), "was regraded since"])
            else:
                jobs.append((item, node, {"clip": item.GetName(), "name": item.GetName(), "gain": e["was"],
                                          "note": ""}, e))
        halted = ""
        if jobs:
            halted, done = self.write_all(jobs, left, None, lambda e: e.update(undoing=True),
                                          self.batch["items"].remove, lambda e: e.pop("undoing"))
            back += done
        return {"done": back, "left": left, "halted": halted}

    # ── the list of what was written ──
    def journal(self) -> None:
        self.written = self.folder.parent / WRITTEN
        self.batches = load(self.written, [])

    def keep(self) -> None:
        self.batches = [b for b in self.batches if b["items"] or b is self.batch]
        save(self.written, [b for b in self.batches if b["items"]])

    def write_all(self, jobs: list, left: list, hero_node, begin, good, bad) -> tuple[str, int]:
        """jobs : (item, node, row, entry). Each grade has a copy beside it until its image is checked."""
        sm = self.sm
        send({"progress": ["Trial", 0, 1]})
        try:
            self.rehearse(*jobs[0][:3], hero_node)
            return self.write_checked(jobs, left, hero_node, begin, good, bad)
        finally:
            self.keep()
            shutil.rmtree(self.folder / "check", ignore_errors=True)

    def write_checked(self, jobs, left, hero_node, begin, good, bad) -> tuple[str, int]:
        sm = self.sm
        done, halted = [], ""
        with sm.write_on_color_page():
            for n, (item, node, row, entry) in enumerate(jobs, 1):
                send({"progress": ["Writing", n, len(jobs)]})
                if stop.is_set():
                    halted = "Stopped along the way."
                    break
                self.same_timeline()
                try:
                    entry["spare"] = self.spare(item)
                except Refused as e:
                    left.append([row["name"], str(e)])
                    continue
                begin(entry)
                self.keep()                          # on disk before the grade changes
                if self.write(item, node, row, hero_node):
                    done.append((item, node, row, entry))
                else:
                    self.swap(item, entry["version"], entry["spare"])
                    del entry["spare"]
                    bad(entry)
                    left.append([row["name"], "Resolve refused the value"])
        wrong = []
        cache = sm.FrameCache(self.project, self.timeline)
        try:
            for n, job in enumerate(done, 1):        # even when stopped : written, so checked
                item, node, row, entry = job
                send({"progress": ["Checking", n, len(done)]})
                if (self.gap(item, node, row["gain"], hero_node, cache.get(item)) > GAP
                        and self.gap(item, node, row["gain"], hero_node) > GAP):
                    wrong.append(job)
        finally:
            cache.save()
        with sm.write_on_color_page():
            for job in done:
                item, _, row, entry = job
                if job in wrong:
                    self.swap(item, entry["version"], entry["spare"])
                    del entry["spare"]
                    bad(entry)
                    left.append([row["name"], "the image did not follow, put back"])
                    continue
                name = entry.pop("spare")
                if item.DeleteVersionByName(name, 0) is not True:
                    send({"log": f"{item.GetName()} keeps version “{name}”"})
                good(entry)
        return halted, len(done) - len(wrong)

    # ── a first cut into scenes ──
    def map(self) -> dict:
        """Scene Map, written nowhere : the page shows the count and asks before any flag."""
        sm = self.sm
        import timeline_inventory
        sys.modules["_timeline_inventory"] = timeline_inventory
        _, self.project, self.timeline, self.fps = sm.open_timeline()
        self.same_timeline()
        before = set(sm.OUT_ROOT.glob("scene_map_*"))
        sm.run_scene_map(confirmed=False)
        folder = max(set(sm.OUT_ROOT.glob("scene_map_*")) - before, default=None)
        if not folder:
            raise Refused("ShotMatch did not suggest any scenes.")
        flags: dict = {}
        tracks: dict = {}
        for c in json.loads((folder / "scene_map.json").read_text())["clips"]:
            track = c["track"]
            if track not in tracks:
                tracks[track] = self.timeline.GetItemListInTrack("video", track) or []
            color = c["flag"] if c["flag"] in sm.FLAG_COLOURS else ""
            flags.setdefault(color, []).append(tracks[track][c["index"]].GetUniqueId())
        self.same_timeline()
        return {"flags": flags}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("do", choices=("preview", "apply", "undo", "hero", "check", "map"))
    p.add_argument("--timeline", required=True)
    p.add_argument("--folder", required=True)
    p.add_argument("--scene", default="")
    p.add_argument("--ids")
    p.add_argument("--by", choices=("faces", "set"), default="faces")
    p.add_argument("--frames", type=Path)
    p.add_argument("--recapture", action="store_true")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    threading.Thread(target=wait_for_stop, daemon=True).start()
    warnings.filterwarnings("ignore")
    try:
        global face_match
        import face_match
        import shot_match as sm
        from resolve_watch import connect
    except ImportError as e:
        send({"error": f"A Python module is missing : {e.name}. ShotMatch needs numpy, tifffile, "
                       "pillow and mediapipe."})
        return 2
    try:
        resolve = connect()
        if not resolve:
            raise Refused("Resolve is closed.")
        sm.get_resolve = lambda: resolve
        sm.Progress = Steps
        sm.say = lambda text: send({"log": str(text)})
        sm.configure(out_root=args.frames)
        sm.RECAPTURE = args.recapture
        scene, at = Scene(sm, args), None
        with sm.on_edit_page():
            tl = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline()
            at = tl.GetCurrentTimecode() if tl else None
            try:
                result = getattr(scene, args.do)()
            finally:
                if at and tl.GetCurrentTimecode() != at:
                    tl.SetCurrentTimecode(at)
        send({"done": result})
        return 0
    except (Refused, Lost, sm.Stop) as e:
        send({"error": str(e)})
    except Exception as e:
        send({"error": f"{type(e).__name__} : {e}. Check in Resolve what was done."})
    finally:
        shutil.rmtree(Path(args.folder) / "stills", ignore_errors=True)
        shutil.rmtree(Path(args.folder + ".new"), ignore_errors=True)
    return 2


if __name__ == "__main__":
    sys.exit(main())
