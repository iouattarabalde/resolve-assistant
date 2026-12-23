#!/usr/bin/env python3
"""Match one flagged scene to its hero with shot_match.py, for Color Assistant.

  python scene_match.py preview --scene Blue --timeline ID --folder DIR
  python scene_match.py apply   --scene Blue --timeline ID --folder DIR --ids FILE
  python scene_match.py hero | check | map ...

shot_match.py does the matching, unchanged. This adds what a window needs : one scene at a time,
a picture before and after for each shot, only the ticked shots written, each in a new version of
its own, the first one checked on the image before the others.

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
VERSION = "ShotMatch"
GAP = 0.05                    # stops between the image and what was asked : same limit as shot_match
SAME = 0.002                  # mean code value between two renders of one grade : 0.03 stop
TELLS = 0.15                  # the node already gives nearly this image : a write would prove nothing
# Which shots to look at first. Checked against 140 hand-graded shots on 2026-12-23 : these two
# signals found more bad matches than chance, "light differs" and skin did not.
UNSTEADY, FAR = 0.4, 1.5

stop = threading.Event()


class Refused(Exception):
    pass


def send(message: dict) -> None:
    print(json.dumps(message, ensure_ascii=False), flush=True)


class Steps:
    """Stands in for shot_match.Progress. Its step() falls between two clips, nodes restored."""

    names = {"Capture": "Images", "Solve": "Calcul", "Grabbing each clip": "Images"}

    def __init__(self, label: str, total: int):
        self.label, self.total = self.names.get(label, label), total

    def step(self, done: int) -> None:
        send({"progress": [self.label, done, self.total]})
        if stop.is_set():
            raise Refused("Arrêté. Rien n'a été écrit.")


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
        return ["aucune surface commune avec le héros"]
    out = []
    if row["spread"] > UNSTEADY:
        out.append("mesure instable")
    if abs(row["surfaces"]) > FAR:
        out.append(f"loin du héros ({row['surfaces']:+.1f} stop)")
    return out


class Scene:
    def __init__(self, sm, args):
        self.sm, self.args = sm, args
        self.folder = Path(args.folder)
        self.project = self.timeline = None

    def same_timeline(self) -> None:
        tl = self.project.GetCurrentTimeline()
        if not tl or tl.GetUniqueId() != self.args.timeline:
            raise Refused("La timeline a changé dans Resolve. Je m'arrête là.")

    # ── reading ──
    def capture(self, stills: Path, ask_hero: bool = False):
        sm = self.sm
        sm.ONLY_SCENES = (self.args.scene,)
        _, self.project, self.timeline, self.fps, marked, clips, scene, order = sm.open_first_pass()
        self.same_timeline()
        if len(clips) < 2:
            raise Refused("Il faut au moins deux plans avec un node « Linear » au layer "
                          f"{sm.LINEAR_LAYER} dans cette scène.")
        stills.mkdir(parents=True, exist_ok=True)
        report: list = []
        got = sm.capture_first_pass(self.project, self.timeline, self.fps, clips, scene, order,
                                    {} if ask_hero else marked, stills, report)
        self.missing = len(clips) - len(got[0])
        for line in report:
            send({"log": line})
            if "BACK ON" in line:
                raise Refused("Un node n'a pas pu être rallumé dans Resolve :" + line)
        hero = next((name for name, _, is_hero in got[0] if is_hero), None)
        if not hero:
            raise Refused("Resolve n'a pas donné l'image du héros.")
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
            out.append(row)
        plan = {"made": datetime.datetime.now().isoformat(timespec="seconds"), "scene": self.args.scene,
                "project": self.project.GetName(), "timeline": self.args.timeline,
                "layer": sm.LINEAR_LAYER, "label": sm.LINEAR_LABEL, "hero": out[0]["uid"],
                "picked": not marked, "node": node, "missing": self.missing, "rows": out}
        save(new / PLAN, plan)
        shutil.rmtree(new / "stills", ignore_errors=True)
        shutil.rmtree(self.folder, ignore_errors=True)
        os.replace(new, self.folder)
        return {"rows": len(out)}

    def pictures(self, folder: Path, row: dict, still: Path, node) -> None:
        """Rough Rec.709 views, enough to compare shots, not to judge a grade."""
        sm = self.sm
        enc = sm.load_still(still)
        step = max(1, round(enc.shape[1] / 480))
        lin = sm.decode_intermediate(enc[::step, ::step])
        power, lift = sm.node_parts(node)
        after = lin                                  # the hero's still already has its node on
        if row["gain"] and not row["hero"]:
            after = sm.np.maximum(lin * sm.np.array(row["gain"]) + lift, 0) ** power
        for name, picture in ((row["before"], lin), (row["after"], after)):
            sm.Image.fromarray((sm.preview(picture) * 255).astype("uint8")).save(folder / name, quality=90)

    # ── the plan and Resolve, still the same ? ──
    def reopen(self) -> tuple[dict, dict]:
        sm = self.sm
        plan = load(self.folder / PLAN, None)
        if not plan:
            raise Refused("Pas d'aperçu pour cette scène.")
        if (plan["layer"], plan["label"]) != (sm.LINEAR_LAYER, sm.LINEAR_LABEL):
            raise Refused("L'aperçu visait un autre node. Refais-le.")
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
            return "Le héros n'est plus dans la scène."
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
            raise Refused("Je n'ai pas pu relire le héros. " + "; ".join(problems))
        was = plan["node"]
        if (np.abs(np.log2(np.array(now["gain"]) / np.array(was["gain"]))).max() > sm.PLAN_HERO_DRIFT
                or np.abs(np.array(now["power"]) - np.array(was["power"])).max() > 0.02
                or np.abs(sm.node_lift(now.get("offset")) - sm.node_lift(was.get("offset"))).max()
                > sm.OFFSET_USED * sm.OFFSET_STEP):
            return "Le héros a été regradé depuis l'aperçu."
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

    def new_version(self, item, uid: str) -> dict:
        """A copy of the grade to write into. The grade of before stays as it is, in its version."""
        now = item.GetCurrentVersion() or {}
        if now.get("versionType") != 0:
            raise Refused("version distante, partagée avec d'autres plans")
        taken = set(item.GetVersionNameList(0) or [])
        name = next(n for n in (VERSION if k == 1 else f"{VERSION} {k}" for k in range(1, 1000))
                    if n not in taken)
        entry = {"uid": uid, "before": now["versionName"], "after": name}
        shape = self.shape(item)
        self.batch["items"].append(entry)            # on disk before anything changes
        save(self.written, self.batches)
        if item.AddVersion(name, 0) is not True:
            self.forget(entry)
            raise Refused("Resolve a refusé la nouvelle version")
        if not self.on_version(item, name):
            item.LoadVersionByName(name, 0)
        if not self.on_version(item, name) or self.shape(item) != shape:
            self.back(item, entry)
            raise Refused("la nouvelle version n'est pas une copie du grade")
        return entry

    def forget(self, entry: dict) -> None:
        self.batch["items"].remove(entry)
        save(self.written, self.batches)

    def back(self, item, entry: dict) -> None:
        """Return to the version of before, then drop the one just made."""
        item.LoadVersionByName(entry["before"], 0)
        if not self.on_version(item, entry["before"]):
            raise Refused(f"{item.GetName()} est resté sur la version « {entry['after']} ». Dans Resolve, "
                          f"recharge « {entry['before']} ».")
        item.DeleteVersionByName(entry["after"], 0)
        self.forget(entry)

    def write(self, item, node: int, row: dict, hero_node) -> bool:
        return bool(self.sm.write_gains([row], {row["clip"]: (item, node)}, self.folder / "log", hero_node))

    def gap(self, item, node: int, gain, hero_node, off: Path | None = None) -> float:
        """Stops between what the Linear node does on the image and what it should do."""
        sm, np = self.sm, self.sm.np
        work = self.folder / "check"
        work.mkdir(exist_ok=True)
        jobs = [(work / "on.tif", node)]
        if off is None:
            off = work / "off.tif"
            jobs.append((off, None))
        for path, keep in jobs:
            path.unlink(missing_ok=True)
            problems = sm.export_ungraded_still(self.project, self.timeline, item, self.fps, path, keep,
                                                size=sm.CAPTURE_SIZE)
            if lost := [p for p in problems if "BACK ON" in p]:
                raise Refused("Un node n'a pas pu être rallumé dans Resolve : " + lost[0])
            if not path.exists():
                return float("inf")
        a, b = (sm.load_still(p)[::sm.ANALYSIS_STEP, ::sm.ANALYSIS_STEP].reshape(-1, 3)
                for p in (off, work / "on.tif"))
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

    def first(self, item, node: int, row: dict, hero_node) -> None:
        """Write one shot and look at it. Resolve writes into the layer on screen and cannot say
        which one that is, so this is the only way to know before touching the others."""
        sm, np = self.sm, self.sm.np
        work = self.folder / "check"
        work.mkdir(exist_ok=True)
        telling = self.gap(item, node, row["gain"], hero_node) > TELLS
        was = self.whole(item, work / "was.tif")
        with sm.write_on_color_page():
            entry = self.new_version(item, row["uid"])
        now = self.whole(item, work / "now.tif")
        if was is None or now is None or was.shape != now.shape or np.abs(was - now).mean() > SAME:
            self.back(item, entry)
            raise Refused("La nouvelle version ne donne pas la même image que ton grade. "
                          "Rien n'a changé.")
        # a node that already gives this image would pass even with the write in the wrong layer
        for gain in ([] if telling else [[g * 1.5 for g in row["gain"]]]) + [row["gain"]]:
            with sm.write_on_color_page():
                ok = self.write(item, node, {**row, "gain": gain}, hero_node)
            if not ok or self.gap(item, node, gain, hero_node) > GAP:
                self.back(item, entry)
                raise Refused(f"Le premier plan n'a pas reçu la bonne valeur. Affiche le layer {sm.LINEAR_LAYER} "
                              "dans l'éditeur de nodes, puis recommence. Le plan est remis comme avant "
                              "et les autres n'ont pas été touchés.")

    def apply(self) -> dict:
        sm = self.sm
        ids = json.loads(Path(self.args.ids).read_text(encoding="utf-8"))
        plan, items = self.reopen()
        if moved := self.hero_moved(plan, items):
            raise Refused(moved + " Refais l'aperçu. Rien n'a été écrit.")
        jobs, left = [], []
        for row in plan["rows"]:
            if row["uid"] not in ids or row["hero"] or not row["gain"]:
                continue
            item = items.get(row["uid"])
            node = sm.linear_node(item) if item else None
            if node is None or self.flag(item) != plan["scene"]:
                left.append([row["name"], "n'est plus dans la scène"])
            elif (item.GetCurrentVersion() or {}).get("versionType") != 0:
                left.append([row["name"], "version distante, partagée avec d'autres plans"])
            else:
                jobs.append((item, node, row))
        if not jobs:
            raise Refused("Aucun plan à écrire. " + "; ".join(f"{n} : {why}" for n, why in left[:3]))
        self.written = self.folder.parent / WRITTEN
        self.batches = load(self.written, [])
        self.batch = {"scene": plan["scene"], "plan": plan["made"], "items": [],
                      "made": datetime.datetime.now().isoformat(timespec="seconds")}
        self.batches.append(self.batch)
        try:
            return self.write_all(plan, jobs, left)
        finally:
            if not self.batch["items"]:
                self.batches.remove(self.batch)
            save(self.written, self.batches)
            shutil.rmtree(self.folder / "check", ignore_errors=True)

    def write_all(self, plan: dict, jobs: list, left: list) -> dict:
        sm, hero_node = self.sm, plan["node"]
        send({"progress": ["Premier plan", 0, 1]})
        self.first(*jobs[0], hero_node)
        done, halted = [], ""
        with sm.write_on_color_page():
            for n, (item, node, row) in enumerate(jobs[1:], 1):
                send({"progress": ["Écriture", n, len(jobs)]})
                if stop.is_set():
                    halted = "Arrêté en cours de route."
                    break
                self.same_timeline()
                try:
                    entry = self.new_version(item, row["uid"])
                except Refused as e:
                    left.append([row["name"], str(e)])
                    if not self.on_first_version(item):
                        raise
                    continue
                if self.write(item, node, row, hero_node):
                    done.append((item, node, row, entry))
                else:
                    self.back(item, entry)
                    left.append([row["name"], "Resolve a refusé la valeur"])
        cache = sm.FrameCache(self.project, self.timeline)
        try:
            for n, (item, node, row, entry) in enumerate(done, 1):    # even when stopped : written, so checked
                send({"progress": ["Contrôle", n, len(done)]})
                if (self.gap(item, node, row["gain"], hero_node, cache.get(item)) > GAP
                        and self.gap(item, node, row["gain"], hero_node) > GAP):
                    self.back(item, entry)
                    left.append([row["name"], "l'image ne suivait pas, remis comme avant"])
        finally:
            cache.save()
        return {"done": len(self.batch["items"]), "left": left, "halted": halted}

    def on_first_version(self, item) -> bool:
        """After a refusal the shot must be back where it was, else stop everything."""
        uid = item.GetUniqueId()
        return not any(e["uid"] == uid for e in self.batch["items"])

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
            raise Refused("ShotMatch n'a pas proposé de découpage.")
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
    p.add_argument("do", choices=("preview", "apply", "hero", "check", "map"))
    p.add_argument("--timeline", required=True)
    p.add_argument("--folder", required=True)
    p.add_argument("--scene", default="")
    p.add_argument("--ids")
    p.add_argument("--frames", type=Path)
    p.add_argument("--recapture", action="store_true")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    threading.Thread(target=wait_for_stop, daemon=True).start()
    warnings.filterwarnings("ignore")
    try:
        import shot_match as sm
        from resolve_watch import connect
    except ImportError as e:
        send({"error": f"Il manque un module Python : {e.name}. ShotMatch a besoin de numpy, tifffile, "
                       "pillow et mediapipe."})
        return 2
    try:
        resolve = connect()
        if not resolve:
            raise Refused("Resolve est fermé.")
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
    except (Refused, sm.Stop) as e:
        send({"error": str(e)})
    except Exception as e:
        send({"error": f"{type(e).__name__} : {e}. Vérifie dans Resolve ce qui a été fait."})
    finally:
        shutil.rmtree(Path(args.folder) / "stills", ignore_errors=True)
        shutil.rmtree(Path(args.folder + ".new"), ignore_errors=True)
    return 2


if __name__ == "__main__":
    sys.exit(main())
