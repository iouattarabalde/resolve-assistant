"""What the window may do in Resolve. Each action runs on one click, for the timeline it was made for.

An action gets the Watch of resolve_watch.py, the project, the timeline and its own arguments. It
returns something JSON can hold, or raises Refused with a sentence for the person at the desk.
Only a real True from Resolve counts as success.
"""
from __future__ import annotations

MARK = "color-assistant:"          # customData of the markers we add, so we only remove ours


class Refused(Exception):
    pass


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
    late = [m for m in c["markers"] if m["frame"] >= w.length]
    if late:
        raise Refused(f"{len(late)} note(s) après la fin de la timeline, à partir de "
                      f"{w.tc(late[0]['frame'])}. Rien n'a été ajouté.")
    taken = {round(f) for f in tl.GetMarkers() or {}}
    added, moved, failed = 0, 0, []
    for m in c["markers"]:
        frame = m["frame"]
        while frame in taken:
            frame += 1
        if frame >= w.length or tl.AddMarker(frame, m["color"], m["text"], "", m["length"],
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


ACTIONS = {"thumb": thumb, "add_markers": add_markers, "remove_markers": remove_markers}
