"""File names and lengths for renders made from markers. No Qt and no Resolve here."""
from __future__ import annotations

import re

TOKENS = {"{num}": "Number", "{name}": "Marker name", "{note}": "Note", "{tc}": "Timecode",
          "{frames}": "Length in frames", "{timeline}": "Timeline"}
IN_QUEUE = "already queued"
RESERVED = {"con", "prn", "aux", "nul", *(f"{p}{n}" for p in ("com", "lpt") for n in range(1, 10))}


def clean(name: str) -> str:
    """A name Windows accepts. A dot could be read as the start of an extension."""
    name = re.sub(r"\s+", " ", name.replace(".", "_"))
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", name)
    return name.strip(" -_")


def note_frames(note: str) -> int | None:
    """A length written in the note : « 48 », « 48 f », « 48 frames ». Nothing else counts."""
    m = re.fullmatch(r"\s*(\d+)\s*(?:f|fr|frames?|images?)?\s*", note, re.IGNORECASE)
    return int(m[1]) if m and int(m[1]) else None


def plan(markers: list[dict], length: int, options: dict, taken: set[str],
         queued: set[str] = frozenset()) -> list[dict]:
    """One line per render : frame, frames, name, and `stop` or `warn` when something is off.

    `taken` holds the names already in the folder, `queued` those in the queue, in lower case.
    """
    word, color = options["search"].casefold().strip(), options["color"]
    found = [m for m in sorted(markers, key=lambda m: m["frame"])
             if (not color or m["color"] == color) and word in f"{m['name']} {m['note']}".casefold()]
    found = found[options["skip"]:]
    if options["limit"]:
        found = found[:options["limit"]]
    out = []
    for n, m in enumerate(found):
        stop = warn = ""
        frames = {"marker": m["duration"], "note": note_frames(m["note"]),
                  "fixed": options["frames"]}[options["length"]]
        if frames is None:
            frames, stop = 0, "the note is not a number of frames"
        elif frames == 1 and options["length"] == "marker":
            warn = "a single frame : the marker has no duration"
        if m["frame"] >= length:
            frames, stop = 0, "after the end of the timeline"
        elif m["frame"] + frames > length:
            frames, warn = length - m["frame"], "cut at the end of the timeline"
        parts = {"{num}": str(options["start"] + n * options["step"]).zfill(options["pad"]),
                 "{name}": m["name"], "{nom}": m["name"], "{note}": m["note"], "{tc}": re.sub("[:;]", "-", m["tc"]),
                 "{frames}": str(frames), "{duree}": str(frames), "{timeline}": options["timeline"]}
        name = clean(re.sub(r"\{\w+\}", lambda t: parts.get(t[0], t[0]), options["name"]))
        if not name or name.casefold() in RESERVED:
            stop = "empty name, or one Windows refuses"
        elif len(name) > 180:
            stop = "name too long"
        out.append({"frame": m["frame"], "tc": m["tc"], "frames": frames, "name": name,
                    "stop": stop, "warn": warn})
    seen: dict[str, int] = {}
    for x in out:
        seen[x["name"].casefold()] = seen.get(x["name"].casefold(), 0) + 1
    for x in out:
        if not x["stop"] and seen[x["name"].casefold()] > 1:
            x["stop"] = "duplicate name"
        elif not x["stop"] and x["name"].casefold() in taken:
            x["stop"] = "already exists in the folder"
        elif not x["stop"] and x["name"].casefold() in queued:
            x["stop"] = IN_QUEUE
    return out
