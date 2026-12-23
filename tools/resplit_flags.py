# Re-split chosen flag colours of the current timeline into more scenes, using the free flags.
# usage: resplit.py <engine.py> <out.json> <colours,comma> [--limit N] [--write]
import sys, json, runpy, os
from pathlib import Path

engine_path, out_path, colours = sys.argv[1], sys.argv[2], sys.argv[3].split(",")
limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
write = "--write" in sys.argv
E = runpy.run_path(engine_path, run_name="shot_match_engine")
sys.path.insert(0, str(Path(engine_path).parent))
import _timeline_inventory as inv

resolve, project, timeline, fps = E["open_timeline"]()
tracks = [t for t in range(1, (timeline.GetTrackCount("video") or 0) + 1) if timeline.GetIsTrackEnabled("video", t)]
items = {(t, i): it for t in tracks for i, it in enumerate(timeline.GetItemListInTrack("video", t) or [])}
flag_of = {k: (it.GetFlagList() or [""])[0] for k, it in items.items()}
used = set(flag_of.values())
free = [f for f in E["FLAG_COLOURS"] if f not in used]
target = {k for k, f in flag_of.items() if f in colours}
print(f"{len(target)} clips in {', '.join(colours)}; free flags: {', '.join(free)}")

inventory = inv.read_timeline(timeline)
inventory["clips"] = [c for c in inventory["clips"] if (c["track"], c["index"]) in target]
cache = E["FrameCache"](project, timeline)
try:
    looks = E["clip_looks"](items, inventory["clips"], cache, project, timeline, fps)
finally:
    cache.save()
print("frames:", cache.report())

limit = limit or len(colours) + len(free)
clock = {c["id"]: c["scene"] for c in inv.build_scene_map(json.loads(json.dumps(inventory)), use_cut=False)["clips"]}
# Shooting time first (locations), the cut smooths it, the look splits mixed runs, then cap with looks
import numpy as np, math
PEN = float(os.environ.get("PEN", "6")); MINLEN = int(os.environ.get("MINLEN", "3")); TOUCH = float(os.environ.get("TOUCH", "0.3"))
sm = {"clips": [{"track": c["track"], "index": c["index"], "name": c.get("name"), "id": c.get("id"),
                 "record_start": c.get("record_start") or 0, "scene": 1} for c in inventory["clips"]]}
order = sorted(sm["clips"], key=lambda c: (c["record_start"], c["track"]))
def feat(lk):
    lev, warm, lay = lk[0], lk[1], np.array(lk[2]).reshape(3, 4, 3)
    return [math.log2(max(lev, 1e-4)), warm, lay[..., 1].mean(), lay[..., 2].mean(), lay[..., 1].std(), lay[..., 2].std(),
            lay[0, :, 0].mean() - lay[2, :, 0].mean(), lay[0, :, 1].mean(), lay[..., 0].std()]
import tifffile
cidx = json.load(open(cache.dir / "index.json"))
def frame_feat(cid):
    e = cidx.get(cid)
    if not e: return None
    a = tifffile.imread(cache.dir / e["file"])[..., :3].astype(np.float32)
    a = a[::4, ::4]; a /= max(float(a.max()), 1e-6)
    y = a @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    rows = np.flatnonzero(y.max(1) > 0.02); cols = np.flatnonzero(y.max(0) > 0.02)
    if len(rows) < 8 or len(cols) < 8: return None
    a = a[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]          # active picture, borders dropped
    lev = float(np.median(a @ np.array([0.2126, 0.7152, 0.0722])))
    m = a.reshape(-1, 3).mean(0) + 1e-4
    lay = E["look_of"](a)[2]
    return (lev, float(np.log2(m[0] / m[2])), lay)
