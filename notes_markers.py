#!/usr/bin/env python3
"""A client's timecoded notes, pasted as text, to an EDL of markers for Resolve.

    python notes_markers.py notes.txt --fps 23.976 --name PROJECT_v2_Notes_Client
    python notes_markers.py - --fps 29.97df --name ...          reads the notes on standard input

A note starts with its timecode : 03:31, 03.31, 01:03:31, 01:00:03:12, or a range (03:31 à 04:11).
Three numbers are hours, minutes, seconds. Notes counted from zero are moved to --start.
Resolve : Timelines > Import > Timeline Markers from EDL. Standard library only.

Exit code: 0 = every note became a marker, 2 = the notes could not be read safely.
"""
from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

RATES = {"23.976": (24, False), "24": (24, False), "25": (25, False), "29.97": (30, False),
         "29.97df": (30, True), "30": (30, False), "50": (50, False), "60": (60, False)}
TC = r"\d{1,2}:\d\d(?::\d\d(?:[:;]\d\d)?)?|\d{1,3}\.\d\d"
LEAD = r"(?:>\s*)*(?:\d{1,3}[.)]\s+)?(?:[-*•–]\s*)?(?:(?:TC|à|a|at|@)\s*:?\s*)?[\[(]?"
NOTE = re.compile(rf"^\s*{LEAD}(?P<a>{TC})(?![\d:;%])[\])]?"
                  rf"(?:\s*(?:à|a|au|to|-|–|—|>|→)\s*[\[(]?(?P<b>{TC})(?![\d:;%])[\])]?)?"
                  r"\s*[-–—:,|]*\s*(?P<text>.*)$", re.I)
INSIDE = re.compile(r"(?<![\d:.])\d{1,2}:\d\d(?::\d\d)?(?![\d:])")
# first match wins : a mistake matters more than its color, a hue more than its level
COLORS = [("Red", r"erreur|oubli|manqu\w*\s+\w+\s+plan|mauvais plan|blast|glitch|wrong|missing|error|mistake"),
          ("Cyan", r"couleur|teinte|peau|dominante|vignett|satur|chaud|froid|vert|bleu|rouge|jaune|"
                   r"magenta|orang|colou?r|skin|hue|warm|cool|green|blue|\bred\b|yellow|tint"),
          ("Yellow", r"noir|sombre|clair|lumi|lumin|contrast|expos|blanc|ombre|écras|cram|"
                     r"dark|bright|black|white|shadow|highlight|crush")]


