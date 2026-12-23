#!/usr/bin/env python3
"""Prep report on a client delivery, before any grading.

Read-only: it never writes into the delivery folder and never touches Resolve.
Needs ffprobe on the PATH. Standard library only.

    python prep_report.py DELIVERY [--edl CUT.edl] [--handles 24]

It lists what arrived, checks it against the cut, and counts what adds conform work.
It gives facts, never hours or a price.

Exit code: 0 = no FAIL, 1 = at least one FAIL, 2 = the report could not run.
"""
from __future__ import annotations

import argparse
import datetime
import re
import shutil
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from qc_check import (FAIL, MEDIA_EXT, ORDER, PASS, SOURCE_EXT, WARN, parse_edl, probe,
                      tc_to_frames)

TIMELINE_EXT = {".edl", ".xml", ".fcpxml", ".aaf", ".drp", ".drt", ".otio"}
SEQUENCE_EXT = {".ari", ".arx", ".dng"}      # one file per frame
RAW_EXT = SOURCE_EXT - MEDIA_EXT             # ffprobe may not read these
REF_RE = re.compile(r"(?<![a-z])(ref|refs|reference|offline)(?![a-z])", re.I)
EVENT_RE = re.compile(r"^(\d{3,})\s+\S+\s+(\S+)\s+([CDWK]\S*)\s", re.I)


def scan(folder: Path) -> dict:
    """Sort the delivery into camera media, frame sequences, references and timelines."""
    found = {"media": [], "sequences": Counter(), "refs": [], "timelines": []}
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        ext = p.suffix.lower()
        if ext in TIMELINE_EXT:
            found["timelines"].append(p)
        elif ext in SEQUENCE_EXT:
            found["sequences"][p.parent] += 1
        elif ext in SOURCE_EXT:
            is_ref = any(REF_RE.search(part) for part in p.relative_to(folder).parts)
            found["refs" if is_ref else "media"].append(p)
    return found


def edl_work(path: Path) -> dict[str, int]:
    """Count the EDL events that need conform work beyond a straight cut."""
    video: set[str] = set()      # a transition is two lines with one event number
    transitions = retimes = 0
    for line in path.read_text(errors="replace").splitlines():
        m = EVENT_RE.match(line.strip())
        if m and m.group(2).upper().startswith(("V", "B")):
            video.add(m.group(1))
            transitions += m.group(3).upper() != "C"
        elif re.match(r"^M2\s", line.strip()):
            retimes += 1
    return {"video events": len(video), "transitions": transitions, "retimes (M2)": retimes}


def label(info: dict) -> str:
    codec = " ".join(str(x) for x in (info["codec"], info["profile"]) if x)
    return f"{codec}, {info['width']}x{info['height']}, {float(info['fps']):.3f} fps"