fl = {c["id"]: frame_feat(c["id"]) for c in order}
seen = [c for c in order if fl.get(c["id"])]
print("clips with a frame:", len(seen), "of", len(order))
X = np.array([feat(fl[c["id"]]) for c in seen]); X = (X - X.mean(0)) / (X.std(0) + 1e-6)
n = len(seen); cs = np.vstack([np.zeros(X.shape[1]), np.cumsum(X, 0)]); cq = np.r_[0, np.cumsum((X ** 2).sum(1))]
def cost(i, j):
    m = j - i; s1 = cs[j] - cs[i]; return (cq[j] - cq[i]) - (s1 @ s1) / m
best = [0.0] + [math.inf] * n; back = [0] * (n + 1)
for j in range(MINLEN, n + 1):
    for i in [0] + list(range(MINLEN, j - MINLEN + 1)):
        if best[i] < math.inf:
            v = best[i] + cost(i, j) + PEN
            if v < best[j]: best[j], back[j] = v, i
runs, j = [], n
while j > 0: runs.append((back[j], j)); j = back[j]
runs.reverse(); print("runs along the cut:", len(runs))
# Agglomerate runs (Ward on run means), neighbours in the cut get a bonus
groups = [{"runs": [k], "n": j - i, "sum": cs[j] - cs[i]} for k, (i, j) in enumerate(runs)]
def ward(a, b):
    ma, mb = a["sum"] / a["n"], b["sum"] / b["n"]; d = (a["n"] * b["n"] / (a["n"] + b["n"])) * ((ma - mb) @ (ma - mb))
    touch = sum(1 for x in a["runs"] for y in b["runs"] if abs(x - y) == 1)
    return d * (1 - TOUCH * min(touch, 3) / 3)
while len(groups) > limit:
    best_pair = min(((ward(groups[x], groups[y]), x, y) for x in range(len(groups)) for y in range(x + 1, len(groups))))
    _, x, y = best_pair; g = groups[x]
    g["runs"] += groups[y]["runs"]; g["n"] += groups[y]["n"]; g["sum"] = g["sum"] + groups[y]["sum"]; del groups[y]
label = {}
for gi, g in enumerate(groups, 1):
    for k in g["runs"]:
        i, j = runs[k]
        for c in seen[i:j]: label[c["id"]] = gi
last = 1
for c in order:
    last = label.get(c["id"], last); c["scene"] = last
# Colours: each original colour stays on the new scene holding most of its clips; the rest take free flags
orig = {(c["track"], c["index"]): flag_of[(c["track"], c["index"])] for c in sm["clips"]}
members = {}
for c in sm["clips"]:
    if c["scene"]:
        members.setdefault(c["scene"], []).append(c)
assign, left = {}, list(free)
pairs = sorted(((sum(1 for c in m if orig[(c["track"], c["index"])] == col), s, col)
                for s, m in members.items() for col in colours), reverse=True)
taken_col = set()
for n, s, col in pairs:
    if s not in assign and col not in taken_col and n > 0:
        assign[s], _ = col, taken_col.add(col)
for s in sorted(members, key=lambda s: -len(members[s])):
    if s not in assign:
        assign[s] = left.pop(0)
lines = []
for s in sorted(members, key=lambda s: -len(members[s])):
    from collections import Counter
    src = Counter(orig[(c["track"], c["index"])] for c in members[s])
    lv = [looks[c["id"]] for c in members[s] if c["id"] in looks]
    lines.append(f"  {assign[s]:9s} {len(members[s]):4d} clips  from {dict(src)}")
print("\n".join(lines))
rows = [{"track": c["track"], "index": c["index"], "id": c["id"], "name": c["name"], "flag": assign.get(c["scene"], ""),
         "was": orig[(c["track"], c["index"])], "record_start": c["record_start"]} for c in sm["clips"]]
json.dump({"timeline": timeline.GetName(), "rows": rows, "summary": lines}, open(out_path, "w"), indent=1)
if write:
    n = 0
    for r in rows:
        if r["flag"] and r["flag"] != r["was"]:
            it = items[(r["track"], r["index"])]
            it.ClearFlags("All")
            n += bool(it.AddFlag(r["flag"]))
    print(f"Reflagged {n} clips.")
