#!/usr/bin/env python3
"""First-pass shot match: every selected clip matched to a hero, with Gain only.

From the Resolve Scripts menu it:
  1. takes the selected clips of the current timeline, and the clip under the playhead
     as the hero (it is added to the scene if it was not selected);
  2. checks that each clip has exactly one node labelled "Linear" in layer 3;
  3. exports one still per clip, at its middle frame, with every node of layers 3 and 4
     and of the group Post-Clip graph switched off (except the hero's Linear node, so
     shots match the hero as graded), then switches them back on;
  4. solves exposure and white balance against the hero and prints Gain R/G/B;
  5. only when saved as "Shot Match Apply.py": writes that Gain into each shot's Linear
     node. Saved under any other name it writes nothing.
It moves the playhead (put back at the end) and toggles nodes off and on.

Saved as "Shot Match Collect.py", on a scene you already matched by hand, it writes nothing
either: it exports each clip with its Linear node off and on (every other node of layers 3 and 4
off both times), measures the Gain, Gamma and Offset of your node (and whether Offset was
used at all), and saves stills plus truth.json, so the scene can tune the solver.

Scoring the solver against collected scenes:
  python shot_match.py --bench FOLDER [FOLDER ...]

Offline, on stills already exported (one name containing HERO):
  python shot_match.py --stills FOLDER

Solver (v07, tuned on five hand-matched scenes): exposure from surfaces both shots share
(pixels grouped by chromaticity, each group votes how many stops apart they are), pulled
10 % towards skin when both frames show skin. Skin comes from MediaPipe's selfie
multiclass segmenter; without it, surfaces alone. Past 1/2 stop from the hero only 30 % of
the rest is corrected (other light is kept). White balance from the same groups.
Shots of one camera angle (thumbnails alike) share one Gain unless the light moved, and
shots are solved under the hero's own Gamma, measured from one extra hero export.

Needs Python 3.9+, numpy, tifffile, pillow; mediapipe for skin (optional).
Offline, values are relative to the hero still as exported.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import numpy as np
    import tifffile
    from PIL import Image
except ImportError as missing:
    # Resolve loads its own Python: packages must be installed into that one
    print(f"Missing Python package: {missing.name}. In Resolve's Console (Py3), run\n"
          "  import sys; print(sys.prefix)\n"
          "then in a terminal:  \"<that folder>\\python.exe\" -m pip install numpy tifffile pillow mediapipe")
    raise SystemExit(2)

LINEAR_LAYER = 3
CAPTURE_OFF_LAYERS = (3, 4)          # shot and scene layers
LINEAR_LABEL = "Linear"
OUT_ROOT = Path.home() / "Code" / "ShotMatch"
KEEP_DAYS = 30                       # older runs in OUT_ROOT are deleted at the start of a run
RUN_NAME = re.compile(r"(collect_)?(\d{8}_\d{6})(\.zip)?")
MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/image_segmenter/"
             "selfie_multiclass_256x256/float32/latest/selfie_multiclass_256x256.tflite")
MODEL_PATH = Path.home() / ".shot_match" / "selfie_multiclass_256x256.tflite"

# DaVinci Intermediate (Blackmagic white paper)
DI_A, DI_B, DI_C, DI_M = 0.0075, 7.0, 0.07329248, 10.44426855
DI_LOG_CUT = 0.02740668
LUMA_DWG = np.array([0.27411851, 0.8736319, -0.14775041])
DWG_TO_709 = np.array([[1.8986149, -0.79217618, -0.10643872],
                       [-0.16894879, 1.48897575, -0.32002697],
                       [-0.12153916, -0.31567585, 1.43721501]])

ANALYSIS_STEP = 2
ANALYSIS_WIDTH = 960       # frames are sampled down to about this width for surfaces (a 1920 still: every 2nd pixel)
SKIN_WIDTH = 480           # and to about this for skin (a 1920 still: every 4th pixel)
CAPTURE_SIZE = 960         # longer edge of the main frame a first pass exports: the solver never looked finer
SOLVE_THREADS = max(1, min(4, (os.cpu_count() or 2) - 1))   # shots solved at once
PROGRESS_EVERY = 10        # seconds between progress lines in the Console
EXTRA_FRAMES = (0.2, 0.8)  # more frames per clip, as fractions of its length (the middle is the main one)
EXTRA_SIZE = 960           # longer edge of the extra frames, pixels
SHEET_ROWS = 100           # clips per contact sheet page
CLIP_MARGIN_DI = 0.015     # sensor clip differs per shot, so it is measured per still
GRIDS = [(b, s) for b in (16, 20, 24, 28, 32) for s in (0.0, 0.5)]
MIN_BIN_PIXELS = 200
NEUTRAL_SCALE = 0.05       # chroma distance that doubles a group's weight
KEEP_LIGHT_FROM = 0.5      # stops: beyond this, only part of the gap to the hero is closed
KEEP_LIGHT_SHARE = 0.3     # share of the gap beyond KEEP_LIGHT_FROM that is corrected
SKIN_WB_SHARE = 0.3       # share of the white balance taken from skin hue
SKIN_WEIGHT = 0.1   # 0.4 until 2026-10-28; 0.1 scores best on the 4 bench scenes (56/60)
MIN_SKIN_PIXELS = 300      # at 1/4 resolution
KEEP_LIGHT = True          # False: close the whole gap to the hero, whatever its size
SAME_ANGLE = 0.9           # thumbnail correlation above which two shots are one camera angle
LIGHT_CHANGE_STOPS = 1 / 3 # a shot solved this far from its group keeps its own value
WB_BINS, WB_STEP, WB_ITERATIONS = 24, 0.5, 3
WB_SEED_SHARE = 0.5        # share of the grey-world blue/red tilt the balance starts from (0: off)
WB_SHARE = 0.5             # share of the balance shift from the hero that is applied (1: all of it)
HERO_FLAG = "Green"        # flag colour that marks the heroes when several scenes are matched in one run
ASSIGN_NEIGHBOURS = 2      # clips on each side on the timeline that also vote for a shot's hero
HERO_MARKER = "Hero"       # first pass: a clip marker whose name starts with this marks a scene's hero
HERO_MARKER_DATA = "shot_match_hero"   # custom data of the markers Scene Map adds, so it can remove its own
FLAG_COLOURS = ("Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia", "Rose", "Lavender",
                "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream")   # the order of Resolve's flag menu
NO_FLAG = "No flag"        # first pass: the unflagged clips are one more scene


def scene_label(s) -> str:
    """Ismael's numbering: scene N is the Nth colour of Resolve's flag menu (Blue 1 ... Cream 16),
    the unflagged clips are scene 17."""
    if s in FLAG_COLOURS:
        return f"{FLAG_COLOURS.index(s) + 1} ({s})"
    if s == NO_FLAG:
        return f"{len(FLAG_COLOURS) + 1} ({s})"
    return str(s)


def scene_labels(scenes) -> str:
    return ", ".join(scene_label(s) for s in scenes)
PICK_SIZE = 480            # longer edge of the frames the first pass looks at to pick each scene's hero
FACE_SHARE = 0.005         # share of the frame that must be face skin for a shot to count as a face shot
CLOSE_CALL = 0.05          # hero scores closer than this: Preview asks to check the shot's hero


# ─── images ─────────────────────────────────────────────────────

def decode_intermediate(v):
    return np.where(v <= DI_LOG_CUT, v / DI_M, 2.0 ** (v / DI_C - DI_B) - DI_A)


def luma(lin):
    return lin @ LUMA_DWG


def load_still(path: Path) -> np.ndarray:
    img = tifffile.imread(str(path))
    if img.ndim == 3 and img.shape[0] in (3, 4) and img.shape[-1] not in (3, 4):
        img = np.moveaxis(img, 0, -1)
    img = img[..., :3]
    if img.dtype == np.uint16:
        return img.astype(np.float64) / 65535.0
    if img.dtype == np.uint8:
        return img.astype(np.float64) / 255.0
    return img.astype(np.float64)


def preview(lin):
    """Rough DWG linear to Rec.709 view, for the contact sheet and the segmenter only."""
    rgb = np.maximum(lin @ DWG_TO_709.T, 0)
    return np.clip((rgb / (rgb + 0.6) * 1.6) ** (1 / 2.4), 0, 1)


def sky_mask(lin):
    """Bright, not warm, connected to the top edge column by column."""
    y = lin @ np.array([0.2627, 0.6780, 0.0593])
    candidate = (y > 2.0 * np.median(y)) & (lin[..., 2] >= 0.9 * lin[..., 0])
    return np.cumprod(candidate, axis=0).astype(bool)


def analysis_pixels(encoded, step: int = ANALYSIS_STEP):
    """Linear pixels worth comparing: not clipped, above the noise floor, no sky."""
    small = encoded[::step, ::step]
    lin = decode_intermediate(small)
    clip = small.reshape(-1, 3).max(axis=0) - CLIP_MARGIN_DI
    valid = (small < clip).all(axis=-1) & (small.min(axis=-1) > 0.005)
    valid &= ~sky_mask(lin)
    # Overcast sky the first mask misses: bright, grey, in the upper 60 % of frame
    y = luma(lin)
    sat = (lin.max(-1) - lin.min(-1)) / np.maximum(lin.max(-1), 1e-6)
    upper = np.zeros_like(valid)
    upper[:int(lin.shape[0] * 0.6)] = True
    valid &= ~(upper & (y > np.percentile(y, 60)) & (sat < 0.25))
    return lin[valid]


# ─── skin ───────────────────────────────────────────────────────

class SkinFinder:
    """MediaPipe multiclass selfie segmenter: classes 2 (body skin) and 3 (face skin)."""

    def __init__(self):
        self.segmenter, self.reason = None, ""
        try:
            stub_unused_mediapipe_deps()
            os.environ.setdefault("GLOG_minloglevel", "2")       # its TensorFlow Lite INFO/WARNING lines
            os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions, vision
        except ImportError:
            self.reason = "mediapipe is not installed"
            return
        except Exception as exc:  # a broken install must not stop the match either
            self.reason = f"mediapipe could not load ({type(exc).__name__}: {exc})"
            return
        try:
            if not MODEL_PATH.exists():
                MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
                urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)
            self.segmenter = vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
                base_options=BaseOptions(model_asset_path=str(MODEL_PATH)), output_category_mask=True))
            self.mp = mp
        except Exception as exc:  # a missing model or GPU library must not stop the match
            self.reason = f"skin model unavailable ({exc})"

    def pixels(self, encoded, step: int = 4):
        if self.segmenter is None:
            return np.empty((0, 3))
        small = encoded[::step, ::step]
        lin = decode_intermediate(small)
        rgb = np.ascontiguousarray((preview(lin) * 255).astype(np.uint8))
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb)
        classes = np.squeeze(self.segmenter.segment(image).category_mask.numpy_view())
        sat = (lin.max(-1) - lin.min(-1)) / np.maximum(lin.max(-1), 1e-6)
        clip = small.reshape(-1, 3).max(0).min() - 0.02
        ok = ((classes == 2) | (classes == 3)) & (small.max(-1) < clip) & (small.min(-1) > 0.005)
        ok &= (sat > 0.08) & (sat < 0.6)   # drops saturated props the segmenter swallows
        return lin[ok]

    def face_share(self, encoded) -> float:
        """Share of the frame that is face skin (class 3), 0 without the segmenter."""
        if self.segmenter is None:
            return 0.0
        rgb = np.ascontiguousarray((preview(decode_intermediate(encoded)) * 255).astype(np.uint8))
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb)
        classes = np.squeeze(self.segmenter.segment(image).category_mask.numpy_view())
        return float((classes == 3).mean())

    def close(self):
        if self.segmenter is not None:
            self.segmenter.close()   # before interpreter shutdown, or MediaPipe errors on exit


def stub_unused_mediapipe_deps() -> None:
    """MediaPipe imports OpenCV, matplotlib and sounddevice at load time for its drawing and
    audio helpers, which the segmenter never calls. MagicScript installs it without them
    (OpenCV's Windows wheel carries an LGPL FFmpeg), so empty modules stand in when absent."""
    import importlib.util
    import types
    for top, subs in (("cv2", ()), ("matplotlib", ("pyplot",)), ("sounddevice", ())):
        # Only the top-level name goes to find_spec: once a stub is in sys.modules it has no
        # spec, and find_spec("matplotlib") then raises (seen on Shark, 2026-10-29)
        if top in sys.modules or importlib.util.find_spec(top) is not None:
            continue
        sys.modules[top] = types.ModuleType(top)
        for sub in subs:
            sys.modules[f"{top}.{sub}"] = types.ModuleType(f"{top}.{sub}")
            setattr(sys.modules[top], sub, sys.modules[f"{top}.{sub}"])


# ─── solver ─────────────────────────────────────────────────────

def chroma(px):
    return px[:, :2] / np.maximum(px.sum(-1, keepdims=True), 1e-6)


def bin_groups(keys) -> dict:
    """{bin: indices of its pixels}, the same members as keys == b, from one sort. The old
    loop compared every pixel with every bin; this gives the same numbers about 5x faster."""
    if len(keys) == 0:                                          # a frame with no usable pixels
        return {}
    order = np.argsort(keys.astype(np.int16), kind="stable")   # radix sort: bins stay under 1100
    k = keys[order]
    starts = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])
    ends = np.r_[starts[1:], len(k)]
    return {int(k[a]): order[a:b] for a, b in zip(starts, ends)}