def to_frames(h: int, m: int, s: int, f: int, base: int, drop: bool) -> int:
    n = (3600 * h + 60 * m + s) * base + f
    if drop:
        minutes = 60 * h + m
        n -= 2 * (minutes - minutes // 10)
    return n


def to_tc(n: int, base: int, drop: bool) -> str:
    if drop:
        tens, rest = divmod(n, 17982)
        n += 18 * tens + (2 * ((rest - 2) // 1798) if rest > 2 else 0)
    s = n // base
    return f"{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}{';' if drop else ':'}{n % base:02}"


def read_tc(text: str, base: int, drop: bool) -> int:
    p = [int(x) for x in re.split(r"[:;.]", text)]
    h, m, s, f = (0, *p, 0) if len(p) == 2 else (*p, 0) if len(p) == 3 else p
    if s > 59 or (len(p) > 2 and m > 59) or f >= base:
        raise ValueError(f"{text} is not a possible timecode")
    if drop and s == 0 and f < 2 and m % 10:
        if len(p) == 4:
            raise ValueError(f"{text} does not exist in drop-frame")
        f = 2                                   # the first frame of that minute
    return to_frames(h, m, s, f, base, drop)


def clean(text: str) -> str:
    text = re.sub(r"\s*[—–]\s*", ", ", text.replace("|", "/"))
    return re.sub(r"\s+", " ", text).strip()


def parse(text: str, base: int, drop: bool) -> list[dict]:
    """Notes in the order given. A line without a timecode continues the note just above it,
    or stands as a general note after an empty line."""
    notes: list[dict] = []
    joined = False
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            # a timecode alone on its line keeps waiting for its text
            joined = bool(notes) and joined and not notes[-1]["text"]
            continue
        m = NOTE.match(line)
        if m:
            try:
                a = read_tc(m["a"], base, drop)
                b = read_tc(m["b"], base, drop) if m["b"] else None
            except ValueError as e:
                raise ValueError(f"line {n} : {e}") from None
            if b is not None and b <= a:
                raise ValueError(f"line {n} : the range ends before it starts")
            notes.append({"a": a, "b": b, "text": m["text"], "line": n})
        elif joined:
            notes[-1]["text"] += " " + line.strip()
        else:
            notes.append({"a": None, "b": None, "text": line.strip(), "line": n})
        joined = True
    for x in notes:
        x["text"] = clean(x["text"])
        if not x["text"]:
            raise ValueError(f"line {x['line']} : a timecode without a note")
        x["color"] = "Green" if x["a"] is None else next(
            (c for c, words in COLORS if re.search(rf"\b(?:{words})", x["text"], re.I)), "Purple")
    return notes


def place(notes: list[dict], start: int) -> bool:
    """Move notes counted from zero to the start of the timeline. One rule for the whole list."""
    timed = [x for x in notes if x["a"] is not None]
    early = [x for x in timed if x["a"] < start]
    if early and len(early) < len(timed):
        raise ValueError("some notes are before the timeline start and some after it. "
                         "Give --counted zero or --counted timeline")
    return bool(early)


def build(text: str, rate: str, start_tc: str, counted: str = "auto") -> tuple[list[dict], bool]:
    """The notes in timeline order, each with its frame `at` and its `length`."""
    base, drop = RATES[rate]
    if not re.fullmatch(r"\d\d:\d\d:\d\d[:;]\d\d", start_tc):
        raise ValueError("--start must look like 01:00:00:00")
    start = read_tc(start_tc, base, drop)
    notes = parse(text, base, drop)
    if not any(x["a"] is not None for x in notes):
        raise ValueError("no timecode found at the start of a line")
    moved = place(notes, start) if counted == "auto" else counted == "zero"
    for x in notes:
        x["at"] = start if x["a"] is None else x["a"] + (start if moved else 0)
        x["length"] = x["b"] - x["a"] if x["b"] is not None else 1
        if x["at"] < start:
            raise ValueError(f"line {x['line']} : before the start of the timeline")
        x["frame"] = x["at"] - start
    return sorted(notes, key=lambda x: x["at"]), moved


def edl(notes: list[dict], title: str, base: int, drop: bool) -> str:
    out = [f"TITLE: {title}", "FCM: DROP FRAME" if drop else "FCM: NON-DROP FRAME", ""]
    for n, x in enumerate(notes, 1):
        a, b = to_tc(x["at"], base, drop), to_tc(x["at"] + x["length"], base, drop)
        out += [f"{n:03}  001      V     C        {a} {b} {a} {b}  ",
                f" |C:ResolveColor{x['color']} |M:{x['text']} |D:{x['length']}", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Client notes to an EDL of Resolve markers.")
    ap.add_argument("notes", help="text file, or - for standard input")
    ap.add_argument("--fps", required=True, choices=RATES)
    ap.add_argument("--start", default="01:00:00:00", help="first timecode of the timeline")
    ap.add_argument("--counted", choices=["auto", "zero", "timeline"], default="auto")
    ap.add_argument("--name", default="", help="name of the files")
    ap.add_argument("--out", type=Path, default=Path("marker_edls"))
    a = ap.parse_args(argv)
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    base, drop = RATES[a.fps]
    try:
        text = sys.stdin.read() if a.notes == "-" else Path(a.notes).read_text("utf-8-sig")
        notes, moved = build(text, a.fps, a.start, a.counted)
        now = datetime.datetime.now()
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", a.name.strip()) or f"Notes_{now:%Y-%m-%d_%H%M%S}"
        path = a.out / f"{name}_markers.edl"
        if path.exists():
            path = a.out / f"{name}_{now:%H%M%S}_markers.edl"
        a.out.mkdir(parents=True, exist_ok=True)
        path.write_text(edl(notes, name, base, drop), encoding="utf-8", newline="\r\n")
        rows = [f"# {name}", "", f"{len(notes)} marker(s), {a.fps} fps, timeline from {a.start}. "
                + ("Notes counted from zero, moved to the start." if moved
                   else "Notes already in timeline timecode."), "",
                "| Timecode | Length | Color | Note |", "|---|---|---|---|"]
        rows += [f"| {to_tc(x['at'], base, drop)} | {x['length']} | {x['color']} | {x['text']} |"
                 for x in notes]
        more = [x for x in notes if INSIDE.search(x["text"])]
        if more:
            rows += ["", "## To check : another timecode inside the note", ""]
            rows += [f"- {to_tc(x['at'], base, drop)} {x['text']}" for x in more]
        report = path.with_suffix(".md")
        report.write_text("\n".join(rows) + "\n", encoding="utf-8")
    except (ValueError, OSError) as e:
        print(f"No EDL written : {e}", file=sys.stderr)
        return 2
    print("\n".join(rows))
    if more:
        print("Result : WARN")
    print(f"Markers : {path.resolve()}")
    print(f"Report : {report.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
