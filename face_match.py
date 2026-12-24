"""The faces of a scene, for scene_match.py : how far each shot's face is from the hero's.

shot_match.py matches what two shots share, mostly the set. Here the faces lead, and the set is
only used for a shot without one. Every shot cut from one recording gets one value : a head that
turns away is not a change of light.
"""
from __future__ import annotations

from collections import deque
from pathlib import Path

import numpy as np

FACE = 0.015          # share of the frame : a smaller face says little, and is often a hand or a neck
LEVELS = (50, 75)     # percentiles : the face as a whole, and its lit side
HUE = 0.6             # share of the way to the hue of the hero's face. People differ, so not all of it
MOVED = 1 / 3         # stops : face and set both this far from the rest of the recording, the light changed
ODD = 1.0             # stops : a face this far from the others of its recording is worth a look
SIDE = 184            # pixels of a face picture


def blobs(mask: np.ndarray) -> list[np.ndarray]:
    """The separate parts of a mask, largest first."""
    todo, out = mask.copy(), []
    for y, x in zip(*np.nonzero(mask)):
        if not todo[y, x]:
            continue
        part, queue = np.zeros_like(mask), deque([(y, x)])
        todo[y, x] = False
        while queue:
            a, b = queue.popleft()
            part[a, b] = True
            for c, d in ((a - 1, b), (a + 1, b), (a, b - 1), (a, b + 1)):
                if 0 <= c < mask.shape[0] and 0 <= d < mask.shape[1] and todo[c, d]:
                    todo[c, d] = False
                    queue.append((c, d))
        out.append(part)
    return sorted(out, key=lambda p: -p.sum())


def find(sm, finder, encoded) -> list[dict]:
    """Every face of a frame, largest first : share of the frame, box (0 to 1), linear pixels."""
    step = max(1, round(encoded.shape[1] / 480))
    small = encoded[::step, ::step]
    lin = sm.decode_intermediate(small)
    rgb = np.ascontiguousarray((sm.preview(lin) * 255).astype(np.uint8))
    image = finder.mp.Image(image_format=finder.mp.ImageFormat.SRGB, data=rgb)
    mask = np.squeeze(finder.segmenter.segment(image).category_mask.numpy_view()) == 3
    usable = (small < small.reshape(-1, 3).max(0) - sm.CLIP_MARGIN_DI).all(-1)
    out = []
    for part in blobs(mask[::3, ::3]):
        here = part.repeat(3, 0).repeat(3, 1)[:mask.shape[0], :mask.shape[1]] & mask
        share = float(here.mean())
        if share < FACE:
            break
        ok = usable[here]
        if ok.mean() < 0.5:
            continue                                 # mostly clipped : no level to read
        ys, xs = np.nonzero(here)
        h, w = mask.shape
        out.append({"share": share, "px": lin[here], "ok": ok,      # clipped pixels still rank as the brightest
                    "box": (xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h)})
    return out


def level(sm, px) -> float:
    return float(np.mean(np.log2(np.maximum(np.percentile(sm.luma(px), LEVELS), 1e-6))))


def hue(sm, px) -> np.ndarray:
    c = np.maximum(np.median(px, 0), 1e-6)
    return c / sm.luma(c)


def read(sm, finder, path: Path, ungrade=lambda px: px) -> dict | None:
    """The main face of a shot over its frames."""
    seen, frames = [], [path, *sm.extra_paths(path)]
    for p in frames:
        faces = find(sm, finder, sm.load_still(p))
        if faces:
            seen.append((p, faces))
    if len(seen) * 2 <= len(frames):
        return None                                  # only passing by
    pixels = [ungrade(faces[0]["px"]) for _, faces in seen]
    clean = [px[faces[0]["ok"]] for px, (_, faces) in zip(pixels, seen)]
    path, faces = seen[0]
    others = [f for f in faces[1:] if f["share"] > faces[0]["share"] / 2]
    first = level(sm, faces[0]["px"])
    return {"level": float(np.median([level(sm, px) for px in pixels])),
            "hue": np.exp(np.median([np.log(hue(sm, px)) for px in clean], axis=0)),
            "share": float(np.median([faces[0]["share"] for _, faces in seen])),
            "path": path, "box": faces[0]["box"],
            "uneven": any(abs(level(sm, f["px"]) - first) > 2 * MOVED for f in others)}