class Pixels:
    """One frame's (or pool's) linear pixels with what the solver reads from them prepared once:
    chromaticity, luma, its colour groups for each grid. The hero's is made once a scene and
    also keeps its per-group statistics, which every shot of the scene compares against."""

    def __init__(self, px):
        self.px, self.c, self.y = px, chroma(px), luma(px)
        self.grids, self.stats, self.wb = {}, {}, None
        self.lock = threading.Lock()

    def grid(self, bin_count, shift) -> dict:
        key = (bin_count, shift)
        if key not in self.grids:
            idx = np.clip((self.c * bin_count + shift).astype(int), 0, bin_count)
            self.grids[key] = bin_groups(idx[:, 0] * (bin_count + 1) + idx[:, 1])
        return self.grids[key]

    def group_stats(self, bin_count, shift, b, members):
        key = (bin_count, shift, b)
        if key not in self.stats:
            self.stats[key] = (np.percentile(self.y[members], [25, 50, 75]),
                               np.linalg.norm(np.median(self.c[members], 0) - 1 / 3))
        return self.stats[key]

    def wb_groups(self):
        """{bin: (median RGB, pixel count)} on the white balance grid."""
        if self.wb is None:
            with self.lock:
                if self.wb is None:
                    groups = bin_groups(wb_bins(self.px))
                    self.wb = {b: (np.median(self.px[i], 0), len(i)) for b, i in groups.items()}
        return self.wb

    def prepare(self):
        """Every grid and statistic up front: the hero's, before the solve threads share it."""
        for b, shift in GRIDS:
            for k, members in self.grid(b, shift).items():
                if len(members) >= MIN_BIN_PIXELS:
                    self.group_stats(b, shift, k, members)
        self.wb_groups()
        return self


def as_pixels(px) -> Pixels:
    return px if isinstance(px, Pixels) else Pixels(px)


def surface_vote(src, hero, bin_count, shift):
    """Stops between shot and hero over the colour groups both show. Grey stone, pavement
    and black leather share one group across many brightnesses, so groups far from
    neutral weigh more, and only the middle half of the votes is averaged."""
    src, hero = as_pixels(src), as_pixels(hero)
    sg, hg = src.grid(bin_count, shift), hero.grid(bin_count, shift)
    stops, weights = [], []
    for b in sorted(sg.keys() & hg.keys()):
        a, h = sg[b], hg[b]
        if len(a) < MIN_BIN_PIXELS or len(h) < MIN_BIN_PIXELS:
            continue
        hero_q, distance = hero.group_stats(bin_count, shift, b, h)
        ratio = hero_q / np.percentile(src.y[a], [25, 50, 75])
        stops.append(np.median(np.log2(ratio)))
        weights.append(np.sqrt(min(len(a), len(h))) * (1 + distance / NEUTRAL_SCALE))
    if not stops:
        return np.nan
    stops, weights = np.array(stops), np.array(weights)
    order = np.argsort(stops)
    stops, weights = stops[order], weights[order]
    cum = np.cumsum(weights) / weights.sum()
    keep = (cum >= 0.25) & (cum - weights / weights.sum() <= 0.75)
    return np.average(stops[keep], weights=weights[keep])


def wb_bins(px):
    idx = np.clip((chroma(px) * WB_BINS).astype(int), 0, WB_BINS - 1)
    return idx[:, 0] * WB_BINS + idx[:, 1]


def white_balance(src, hero):
    """Luma-neutral channel multipliers from the colour shift of shared groups, in half steps."""
    src, hero = as_pixels(src).px, as_pixels(hero)
    wb = np.ones(3)
    if WB_SEED_SHARE > 0:
        # Colour groups only pair up the same surfaces once the shots are already close, so a
        # big shift was left mostly in place. Start from part of the grey-world blue/red tilt,
        # green/magenta left to the groups. Added 2026-11-13: on the 9 bench scenes B/R RMS
        # 0.112 -> 0.093 stop, episode collect (1,031 shots) 0.239 -> 0.192, G/M unchanged;
        # a full grey-world seed did worse (0.157), content differs too much between shots.
        seed = (hero.px.mean(0) / np.maximum(src.mean(0), 1e-9)) ** WB_SEED_SHARE
        wb = np.array([seed[0], np.sqrt(seed[0] * seed[2]), seed[2]])
        wb = wb / luma(wb)
    hero_groups = hero.wb_groups()
    for _ in range(WB_ITERATIONS):
        src_groups = bin_groups(wb_bins(src * wb))
        shifts, weights = [], []
        for b in sorted(src_groups.keys() & hero_groups.keys()):
            a, (h_median, h_count) = src[src_groups[b]] * wb, hero_groups[b]
            if len(a) < MIN_BIN_PIXELS or h_count < MIN_BIN_PIXELS:
                continue
            shifts.append(np.log(h_median / np.median(a, 0)))
            weights.append(min(len(a), h_count))
        if not shifts:
            break
        shift = np.average(np.array(shifts), axis=0, weights=weights)
        shift -= np.log(luma(np.exp(shift)))
        wb = wb * np.exp(shift * WB_STEP)
    return wb / luma(wb)


def keep_light(exposure: float) -> float:
    """A shot far brighter or darker than the hero is usually other light (sun against the
    shade of a shelter), which a first pass keeps: close the first KEEP_LIGHT_FROM stops,
    then only KEEP_LIGHT_SHARE of the rest. Tuned on the 5 bench scenes, 2026-10-28."""
    size = abs(exposure)
    if not KEEP_LIGHT or size <= KEEP_LIGHT_FROM:
        return exposure
    return float(np.sign(exposure) * (KEEP_LIGHT_FROM + (size - KEEP_LIGHT_FROM) * KEEP_LIGHT_SHARE))


def part_balance(gain, hero_gain) -> np.ndarray:
    """The solved Gain with only WB_SHARE of its colour shift away from the hero's own Gain, at the
    same exposure. Part of the shift measured is the set, not the light. 2026-12-23, against a hand
    grade of 1,032 shots, on 13 scenes kept apart: error 0.248 -> 0.189 stop, 11 scenes better.
    A share that grows with the shift did no better. face_match.py uses it on the faces' Gain too:
    0.187 -> 0.157 on the 185 face-led shots of those scenes, 14 of all 19 scenes better.
    The skins end up less alike than with the whole shift, still closer than by hand."""
    gain, hero_gain = np.asarray(gain, float), np.asarray(hero_gain, float)
    wb = gain ** WB_SHARE * hero_gain ** (1 - WB_SHARE)
    return wb / luma(wb) * luma(gain)


def solve(src, hero, src_skin, hero_skin) -> dict:
    """src, hero: linear pixels (arrays, or Pixels already prepared: the hero's once a scene)."""
    src, hero = as_pixels(src), as_pixels(hero)
    votes = np.array([surface_vote(src, hero, b, s) for b, s in GRIDS])
    votes = votes[~np.isnan(votes)]
    if votes.size == 0:
        return {"gain": None, "note": "no surface in common with the hero"}
    surfaces = float(np.median(votes))
    skin = np.nan
    exposure = surfaces
    if len(src_skin) >= MIN_SKIN_PIXELS and len(hero_skin) >= MIN_SKIN_PIXELS:
        skin = float(np.log2(np.median(luma(hero_skin)) / np.median(luma(src_skin))))
        exposure = surfaces + SKIN_WEIGHT * (skin - surfaces)
    exposure = keep_light(exposure)
    # Balancing before voting was tried: lower RMS, but 8/11 instead of 10/11 within 1/3 stop
    wb = white_balance(src, hero)
    if not np.isnan(skin):
        # Skin hue varies less between people than skin brightness does: on the 6 bench scenes
        # pulling the balance this far towards the skin's cut the B/R error from 0.10 to 0.09 stop
        skin_wb = np.median(hero_skin, 0) / np.median(src_skin, 0)
        skin_wb = skin_wb / luma(skin_wb)
        wb = wb * (skin_wb / wb) ** SKIN_WB_SHARE
        wb = wb / luma(wb)
    gain = 2 ** exposure * wb
    return {"gain": gain, "surfaces": surfaces, "skin": skin, "spread": float(votes.std()), "note": ""}


def node_parts(node: dict | None):
    """Gamma exponent and Offset lift of a measured Linear node (none: neutral)."""
    if not node:
        return np.ones(3), np.zeros(3)
    return np.asarray(node.get("power", [1, 1, 1]), float), node_lift(node.get("offset"))


def extra_paths(path: Path) -> list[Path]:
    """The extra frames saved next to a still: NAME__f1.tif, NAME__f2.tif..."""
    return sorted(path.parent.glob(glob_escape(path.stem) + "__f*.tif"))


