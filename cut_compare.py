#!/usr/bin/env python3
"""What changed between two versions of a cut, seen from the grade.

Compares two CMX3600 EDLs and lists the shots to grade, the shots to render again, and the ones
that only moved or got shorter. Read-only on the EDLs. Standard library only.

    python cut_compare.py OLD.edl NEW.edl --fps 23.976 [--handles 24] [--out FOLDER]

It writes a report and, when there is something to do, an EDL of markers for the new timeline
(Resolve : Timelines > Import > Timeline Markers from EDL).

Exit code: 0 = nothing to grade or render, 1 = there is work, 2 = the comparison could not run.
"""
from __future__ import annotations

import argparse
import bisect
import datetime
import sys
from fractions import Fraction
from pathlib import Path

from qc_check import frames_to_tc, read_events, tc_to_frames

RATES = ("23.976", "24", "25", "29.97", "30", "50", "59.94", "60")
GRADE, RENDER, SPEED, MOVED, SAME = "grade", "render", "speed", "moved", "same"
TITLES = {GRADE: "To grade : not in the old cut",
          RENDER: "To render again : longer than the old render with its handles",
          SPEED: "To check : speed changed",
          MOVED: "Moved : same grade, new place",
          "removed": "Removed from the cut"}
COLORS = {GRADE: "Red", RENDER: "Yellow", SPEED: "Purple"}


def load(path: Path, fps: Fraction) -> list[dict]:
    out = []
    unnamed = 0
    for e in read_events(path):
        if not e["track"].startswith(("V", "B")):
            continue
        times = [e[k] for k in ("in", "out", "rec_in", "rec_out")]
        if any(";" in t for t in times):
            raise RuntimeError(f"{path.name} is drop-frame, which this version does not read")
        a, b, ra, rb = (tc_to_frames(t, fps) for t in times)
        if any(int(t[-2:]) >= round(fps) for t in times):
            raise RuntimeError(f"{path.name} has frame numbers above {round(fps) - 1} : wrong --fps")
        if a == b:                 # the outgoing line of a dissolve holds no picture of its own
            continue
        unnamed += not e["named"] and e["name"].upper() == "AX"
        speed = e["speed"]
        if speed is not None and abs(speed - float(fps)) < 0.1:
            speed = None           # an M2 line at normal speed is not a retime
        out.append({"name": e["name"], "key": e["name"].lower(), "in": min(a, b), "out": max(a, b),
                    "rec": ra, "rec_out": rb, "speed": speed})
    if not out:
        raise RuntimeError(f"no video event read in {path.name}")
    if unnamed:
        raise RuntimeError(f"{path.name} : {unnamed} event(s) with reel AX and no clip name. "
                           "Export the EDL again with clip names")
    return sorted(out, key=lambda e: e["rec"])


def in_order(values: list[int]) -> set[int]:
    """Positions of the longest non-decreasing run : these shots kept their order."""
    tails: list[int] = []
    at: list[int] = []
    prev = [-1] * len(values)
    for i, v in enumerate(values):
        k = bisect.bisect_right(tails, v)
        if k == len(tails):
            tails.append(v)
            at.append(i)
        else:
            tails[k], at[k] = v, i
        prev[i] = at[k - 1] if k else -1
    keep, i = set(), at[-1] if at else -1
    while i >= 0:
        keep.add(i)
        i = prev[i]
    return keep


