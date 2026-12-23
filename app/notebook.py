"""The notes written in the window and the ticks, in one local file. No Qt here.

A note is tied to its media and source frame, not to a timecode : it follows its shot when the
cut changes. Notes written here are stored in full. Resolve's own markers are not : their ticks
are kept as hashes.
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import os
import uuid
from pathlib import Path

STEPS = 20


def media_key(media: str | None, name: str) -> str:
    return media or f"name:{name}"


def source_frame(clip: dict, frame: int) -> int:
    """Timeline frame to source frame, at the clip's own constant speed."""
    span = max(1, clip["b"] - clip["a"])
    return clip["src_a"] + round((frame - clip["a"]) * (clip["src_b"] - clip["src_a"]) / span)


def find(places: list, key: str, src: int, near: int = 0) -> int | None:
    """Where that source frame is in the timeline now : the closest to `near` if used twice."""
    found = []
    for media, name, src_a, src_b, a, b in places:
        if media_key(media, name) != key:
            continue
        if src_a == src_b:                       # a title or a still : no source to count in
            found.append(a)
        elif min(src_a, src_b) <= src < max(src_a, src_b):
            found.append(min(b - 1, max(a, a + round((src - src_a) * (b - a) / (src_b - src_a)))))
    return min(found, key=lambda f: abs(f - near)) if found else None


class Notebook:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = {"version": 1, "ticks": {}, "timelines": {}}
        self.broken = False
        self.past: dict[str, list] = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
                self.data["ticks"], self.data["timelines"]  # noqa: B018
            except (ValueError, KeyError, TypeError, OSError):
                self.broken = True               # never write over a file we could not read
                self.data = {"version": 1, "ticks": {}, "timelines": {}}

    # every change goes through here, so every change can be undone and is on disk
    def change(self, key: str, work) -> bool:
        if self.broken:
            return False
        before = self.state(key)
        work()
        if self.save():
            self.past.setdefault(key, []).append(before)
            del self.past[key][:-STEPS]
            return True
        self.restore(key, before)
        return False

    def state(self, key: str) -> tuple:
        return copy.deepcopy((self.data["ticks"].get(key), self.data["timelines"].get(key)))

    def restore(self, key: str, state: tuple):
        for part, value in zip(("ticks", "timelines"), state):
            if value is None:
                self.data[part].pop(key, None)
            else:
                self.data[part][key] = value

    def undo(self, key: str) -> bool:
        if not self.past.get(key):
            return False
        now = self.state(key)
        self.restore(key, self.past[key][-1])
        if self.save():
            self.past[key].pop()
            return True
        self.restore(key, now)
        return False

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False

    # ticks on Resolve's markers
    @staticmethod
    def name(marker: dict) -> str:
        return hashlib.sha256(f"{marker['frame']}|{marker['text']}".encode()).hexdigest()[:20]

    def ticked(self, key: str, marker: dict) -> bool:
        return self.name(marker) in self.data["ticks"].get(key, [])

    def tick(self, key: str, marker: dict, on: bool) -> bool:
        def work():
            names = set(self.data["ticks"].get(key, []))
            (names.add if on else names.discard)(self.name(marker))
            self.data["ticks"][key] = sorted(names)
        return self.change(key, work)

    # notes written here
    def notes(self, key: str) -> list[dict]:
        return self.data["timelines"].get(key, {}).get("notes", [])

    def add(self, key: str, title: str, clip: dict, frame: int, text: str) -> dict | None:
        note = {"id": uuid.uuid4().hex[:12], "media": media_key(clip["media"], clip["name"]),
                "clip": clip["name"], "src": source_frame(clip, frame), "near": frame,
                "text": text, "done": False,
                "made": datetime.datetime.now().isoformat(timespec="seconds")}

        def work():
            page = self.data["timelines"].setdefault(key, {"title": title, "notes": []})
            page["title"] = title
            page["notes"].append(note)
        return note if self.change(key, work) else None

    def edit(self, key: str, uid: str, **values) -> bool:
        return self.change(key, lambda: [n.update(values) for n in self.notes(key) if n["id"] == uid])

    def delete(self, key: str, uid: str) -> bool:
        return self.change(key, lambda: self.data["timelines"][key].update(
            notes=[n for n in self.notes(key) if n["id"] != uid]))

    def others(self, key: str) -> list[tuple[str, str, int]]:
        """Other timelines of the same project that hold notes : key, title, how many."""
        project = key.split("/")[0]
        return [(k, v["title"], len(v["notes"])) for k, v in self.data["timelines"].items()
                if k != key and k.split("/")[0] == project and v["notes"]]

    def carry(self, key: str, title: str, source: str) -> int:
        """Copy the notes of another timeline that are not here yet. The source keeps its own."""
        have = {(n["media"], n["src"], n["text"]) for n in self.notes(key)}
        new = [{**n, "id": uuid.uuid4().hex[:12], "from": n["id"]} for n in self.notes(source)
               if (n["media"], n["src"], n["text"]) not in have]

        def work():
            page = self.data["timelines"].setdefault(key, {"title": title, "notes": []})
            page["notes"].extend(new)
        return len(new) if not new or self.change(key, work) else -1