def glob_escape(text: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", text)


def match_stills(stills: list[tuple[str, Path]], hero_name: str, out_dir: Path,
                 hero_node: dict | None = None, notes: dict | None = None) -> list[dict]:
    """stills: (clip name, still path), the hero as graded. Writes match_values.csv and
    contact_sheet.jpg. hero_node: the hero's Linear node as measured (Gain, Gamma, Offset).
    The hero is taken back before its Gamma and Offset, so each Gain is the one that, under
    the same Gamma and Offset, matches the hero: the value for a node that keeps them. Shots
    of the hero's angle get the hero's own Gain."""
    # One segmenter a thread: MediaPipe's is not known to be safe to share
    local, finders = threading.local(), []
    lock = threading.Lock()

    def skin_finder():
        if not hasattr(local, "finder"):
            local.finder = SkinFinder()
            with lock:
                if not finders and local.finder.reason:
                    say(f"  Skin: off, {local.finder.reason}. Matching on surfaces only.")
                finders.append(local.finder)
        return local.finder
    # Only a thumbnail and a fingerprint of each clip stay in memory: a full frame is about
    # 50 MB, too much to hold for an episode of 200 shots
    prints, thumbs = {}, {}

    def pooled(name, path):
        """Surface and skin pixels of the main frame and of its extra frames, if any."""
        enc = load_still(path)
        thumb_step = max(1, round(enc.shape[1] / 480))
        prints[name], thumbs[name] = fingerprint(enc), enc[::thumb_step, ::thumb_step].astype(np.float32)
        extras = [load_still(x) for x in extra_paths(path)]
        finder = skin_finder()
        if not extras:
            return (analysis_pixels(enc, max(1, round(enc.shape[1] / ANALYSIS_WIDTH))),
                    finder.pixels(enc, max(1, round(enc.shape[1] / SKIN_WIDTH))))
        # Extra frames are smaller: bring the main one to their size so each frame counts alike
        factor = max(1, round(enc.shape[1] / extras[0].shape[1]))
        frames = [enc[::factor, ::factor]] + extras
        width = frames[0].shape[1]
        step, skin_step = max(1, round(width / ANALYSIS_WIDTH)), max(1, round(width / SKIN_WIDTH))
        return (np.concatenate([analysis_pixels(f, step) for f in frames]),
                np.concatenate([finder.pixels(f, skin_step) for f in frames]))
    paths = dict(stills)
    hero_px, hero_skin = pooled(hero_name, paths[hero_name])
    power, lift = node_parts(hero_node)
    if not (np.allclose(power, 1, atol=0.005) and not lift.any()):
        def before_node(px):
            return np.maximum(px ** (1 / power) - lift, 1e-6)
        hero_px, hero_skin = before_node(hero_px), before_node(hero_skin)
    hero_px = Pixels(hero_px).prepare()   # once a scene, shared by the solve threads
    sheet = []
    progress, done = Progress("Solve", len(stills)), [0]

    def one(item):
        name, _ = item
        if name == hero_name:
            r = {"gain": np.ones(3), "surfaces": 0.0, "skin": np.nan, "spread": 0.0, "note": "hero"}
        else:
            px, skin = pooled(name, paths[name])
            r = solve(px, hero_px, skin, hero_skin)
            if r["gain"] is not None and hero_node:      # without the hero's Gain there is no start point
                r["gain"] = part_balance(r["gain"], hero_node["gain"])
        r["clip"] = name
        with lock:
            done[0] += 1
            progress.step(done[0])
        return r
    try:
        if SOLVE_THREADS > 1 and len(stills) > 2:
            with ThreadPoolExecutor(SOLVE_THREADS) as pool:
                rows = list(pool.map(one, stills))   # map keeps the order of stills
        else:
            rows = [one(x) for x in stills]
    finally:
        for finder in finders:
            finder.close()
    for r in rows:
        if (notes or {}).get(r["clip"]):
            r["note"] = (r["note"] + "; " if r["note"] else "") + notes[r["clip"]]
    group_by_angle(rows, prints, hero_node["gain"] if hero_node else None)
    for r in rows:
        lin = decode_intermediate(thumbs.pop(r["clip"]).astype(np.float64))
        after = np.maximum(lin * r["gain"] + lift, 0) ** power if r["gain"] is not None else lin
        sheet.append((np.hstack([preview(lin), preview(after)]) * 255).astype(np.uint8))
    write_outputs(rows, sheet, out_dir)
    return rows


def without_bars(encoded: np.ndarray) -> np.ndarray:
    """The frame without black bars, on the sides or above and below: flat, dark, and as wide
    on both edges. A dark corner of the picture is none of these for long."""
    for _ in range(2):
        rows = encoded.reshape(len(encoded), -1)
        flat = (rows.max(1) < 0.12) & (np.ptp(rows, axis=1) < 0.02)
        if not flat.all():
            top, bottom = int(np.argmin(flat)), int(np.argmin(flat[::-1]))
            if min(top, bottom) > 0 and abs(top - bottom) <= 2 and top + bottom < len(flat) / 2:
                encoded = encoded[top + 1:len(flat) - bottom - 1]      # one more: the edge is soft
        encoded = encoded.swapaxes(0, 1)
    return encoded


def fingerprint(encoded: np.ndarray) -> np.ndarray:
    """48 x 27 thumbnail of log luma, centred and scaled to unit length: two shots of one
    camera angle correlate above SAME_ANGLE whatever their exposure or contrast. Black bars
    are left out: they are alike in every shot, and weigh more than the picture."""
    y = np.log2(np.maximum(luma(decode_intermediate(without_bars(encoded[::8, ::8]))), 1e-4))
    v = np.asarray(Image.fromarray(y.astype(np.float32)).resize((48, 27), Image.BILINEAR)).ravel()
    v = v - v.mean()
    return v / max(float(np.linalg.norm(v)), 1e-9)


def scene_signature(encoded: np.ndarray) -> np.ndarray:
    """Which colours a frame holds and how bright each is against its median: two shots of
    one place and light share most of it, whatever their exposure. Mixing the 6 bench scenes
    into one timeline, it alone finds the right hero for 86 shots of 110, 103 with the
    timeline neighbours voting too."""
    px = analysis_pixels(encoded, max(1, encoded.shape[1] // 480))
    y = np.log2(np.maximum(luma(px), 1e-5))
    h, _ = np.histogramdd(np.column_stack([chroma(px), y - np.median(y)]), bins=(24, 24, 8),
                          range=((0, 1), (0, 1), (-4, 4)))
    return h / max(h.sum(), 1)


def assign_heroes(order: list[str], signatures: dict, heroes: list[str], colours: dict) -> dict:
    """Hero of each shot, for a run with several heroes: {shot: (hero, how)}. order: every
    clip, heroes included, in timeline order. A shot with the clip colour of exactly one hero
    goes to that hero. Any other shot goes to the hero whose signature it shares most, its
    ASSIGN_NEIGHBOURS neighbours on each side voting too (scenes are mostly runs of clips)."""
    by_colour = {}
    for h in heroes:
        by_colour.setdefault(colours.get(h) or None, []).append(h)
    forced = {n: by_colour[colours[n]][0] for n in order
              if n not in heroes and colours.get(n) and len(by_colour.get(colours[n], [])) == 1}
    scores = []
    for n in order:
        if n in heroes or n in forced:
            row = np.array([1.0 if h == (n if n in heroes else forced[n]) else 0.0 for h in heroes])
        else:
            row = np.array([np.minimum(signatures[n], signatures[h]).sum() for h in heroes])
            row = row / max(row.max(), 1e-9)
        scores.append(row)
    scores = np.array(scores)
    # Subclips of one recording (CAMA_0004_S003, CAMA_0004_S011...) were shot in one place and
    # light: each also hears the others of its recording
    takes = {}
    for i, n in enumerate(order):
        takes.setdefault(take_name(n), []).append(i)
    take_vote = np.array([scores[takes[take_name(n)]].mean(0) for n in order])
    out = {}
    for i, n in enumerate(order):
        if n in heroes:
            continue
        if n in forced:
            out[n] = (forced[n], "hero by clip colour")
            continue
        near = scores[max(0, i - ASSIGN_NEIGHBOURS):i + ASSIGN_NEIGHBOURS + 1].mean(0)
        total = scores[i] + near + take_vote[i]
        top = np.argsort(total)[::-1]
        how = ""
        if len(heroes) > 1 and total[top[0]] - total[top[1]] < CLOSE_CALL:
            how = f"check its hero: close call with {heroes[top[1]][:24]}"
        out[n] = (heroes[top[0]], how)
    return out


def take_name(name: str) -> str:
    """The recording a clip comes from: its name without the numbering this script adds
    (12_), the subclip suffix (_S003) and the extension."""
    stem = re.sub(r"^\d+_", "", name)
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", stem)
    return re.sub(r"_S\d{3}$", "", stem)


def camera_tag(name: str) -> str | None:
    """Camera letter from names like CAMA_0043, CAM_B0090 or CAMC_0003, else None."""
    found = re.search(r"CAM_?([A-Z])(?=[_\d])", name.upper())
    return found.group(1) if found else None


def group_by_angle(rows: list[dict], prints: dict, hero_gain=None) -> None:
    """One Gain per camera angle, as in a hand first pass. Shots whose thumbnails correlate
    above SAME_ANGLE (chained) form a group; each takes the group's median Gain, or the
    hero's own Gain when the hero is in it. A shot solved more than LIGHT_CHANGE_STOPS from
    its group keeps its own value: the light moved. Two cameras named in the clip names
    (CAMA, CAM_B...) are never one angle, however alike the thumbnails."""
    names = [r["clip"] for r in rows if r["gain"] is not None]
    group = {n: n for n in names}

    def root(n):
        while group[n] != n:
            n = group[n]
        return n
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            cams = camera_tag(a), camera_tag(b)
            if None not in cams and cams[0] != cams[1]:
                continue
            if float(prints[a] @ prints[b]) > SAME_ANGLE:
                group[root(b)] = root(a)
    by_name = {r["clip"]: r for r in rows}
    for r in rows:
        r["angle"] = root(r["clip"]) if r["clip"] in group else r["clip"]
    groups = {}
    for n in names:
        groups.setdefault(root(n), []).append(by_name[n])
    for members in groups.values():
        shots = [r for r in members if r["note"] != "hero"]
        if len(members) < 2 or not shots:
            continue
        has_hero = len(shots) < len(members)
        if has_hero and hero_gain is not None:
            target = np.asarray(hero_gain, float)
        elif has_hero:
            continue   # the hero's own Gain is unknown, so each shot keeps its solve
        else:
            target = 2 ** np.median([np.log2(r["gain"]) for r in shots], axis=0)
        label = ", ".join(r["clip"][:2] for r in members)
        for r in shots:
            if abs(np.log2(luma(r["gain"]) / luma(target))) > LIGHT_CHANGE_STOPS:
                r["note"] = (r["note"] + "; " if r["note"] else "") + "same angle as " + label + ", light differs"
                continue
            r["solved"], r["gain"] = r["gain"], target
            r["note"] = (r["note"] + "; " if r["note"] else "") + "angle " + label


def write_outputs(rows: list[dict], sheet: list[np.ndarray], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "match_values.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["clip", "exposure_stops", "gain_r", "gain_g", "gain_b", "offset", "gamma",
                    "surfaces_stops", "skin_stops", "grid_spread_stops", "note"])
        for r in rows:
            g = r["gain"]
            if g is None:
                w.writerow([r["clip"], "", "", "", "", "", "", "", "", "", r["note"]])
                continue
            w.writerow([r["clip"], f"{np.log2(luma(g)):+.2f}", f"{g[0]:.2f}", f"{g[1]:.2f}", f"{g[2]:.2f}",
                        "25.00", "0.00", f"{r['surfaces']:+.2f}",
                        "" if np.isnan(r["skin"]) else f"{r['skin']:+.2f}", f"{r['spread']:.2f}", r["note"]])
    height = 216
    tiles = [Image.fromarray(t) for t in sheet]
    tiles = [t.resize((int(t.width * height / t.height), height)) for t in tiles]
    # A JPEG is at most 65535 pixels tall: past SHEET_ROWS clips, one more sheet per page
    for page, start in enumerate(range(0, len(tiles), SHEET_ROWS)):
        chunk = tiles[start:start + SHEET_ROWS]
        canvas = Image.new("RGB", (max(t.width for t in chunk) + 20, (height + 10) * len(chunk) + 10), (40, 40, 40))
        for i, t in enumerate(chunk):
            canvas.paste(t, (10, 10 + i * (height + 10)))
        canvas.save(out_dir / ("contact_sheet.jpg" if not page else f"contact_sheet_{page + 1}.jpg"), quality=90)


def print_table(rows: list[dict], hero_node: dict | None = None) -> None:
    power, lift = node_parts(hero_node)
    gamma = " ".join(f"{gamma_wheel(p):+.2f}" for p in power)
    offset = " ".join(f"{25 + v / OFFSET_STEP:.2f}" for v in lift)
    say(f"\n  Linear node, Gain R / G / B (Offset {offset}, Gamma {gamma} as on the hero), matched to the hero as graded.")
    for r in rows:
        g = r["gain"]
        if g is None:
            say(f"  {r['clip'][:40]:40s}  skipped: {r['note']}")
            continue
        note = "  (hero)" if r["note"] == "hero" else (f"  {r['note']}" if r["note"] else "")
        say(f"  {r['clip'][:40]:40s}  {g[0]:.2f}  {g[1]:.2f}  {g[2]:.2f}   {np.log2(luma(g)):+.2f} stops{note}")


# ─── Resolve ────────────────────────────────────────────────────

def gamma_wheel(power: float) -> float:
    """Gamma wheel value of a Linear node from its exponent (calibrated on 21.1: pivot at
    linear 1.0, exponent 1 / (1 + 4 g) for g > 0 and 1 - 4 g below)."""
    return (1 / power - 1) / 4 if power <= 1 else (1 - power) / 4


OFFSET_STEP = 0.0073   # linear added per Offset wheel unit away from 25.00 (calibrated on 21.1)
OFFSET_USED = 0.25     # wheel units: below this, and without a clear gain in fit, Offset is untouched


def fit_node(x: np.ndarray, y: np.ndarray, offset: float):
    """Gain and Gamma exponent for on = (off * gain + k) ** power with a given Offset (wheel
    units), fitted in log on level medians x, y. Returns (rms, worst, gain, power) in stops."""
    k, gain = (offset - 25) * OFFSET_STEP, 1.0
    for _ in range(4):   # k sits inside the power, next to the Gain: refine both in turn
        lx = np.log2(np.maximum(x + k / gain, 1e-6))
        (power, lift), *_ = np.linalg.lstsq(np.c_[lx, np.ones_like(lx)], np.log2(y), rcond=None)
        gain = 2.0 ** (lift / power)
    error = np.log2(y) - (power * lx + lift)
    return float(np.sqrt(np.mean(error ** 2))), float(np.abs(error).max()), gain, power


def measure_node(off: np.ndarray, on: np.ndarray) -> dict | None:
    """Gain, Gamma and Offset of a Linear node, from one frame exported with only that node
    off and on (DI stills). Per channel, pixels are grouped in 40 levels and on =
    (off * gain + (offset - 25) * OFFSET_STEP) ** power is fitted to the group medians. The
    Offset is only kept when it is clearly there: one wheel unit is 0.0073 linear, so an
    untouched wheel would otherwise read anywhere from 24.9 to 25.3. Misfit is the worst level
    left unexplained, in stops: curves or saturation in the node show there."""
    a = off[::ANALYSIS_STEP, ::ANALYSIS_STEP].reshape(-1, 3)
    b = on[::ANALYSIS_STEP, ::ANALYSIS_STEP].reshape(-1, 3)
    ok = ((a < a.max(0) - CLIP_MARGIN_DI).all(1) & (b < b.max(0) - CLIP_MARGIN_DI).all(1)
          & (a.min(1) > 0.01) & (b.min(1) > 0.01))
    if ok.sum() < 1000:
        return None
    la, lb = decode_intermediate(a[ok]), np.maximum(decode_intermediate(b[ok]), 1e-6)
    gain, power, offset, misfit = [], [], [], 0.0
    for c in range(3):
        level = np.clip(np.searchsorted(np.quantile(la[:, c], np.linspace(0, 1, 41)), la[:, c]) - 1, 0, 39)
        filled = [i for i in range(40) if (level == i).any()]   # flat frames leave levels empty
        x = np.array([np.median(la[level == i, c]) for i in filled])
        y = np.array([np.median(lb[level == i, c]) for i in filled])
        if len(x) < 5 or np.ptp(np.log2(np.maximum(x, 1e-6))) < 0.5:
            return None   # too little tonal range in this frame to read a node from
        plain = fit_node(x, y, 25.0)
        best_offset, best = min(((o, fit_node(x, y, o)) for o in np.arange(20, 30.001, 0.05)),
                                key=lambda t: t[1][0])
        if abs(best_offset - 25) < OFFSET_USED or plain[0] - best[0] < 0.005:
            best_offset, best = 25.0, plain
        offset.append(round(float(best_offset), 2))
        gain.append(best[2])
        power.append(best[3])
        misfit = max(misfit, best[1])
    return {"gain": [round(float(g), 4) for g in gain],
            "gamma": [round(gamma_wheel(p), 3) for p in power],
            "power": [round(float(p), 4) for p in power],
            "offset": offset, "offset_used": any(o != 25.0 for o in offset),
            "exposure_stops": round(float(np.median(np.log2(luma(lb) / np.maximum(luma(la), 1e-6)))), 3),
            "misfit_stops": round(misfit, 3)}


def node_lift(offset) -> np.ndarray:
    """Linear added by Offset wheels (25.00 = none)."""
    return ((np.full(3, 25.0) if offset is None else np.asarray(offset, float)) - 25.0) * OFFSET_STEP


def output_exposure(encoded: np.ndarray, gain, power=None, offset=None) -> float:
    """Median exposure change, in stops, of a Linear node with this Gain, Gamma exponent and Offset."""
    small = encoded[::ANALYSIS_STEP, ::ANALYSIS_STEP].reshape(-1, 3)
    lin = decode_intermediate(small[(small < small.max(0) - CLIP_MARGIN_DI).all(1) & (small.min(1) > 2 * DI_LOG_CUT)])
    out = np.maximum(lin * np.asarray(gain) + node_lift(offset), 1e-6) ** (1 if power is None else np.asarray(power))
    return float(np.median(np.log2(np.maximum(luma(out), 1e-6) / np.maximum(luma(lin), 1e-6))))


def run_bench(folders: list[Path]) -> int:
    """Solver against hand matches saved by Shot Match Collect (stills/ + truth.json)."""
    errors = []
    for folder in folders:
        truth = json.loads((folder / "truth.json").read_text())
        hero = truth["hero"]
        stills = [(name, folder / "stills" / f"{name}.tif") for name in truth["clips"]]
        # Shots are matched to the hero as graded, as in Resolve
        stills = [(n, folder / "hero_graded.tif" if n == hero else p) for n, p in stills]
        rows = match_stills(stills, hero, folder / "_bench", truth["clips"][hero])
        say(f"\n  {folder.name}  (hero {hero})\n  clip                                      solver   hand    error")
        for r in rows:
            if r["note"] == "hero" or r["gain"] is None:
                continue
            hand = truth["clips"][r["clip"]]
            # Compared on what reaches the screen: median exposure change of the shot, the
            # solver's Gain under the hero's Gamma against what the hand node measured
            hand_gain, hand_ev = np.array(hand["gain"]), hand["exposure_stops"]
            ev = output_exposure(load_still(folder / "stills" / f"{r['clip']}.tif"), r["gain"],
                                 truth["clips"][hero].get("power"), truth["clips"][hero].get("offset"))
            wb = float(np.log2(r["gain"][2] / r["gain"][0]) - np.log2(hand_gain[2] / hand_gain[0]))
            errors.append((ev - hand_ev, wb))
            flag = "" if abs(ev - hand_ev) <= 1 / 3 else "   <-- over 1/3 stop"
            say(f"  {r['clip'][:40]:40s}  {ev:+.2f}   {hand_ev:+.2f}   {ev - hand_ev:+.2f}{flag}")
    if not errors:
        raise Stop("No shots to score.")
    ev_err, wb_err = np.array(errors).T
    say(f"\n  {len(errors)} shots. Exposure error RMS {np.sqrt(np.mean(ev_err ** 2)):.2f}, "
          f"max {np.abs(ev_err).max():.2f} stops, {int((np.abs(ev_err) <= 1 / 3).sum())} within 1/3 stop. "
          f"White balance (B/R) RMS {np.sqrt(np.mean(wb_err ** 2)):.2f} stops.")
    return 0


class Progress:
    """Prints how far a loop is and roughly how long is left, from the pace so far: at most
    every PROGRESS_EVERY seconds, and when done."""

    def __init__(self, label: str, total: int):
        self.label, self.total, self.start, self.last = label, total, time.time(), time.time()

    def step(self, done: int) -> None:
        now = time.time()
        if done < self.total and now - self.last < PROGRESS_EVERY:
            return
        self.last = now
        spent = now - self.start
        if done >= self.total:
            say(f"  {self.label}: {self.total}/{self.total} done in {clock(spent)}")
        else:
            say(f"  {self.label}: {done}/{self.total}, about {clock(spent / done * (self.total - done))} left")


def say(text) -> None:
    """print, flushed where the stream allows: Resolve's Console stream (fu_stdout) has no
    flush and raises on print(..., flush=True)."""
    print(text)
    try:
        sys.stdout.flush()
    except AttributeError:
        pass


def clock(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60} min {seconds % 60:02d} s" if seconds >= 60 else f"{seconds} s"


class Stop(Exception):
    """A plain-language reason to stop, printed as is."""


def configure(layer=None, label=None, out_root=None, keep_light=None, hero_flag=None) -> None:
    """Settings from the command line (MagicScript's dialog), in place of the constants above.
    The layers switched off for capture are the shot and scene layers plus the Linear node's own."""
    global LINEAR_LAYER, LINEAR_LABEL, OUT_ROOT, KEEP_LIGHT, CAPTURE_OFF_LAYERS, HERO_FLAG
    if layer is not None:
        LINEAR_LAYER = int(layer)
        CAPTURE_OFF_LAYERS = tuple(sorted({3, 4, LINEAR_LAYER}))
    if label:
        LINEAR_LABEL = label
    if out_root:
        OUT_ROOT = Path(out_root)
    if keep_light is not None:
        KEEP_LIGHT = bool(keep_light)
    if hero_flag:
        HERO_FLAG = hero_flag


@contextlib.contextmanager
def on_edit_page():
    """The Edit page for the duration, then back to the page the run started on. Every node
    switched off or on makes the Color page redraw: on Shark 2026-11-12 a capture took 1 to 4 s
    there and 0.3 s on the Edit page, for the same image to the bit. Writing (SetCDL into the
    layer the node editor shows) still happens on the Color page, see write_on_color_page()."""
    resolve = get_resolve()
    start = resolve.GetCurrentPage() or "color"
    resolve.OpenPage("edit")
    try:
        yield
    finally:
        resolve.OpenPage(start)


@contextlib.contextmanager
def write_on_color_page():
    resolve = get_resolve()
    resolve.OpenPage("color")
    try:
        yield
    finally:
        resolve.OpenPage("edit")


def get_resolve():
    injected = globals().get("resolve")   # the Scripts menu provides it
    if injected:
        return injected
    try:
        import DaVinciResolveScript as dvr   # ResolvePython has it built in (MagicScript runs us there)
    except ImportError:
        dll = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blackmagic Design" / "DaVinci Resolve" / "fusionscript.dll"
        if sys.platform != "win32" or not dll.exists():
            raise Stop("Run this from Workspace > Scripts inside Resolve, or set up the Resolve "
                       "scripting environment variables for the terminal.")
        import importlib.machinery
        dvr = importlib.machinery.ExtensionFileLoader("fusionscript", str(dll)).load_module()
    r = dvr.scriptapp("Resolve")
    if not r:
        raise Stop("Resolve is not running, or external scripting is off "
                   "(Preferences > System > General > External scripting using: Local).")
    return r


DROP_FRAME = False   # set by open_scene from the timeline settings


def frames_to_tc(frame: int, fps: int) -> str:
    sep = ":"
    if DROP_FRAME:   # SMPTE drop-frame: skip 2 (29.97) or 4 (59.94) frame numbers a minute, except every tenth
        d = round(fps / 15)
        per10, per1 = fps * 600 - 9 * d, fps * 60 - d
        tens, rem = divmod(frame, per10)
        frame += 9 * d * tens + (d * ((rem - d) // per1) if rem >= d else 0)
        sep = ";"
    s, f = divmod(frame, fps)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}{sep}{f:02d}"


def selected_clips(timeline) -> list:
    clips = timeline.GetSelectedClips()
    if clips is None:
        raise Stop("This Resolve has no Timeline.GetSelectedClips() (it arrived in 21.0.4). "
                   "Update Resolve, then run this again.")
    if isinstance(clips, dict):
        clips = list(clips.values())
    return [c for c in clips if c]


def linear_node(item) -> int | None:
    """Index of the one node labelled Linear in layer 3, or None when there are 0 or 2+."""
    graph = item.GetNodeGraph(LINEAR_LAYER)
    if not graph:
        return None
    hits = [i for i in range(1, (graph.GetNumNodes() or 0) + 1) if graph.GetNodeLabel(i) == LINEAR_LABEL]
    return hits[0] if len(hits) == 1 else None


def capture_graphs(item) -> list[tuple[str, object]]:
    graphs = [(f"layer {layer}", item.GetNodeGraph(layer)) for layer in CAPTURE_OFF_LAYERS]
    group = item.GetColorGroup()
    if group:
        graphs.append(("Post-Clip", group.GetPostClipNodeGraph()))
    return [(where, g) for where, g in graphs if g]


@contextlib.contextmanager
def grade_switched_off(item, keep_linear: int | None = None):
    """Layers 3-4 and Post-Clip off for the duration, except the Linear node `keep_linear`
    when given. Yields the list of problems, which the caller reports."""
    problems = []
    switched = []
    try:
        for where, graph in capture_graphs(item):
            for i in range(1, (graph.GetNumNodes() or 0) + 1):
                if where == f"layer {LINEAR_LAYER}" and i == keep_linear:
                    continue
                # GetNodeEnabled exists since Resolve 21.2: a node already off is left alone, so it
                # stays off. Before that, Resolve answers None for the name and it comes back on.
                getter = getattr(graph, "GetNodeEnabled", None)
                was_on = getter(i) if callable(getter) else None
                if was_on is False:
                    continue
                if graph.SetNodeEnabled(i, False):
                    switched.append((where, graph, i))
                else:
                    problems.append(f"could not switch off {where} node {i}")
        yield problems
    finally:
        for where, graph, i in switched:
            # Seen once on 21.1: SetNodeEnabled(True) refused, so give Resolve a moment and retry
            for attempt in range(3):
                if graph.SetNodeEnabled(i, True):
                    break
                time.sleep(0.3)
            else:
                label = graph.GetNodeLabel(i) or "no label"
                problems.append(f"COULD NOT SWITCH {where} NODE {i} ({label}) BACK ON, switch it on by hand")


def export_ungraded_still(project, timeline, item, fps: int, path: Path, keep_linear: int | None = None,
                          extras: bool = False, whole_grade: bool = False, size: int | None = None) -> list[str]:
    """Middle frame of the clip with layers 3-4 and Post-Clip off, except the Linear node
    `keep_linear` when given (the hero's, so shots match the hero as graded). Returns problems.
    Uses TimelineItem.ExportFrame (21.1.2: no playhead move; on Shark 2026-10-28 it gave the
    same 16-bit image and honoured switched-off nodes), else the playhead and a still."""
    export = getattr(item, "ExportFrame", None)   # Resolve answers None for unknown names
    switching = contextlib.nullcontext([]) if whole_grade else grade_switched_off(item, keep_linear)
    with switching as problems:
        if callable(export):
            offset = (int(item.GetEnd()) - int(item.GetStart())) // 2
            options = {"outputType": "file", "filePath": str(path)}
            if size:
                options["maxDimension"] = size
            result = export(offset, options) or {}
            if result.get("success") and path.exists():
                # More frames of the clip, smaller, so one odd moment weighs less (ExportFrame only)
                length = int(item.GetEnd()) - int(item.GetStart())
                for k, at in enumerate(EXTRA_FRAMES if extras else (), 1):
                    extra = path.with_name(f"{path.stem}__f{k}.tif")
                    export(int(length * at), {"outputType": "file", "filePath": str(extra),
                                              "maxDimension": EXTRA_SIZE})
                return problems
        # The viewer shows the top track: a clip under another is only seen with the tracks above it off
        with only_track(timeline, item) as track_problems:
            problems.extend(track_problems)
            mid = (int(item.GetStart()) + int(item.GetEnd())) // 2
            if not timeline.SetCurrentTimecode(frames_to_tc(mid, fps)):
                problems.append("could not move the playhead to the clip")
                return problems
            time.sleep(0.5)   # let the viewer re-render before grabbing it
            if not project.ExportCurrentFrameAsStill(str(path)) or not path.exists():
                problems.append("still export failed")
    return problems


def item_track(item) -> int | None:
    where = item.GetTrackTypeAndIndex() if callable(getattr(item, "GetTrackTypeAndIndex", None)) else None
    return int(where[1]) if where and len(where) == 2 else None


@contextlib.contextmanager
def only_track(timeline, item):
    """Every other enabled video track off for the duration, then back on. Only for the playhead
    route: TimelineItem.ExportFrame gives a clip's own picture whatever sits above it (seen on
    21.2, 2026-11-12: a V1 clip fully covered by V2 exported as itself)."""
    problems, switched = [], []
    track = item_track(item)
    try:
        if track is None:
            problems.append("could not tell the clip's track, so clips above it may be in the still")
        else:
            for other in range(1, (timeline.GetTrackCount("video") or 0) + 1):
                if other != track and timeline.GetIsTrackEnabled("video", other):
                    if timeline.SetTrackEnable("video", other, False):
                        switched.append(other)
                    else:
                        problems.append(f"could not switch off track V{other}")
        yield problems
    finally:
        for other in switched:
            if not timeline.SetTrackEnable("video", other, True):
                say(f"  COULD NOT SWITCH TRACK V{other} BACK ON, switch it on by hand")


def timeline_clips(timeline) -> list:
    """Every clip of the enabled video tracks, bottom track first."""
    clips = []
    for track in range(1, (timeline.GetTrackCount("video") or 0) + 1):
        if timeline.GetIsTrackEnabled("video", track):
            clips.extend(timeline.GetItemListInTrack("video", track) or [])
    return clips


FRAME_CACHE_HOURS = 48     # Scene Map's frames are reused by First Pass this long (then grabbed again)
FRAME_CACHE_KEEP_DAYS = 7  # cached frames older than this are deleted at the start of a run
RECAPTURE = False          # dialog "Recapture frames": ignore the cache, grab every clip again


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text or "")[:80] or "_"


def grade_signature(item) -> list:
    """What, outside the layers switched off for capture, shapes a clip's frame: node count,
    labels and LUTs of the other layers. Wheel values cannot be read, so the cache also expires
    after FRAME_CACHE_HOURS and the dialog can force a new grab."""
    sig = []
    for layer in range(1, max(CAPTURE_OFF_LAYERS) + 1):
        if layer in CAPTURE_OFF_LAYERS:
            continue
        graph = item.GetNodeGraph(layer)
        if not graph:
            sig.append(None)
            continue
        nodes = []
        for i in range(1, (graph.GetNumNodes() or 0) + 1):
            lut = getattr(graph, "GetLUT", None)
            nodes.append([graph.GetNodeLabel(i) or "", (lut(i) if callable(lut) else None) or ""])
        sig.append(nodes)
    return sig


def clip_key(item) -> list:
    """Changes when the clip, its place, its source range or its fixed grade changes."""
    def call(name):
        f = getattr(item, name, None)
        try:
            return f() if callable(f) else None
        except Exception:
            return None
    media = call("GetMediaPoolItem")
    return [item.GetUniqueId(), call("GetStart"), call("GetEnd"), call("GetLeftOffset"),
            call("GetSourceStartFrame"), media.GetUniqueId() if media else None,
            list(CAPTURE_OFF_LAYERS), CAPTURE_SIZE, list(EXTRA_FRAMES), grade_signature(item)]


class FrameCache:
    """The frames First Pass solves on (layers 3-4 and Post-Clip off, main frame + extras),
    kept per clip in OUT_ROOT/frames/<project>__<timeline>. Scene Map fills it, First Pass
    reuses every clip whose key is unchanged and grabs only the others. Files are recompressed
    (lossless) in the background so an episode takes a few GB, not ten."""

    def __init__(self, project, timeline):
        self.dir = OUT_ROOT / "frames" / f"{_safe(project.GetName())}__{_safe(timeline.GetName())}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "index.json"
        try:
            self.index = json.loads(self.index_path.read_text())
        except (OSError, ValueError):
            self.index = {}
        self.hits = self.grabs = 0
        self.packer = ThreadPoolExecutor(1)
        self.pending = []
        self._prune()

    def _prune(self) -> None:
        root = OUT_ROOT / "frames"
        cutoff = time.time() - FRAME_CACHE_KEEP_DAYS * 86400
        for f in root.glob("*/*.tif"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
        for d in root.iterdir():
            if d.is_dir() and not any(d.glob("*.tif")):
                shutil.rmtree(d, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index = {k: v for k, v in self.index.items() if (self.dir / v["file"]).exists()}

    def path_of(self, item) -> Path:
        return self.dir / f"{_safe(item.GetUniqueId())}.tif"

    def get(self, item, key=None) -> Path | None:
        if RECAPTURE:
            return None
        entry = self.index.get(item.GetUniqueId())
        if not entry or entry["key"] != json.loads(json.dumps(key or clip_key(item))):
            return None
        if time.time() - entry["made"] > FRAME_CACHE_HOURS * 3600:
            return None
        path = self.dir / entry["file"]
        if not path.exists():
            return None
        self.hits += 1
        return path

    def frames(self, project, timeline, item, fps: int) -> tuple[Path | None, np.ndarray | None, list[str]]:
        """(main frame path, main frame as loaded, problems): from the cache, else grabbed now.
        The frame is loaded here, before the background recompression touches the file."""
        key = clip_key(item)
        hit = self.get(item, key)
        if hit:
            try:
                return hit, load_still(hit), []
            except Exception:
                self.hits -= 1   # unreadable: grab it again
        path = self.path_of(item)
        for old in [path] + extra_paths(path):
            old.unlink(missing_ok=True)
        problems = export_ungraded_still(project, timeline, item, fps, path, extras=True, size=CAPTURE_SIZE)
        if not path.exists():
            return None, None, problems
        encoded = load_still(path)
        self.grabs += 1
        self.index[item.GetUniqueId()] = {"key": key, "file": path.name, "made": time.time()}
        self.pending.append(self.packer.submit(self._pack, [path] + extra_paths(path)))
        return path, encoded, problems

    @staticmethod
    def _pack(paths) -> None:
        for p in paths:
            try:
                img = tifffile.imread(str(p))
                tmp = p.with_suffix(".tmp")
                tifffile.imwrite(str(tmp), img, compression=("zlib", 1))
                os.replace(tmp, p)
            except Exception:
                p.with_suffix(".tmp").unlink(missing_ok=True)   # an uncompressed frame is still a good frame

    def save(self) -> None:
        for f in self.pending:
            f.result()
        self.pending = []
        self.packer.shutdown()
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.index))
        os.replace(tmp, self.index_path)

    def report(self) -> str:
        return (f"{self.hits} clips from frames already grabbed (Scene Map or an earlier run), "
                f"{self.grabs} grabbed now")


def hero_marked(item) -> bool:
    markers = item.GetMarkers() or {}
    return any(str((m or {}).get("name", "")).strip().lower().startswith(HERO_MARKER.lower())
               for m in markers.values())


def confirm_write(resolve, count: int, hero_text: str) -> bool:
    """Yes/Cancel window before Apply writes. The API cannot target a layer or tell which one
    the node editor shows (checked in the 21.1 and 21.1.2 DaVinciResolveScript.pyi), so ask. No window,
    no write."""
    fu = globals().get("fu") or resolve.Fusion()
    bmd = globals().get("bmd")   # the Scripts menu provides it, a terminal does not
    ui = fu.UIManager if fu else None
    if not ui or not bmd:
        say("\n  Could not open the confirm window, so nothing was written. "
              "Run Shot Match Apply from Workspace > Scripts.")
        return False
    disp = bmd.UIDispatcher(ui)
    text = (f"Write Gain to {count} clips? Heroes are left as they are ({hero_text}).\n\n"
            f"Resolve writes into the layer on screen. Check that layer {LINEAR_LAYER} is showing: "
            "a wrong layer is overwritten, with no undo.")
    button = {"Weight": 0, "MinimumSize": [88, 24], "MaximumSize": [88, 24]}
    # Weight 0 on the button row keeps the layout from stretching the buttons to fill the window
    win = disp.AddWindow({"ID": "ShotMatchConfirm", "WindowTitle": "Shot Match Apply",
                          "Geometry": [400, 300, 420, 140]},
                         ui.VGroup({"Spacing": 12}, [
                             ui.Label({"Text": text, "WordWrap": True, "Weight": 1}),
                             ui.HGroup({"Weight": 0, "Spacing": 8}, [
                                 ui.HGap(0, 1),
                                 ui.Button({"ID": "Cancel", "Text": "Cancel", **button}),
                                 ui.Button({"ID": "Write", "Text": "Write", **button})])]))
    answer = {"write": False}

    def close(ev, write=False):
        answer["write"] = write
        disp.ExitLoop()
    win.On.Write.Clicked = lambda ev: close(ev, True)
    win.On.Cancel.Clicked = close
    win.On.ShotMatchConfirm.Close = close
    win.Show()
    disp.RunLoop()
    win.Hide()
    return answer["write"]


def write_gains(rows: list[dict], targets: dict, out_dir: Path, hero_node: dict | None = None) -> list[str]:
    """Each shot's Linear node through SetCDL: the solved Gain as Slope, the hero's Offset as
    CDL Offset (linear) and its Gamma exponent as Power, so a shot gets the hero's Offset and
    Gamma with its own Gain. Seen on 21.1: Slope lands on Gain R/G/B one to one, and a CDL
    Offset does not move the Offset wheel (Resolve spreads it over other wheels), so which
    wheels show it is Resolve's business: verify_written() checks the result on the image.
    SetCDL replaces the node's wheels and has no layer argument: it writes into the layer the
    node editor is SHOWING (seen on 21.1: run from layer 4, it wrote node 1 of layer 4).
    Returns the clips written."""
    power, lift = node_parts(hero_node)
    written, failed = [], []
    for r in rows:
        if r["gain"] is None or r["note"] == "hero" or r["clip"] not in targets:
            continue
        item, node = targets[r["clip"]]
        g = r["gain"]
        cdl = {"NodeIndex": str(node), "Slope": f"{g[0]:.4f} {g[1]:.4f} {g[2]:.4f}",
               "Offset": f"{lift[0]:.5f} {lift[1]:.5f} {lift[2]:.5f}",
               "Power": f"{power[0]:.4f} {power[1]:.4f} {power[2]:.4f}", "Saturation": "1.0000"}
        (written if item.SetCDL(cdl) else failed).append(r["clip"])
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "written.txt", "w") as f:
        f.write(f"Written to the {LINEAR_LABEL} node (layer {LINEAR_LAYER}) of:\n" + "\n".join(written) + "\n")
        if failed:
            f.write("\nSetCDL refused:\n" + "\n".join(failed) + "\n")
    say(f"\n  Written: {len(written)} clips." + (f" REFUSED: {', '.join(failed)}" if failed else ""))
    return written


def verify_written(project, timeline, fps: int, rows: list[dict], targets: dict, stills: dict,
                   hero_node: dict | None, still_dir: Path, size: int | None = None) -> None:
    """Exports each written shot with only its Linear node on and compares it with what the
    node should do to the Linear-off still already taken: Gain, then the hero's Offset and
    Gamma. A gap over 0.05 stop means Resolve did not put the values where intended."""
    power, lift = node_parts(hero_node)
    start_tc, gaps, bad = timeline.GetCurrentTimecode(), [], []
    try:
        for r in rows:
            if r["clip"] not in targets or r["clip"] not in stills or r["note"] == "hero" or r["gain"] is None:
                continue
            item, node = targets[r["clip"]]
            path = still_dir / f"_check_{r['clip']}.tif"
            export_ungraded_still(project, timeline, item, fps, path, node, size=size)
            if not path.exists():
                bad.append(f"{r['clip']}: could not export it to check")
                continue
            off = load_still(stills[r["clip"]])[::ANALYSIS_STEP, ::ANALYSIS_STEP].reshape(-1, 3)
            on = load_still(path)[::ANALYSIS_STEP, ::ANALYSIS_STEP].reshape(-1, 3)
            ok = ((off < off.max(0) - CLIP_MARGIN_DI).all(1) & (on < on.max(0) - CLIP_MARGIN_DI).all(1)
                  & (off.min(1) > 2 * DI_LOG_CUT))
            expected = np.maximum(decode_intermediate(off[ok]) * r["gain"] + lift, 1e-6) ** power
            got = np.maximum(decode_intermediate(on[ok]), 1e-6)
            with np.errstate(invalid="ignore", divide="ignore"):
                ratio = np.log2(np.maximum(luma(got), 1e-6) / np.maximum(luma(expected), 1e-6))
            ratio = ratio[np.isfinite(ratio)]
            gap = float(np.median(np.abs(ratio))) if ratio.size else 0.0
            gaps.append(gap)
            if gap > 0.05:
                bad.append(f"{r['clip']}: {gap:.2f} stop from what was intended")
    finally:
        timeline.SetCurrentTimecode(start_tc)
    if bad:
        say("  CHECK FAILED, the written nodes do not do what was intended:\n    " + "\n    ".join(bad))
    elif gaps:
        say(f"  Checked {len(gaps)} shots on the image: the written nodes do what was intended "
              f"(within {max(gaps):.2f} stop).")


def clean_old_runs(now: datetime.datetime | None = None) -> None:
    """Delete runs older than KEEP_DAYS from OUT_ROOT. Only names this script creates
    (20261027_161135, collect_20261027_161135, collect_20261027_161135.zip) are touched."""
    if not OUT_ROOT.is_dir():
        return
    cutoff = (now or datetime.datetime.now()) - datetime.timedelta(days=KEEP_DAYS)
    removed, freed = 0, 0
    for entry in OUT_ROOT.iterdir():
        match = RUN_NAME.fullmatch(entry.name)
        if not match or datetime.datetime.strptime(match.group(2), "%Y%m%d_%H%M%S") >= cutoff:
            continue
        files = [entry] if entry.is_file() else [f for f in entry.rglob("*") if f.is_file()]
        size = sum(f.stat().st_size for f in files)
        try:
            entry.unlink() if entry.is_file() else shutil.rmtree(entry)
        except OSError:
            continue
        removed, freed = removed + 1, freed + size
    if removed:
        say(f"  Cleaned {OUT_ROOT}: {removed} runs older than {KEEP_DAYS} days deleted, {freed / 1e6:.0f} MB freed.")


def open_timeline():
    """resolve, project, timeline, fps, or Stop."""
    resolve = get_resolve()
    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    if not timeline:
        raise Stop("Open a project and a timeline first, then run this again.")
    settings = timeline.GetSettings() or {}  # GetSetting(name) is deprecated in 21.1
    rate = str(settings.get("timelineFrameRate", ""))
    global DROP_FRAME
    DROP_FRAME = str(settings.get("timelineDropFrameTimecode")) == "1" or "DF" in rate.upper()
    try:
        fps = round(float(rate.split()[0]))
    except (IndexError, ValueError):
        raise Stop(f"Could not read the timeline frame rate (got {rate!r}).")
    return resolve, project, timeline, fps


def open_scene(flags: bool = True):
    """resolve, project, timeline, fps, heroes, clips (heroes included), or Stop. The heroes
    are the selected clips flagged HERO_FLAG when there are any (several scenes in one run,
    flags=True), else the clip under the playhead."""
    resolve, project, timeline, fps = open_timeline()
    clips = selected_clips(timeline)
    flagged = [c for c in clips if HERO_FLAG in (c.GetFlagList() or [])] if flags else []
    if flagged:
        if len(flagged) == len(clips):
            raise Stop(f"Every selected clip has a {HERO_FLAG} flag: flag only the heroes, then run this again.")
        return resolve, project, timeline, fps, flagged, clips
    hero = timeline.GetCurrentVideoItem()
    if not hero:
        raise Stop(f"Park the playhead on the hero clip (or flag the heroes {HERO_FLAG}), then run this again.")
    if hero.GetUniqueId() not in {c.GetUniqueId() for c in clips}:
        clips.append(hero)
    if len(clips) < 2:
        raise Stop("Select the clips of the scene (the hero can be one of them), then run this again.")
    return resolve, project, timeline, fps, [hero], clips


def scenes_by_flag(clips: list, heroes: list) -> dict:
    """{clip id: scene flag colour} when the scenes are flagged by colour (every clip of a scene
    flagged in its colour, its hero flagged HERO_FLAG as well, or the clip under the playhead
    for a single scene), else {}. Stop when a scene has no hero or two, or a clip carries two
    scene colours."""
    colour = {}
    for c in clips:
        found = [f for f in (c.GetFlagList() or []) if f != HERO_FLAG]
        if len(found) > 1:
            raise Stop(f"{c.GetName()} has flags {', '.join(found)}: one scene colour a clip, then run this again.")
        if found:
            colour[c.GetUniqueId()] = found[0]
    if not colour:
        return {}
    hero_ids = {h.GetUniqueId() for h in heroes}
    for h in heroes:
        if h.GetUniqueId() not in colour:
            raise Stop(f"Hero {h.GetName()} has no scene flag: flag it in its scene's colour too.")
    for scene in sorted(set(colour.values())):
        found = [c.GetName() for c in clips if colour.get(c.GetUniqueId()) == scene and c.GetUniqueId() in hero_ids]
        if len(found) != 1:
            raise Stop(f"Scene {scene} has {len(found) or 'no'} clip{'s' if len(found) > 1 else ''} also flagged "
                       f"{HERO_FLAG}{': ' + ', '.join(found) if found else ''}. Give each scene exactly one hero.")
    return colour


ONLY_SCENES: tuple = ()    # first pass: only these scenes (flag colours or NO_FLAG), all when empty


def open_first_pass():
    """The whole timeline as scenes: every clip of the enabled tracks, one scene per flag
    colour plus one for the clips with no flag (Scene Map sets the flags up). Each scene's
    hero is picked here, see pick_heroes(); a clip marker named HERO_MARKER overrides the pick
    for its scene. Returns resolve, project, timeline, fps, heroes, clips, {clip id: scene}."""
    resolve, project, timeline, fps = open_timeline()
    scene, marked = {}, {}
    clips = [c for c in timeline_clips(timeline) if linear_node(c) is not None]
    for c in clips:
        flags = c.GetFlagList() or []
        if len(flags) > 1:
            raise Stop(f"{c.GetName()} has flags {', '.join(flags)}: one scene colour a clip, then run this again.")
        scene[c.GetUniqueId()] = flags[0] if flags else NO_FLAG
        if hero_marked(c):
            marked.setdefault(scene[c.GetUniqueId()], []).append(c)
    twice = [f"{s}: {', '.join(h.GetName() for h in found)}" for s, found in marked.items() if len(found) > 1]
    if twice:
        raise Stop(f"More than one clip with a {HERO_MARKER} marker in a scene. Keep one a scene, then run "
                   "this again.\n    " + "\n    ".join(twice))
    order = [s for s in FLAG_COLOURS + (NO_FLAG,) if s in set(scene.values())]
    if ONLY_SCENES:
        unknown = [s for s in ONLY_SCENES if s not in order]
        if unknown:
            say(f"No clip in scene {scene_labels(unknown)}, skipped. The scenes here: {scene_labels(order)}.")
        order = [s for s in order if s in ONLY_SCENES]
        if not order:
            raise Stop("None of the ticked scenes has a clip: nothing to match.")
    clips = [c for c in clips if scene[c.GetUniqueId()] in order]
    say(f"First pass: {len(clips)} clips in {len(order)} scenes. The heroes are picked from the frames "
        "grabbed for matching.")
    scene = {c.GetUniqueId(): scene[c.GetUniqueId()] for c in clips}
    return resolve, project, timeline, fps, {s: marked[s][0] for s in marked}, clips, scene, order


def capture_first_pass(project, timeline, fps: int, clips: list, scene: dict, order: list, marked: dict,
                       still_dir: Path, report: list):
    """Frames of every clip (shot and scene layers off) from the frame cache or grabbed now, the
    heroes picked from them, then each hero grabbed once more with its Linear node on, which is
    what its scene is matched to. Its frame with the node off measures that node. Returns
    stills [(name, path, is_hero)], targets {name: (item, node)}, colours {name: scene},
    hero_off {name: path}."""
    cache = FrameCache(project, timeline)
    stills, targets, colours, seen, names = [], {}, {}, {}, {}
    skin_finder = SkinFinder()
    if skin_finder.reason:
        say(f"  Faces: off, {skin_finder.reason}. Heroes are picked on level only.")
    try:
        progress = Progress("Capture", len(clips))
        for n, item in enumerate(sorted(clips, key=lambda c: c.GetStart()), 1):
            if n > 1:
                progress.step(n - 1)
            name = f"{n:02d}_{item.GetName()}"
            node = linear_node(item)
            if node is None:
                report.append(f"  {name}: skipped, needs exactly one node labelled {LINEAR_LABEL} in layer {LINEAR_LAYER}")
                continue
            path, encoded, problems = cache.frames(project, timeline, item, fps)
            colours[name] = scene[item.GetUniqueId()]
            report.append(f"  {name}: {LINEAR_LABEL} is node {node} of layer {LINEAR_LAYER}"
                          + (f"; {'; '.join(problems)}" if problems else ""))
            if path is None:
                continue
            stills.append([name, path, False])
            targets[name], names[item.GetUniqueId()] = (item, node), name
            small = shrink(encoded, PICK_SIZE)
            seen[name] = (float(small.mean()), skin_finder.face_share(small))
        progress.step(len(clips))
    finally:
        skin_finder.close()
        cache.save()
    say(f"  Frames: {cache.report()}.")

    heroes = {}
    for s in order:
        members = [x[0] for x in stills if colours[x[0]] == s]
        if s in marked and marked[s].GetUniqueId() in names:
            heroes[s] = names[marked[s].GetUniqueId()]
            say(f"  Scene {scene_label(s)}: hero {targets[heroes[s]][0].GetName()} ({HERO_MARKER} marker)")
        elif members:
            hero, why = pick_hero([(seen[m][0], seen[m][1], targets[m][0], m) for m in members])
            heroes[s] = hero
            say(f"  Scene {scene_label(s)}: hero {targets[hero][0].GetName()} ({why})")
        else:
            say(f"  Scene {scene_label(s)}: no frame could be read, left as it is")
    if not heroes:
        raise Stop("No hero could be picked: nothing to match against.")

    hero_off = {}
    for s, name in heroes.items():
        item, node = targets[name]
        graded = still_dir / f"{name}.tif"
        problems = export_ungraded_still(project, timeline, item, fps, graded, node, extras=True, size=CAPTURE_SIZE)
        entry = next(x for x in stills if x[0] == name)
        if graded.exists():
            hero_off[name] = entry[1]
            entry[1], entry[2] = graded, True
        else:
            report.append(f"  {name}: hero, could not grab it with its {LINEAR_LABEL} node on"
                          + (f" ({'; '.join(problems)})" if problems else ""))
    return [tuple(x) for x in stills], targets, colours, hero_off


PLAN_NAME = "first_pass_plan.json"
PLAN_MAX_HOURS = 48        # an older Preview is not reused by First Pass Apply
PLAN_HERO_DRIFT = 0.05     # stops: a hero's Linear node moved more than this since the Preview, so redo


def save_plan(out_dir: Path, project, timeline, runs, targets: dict, colours: dict) -> None:
    """What First Pass Apply needs to write a Preview's values without capturing again."""
    scenes = {}
    for rows, hero_node, _ in runs:
        hero = next(r["clip"] for r in rows if r["note"] == "hero")
        scenes[colours[hero]] = {
            "hero_id": targets[hero][0].GetUniqueId(), "hero": hero, "hero_node": hero_node,
            "rows": [{"id": targets[r["clip"]][0].GetUniqueId(), "clip": r["clip"], "note": r["note"],
                      "gain": None if r["gain"] is None else [round(float(g), 5) for g in r["gain"]]}
                     for r in rows if r["clip"] in targets]}
    with open(out_dir / PLAN_NAME, "w") as f:
        json.dump({"project": project.GetName(), "timeline": timeline.GetName(),
                   "made": datetime.datetime.now().isoformat(timespec="seconds"),
                   "layer": LINEAR_LAYER, "label": LINEAR_LABEL, "scenes": scenes}, f, indent=1)


def latest_plan(project, timeline) -> tuple[Path, dict] | None:
    if not OUT_ROOT.is_dir():
        return None
    cutoff = datetime.datetime.now() - datetime.timedelta(hours=PLAN_MAX_HOURS)
    for path in sorted(OUT_ROOT.glob(f"*/{PLAN_NAME}"), reverse=True):   # run folders are named by time
        try:
            plan = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (plan.get("project"), plan.get("timeline")) != (project.GetName(), timeline.GetName()):
            continue
        if plan.get("layer") != LINEAR_LAYER or plan.get("label") != LINEAR_LABEL:
            continue
        if datetime.datetime.fromisoformat(plan["made"]) < cutoff:
            return None
        return path.parent, plan
    return None


def apply_from_plan(confirmed: bool) -> bool:
    """First Pass Apply from the last First Pass Preview of this timeline: same Gains, nothing
    captured again. Used only when every scene asked for was in that Preview, with the same
    clips, and each hero's Linear node still measures as it did. Returns False to do it all."""
    resolve, project, timeline, fps = open_timeline()
    found = latest_plan(project, timeline)
    if not found:
        return False
    run_dir, plan = found
    scene, items = {}, {}
    for c in timeline_clips(timeline):
        if linear_node(c) is None:
            continue
        flags = c.GetFlagList() or []
        if len(flags) > 1:
            return False   # the full run stops with the reason
        items[c.GetUniqueId()] = c
        scene[c.GetUniqueId()] = flags[0] if flags else NO_FLAG
    wanted = [s for s in FLAG_COLOURS + (NO_FLAG,) if s in set(scene.values())
              and (not ONLY_SCENES or s in ONLY_SCENES)]
    made = plan["made"].replace("T", " ")[:16]
    missing = [s for s in wanted if s not in plan["scenes"]]
    if missing:
        say(f"The Preview of {made} did not cover scene {scene_labels(missing)}: matching from scratch.")
        return False
    changed = [s for s in wanted
               if {r["id"] for r in plan["scenes"][s]["rows"]} != {i for i, v in scene.items() if v == s}]
    if changed:
        say(f"Scene {scene_labels(changed)} changed since the Preview of {made} (clips added, removed or "
            "reflagged): matching from scratch.")
        return False
    say(f"First Pass APPLY from the Preview of {made} ({run_dir.name}): its values, nothing captured again.")
    still_dir = run_dir / "_check"
    still_dir.mkdir(exist_ok=True)
    try:
        # A hero regraded since the Preview would make every value of its scene stale
        for s in wanted:
            entry = plan["scenes"][s]
            hero = items.get(entry["hero_id"])
            node = linear_node(hero) if hero else None
            if node is None or not entry["hero_node"]:
                continue
            graded = still_dir / f"_hero_{s.replace(' ', '_')}.tif"
            export_ungraded_still(project, timeline, hero, fps, graded, node, size=CAPTURE_SIZE)
            now = (measure_hero_node(project, timeline, hero, fps, node, load_still(graded),
                                     still_dir / "_hero_off.tif", CAPTURE_SIZE) if graded.exists() else None)
            before = entry["hero_node"]
            if now is None or abs(np.log2(luma(np.array(now["gain"])) / luma(np.array(before["gain"])))) > PLAN_HERO_DRIFT \
                    or np.abs(np.array(now["power"]) - np.array(before["power"])).max() > 0.02:
                say(f"The hero of scene {scene_label(s)} ({entry['hero']}) was regraded since the Preview: matching from scratch.")
                return False
        runs, targets = [], {}
        for s in wanted:
            entry = plan["scenes"][s]
            rows = []
            for r in entry["rows"]:
                item = items[r["id"]]
                targets[r["clip"]] = (item, linear_node(item))
                rows.append({"clip": r["clip"], "note": r["note"],
                             "gain": None if r["gain"] is None else np.array(r["gain"])})
            runs.append((s, rows, entry["hero_node"]))
        count = sum(1 for _, rows, _ in runs for r in rows if r["gain"] is not None and r["note"] != "hero")
        out_dir = OUT_ROOT / (datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + "_apply")
        if not (confirmed or confirm_write(resolve, count, f"{len(runs)} scenes, heroes of the Preview")):
            say("\n  Cancelled: nothing written.")
            return True
        with write_on_color_page():
            for s, rows, hero_node in runs:
                write_gains(rows, targets, out_dir / s.replace(" ", "_"), hero_node)
        # Check a few shots a scene on the image, not all: the values were checked in the Preview
        for s, rows, hero_node in runs:
            sample = [r for r in rows if r["gain"] is not None and r["note"] != "hero"][:2]
            stills = {}
            for r in sample:
                item, _ = targets[r["clip"]]
                path = still_dir / f"_off_{len(stills)}_{s.replace(' ', '_')}.tif"
                export_ungraded_still(project, timeline, item, fps, path, size=CAPTURE_SIZE)
                if path.exists():
                    stills[r["clip"]] = path
            verify_written(project, timeline, fps, sample, targets, stills, hero_node, still_dir, CAPTURE_SIZE)
    finally:
        shutil.rmtree(still_dir, ignore_errors=True)
    say(f"\n  Written: from the Preview in {run_dir}")
    return True


def run_in_resolve(apply: bool = False, confirmed: bool = False, first_pass: bool = False) -> int:
    """confirmed: the host already asked before writing (MagicScript's destructive tick).
    first_pass: the whole timeline, scenes and heroes as open_first_pass() reads them."""
    if first_pass and apply and apply_from_plan(confirmed):
        return 0
    if first_pass:
        resolve, project, timeline, fps, marked, clips, scene_flag, scene_order = open_first_pass()
        hero_items = []
    else:
        resolve, project, timeline, fps, hero_items, clips = open_scene()
        scene_flag = scenes_by_flag(clips, hero_items)
    hero_ids = {h.GetUniqueId() for h in hero_items}
    if scene_flag and not first_pass:
        loose = [c.GetName() for c in clips if c.GetUniqueId() not in scene_flag]
        clips = [c for c in clips if c.GetUniqueId() in scene_flag]
        if loose:
            say(f"Left as they are, no scene flag: {', '.join(loose)}")
    hero_text = (f"{len(scene_order)} scenes by flag colour, one hero picked for each" if first_pass
                 else f"hero {hero_items[0].GetName()}" if len(hero_items) == 1
                 else f"{len(hero_items)} scenes by flag colour, heroes flagged {HERO_FLAG}" if scene_flag
                 else f"{len(hero_items)} heroes flagged {HERO_FLAG}")
    clean_old_runs()
    start_tc = timeline.GetCurrentTimecode()
    out_dir = OUT_ROOT / datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    still_dir = out_dir / "stills"
    still_dir.mkdir(parents=True, exist_ok=True)
    if apply:
        say(f"Shot match APPLY: {len(clips)} clips, {hero_text}. "
              "Gain will be written into each Linear node, the heroes' are left as they are.\n"
              f"  It writes into the layer the node editor shows: layer {LINEAR_LAYER} must be on screen.\n"
              "  A window asks you to confirm before anything is written.")
    else:
        say(f"Shot match preview: {len(clips)} clips, {hero_text}. Nothing is written to the grade.")

    stills, report, targets, colours, hero_off = [], [], {}, {}, {}
    try:
        if first_pass:
            stills, targets, colours, hero_off = capture_first_pass(
                project, timeline, fps, clips, scene_flag, scene_order, marked, still_dir, report)
            clips = []   # captured above
        progress = Progress("Capture", len(clips))
        for n, item in enumerate(sorted(clips, key=lambda c: c.GetStart()), 1):
            if n > 1:
                progress.step(n - 1)
            name = f"{n:02d}_{item.GetName()}"
            node = linear_node(item)
            if node is None:
                report.append(f"  {name}: skipped, needs exactly one node labelled {LINEAR_LABEL} in layer {LINEAR_LAYER}")
                continue
            path = still_dir / f"{name}.tif"
            is_hero = item.GetUniqueId() in hero_ids
            problems = export_ungraded_still(project, timeline, item, fps, path, node if is_hero else None,
                                             extras=True, size=CAPTURE_SIZE)
            colours[name] = scene_flag.get(item.GetUniqueId()) or item.GetClipColor() or ""
            report.append(f"  {name}: {LINEAR_LABEL} is node {node} of layer {LINEAR_LAYER}"
                          + (f"; {'; '.join(problems)}" if problems else ""))
            if path.exists():
                stills.append((name, path, is_hero))
                targets[name] = (item, node)
        if clips:
            progress.step(len(clips))
    finally:
        timeline.SetCurrentTimecode(start_tc)
    say("\n".join(report))

    try:
        heroes = [name for name, _, is_hero in stills if is_hero]
        if not heroes:
            raise Stop("No still of the hero, so nothing to match against. See the lines above.")
        paths = {name: path for name, path, _ in stills}
        sample = tifffile.imread(str(paths[heroes[0]]))
        extra = [tifffile.imread(str(x)) for x in extra_paths(paths[heroes[0]])]
        extra_format = (f"; {len(extra)} more frames a clip, {extra[0].shape[1]}x{extra[0].shape[0]}, "
                        f"{extra[0].dtype}" if extra else "")
        say(f"\n  Still format: {sample.shape[1]}x{sample.shape[0]}, {sample.dtype}{extra_format}")
        if scene_flag:   # a flagged scene whose hero gave no still has nothing to match against
            lost = sorted({colours[n] for n, _, _ in stills} - {colours[h] for h in heroes})
            if lost:
                say(f"  No still of the hero of scene {scene_labels(lost)}: left as they are.")
                stills = [x for x in stills if colours[x[0]] not in lost]
        if len(heroes) == 1 and not first_pass:
            scenes = {heroes[0]: [(n, p) for n, p, _ in stills]}
            assigned = {}
        else:
            order = [name for name, _, _ in stills]
            if scene_flag:   # colours holds each clip's scene flag, one hero per colour
                by_flag = {colours[h]: h for h in heroes}
                assigned = {n: (by_flag[colours[n]], "") for n in order if n not in heroes}
            else:
                assigned = assign_heroes(order, {n: scene_signature(load_still(paths[n])) for n in order},
                                         heroes, colours)
            scenes = {h: [(h, paths[h])] + [(n, paths[n]) for n in order if n in assigned and assigned[n][0] == h]
                      for h in heroes}
        runs = []
        for k, (hero_name, members) in enumerate(scenes.items(), 1):
            item, node = targets[hero_name]
            flag = f" ({colours[hero_name]})" if scene_flag else ""
            if first_pass:
                say(f"\n  Scene {scene_label(colours[hero_name])}, {k} of {len(scenes)}: hero {hero_name}, "
                    f"{len(members) - 1} shots")
            elif len(heroes) > 1:
                say(f"\n  Scene {k} of {len(scenes)}{flag}: hero {hero_name}, {len(members) - 1} shots")
            hero_node = measure_hero_node(project, timeline, item, fps, node, load_still(paths[hero_name]),
                                          still_dir / f"_hero_off_{k}.tif", CAPTURE_SIZE,
                                          off=hero_off.get(hero_name))
            scene_dir = (out_dir if len(heroes) == 1 and not first_pass
                         else out_dir / (f"scene_{scene_label(colours[hero_name]).split()[0].zfill(2)}_"
                                         f"{colours[hero_name].replace(' ', '_')}" if first_pass
                                         else f"scene_{k:02d}_{colours[hero_name].replace(' ', '_')}" if scene_flag
                                         else f"scene_{k:02d}"))
            rows = match_stills(members, hero_name, scene_dir, hero_node,
                                {n: how for n, (_, how) in assigned.items()})
            print_table(rows, hero_node)
            runs.append((rows, hero_node, scene_dir))
        if first_pass and not apply:
            save_plan(out_dir, project, timeline, runs, targets, colours)
        if apply:
            # A shot whose hero is a close call is not written: a wrong hero is worse than none
            unsure = [n for n, (_, how) in assigned.items() if how.startswith("check its hero")]
            if unsure:
                targets = {n: t for n, t in targets.items() if n not in unsure}
                print(f"\n  {len(unsure)} shots with an unsure hero will NOT be written. Give each one its "
                      "hero's clip colour and run again:\n    " + "\n    ".join(unsure))
            count = sum(1 for rows, _, _ in runs for r in rows
                        if r["gain"] is not None and r["note"] != "hero" and r["clip"] in targets)
            if confirmed or confirm_write(resolve, count, hero_text):
                with write_on_color_page():
                    for rows, hero_node, scene_dir in runs:
                        write_gains(rows, targets, scene_dir, hero_node)
                for rows, hero_node, scene_dir in runs:
                    verify_written(project, timeline, fps, rows, targets, paths, hero_node, still_dir, CAPTURE_SIZE)
            else:
                say("\n  Cancelled: nothing written.")
    finally:
        shutil.rmtree(still_dir, ignore_errors=True)   # 12 MB a clip; the contact sheet shows them
    say(f"\n  Values and contact sheet: {out_dir}")
    return 0


def pick_hero(seen: list) -> tuple:
    """(hero name, why) from [(level, face share, clip, name)] of one scene. Shots with a face
    come first, the third of them where the face is biggest: among those (all shots when none
    has a face), the camera with the most such shots, and of that camera the shot whose level
    is the middle one."""
    rows = []
    for level, face, clip, name in seen:
        title = clip.GetName() or ""
        family = re.match(r"[A-Za-z]+", title)   # C4567.MP4, DJI_..., GS01...: the letters name the camera
        rows.append((level, face, camera_tag(title) or (family.group(0).upper() if family else ""), name))
    faces = sorted((x for x in rows if x[1] >= FACE_SHARE), key=lambda x: -x[1])
    # The third of the face shots where the face is biggest: a figure far away is no reference
    pool = faces[:max(1, -(-len(faces) // 3))] or rows
    count: dict = {}
    for x in pool:
        count[x[2]] = count.get(x[2], 0) + 1
    main = max(count, key=count.get)
    pool = sorted((x for x in pool if x[2] == main), key=lambda x: x[0])
    return (pool[len(pool) // 2][3],
            f"{len(faces)} of {len(rows)} shots show a face" if faces else "no face in this scene")


REPLACE_FLAGS = False      # Scene Map: overwrite flags already on the timeline (set from the dialog)


LOOK_SIZE = 256   # Scene Map: frame size for each clip's look


def shrink(encoded: np.ndarray, size: int) -> np.ndarray:
    """Block average down to about `size` on the longer edge (what Resolve's maxDimension gave)."""
    f = max(1, round(max(encoded.shape[:2]) / size))
    h, w = encoded.shape[0] // f * f, encoded.shape[1] // f * f
    return encoded[:h, :w].reshape(h // f, f, w // f, f, -1).mean((1, 3))


def look_of(encoded: np.ndarray) -> tuple:
    """(median level, warmth, 3 x 4 zone layout) of a frame, see clip_looks()."""
    a = shrink(encoded, LOOK_SIZE)
    y = a @ np.array([0.2126, 0.7152, 0.0722])
    lo, hi = np.percentile(y, 20), np.percentile(y, 95)
    mid = a[(y > lo) & (y < hi)]
    m = (mid.mean(0) if len(mid) else a.reshape(-1, 3).mean(0)) + 1e-4
    h, w = y.shape
    layout = []          # 3 x 4 zones: log2 level, log2 red / blue, log2 green / magenta
    for i in range(3):
        for j in range(4):
            z = a[i * h // 3:(i + 1) * h // 3, j * w // 4:(j + 1) * w // 4].reshape(-1, 3).mean(0) + 1e-3
            zy = float(z @ np.array([0.2126, 0.7152, 0.0722]))
            layout += [float(np.log2(zy)), float(np.log2(z[0] / z[2])),
                       float(np.log2(z[1] / np.sqrt(z[0] * z[2])))]
    return float(np.median(y)), float(np.log2(m[0] / m[2])), layout


def clip_looks(items: dict, clips: list, cache: FrameCache, project, timeline, fps: int) -> dict:
    """{clip id: (median level, warmth, layout)} from each clip's middle frame, small: warmth is
    log2(red / blue) of the mid-tones. Day street, shop, night bar: the scene map splits and joins
    scenes on it (_timeline_inventory.split_by_look, cap_scenes). The frame is the one First Pass
    solves on (shot and scene layers off), grabbed once into the frame cache so First Pass does
    not grab it again."""
    looks, progress = {}, Progress("Grabbing each clip", len(clips))
    for n, c in enumerate(clips, 1):
        item = items.get((c["track"], c["index"]))
        if item is not None and item.GetMediaPoolItem() is not None:
            _, encoded, _ = cache.frames(project, timeline, item, fps)
            if encoded is not None:
                looks[c["id"]] = look_of(encoded)
        progress.step(n)
    return looks


def run_scene_map(confirmed: bool = False, limit: int = len(FLAG_COLOURS) + 1) -> int:
    """Scenes for the whole timeline, written as flags: one colour a scene (at most 16) and the
    smallest scene left with no flag. Scenes come from the footage itself
    (_timeline_inventory.py: recordings, shooting time, the cut). Without `confirmed` it only
    prints the map. With it, the flags of every clip of the enabled tracks are replaced, and
    the hero markers an earlier build added are removed."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _timeline_inventory as inventory_tools
    resolve, project, timeline, fps = open_timeline()
    tracks = [t for t in range(1, (timeline.GetTrackCount("video") or 0) + 1) if timeline.GetIsTrackEnabled("video", t)]
    items = {(t, i): item for t in tracks for i, item in enumerate(timeline.GetItemListInTrack("video", t) or [])}
    say(f"Scene map: reading {len(items)} clips on {len(tracks)} tracks.")
    inventory = inventory_tools.read_timeline(timeline)
    inventory["clips"] = [c for c in inventory["clips"] if (c["track"], c["index"]) in items]
    cache = FrameCache(project, timeline)
    try:
        looks = clip_looks(items, inventory["clips"], cache, project, timeline, fps)
    finally:
        cache.save()
    say(f"  Frames: {cache.report()}. First Pass reuses them for {FRAME_CACHE_HOURS} h.")
    # Look first, cut second, clock last (Ismael, 2026-11-12): the clock and the cut give a first
    # map, the look splits and joins its scenes, then each clip settles where it looks best
    clock = {c["id"]: c["scene"] for c in
             inventory_tools.build_scene_map(json.loads(json.dumps(inventory)), use_cut=False)["clips"]}
    scene_map = inventory_tools.smooth_by_cut(inventory_tools.build_scene_map(inventory))
    scene_map = inventory_tools.cap_scenes(inventory_tools.split_by_look(scene_map, looks), limit, looks)
    scene_map = inventory_tools.refine_by_look(scene_map, looks, clock)
    members: dict = {}
    for c in scene_map["clips"]:
        if c["scene"]:
            members.setdefault(c["scene"], []).append(c)
    by_size = sorted(members, key=lambda s: -len(members[s]))
    unflagged = by_size[-1] if len(by_size) > len(FLAG_COLOURS) else None   # 16 colours: the smallest goes without
    colour, free = {}, list(FLAG_COLOURS)
    for s in sorted(members):
        colour[s] = NO_FLAG if s == unflagged else free.pop(0)
    # Renumber to Ismael's numbering: scene N = Nth flag colour, the unflagged one is 17
    number = {s: int(scene_label(colour[s]).split()[0]) for s in members}
    for c in scene_map["clips"]:
        if c["scene"]:
            c["scene"] = number[c["scene"]]
    members = {number[s]: m for s, m in members.items()}
    colour = {number[s]: v for s, v in colour.items()}

    out_dir = OUT_ROOT / ("scene_map_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"{timeline.GetName()}: {len(members)} scenes"]
    for s in sorted(members):
        cameras: dict = {}
        for c in members[s]:
            cameras[c["camera"]] = cameras.get(c["camera"], 0) + 1
        lines.append(f"  Scene {s:2d}  {colour[s]:9s} {len(members[s]):4d} clips  "
                     + ", ".join(f"{k} x{n}" for k, n in sorted(cameras.items(), key=lambda x: -x[1])))
    aside = [c for c in scene_map["clips"] if not c["scene"]]
    if aside:
        lines.append(f"  Left alone (reference or no media): {', '.join(str(c['name']) for c in aside)}")
    say("\n".join(lines))
    for c in scene_map["clips"]:
        c["flag"] = colour.get(c["scene"], "")
    with open(out_dir / "scene_map.json", "w") as f:
        json.dump({"timeline": timeline.GetName(), "colours": {str(s): v for s, v in colour.items()},
                   "clips": scene_map["clips"], "merges": scene_map["merges"]}, f, indent=1)
    with open(out_dir / "scene_map.txt", "w") as f:
        f.write("\n".join(lines) + "\n")
    if not confirmed:
        say(f"\n  Nothing written to the timeline. Saved: {out_dir}")
        return 0

    already = sum(1 for item in items.values() if item.GetFlagList())
    if already and not REPLACE_FLAGS:
        raise Stop(f"{already} clips already carry flags, so nothing was written. Tick \"Replace existing flags\" "
                   f"to overwrite them with this map (it is saved in {out_dir}).")
    flagged = refused = 0
    for c in scene_map["clips"]:
        item = items[(c["track"], c["index"])]
        item.ClearFlags("All")
        while item.DeleteMarkerByCustomData(HERO_MARKER_DATA):
            pass
        if c["scene"] and colour[c["scene"]] != NO_FLAG:
            if item.AddFlag(colour[c["scene"]]):
                flagged += 1
            else:
                refused += 1
    say(f"\n  Flags written on {flagged} clips" + (f", REFUSED on {refused}" if refused else "")
        + f".\n  Saved: {out_dir}")
    return 0


def measure_hero_node(project, timeline, hero, fps: int, node: int, graded: np.ndarray, path: Path,
                      size: int | None = None, off: Path | None = None) -> dict | None:
    """Gain and Gamma of the hero's Linear node: one more export of the hero with it off, or
    `off` when that frame was grabbed already (First Pass: the frame cache)."""
    problems = []
    if off is not None and off.exists():
        path = off
    else:
        start_tc = timeline.GetCurrentTimecode()
        try:
            problems = export_ungraded_still(project, timeline, hero, fps, path, size=size)
        finally:
            timeline.SetCurrentTimecode(start_tc)
    m = measure_node(load_still(path), graded) if path.exists() else None
    if m is None:
        say("  Hero's Linear node: could not be measured" + (f" ({'; '.join(problems)})" if problems else "")
              + ". Shots are matched without its Gamma.")
        return None
    if m["misfit_stops"] > 0.1:
        say("  Hero's Linear node does more than Gain, Gamma and Offset (curves?): values are approximate.")
    return m


def run_collect(final: bool = False) -> int:
    """Measure the Linear node of a scene matched by hand. Writes nothing to the grade.
    final: also save each clip with its whole grade on (final/), to see what the finished
    grade lines up (faces, surfaces), not only the first pass."""
    resolve, project, timeline, fps, (hero,), clips = open_scene(flags=False)
    clean_old_runs()
    start_tc = timeline.GetCurrentTimecode()
    out_dir = OUT_ROOT / ("collect_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    still_dir, graded_dir = out_dir / "stills", out_dir / "_graded"
    still_dir.mkdir(parents=True, exist_ok=True)
    graded_dir.mkdir()
    if final:
        (out_dir / "final").mkdir()
    say(f"Shot match COLLECT{' FINAL' if final else ''}: {len(clips)} clips, hero {hero.GetName()}. "
          "Measures your Linear nodes; nothing is written to the grade.")
    truth, report, hero_name = {}, [], None
    try:
        progress = Progress("Capture", len(clips))
        for n, item in enumerate(sorted(clips, key=lambda c: c.GetStart()), 1):
            if n > 1:
                progress.step(n - 1)
            name = f"{n:02d}_{item.GetName()}"
            node = linear_node(item)
            if node is None:
                report.append(f"  {name}: skipped, needs exactly one node labelled {LINEAR_LABEL} in layer {LINEAR_LAYER}")
                continue
            off, on = still_dir / f"{name}.tif", graded_dir / f"{name}.tif"
            is_hero = item.GetUniqueId() == hero.GetUniqueId()
            problems = (export_ungraded_still(project, timeline, item, fps, off, extras=True)
                        + export_ungraded_still(project, timeline, item, fps, on, node, extras=is_hero))
            if final:
                problems += export_ungraded_still(project, timeline, item, fps, out_dir / "final" / f"{name}.tif",
                                                  whole_grade=True)
            try:
                m = measure_node(load_still(off), load_still(on)) if off.exists() and on.exists() else None
            except (np.linalg.LinAlgError, ValueError, FloatingPointError):
                m = None
            if m is None:
                problems.append("could not measure the Linear node")
            else:
                truth[name] = m
                if is_hero:
                    hero_name = name
                    on.replace(out_dir / "hero_graded.tif")
                    for k, extra in enumerate(extra_paths(on), 1):
                        extra.replace(out_dir / f"hero_graded__f{k}.tif")
                if m["misfit_stops"] > 0.1:
                    problems.append("the node does more than Gain, Gamma and Offset (curves?): values are approximate")
            report.append(f"  {name}: " + ("; ".join(problems) if problems else "measured"))
        progress.step(len(clips))
    finally:
        timeline.SetCurrentTimecode(start_tc)
        for leftover in graded_dir.glob("*.tif"):
            leftover.unlink()
        graded_dir.rmdir()
    say("\n".join(report))
    if hero_name is None:
        raise Stop("The hero could not be measured, so nothing was saved. See the lines above.")
    (out_dir / "truth.json").write_text(json.dumps({"hero": hero_name, "clips": truth}, indent=1))
    say("\n  Your Linear node as measured:  Gain R / G / B    Gamma R / G / B    Offset R / G / B")
    for name, m in truth.items():
        g, y, o = m["gain"], m["gamma"], m["offset"]
        offset = f"{o[0]:.2f} {o[1]:.2f} {o[2]:.2f}" if m["offset_used"] else "not used"
        say(f"  {name[:40]:40s}  {g[0]:.2f}  {g[1]:.2f}  {g[2]:.2f}    {y[0]:+.2f} {y[1]:+.2f} {y[2]:+.2f}    {offset}"
              + ("  (hero)" if name == hero_name else ""))
    shrink_for_upload(out_dir)
    archive = Path(shutil.make_archive(str(out_dir), "zip", out_dir.parent, out_dir.name))
    shutil.rmtree(out_dir, ignore_errors=True)   # the zip holds it all
    say(f"\n  Saved: {archive}\n  Send that zip: it is one more scene to tune the solver on.")
    show_in_file_browser(archive)
    return 0


def shrink_for_upload(folder: Path) -> None:
    """Every still brought to EXTRA_SIZE (the solver analyses at about that size anyway) and
    saved with lossless zlib compression: a zip about a tenth of the size, same values."""
    for path in folder.rglob("*.tif"):
        img = tifffile.imread(str(path))
        if img.ndim == 3 and img.shape[0] in (3, 4) and img.shape[-1] not in (3, 4):
            img = np.moveaxis(img, 0, -1)
        step = max(1, round(max(img.shape[:2]) / EXTRA_SIZE))
        tifffile.imwrite(str(path), np.ascontiguousarray(img[::step, ::step]), compression="zlib", predictor=2)


def show_in_file_browser(path: Path) -> None:
    """Explorer (or Finder) opened on the folder, with the file selected. Best effort."""
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", f"/select,{path}"])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
    except OSError:
        pass


def run_offline(folder: Path) -> int:
    stills = sorted((p for p in folder.iterdir() if p.suffix.lower() in (".tif", ".tiff")),
                    key=lambda p: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p.name)])
    heroes = [p for p in stills if "HERO" in p.name.upper()]
    if len(heroes) != 1:
        raise Stop(f"Name exactly one still with HERO in it (found {len(heroes)}).")
    rows = match_stills([(p.stem, p) for p in stills], heroes[0].stem, folder / "_shot_match")
    print_table(rows)
    say(f"\n  Values and contact sheet: {folder / '_shot_match'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--stills", type=Path, help="match exported stills offline instead of driving Resolve")
    parser.add_argument("--bench", type=Path, nargs="+", help="score the solver on folders saved by Collect")
    # MagicScript runs this file in a separate ResolvePython, connected to Resolve, with its dialog's settings
    parser.add_argument("--resolve", choices=("preview", "apply", "collect", "collect_final", "scene_map",
                                              "first_pass_preview", "first_pass_apply"),
                        help="drive Resolve in this mode")
    parser.add_argument("--layer", type=int, help=f"layer of the Linear node (default {LINEAR_LAYER})")
    parser.add_argument("--label", help=f"label of the node to measure and write (default {LINEAR_LABEL})")
    parser.add_argument("--out", type=Path, help=f"output folder (default {OUT_ROOT})")
    parser.add_argument("--no-keep-light", action="store_true", help="close the whole gap to the hero")
    parser.add_argument("--hero-flag", help=f"flag colour of the heroes when several scenes run at once (default {HERO_FLAG})")
    parser.add_argument("--scenes", help="first pass: only these scenes, flag colours separated by commas "
                                         f"('{NO_FLAG}' for the unflagged one); all scenes when left out")
    parser.add_argument("--recapture", action="store_true", help="grab every clip again, ignore the frames "
                                                                 "Scene Map or an earlier run kept")
    parser.add_argument("--replace-flags", action="store_true", help="scene map: overwrite flags already set")
    parser.add_argument("--confirmed", action="store_true", help="apply without the confirm window: the caller asked")
    args = parser.parse_args(argv)
    configure(args.layer, args.label, args.out, False if args.no_keep_light else None, args.hero_flag)
    global REPLACE_FLAGS, RECAPTURE
    REPLACE_FLAGS, RECAPTURE = args.replace_flags, args.recapture
    if args.scenes and args.scenes.strip():
        global ONLY_SCENES
        names = {c.lower(): c for c in FLAG_COLOURS + (NO_FLAG,)}
        ONLY_SCENES = tuple(names.get(x.strip().lower(), x.strip()) for x in args.scenes.split(",") if x.strip())
    try:
        if args.stills:
            return run_offline(args.stills)
        if args.bench:
            return run_bench(args.bench)
        if args.resolve:
            with on_edit_page():
                if args.resolve.startswith("collect"):
                    return run_collect(final=args.resolve == "collect_final")
                if args.resolve == "scene_map":
                    return run_scene_map(confirmed=args.confirmed)
                return run_in_resolve(apply=args.resolve.endswith("apply"), confirmed=args.confirmed,
                                      first_pass=args.resolve.startswith("first_pass"))
        # The same file does three jobs, picked by the name it is saved under in the Scripts
        # folder. The Scripts menu does not set __file__, but the code object knows its file.
        stem = Path(main.__code__.co_filename).stem.lower()
        if "collect" in stem:
            return run_collect(final="final" in stem)
        return run_in_resolve(apply="apply" in stem)
    except Stop as stop:
        say(stop)
        return 2


if __name__ == "__main__":
    if "resolve" in globals():
        main([])   # inside Resolve: sys.exit would only print a traceback in the console
    else:
        sys.exit(main())