def compare(old: list[dict], new: list[dict], handles: int) -> dict[str, list[dict]]:
    known: dict[str, list[int]] = {}
    for i, e in enumerate(old):
        known.setdefault(e["key"], []).append(i)
    out: dict[str, list[dict]] = {k: [] for k in (GRADE, RENDER, SPEED, MOVED, SAME, "removed")}
    pairs: list[tuple[dict, int]] = []
    for e in new:
        best = None
        for i in known.get(e["key"], []):
            o = old[i]
            if min(e["out"], o["out"]) <= max(e["in"], o["in"]):
                continue                      # no common frame
            over = (max(0, o["in"] - e["in"]), max(0, e["out"] - o["out"]))
            rank = (max(over), abs(i - len(pairs)))
            if best is None or rank < best[0]:
                best = (rank, i, over)
        if best is None:
            e["why"] = "other part of a known clip" if e["key"] in known else "new clip"
            out[GRADE].append(e)
            continue
        _, i, (head, tail) = best
        pairs.append((e, i))
        if max(head, tail) > handles:
            e["why"] = f"+{head} frames at the head, +{tail} at the tail, {handles} available"
            out[RENDER].append(e)
        elif e["speed"] != old[i]["speed"]:
            show = lambda s: "normal" if s is None else f"{s:g} fps"  # noqa: E731
            e["why"] = f"{show(old[i]['speed'])} → {show(e['speed'])}"
            out[SPEED].append(e)
        else:
            e["why"] = ""
            out[SAME].append(e)
    kept = in_order([i for _, i in pairs])
    moved = [e for n, (e, _) in enumerate(pairs) if n not in kept]
    out[MOVED] = [e for e in moved if any(e is s for s in out[SAME])]
    out[SAME] = [e for e in out[SAME] if not any(e is m for m in moved)]
    for o in old:
        if not any(e["key"] == o["key"] and min(e["out"], o["out"]) > max(e["in"], o["in"])
                   for e in new):
            o["why"] = ""
            out["removed"].append(o)
    return out


def report(r: dict, old: Path, new: Path, fps: Fraction, handles: int) -> str:
    seconds = lambda es: sum(e["rec_out"] - e["rec"] for e in es) / float(fps)  # noqa: E731
    out = [f"# {old.stem} → {new.stem}", "",
           f"Handles : {handles} frames · {len(r[SAME])} shot(s) unchanged for the grade", "",
           "| | Shots | Screen time |", "|---|---|---|"]
    for k in (GRADE, RENDER, SPEED, MOVED, "removed"):
        out.append(f"| {TITLES[k]} | {len(r[k])} | {seconds(r[k]):.1f} s |")
    for k in (GRADE, RENDER, SPEED, MOVED, "removed"):
        if r[k]:
            out += ["", f"## {TITLES[k]}", ""]
            where = "old cut" if k == "removed" else "new cut"
            out += [f"- `{frames_to_tc(e['rec'], fps)}` {e['name']}"
                    + (f" : {e['why']}" if e["why"] else "") for e in r[k]]
            out.append(f"\n*Timecodes of the {where}.*")
    return "\n".join(out) + "\n"


def markers(r: dict, title: str, fps: Fraction) -> str:
    out = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    todo = sorted(((e, k) for k in COLORS for e in r[k]), key=lambda x: x[0]["rec"])
    for n, (e, k) in enumerate(todo, 1):
        a, b = frames_to_tc(e["rec"], fps), frames_to_tc(e["rec"] + 1, fps)
        text = f"{k.upper()} {e['name']} : {e['why']}".replace("|", "/").replace("→", "to")
        out += [f"{n:03}  001      V     C        {a} {b} {a} {b}  ",
                f" |C:ResolveColor{COLORS[k]} |M:{text} |D:1", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="What changed between two cuts, seen from the grade.")
    ap.add_argument("old", type=Path)
    ap.add_argument("new", type=Path)
    ap.add_argument("--fps", required=True, choices=RATES, help="timeline frame rate")
    ap.add_argument("--handles", type=int, default=24)
    ap.add_argument("--out", type=Path, default=Path("cut_reports"))
    a = ap.parse_args(argv)
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    try:
        fps = Fraction(a.fps)
        r = compare(load(a.old, fps), load(a.new, fps), a.handles)
        text = report(r, a.old, a.new, fps, a.handles)
        a.out.mkdir(parents=True, exist_ok=True)
        base = a.out / f"CUT_{a.new.stem}_{datetime.datetime.now():%Y-%m-%d_%H%M%S}"
        path = base.with_name(base.name + ".md")
        path.write_text(text, encoding="utf-8")
        work = any(r[k] for k in COLORS)
        print(text)
        print(f"Report : {path.resolve()}")
        if work:
            edl = base.with_name(base.name + "_MARKERS.edl")
            edl.write_text(markers(r, base.name, fps), encoding="utf-8", newline="\r\n")
            print(f"Markers : {edl.resolve()}")
    except (RuntimeError, OSError, ValueError) as e:
        print(f"Comparison could not run : {e}", file=sys.stderr)
        return 2
    return 1 if work else 0


if __name__ == "__main__":
    sys.exit(main())