def lead(sm, rows: list[dict], faces: dict, recording: dict, hero: str, node: dict | None) -> None:
    """Puts the faces' Gain into the rows of shot_match. faces : {clip: read()}, recording : {clip: key}."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(recording[r["clip"]], []).append(r)
    target = dict(faces[hero])
    if node is not None:
        # The hero's head moves too, by up to a stop in one shot. The other shots of its recording
        # get its Gain, so under that Gain their faces are as good a target as its own.
        own = np.array(node["gain"], float)
        same = [faces[r["clip"]] for r in groups[recording[hero]] if r["clip"] != hero and faces[r["clip"]]]
        target["level"] = float(np.median([target["level"]] + [f["level"] + np.log2(sm.luma(own)) for f in same]))
        tilt = own / sm.luma(own)
        target["hue"] = np.exp(np.median([np.log(target["hue"])] + [np.log(f["hue"] * tilt) for f in same], axis=0))
    for members in groups.values():
        shots = [r for r in members if r["clip"] != hero]
        apart = {r["clip"]: target["level"] - faces[r["clip"]]["level"] for r in shots if faces[r["clip"]]}
        with_hero = len(shots) < len(members) and node is not None
        if not apart and not with_hero:
            continue
        sets = [r["surfaces"] for r in shots if r["gain"] is not None]
        if with_hero:
            middle = middle_set = float(np.log2(sm.luma(np.array(node["gain"]))))
        else:
            middle = middle_of(list(apart.values()), [faces[c]["share"] for c in apart])
            middle_set = float(np.median(sets)) if sets else 0.0

        def gain(far, clips):
            wb = np.exp(np.mean([np.log(target["hue"] / faces[c]["hue"]) for c in clips], axis=0) * HUE)
            out = 2 ** sm.keep_light(far) * wb / sm.luma(wb)
            return out if node is None else sm.part_balance(out, node["gain"])      # half the shift, as on the set
        shared = np.array(node["gain"], float) if with_hero else gain(middle, list(apart))
        for r in shots:
            far = apart.get(r["clip"])
            off = 0.0 if far is None else far - middle
            off_set = 0.0 if r["gain"] is None else r["surfaces"] - middle_set
            r["by"], r["far"], r["note"] = "face", middle, ""
            if abs(off) > MOVED and abs(off_set) > MOVED and off * off_set > 0:
                r["gain"], r["far"], r["moved"] = gain(far, [r["clip"]]), far, True
            else:
                r["gain"] = shared
                r["odd"] = abs(off) > ODD
            r["uneven"] = bool(faces[r["clip"]] and faces[r["clip"]]["uneven"])


def middle_of(values, weights) -> float:
    """The weighted median : a face seen close and whole counts more than a small one."""
    order = np.argsort(values)
    total = np.cumsum(np.array(weights)[order])
    return float(np.array(values)[order][np.searchsorted(total, total[-1] / 2)])


def cut(encoded, box) -> np.ndarray:
    """A square around a face, so that every face is seen at the same size."""
    h, w = encoded.shape[:2]
    x0, y0, x1, y1 = box[0] * w, box[1] * h, box[2] * w, box[3] * h
    half = int(min(max(x1 - x0, y1 - y0) * 0.62, w / 2, h / 2))
    cx = int(min(max((x0 + x1) / 2, half), w - half))
    cy = int(min(max((y0 + y1) / 2, half), h - half))
    return encoded[cy - half:cy + half, cx - half:cx + half]
