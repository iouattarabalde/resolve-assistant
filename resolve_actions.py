"""What the window may do in Resolve. Each action runs on one click, for the timeline it was made for.

An action gets the Watch of resolve_watch.py, the project, the timeline and its own arguments. It
returns something JSON can hold, or raises Refused with a sentence for the person at the desk.
Only a real True from Resolve counts as success.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

MARK = "color-assistant:"          # customData of the markers we add, so we only remove ours


class Refused(Exception):
    pass


def length(tl) -> int:
    """Read now : the edit may have been trimmed since the reader last looked."""
    return round(tl.GetEndFrame() - tl.GetStartFrame())


# ─── notes ──────────────────────────────────────────────────────

def thumb(w, project, tl, c) -> dict:
    """The picture of the clip under the playhead. Resolve only gives it on the Color page."""
    item = tl.GetCurrentVideoItem()
    if not item or item.GetUniqueId() != c["uid"]:
        raise Refused("La tête de lecture a bougé.")
    data = tl.GetCurrentClipThumbnailImage() or {}
    if not data.get("data"):
        raise Refused("Pas d'image : ouvre la page Color.")
    return {k: data.get(k) for k in ("width", "height", "format", "data")}


def add_markers(w, project, tl, c) -> dict:
    """Add markers. One marker fits per frame : a taken frame moves the note to the next free one."""
    if c["base"] != w.fps[0] or bool(c["drop"]) != w.fps[1]:
        raise Refused("La cadence choisie n'est pas celle de la timeline.")
    if c["start"] != w.start:
        raise Refused(f"La timeline commence à {w.tc(0)}. Corrige « Début de la timeline ».")
    total = length(tl)
    late = [m for m in c["markers"] if m["frame"] >= total]
    if late:
        raise Refused(f"{len(late)} note(s) après la fin de la timeline, à partir de "
                      f"{w.tc(late[0]['frame'])}. Rien n'a été ajouté.")
    taken = {round(f) for f in tl.GetMarkers() or {}}
    added, moved, failed = 0, 0, []
    for m in c["markers"]:
        frame = m["frame"]
        while frame in taken:
            frame += 1
        if frame >= total or tl.AddMarker(frame, m["color"], m["text"], "", m["length"],
                                             MARK + c["token"]) is not True:
            failed.append(w.tc(m["frame"]))
            continue
        taken.add(frame)
        added += 1
        moved += frame != m["frame"]
    return {"added": added, "moved": moved, "failed": failed}


def remove_markers(w, project, tl, c) -> dict:
    """Take back one batch of add_markers, and nothing else."""
    ours = [round(f) for f, m in (tl.GetMarkers() or {}).items()
            if m.get("customData") == MARK + c["token"]]
    return {"removed": sum(tl.DeleteMarkerAtFrame(f) is True for f in ours), "found": len(ours)}


# ─── clips ──────────────────────────────────────────────────────

def text(value) -> str:
    return str(value).strip() if value not in (None, "") else ""


def about(media) -> dict:
    """What a media says about itself. Camera fields are metadata, often empty."""
    if not media:
        return {}
    p, m = media.GetClipProperty() or {}, media.GetMetadata() or {}
    camera = " ".join(t for t in (text(m.get("Camera Manufacturer")), text(m.get("Camera Type"))) if t)
    status = text(p.get("Online Status"))
    return {"reel": text(p.get("Reel Name")), "codec": text(p.get("Video Codec")),
            "resolution": text(p.get("Resolution")), "fps": text(p.get("FPS")),
            "bits": text(p.get("Bit Depth")), "camera": camera or text(m.get("Camera #")),
            "offline": bool(status) and status != "Online"}


def read(item, what: str):
    if what == "color":
        return item.GetClipColor() or ""
    if what == "flag":
        return sorted(item.GetFlagList() or [])
    if what == "enabled":
        return bool(item.GetClipEnabled())
    group = item.GetColorGroup()
    return group.GetName() if group else ""


def write(item, what: str, value, groups: dict) -> bool:
    """Set a value, and trust what Resolve then says rather than what the call answered."""
    if what == "color":
        item.SetClipColor(value) if value else item.ClearClipColor()
    elif what == "flag":
        now = set(item.GetFlagList() or [])
        for color in now - set(value):
            item.ClearFlags(color)
        for color in set(value) - now:
            item.AddFlag(color)
    elif what == "enabled":
        item.SetClipEnabled(value)
    elif value:
        item.AssignToColorGroup(groups[value])
    else:
        item.RemoveFromColorGroup()
    return read(item, what) == value


def progress(w, n: int, total: int) -> None:
    if n % 25 == 0:
        w.send({"progress": [n, total]})


def list_clips(w, project, tl, c) -> list[dict]:
    known, out = {}, []
    for n, (uid, item) in enumerate(w.items.items()):
        progress(w, n, len(w.items))
        clip = w.clips[uid]
        if clip["media"] not in known:
            known[clip["media"]] = about(item.GetMediaPoolItem())
        out.append({"uid": uid, "name": clip["name"], "track": clip["track"], "a": clip["a"],
                    "b": clip["b"], "tc": w.tc(clip["a"]), **known[clip["media"]],
                    **{what: read(item, what) for what in ("color", "flag", "enabled", "group")}})
    return sorted(out, key=lambda x: (x["a"], x["track"]))


def apply(w, project, tl, c) -> dict:
    """One change on many clips : color, flag, enabled or group. `undo` holds what it replaced."""
    what, plan, failed, same, skipped = c["what"], [], [], 0, 0
    for job in c["jobs"]:
        for uid in job["uids"]:
            item = w.items.get(uid)
            if not item:
                failed.append("?")
                continue
            before = read(item, what)
            value = job["value"]
            if what == "flag":
                value = [value] if c.get("replace") and value else sorted({*before, value}) if value else []
            if before == value:
                same += 1
            elif what == "group" and before and value and not c.get("regroup"):
                skipped += 1                     # another group means another Pre-Clip and Post-Clip
            else:
                plan.append((uid, item, before, value))
    groups = {}
    if what == "group":
        groups = {g.GetName(): g for g in project.GetColorGroupsList() or []}
        for name in sorted({value for *_, value in plan if value} - set(groups)):
            groups[name] = project.AddColorGroup(name)
            if not groups[name]:
                raise Refused(f"Resolve n'a pas créé le groupe {name}. Aucun plan n'a changé.")
    undo = []
    for n, (uid, item, before, value) in enumerate(plan):
        progress(w, n, len(plan))
        try:
            ok = write(item, what, value, groups)
        except Exception:
            ok = False
        if ok:
            undo.append({"uid": uid, "before": before, "after": value})
        else:
            failed.append(w.tc(w.clips[uid]["a"]))
    return {"done": len(undo), "same": same, "skipped": skipped, "failed": failed,
            "undo": {"what": what, "items": undo}}


def undo(w, project, tl, c) -> dict:
    """Put back what `apply` replaced. A clip changed since then is left as it is."""
    what, back, changed, failed = c["what"], 0, 0, []
    groups = ({g.GetName(): g for g in project.GetColorGroupsList() or []} if what == "group" else {})
    for n, x in enumerate(c["items"]):
        progress(w, n, len(c["items"]))
        item = w.items.get(x["uid"])
        now = read(item, what) if item else None
        if now == x["before"]:
            back += 1                            # a flag can come off with another use of the media
        elif now != x["after"]:
            changed += 1
        elif what == "group" and x["before"] and x["before"] not in groups:
            failed.append(w.tc(w.clips[x["uid"]]["a"]))
        elif write(item, what, x["before"], groups):
            back += 1
        else:
            failed.append(w.tc(w.clips[x["uid"]]["a"]))
    return {"done": back, "changed": changed, "failed": failed}


# ─── scenes ─────────────────────────────────────────────────────
# The names shot_match.py uses. It is not imported here : it brings numpy with it.

LINEAR = (3, "Linear")
HERO, HERO_DATA = "Hero", "shot_match_hero"


def hero_of(item) -> str:
    """"ours", "hand" for a marker named Hero that someone placed, or nothing."""
    found = [m or {} for m in (item.GetMarkers() or {}).values()
             if text((m or {}).get("name")).casefold().startswith(HERO.casefold())]
    if not found:
        return ""
    return "ours" if all(m.get("customData") == HERO_DATA for m in found) else "hand"


def list_scenes(w, project, tl, c) -> list[dict]:
    """The clips of the enabled tracks, with what ShotMatch goes by."""
    out, on = [], {}
    for n, (uid, item) in enumerate(w.items.items()):
        progress(w, n, len(w.items))
        clip = w.clips[uid]
        track = clip["track"]
        if track not in on:
            on[track] = bool(tl.GetIsTrackEnabled("video", track))
        if not on[track]:
            continue
        graph = item.GetNodeGraph(LINEAR[0]) if layers(project) >= LINEAR[0] else None
        linear = bool(graph) and sum(label == LINEAR[1] for _, label in nodes_in(graph)) == 1
        out.append({"uid": uid, "name": clip["name"], "a": clip["a"], "tc": w.tc(clip["a"]),
                    "flag": read(item, "flag"), "linear": linear, "hero": hero_of(item)})
    return sorted(out, key=lambda x: x["a"])


def set_hero(w, project, tl, c) -> dict:
    """One hero in the scene. Only markers of ours are moved."""
    item = w.items.get(c["uid"])
    if not item:
        raise Refused("Ce plan n'est plus dans la timeline.")
    others = [w.items[u] for u in c["scene"] if u in w.items and u != c["uid"]]
    by_hand = [i.GetName() for i in others if hero_of(i) == "hand"]
    if by_hand:
        raise Refused(f"{by_hand[0]} a déjà un marqueur « Hero » posé à la main. Retire-le dans Resolve.")
    if not hero_of(item):
        taken = {round(f) for f in item.GetMarkers() or {}}
        middle = round(item.GetEnd() - item.GetStart()) // 2
        at = next(f for f in range(middle, middle + len(taken) + 1) if f not in taken)
        item.AddMarker(at, "Cream", HERO, "", 1, HERO_DATA)
        if not hero_of(item):
            raise Refused("Resolve n'a pas posé le marqueur du héros.")
    for other in others:
        while other.DeleteMarkerByCustomData(HERO_DATA) is True:
            pass
    left = [i.GetName() for i in others if hero_of(i)]
    if left:
        raise Refused(f"{left[0]} porte aussi le marqueur « Hero », sans doute parce que c'est le même média.")
    return {"name": item.GetName()}


def pictures(w, project, tl, c) -> dict:
    """Small pictures of a few clips, as graded, without moving the playhead."""
    out = {}
    for uid in c["uids"]:
        item = w.items.get(uid)
        export = getattr(item, "ExportFrame", None) if item else None
        got = (export(round(item.GetEnd() - item.GetStart()) // 2,
                      {"outputType": "encodedString", "encodedImageFormat": "jpg", "maxDimension": 320,
                       "quality": 85}) or {}) if callable(export) else {}
        out[uid] = got.get("data") if got.get("success") else None
    return out


def load_versions(w, project, tl, c) -> dict:
    """Back to the version each shot had before ShotMatch. Deletes nothing."""
    done, changed, failed = [], 0, []
    for n, x in enumerate(c["items"]):
        progress(w, n, len(c["items"]))
        item = w.items.get(x["uid"])
        now = (item.GetCurrentVersion() or {}) if item else {}
        if now.get("versionType") != 0 or now.get("versionName") != x["after"]:
            changed += 1
            continue
        item.LoadVersionByName(x["before"], 0)
        if (item.GetCurrentVersion() or {}).get("versionName") == x["before"]:
            done.append(x["uid"])
        else:
            failed.append(item.GetName())
    return {"done": done, "changed": changed, "failed": failed}


# ─── nodes ──────────────────────────────────────────────────────
# A graph is named by its key : clip|uid|layer, pre|group, post|group or timeline.

def layers(project) -> int:
    try:
        return max(1, int(project.GetSetting("nodeStackLayers") or 1))
    except (TypeError, ValueError):
        return 1


def clip_graphs(project, uid: str, item):
    for layer in range(1, layers(project) + 1):
        if graph := item.GetNodeGraph(layer):
            yield f"clip|{uid}|{layer}", graph


def graphs(w, project, tl, where: str, scope: str):
    """The graphs a switch looks in. scope is "current", the clip under the playhead, or "all"."""
    if where == "timeline":
        if graph := tl.GetNodeGraph():
            yield "timeline", graph
        return
    if scope == "current":
        item = tl.GetCurrentVideoItem()
        if not item:
            raise Refused("Aucun plan sous la tête de lecture.")
        if where == "clip":
            yield from clip_graphs(project, item.GetUniqueId(), item)
            return
        group = item.GetColorGroup()
        if not group:
            raise Refused("Ce plan n'est dans aucun groupe.")
        found = [group]
    elif where == "clip":
        for n, (uid, item) in enumerate(w.items.items()):
            progress(w, n, len(w.items))
            yield from clip_graphs(project, uid, item)
        return
    else:
        found = [g for g in project.GetColorGroupsList() or [] if g.GetClipsInTimeline(tl)]
    for g in found:
        if graph := g.GetPreClipNodeGraph() if where == "pre" else g.GetPostClipNodeGraph():
            yield f"{where}|{g.GetName()}", graph


def nodes_in(graph):
    for i in range(1, (graph.GetNumNodes() or 0) + 1):
        yield i, text(graph.GetNodeLabel(i))


def list_nodes(w, project, tl, c) -> list[dict]:
    """Every node that acts on the clip under the playhead, from the clip to the timeline."""
    out = []
    for where in ("pre", "clip", "post", "timeline"):
        try:
            for key, graph in graphs(w, project, tl, where, "current"):
                out += [{"where": where, "key": key, "index": i, "label": label,
                         "on": graph.GetNodeEnabled(i) is True,
                         "tools": [str(t) for t in graph.GetToolsInNode(i) or []]}
                        for i, label in nodes_in(graph)]
        except Refused:
            pass                                 # no clip, or no group : the other graphs still count
    return out


class Journal:
    """The nodes a switch turned off, on disk before the first one goes dark.

    Without it a crash would leave nodes off with nothing to say which, and turning back on would
    also light the nodes that were meant to stay off.
    """

    def __init__(self, path: str, timeline: str):
        self.path, self.timeline = Path(path), timeline
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
            self.mine = [tuple(x) for x in self.data.get(timeline, [])]
        except (OSError, ValueError, AttributeError, TypeError):
            raise Refused(f"Je ne peux pas lire {self.path}. Je ne touche à aucun node.") from None

    def save(self, entries) -> None:
        self.mine = sorted(set(entries))
        data = {**self.data, self.timeline: [list(x) for x in self.mine]}
        if not self.mine:
            del data[self.timeline]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            raise Refused(f"Je ne peux pas écrire {self.path}.") from None
        self.data = data


def turn_on(journal: Journal, entries, found: dict) -> tuple[int, int]:
    """Light the recorded nodes again. Returns how many are on, and how many could not be."""
    lit = []
    for entry in entries:
        key, index, label = entry
        graph = found.get(key)
        same = graph and dict(nodes_in(graph)).get(index) == label
        if same and (graph.GetNodeEnabled(index) is True or graph.SetNodeEnabled(index, True) is True
                     and graph.GetNodeEnabled(index) is True):
            lit.append(entry)
    journal.save(set(journal.mine) - set(lit))
    return len(lit), len(entries) - len(lit)


def switch(w, project, tl, c) -> dict:
    """Turn the nodes with this label off, or back on. Only what it turned off comes back on."""
    name, scope = c["label"].strip().casefold(), c["scope"]
    journal = Journal(c["journal"], tl.GetUniqueId())
    found, hits = {}, []
    for key, graph in graphs(w, project, tl, c["where"], scope):
        found[key] = graph
        hits += [(key, i, label) for i, label in nodes_in(graph) if label.casefold() == name]
    mine = [x for x in journal.mine if x[0] in found and x[2].casefold() == name]
    lit = [x for x in hits if found[x[0]].GetNodeEnabled(x[1]) is True]
    if not hits and not mine:
        raise Refused(f"Aucun node « {c['label']} » ici.")
    places = len({x[0].rsplit("|", 1)[0] if x[0].startswith("clip") else x[0]
                  for x in mine or lit or hits})
    if not mine and not lit and scope == "all" and len(hits) > 1:
        raise Refused(f"Les {len(hits)} nodes « {c['label']} » sont déjà éteints, et pas par "
                      "Color Assistant. Je n'y touche pas.")
    result = {"on": not (lit and not mine), "nodes": len(mine or lit or hits), "places": places,
              "failed": 0}
    if c.get("dry"):
        return result
    if mine:
        result["nodes"], result["failed"] = turn_on(journal, mine, found)
    elif lit:
        journal.save([*journal.mine, *lit])      # first the trace, then the change
        dark = []
        for n, (key, i, label) in enumerate(lit):
            progress(w, n, len(lit))
            found[key].SetNodeEnabled(i, False)
            if found[key].GetNodeEnabled(i) is not True:
                dark.append((key, i, label))
        journal.save(set(journal.mine) - (set(lit) - set(dark)))
        result.update(nodes=len(dark), failed=len(lit) - len(dark))
    else:
        done = sum(found[key].SetNodeEnabled(i, True) is True for key, i, _ in hits)
        result.update(nodes=done, failed=len(hits) - done)
    return result


def graph_of(w, project, tl, key: str):
    kind, _, rest = key.partition("|")
    if kind == "timeline":
        return tl.GetNodeGraph()
    if kind == "clip":
        uid, _, layer = rest.rpartition("|")
        item = w.items.get(uid)
        return item.GetNodeGraph(int(layer)) if item else None
    group = next((g for g in project.GetColorGroupsList() or [] if g.GetName() == rest), None)
    if not group:
        return None
    return group.GetPreClipNodeGraph() if kind == "pre" else group.GetPostClipNodeGraph()


def pending(w, project, tl, c) -> dict:
    """What the switches left off in this timeline. A node lit by hand since then is forgotten."""
    journal = Journal(c["journal"], tl.GetUniqueId())
    off, lost, seen = [], [], []
    for entry in journal.mine:
        key, index, label = entry
        graph = graph_of(w, project, tl, key)
        if not graph or dict(nodes_in(graph)).get(index) != label:
            lost.append(entry)
        elif graph.GetNodeEnabled(index) is True:
            seen.append(entry)
        else:
            off.append(entry)
    if c.get("restore"):
        done, failed = turn_on(journal, off, {e[0]: graph_of(w, project, tl, e[0]) for e in off})
        return {"done": done, "failed": failed}
    if c.get("forget"):
        journal.save(set(off))
        return {"done": len(lost), "failed": 0}
    if seen:
        journal.save(set(off) | set(lost))
    return {"off": [name_place(w, *e) for e in off], "lost": [name_place(w, *e) for e in lost]}


def name_place(w, key: str, index: int, label: str) -> dict:
    kind, _, rest = key.partition("|")
    out = {"label": label, "frame": None}
    if kind == "timeline":
        return {**out, "where": "Timeline"}
    if kind == "clip":
        uid, _, layer = rest.rpartition("|")
        clip = w.clips.get(uid)
        return {**out, "where": f"{clip['name']}, couche {layer}" if clip else "Plan retiré du montage",
                "frame": clip["a"] if clip else None}
    return {**out, "where": f"Groupe {rest}, {'Pre-Clip' if kind == 'pre' else 'Post-Clip'}"}


def plain(value: str) -> str:
    return "".join(c for c in value.casefold() if c.isalnum())


def check(w, project, tl, c) -> dict:
    """Read every node of the timeline for tools that must not reach a render. Changes nothing."""
    words = [plain(x) for x in c["words"] if plain(x)]
    lit, count = [], 0
    for where in ("timeline", "pre", "post", "clip"):
        for key, graph in graphs(w, project, tl, where, "all"):
            for i, label in nodes_in(graph):
                count += 1
                tools = [text(t) for t in graph.GetToolsInNode(i) or []]
                hit = next((x for x in (label, *tools) if any(word in plain(x) for word in words)), None)
                if hit and graph.GetNodeEnabled(i) is True:
                    lit.append(name_place(w, key, i, hit))
    return {"lit": lit, "nodes": count, **pending(w, project, tl, {"journal": c["journal"]})}


# ─── renders ────────────────────────────────────────────────────

def render_info(w, project, tl, c) -> dict:
    """What the page needs to plan : presets, markers with name and note apart, what is queued."""
    return {"length": length(tl), "presets": sorted(project.GetRenderPresetList() or [], key=str.casefold),
            "markers": [{"frame": round(f), "tc": w.tc(round(f)), "name": text(m.get("name")),
                         "note": text(m.get("note")), "color": m.get("color", ""),
                         "duration": max(1, round(m.get("duration") or 1))}
                        for f, m in sorted((tl.GetMarkers() or {}).items())],
            "queue": [[text(j.get("TargetDir")), text(j.get("OutputFilename"))]
                      for j in project.GetRenderJobList() or []]}


def single_clip(project) -> bool:
    """Resolve can take a moment to accept the render mode, so read it back."""
    for _ in range(4):
        project.SetCurrentRenderMode(1)
        if project.GetCurrentRenderMode() == 1:
            return True
        time.sleep(0.3)
    return False


def remove_jobs(w, project, tl, c) -> dict:
    there = {j.get("JobId") for j in project.GetRenderJobList() or []}
    ours = [i for i in c["ids"] if i in there]
    return {"done": sum(project.DeleteRenderJob(i) is True for i in ours), "found": len(ours)}


def add_jobs(w, project, tl, c) -> dict:
    """Add renders to the queue, all or none. Never starts them."""
    if any(j["frame"] + j["frames"] > length(tl) for j in c["jobs"]):
        raise Refused("La timeline est plus courte qu'avant. Rien n'a été ajouté, actualise.")
    first = round(tl.GetStartFrame())
    if project.LoadRenderPreset(c["preset"]) is not True:
        raise Refused(f"Resolve n'a pas chargé le préréglage {c['preset']}. Rien n'a été ajouté.")
    if not single_clip(project):
        raise Refused("Resolve n'est pas passé en mode « Single clip ». Rien n'a été ajouté.")
    ids, why = [], ""
    for n, job in enumerate(c["jobs"]):
        progress(w, n, len(c["jobs"]))
        start, end = first + job["frame"], first + job["frame"] + job["frames"] - 1
        try:
            if project.SetRenderSettings({"SelectAllFrames": False, "MarkIn": start, "MarkOut": end,
                                          "TargetDir": c["folder"], "CustomName": job["name"]}) is not True:
                why = "réglages refusés"
                break
            uid = project.AddRenderJob()
        except Exception as e:
            why = type(e).__name__
            break
        if not uid:
            why = "ajout refusé"
            break
        ids.append(uid)
        made = next((j for j in project.GetRenderJobList() or [] if j.get("JobId") == uid), {})
        if (made.get("MarkIn"), made.get("MarkOut")) != (start, end):
            why = f"marques {made.get('MarkIn')} à {made.get('MarkOut')} au lieu de {start} à {end}"
            break
    if why:
        gone = remove_jobs(w, project, tl, {"ids": ids})
        left = len(ids) - gone["done"]
        raise Refused(f"« {c['jobs'][n]['name']} » : {why}. "
                      + (f"{left} rendu(s) restent dans la file, à retirer à la main." if left
                         else "La file est comme avant."))
    return {"ids": ids}


ACTIONS = {f.__name__: f for f in (thumb, add_markers, remove_markers, list_clips, apply, undo,
                                   list_scenes, set_hero, pictures, load_versions,
                                   list_nodes, switch, pending, check, render_info, add_jobs,
                                   remove_jobs)}