def check(folder: Path, edl: Path | None, handles: int) -> dict:
    found = scan(folder)
    media = found["media"]
    if not media and not found["sequences"]:
        raise RuntimeError(f"no media found in {folder}")
    with ThreadPoolExecutor(max_workers=4) as pool:
        infos = dict(zip(media, pool.map(probe, media)))

    notes: list[tuple[str, str]] = []
    add = lambda level, text: notes.append((level, text))  # noqa: E731
    rel = lambda p: p.relative_to(folder).as_posix()       # noqa: E731

    groups: dict[str, list[Path]] = defaultdict(list)
    raw: list[Path] = []
    for p, info in infos.items():
        if info and info["frames"] > 0 and info["fps"]:
            groups[label(info)].append(p)
            if not info["timecode"]:
                add(WARN, f"{rel(p)} : no timecode, it can only be conformed by name")
        elif p.suffix.lower() in RAW_EXT:
            raw.append(p)
        else:
            add(FAIL, f"{rel(p)} : unreadable or empty, ask for it again")
    if raw:
        add(WARN, f"{len(raw)} RAW clip(s) ffprobe cannot read : check them in Resolve")

    rates = {float(i["fps"]) for i in infos.values() if i and i["fps"]}
    if len(rates) > 1:
        add(WARN, "mixed frame rates : " + ", ".join(f"{r:.3f}" for r in sorted(rates)))

    by_stem: dict[str, list[Path]] = defaultdict(list)
    for p in media:
        by_stem[p.stem.lower()].append(p)
    for paths in by_stem.values():
        if len(paths) > 1:
            add(WARN, "same clip name twice : " + ", ".join(rel(p) for p in paths))

    if not found["refs"]:
        add(WARN, "no offline reference found (no file or folder named ref, reference or offline)")
    if not found["timelines"] and edl is None:
        add(WARN, "no timeline found (EDL, XML, AAF, DRP)")

    work: dict[str, int] = {}
    if edl is None:
        add(WARN, "no EDL given : missing clips and handles were not checked")
    else:
        cut = parse_edl(edl)
        if not cut:
            raise RuntimeError(f"no events read in {edl}")
        work = edl_work(edl)
        sequences = {d.name.lower() for d in found["sequences"]}
        short = 0
        for name, events in cut.items():
            paths = by_stem.get(name)
            if not paths:
                if name in sequences:
                    add(WARN, f"{name} : frame sequence, handles not checked")
                else:
                    add(FAIL, f"{name} : in the cut, not in the delivery")
                continue
            # Same name twice: accept the copy that covers the cut best.
            known = [i for i in (infos[p] for p in paths) if i and i["timecode"] and i["fps"]]
            if not known:
                add(WARN, f"{name} : handles not checked, no readable timecode")
                continue
            margins = []
            for i in known:
                start = tc_to_frames(i["timecode"], i["fps"])
                margins.append(min(min(tc_to_frames(a, i["fps"]) - start,
                                       start + i["frames"] - tc_to_frames(b, i["fps"]))
                                   for a, b in events))
            margin = max(margins)
            if margin < 0:
                add(FAIL, f"{name} : the cut runs {-margin} frame(s) outside the media")
            elif margin < handles:
                short += 1
                add(WARN, f"{name} : {margin} frame(s) of handle, {handles} expected")
        unused = [s for s in by_stem if s not in cut]
        work["clips with short handles"] = short
        work["clips delivered but not in the cut"] = len(unused)
        if work["transitions"]:
            add(WARN, f"{work['transitions']} transition(s) in the cut, to rebuild or bake")
        if work["retimes (M2)"]:
            add(WARN, f"{work['retimes (M2)']} retime(s) in the cut, to check against the reference")
        if unused:
            add(WARN, f"{len(unused)} clip(s) delivered but not in the cut")

    size = sum(p.stat().st_size for p in media)
    return {"groups": groups, "raw": raw, "sequences": found["sequences"], "refs": found["refs"],
            "timelines": found["timelines"], "notes": notes, "work": work, "size": size,
            "count": len(media),
            "status": max((n[0] for n in notes), key=ORDER.get, default=PASS)}


def render(r: dict, folder: Path, handles: int) -> str:
    rel = lambda p: p.relative_to(folder).as_posix()  # noqa: E731
    out = [f"# Prep report : {folder.name}", "",
           f"Result : **{r['status']}** · {r['count']} clip(s), {r['size'] / 1e9:.1f} GB · "
           f"handles expected : {handles} frames", "", "## What arrived", "",
           "| Format | Clips |", "|---|---|"]
    out += [f"| {k} | {len(v)} |" for k, v in sorted(r["groups"].items(), key=lambda x: -len(x[1]))]
    if r["raw"]:
        out.append(f"| RAW, not read by ffprobe | {len(r['raw'])} |")
    out += [f"| Frame sequence {rel(d)} | {n} frames |" for d, n in r["sequences"].items()]
    out += ["", "Timelines : " + (", ".join(map(rel, r["timelines"])) or "none"), "",
            "References : " + (", ".join(map(rel, r["refs"])) or "none")]
    if r["work"]:
        out += ["", "## Conform load", "", "| Signal | Count |", "|---|---|"]
        out += [f"| {k} | {v} |" for k, v in r["work"].items()]
    for level in (FAIL, WARN):
        lines = [t for lv, t in r["notes"] if lv == level]
        if lines:
            out += ["", f"## {level}", ""] + [f"- {t}" for t in lines]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Prep report on a client delivery (read-only).")
    ap.add_argument("delivery", type=Path)
    ap.add_argument("--edl", type=Path)
    ap.add_argument("--handles", type=int, default=24)
    ap.add_argument("--out", type=Path, default=Path("prep_reports"))
    a = ap.parse_args(argv)
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    try:
        if shutil.which("ffprobe") is None:
            raise RuntimeError("ffprobe is not on the PATH")
        folder = a.delivery.resolve()
        if not folder.is_dir():
            raise RuntimeError(f"not a folder : {a.delivery}")
        out = a.out.resolve()
        if out == folder or folder in out.parents:
            raise RuntimeError("the report folder is inside the delivery, choose another --out")
        result = check(folder, a.edl, a.handles)
        text = render(result, folder, a.handles)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"PREP_{folder.name}_{datetime.datetime.now():%Y-%m-%d_%H%M%S}.md"
        path.write_text(text, encoding="utf-8")
    except (RuntimeError, OSError, ValueError) as e:
        print(f"Prep report could not run : {e}", file=sys.stderr)
        return 2
    print(text)
    print(f"Report : {path}")
    return 1 if result["status"] == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
