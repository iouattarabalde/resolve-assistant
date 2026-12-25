# Resolve Assistant

Scripts that do the assistant's side of a grading job : checking what comes in, and checking
what goes out. Built for one freelance suite, kept generic : no client names, no paths beyond
Resolve's defaults.

## qc_check.py

QC of graded renders against their sources, before anything is sent to a client. Read-only :
it never writes into the render or source folders and never touches Resolve.

```
python qc_check.py RENDERS --sources CAMERA_MEDIA --edl CUT.edl
```

| Check | FAIL when |
|---|---|
| Inventory | a source, or an EDL clip, has no render with the same name |
| Codec | codec or profile differs from `--codec` (default `prores4444`) |
| Format | resolution or frame rate differs from the source, or from `--resolution` / `--fps` |
| Handles | the render does not cover each EDL event plus `--handles` (default 24), or runs outside the source media |
| Frames | a black run of 3 frames or fewer inside the clip. Possible flash frames are a WARN |
| Levels | never : luma outside video range is a WARN, since some deliveries allow it |
| Audio | no audio stream, with `--audio` |

It writes two files to `qc_reports/` : the full report, and a short client summary, written
only when nothing failed. Exit code 0 means no FAIL, 1 means at least one FAIL, 2 means the
check could not run. A check that crashes is reported as a FAIL, never as a pass.

**Limits of v1.** Sources that ffprobe cannot read (R3D, BRAW) are compared to the spec only,
and a short handle against them is a WARN, since the media length is unknown. Drop-frame
timecode is read as non-drop. EDL only, CMX3600 : no XML or AAF yet. The black and flash
thresholds are tuned on test patterns, not yet on real footage.

### Needs

Python 3.9 or later and ffmpeg/ffprobe on the PATH. Standard library only.

### Tests

```
python -m unittest tests.test_qc_check -v
```

Builds a clean delivery and a broken one with ffmpeg (wrong frame rate, a 12-frame head
handle, a renamed clip, one black frame) and checks that the first passes and each fault in
the second is caught.

## prep_report.py

What a client delivery holds, before any grading. Read-only, like `qc_check.py`, whose
probing and EDL code it reuses.

```
python prep_report.py DELIVERY --edl CUT.edl
```

It groups the clips by codec, resolution and frame rate, then flags : clips in the cut but not
delivered, cuts running outside the media, handles under `--handles` (default 24), unreadable
files, missing timecode, duplicate names, mixed frame rates, and a missing reference or timeline.
With an EDL it also counts transitions, retimes and unused clips, the signals of conform work.
It never turns them into hours or a price. The report goes to `prep_reports/`, same exit codes
as `qc_check.py`.

**Limits of v1.** CMX3600 EDL only : an XML or AAF is listed, not read. RAW clips and frame
sequences are counted, their handles are not checked. Handles are measured with the clip's own
frame rate, so check retimed and off-speed clips by eye. A reference is recognised by a file or
folder named ref, reference or offline.

```
python -m unittest tests.test_prep_report -v
```

## archive_copy.py

Copies a finished project to an archive drive and proves the copy is complete. It never deletes
and never overwrites : clearing the source stays a manual decision.

```
python archive_copy.py copy PROJECT ARCHIVE_ROOT
python archive_copy.py verify ARCHIVED_PROJECT
python archive_copy.py compare A B
```

`copy` writes each file under a temporary name, re-reads it, then gives it its real name. The
checksums go in `_CHECKSUMS.b2` inside the archived project. A stopped run continues with the same
command. `verify` re-reads an archive years later. `compare` says whether everything in A is also
in B, for a copy made by another tool ; `--quick` checks names and sizes only and misses
corruption. Exit codes : 0 complete, 1 problem, 2 could not run.

**Limits.** The re-read right after a copy may come from memory rather than the disk : before
clearing a source, eject the drive, plug it back in and run `verify`. System files (`.DS_Store`,
`Thumbs.db`, `._*`) are left out. Links are reported as problems, never followed.

```
python -m unittest tests.test_archive_copy -v
```

## cut_compare.py

What changed between two versions of a cut, seen from the grade : for a re-edit after picture lock.

```
python cut_compare.py OLD.edl NEW.edl --fps 23.976
```

It lists the shots to grade (new clip, or another part of a known one), the shots to render again
(longer than the old render with its `--handles`, default 24), changed speeds, moved shots and
removed shots, with their screen time. When there is work it also writes an EDL of markers for the
new timeline : red to grade, yellow to render again, purple for speed. Exit codes : 0 nothing to
do, 1 work, 2 could not run.

**Limits.** CMX3600, non-drop-frame, one video track per EDL. Clips are matched by name, so a
renamed file reads as new. Reframes, effects and the extra frames a dissolve
needs are not measured : check them against the reference. The marker file follows Resolve's format but has not
been imported in Resolve yet.

```
python -m unittest tests.test_cut_compare -v
```

## notes_markers.py

A client's timecoded notes, pasted as text, to an EDL of colored markers for Resolve.

```
python notes_markers.py notes.txt --fps 23.976 --name PROJECT_v2_Notes_Client
```

A note starts with its timecode : `03:31`, `03.31`, `01:03:31`, `01:00:03:12`, or a range. Lines
under it continue it ; a line on its own after a blank one is a general note, on the first frame.
Notes counted from zero are moved to `--start` (default 01:00:00:00). Colors come from keywords in
French and English : yellow for level, cyan for color, red for a mistake, green for general notes,
purple for the rest. A timecode it cannot read stops it, with the line number, and writes nothing.

**Limits.** `MM:SS` is read as timecode. A web player shows real time, which at 23.976 or 29.97 fps
drifts by 3.6 s per hour. It does not know where the timeline ends. The colors are a first guess.

```
python -m unittest tests.test_notes_markers -v
```

## Color Assistant, the window

`app/Color Assistant.pyw` is one window with four tabs, in the order of a job : *Prep*, *Grade*,
*Deliver*, *Archive*. Needs `pip install PySide6`.

On Windows, `powershell -ExecutionPolicy Bypass -File app\install.ps1` adds it to the Start menu, from
where it can be pinned to the taskbar. It still runs from this folder, so an update needs no new
install. Run it again after moving the folder or changing Python ; `-Remove` takes it away.

- The script pages build the command of a script above and show its report. Two can run at once.
- The live pages follow Resolve through `resolve_watch.py`, a separate process that runs only while
  a page needs it. They need Resolve Studio with external scripting set to Local.
- Everything the window remembers is in `~/.color-assistant` : settings, notes, thumbnails.

Anything that changes Resolve starts with your click, is refused if the timeline changed in the
meantime, and counts as done only when Resolve answers `True`. The live pages were tested against
a fake Resolve (`tests/fake_resolve`), not yet on a real project.

Every text of the window is in English ; `tests/test_app.py` fails on a French one. Client notes are
still read in French and English.

To add a tool, write a page in its own file and add it to `PLACES` in `app/app.py`.

### Notes

The timeline's markers and your own notes in one list to tick off, with the clip under the playhead
and every other place it is used. A click moves the playhead ; nothing else changes in Resolve.

- A note belongs to a media and a source frame, so it follows its shot when the cut changes.
  *More > Bring notes from…* brings the notes of another timeline of the project.
- Thumbnails are taken on the Color page, when the playhead rests on a noted shot.
- Ctrl+Z undoes ticks and edits. *More > Export as PDF…* prints the list.
- Your notes are saved as text. The client's markers are not : only a hash of each tick is kept.

*Notes to markers* can also put pasted notes straight into the open timeline, and take back
that batch.

### Find clips

Filters the clips of the timeline by name, reel, codec, resolution, frame rate, bit depth, camera,
color, flag, group, state and zone, all combined. A click moves the playhead. The clips found, or
the ones selected, can take a color, a flag or a group, be enabled or disabled, or be sorted into
colors or groups by one of those values. A clip that already has a group keeps it unless asked,
because a group brings its Pre-Clip and Post-Clip. *Undo* puts back what was there, except on
clips changed since.

### Scenes

Groups the clips into scenes, one flag color each, and matches a scene to its hero with
`shot_match.py`. Nothing of the solver is copied : `scene_match.py` calls it in its own process.

1. Select pictures, choose a scene, “Move”. The flag replaces the one the clip had. “Suggest
   scenes” runs Scene Map and asks before setting any flag. A flag can follow the media to
   its other uses ; the page says so when that happens.
2. “Hero” puts a clip marker named Hero, the one First Pass reads. “Suggest a hero” asks
   ShotMatch for one. Grade the hero's `Linear` node.
3. “Match scene” shows the hero's face and each shot's, before and after, all at one size ;
   “Full frames” shows the frames, the hero's beside them. The faces lead (`face_match.py`) : the level of the main
   face goes to the hero's, its hue part of the way (`HUE`, then `WB_SHARE`), and all shots of one source file get one
   value, unless face and set both say the light changed. A shot without a usable face is matched
   on the set, and says so. A finished edit in one file, cut back into shots, is recognised (6 shots
   or more, over half of them end to end in the file) : there each camera angle counts as a source
   of its own. “Set” matches everything on the set. It writes nothing : nodes go off for the
   capture and come back, also when stopped. The first run of a session says so before Resolve
   changes page. Shots to look at first come first (unsteady
   measure, or more than 1.5 stop from the hero) : a help, not a proof.
4. “Write” replaces the Gain of the `Linear` node of the ticked shots, in the version they are
   on. A trial goes first into a temporary copy of one grade, because `SetCDL` writes into the layer
   on screen and Resolve cannot say which one that is. Then each shot has a copy, “Before ShotMatch”,
   until its image is checked : the copy is deleted, or takes its place back if the image does not
   follow. Clips on a remote version, and nodes that hold more than a Gain, are left alone.
5. “Restore previous” writes back the Gain each node had, measured before the match, with the
   same checks. A shot graded since is left as it is.

Tick “New frames” after changing layers 1 or 2 : frames are kept 48 h (see `shot_match.py`).
Previews and the list of what was written live in `~/.color-assistant/scenes`.
Writing in the current version and restoring were each done once in a real project, on 29 shots
(2026-12-23). Try it on a copy of a project first.

### Nodes on/off

Up to five switches, by node label, for the current clip or the whole timeline. Only what a switch
turned off comes back on : a node you had off yourself stays off. The list is written to
`~/.color-assistant/switched_off.json` before the first node goes dark, so *Turn all back on* works
even after a crash. The keys Ctrl+Alt+F1 to F5 work inside Resolve while the window is open.
Needs Resolve 21.2, the first version that can read whether a node is on.

A node is remembered in the version that was active. Load another version while it is off, and the
first one stays off.

### Pre-render check

Reads every node of the timeline, the groups and the clips. Reports the ones that are on and carry
a name you watch for (by default *Checker* and *Face-Off*, in the label, the OFX or the LUT), and
the ones a switch left off. Reading nothing is reported as not checked, never as a pass.

### Renders from markers

One render per marker, chosen by color, text, skip and limit. Names are built from a pattern
(number, marker name, note, timecode, length, timeline), and all shown before anything is added. A
double, an empty name or a file already in the folder blocks the button. Adding is all or none : a
refused job, or in and out points that do not read back, takes the others off the queue. Loading
the preset replaces the current Deliver settings. Nothing is ever started.

```
python -m unittest tests.test_app tests.test_live_notes tests.test_clips tests.test_nodes tests.test_render -v
```

## shot_match.py

First-pass shot matching on the Color page. Park the playhead on the hero, select the other
clips of the scene, run the script. Each clip is matched to the hero as graded, with Gain
R/G/B only, in the node labelled `Linear` at the head of layer 3.

### In MagicScript (retired)

ShotMatch is now used from Color Assistant, “Scenes”. This wrapper still builds, but is no longer
installed.

One script, **ShotMatch** (Colour), with a Mode box: Scene Map, First Pass Preview, First Pass
Apply, Collect or Collect Final. Scene Map gives each scene of the timeline its own flag colour
(on a timeline that already has flags, only when "Replace existing flags" is ticked). First
Pass picks a hero in each flagged scene and matches every other shot to it; Preview writes
nothing, Apply writes Gain into each shot's Linear node. Collect and Collect Final measure a
scene matched by hand. The layer, node label, output folder, scenes to run and "Recapture
frames" are boxes in its dialog.
Build it from this repo, never edit the copies:

```
python magicscript/build.py      # -> dist/magicscript/Colour/: shot_match.py, _shot_match_engine.py, _timeline_inventory.py
```

Copy the three files into
`%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\MagicScript\scripts\Colour\` and press
Reload. MagicScript skips files starting with `_`, so the engine (a copy of `shot_match.py`) is
not listed. The script installs numpy, tifffile, Pillow and MediaPipe into MagicScript's
`pydeps` on first run, then runs the engine in a separate ResolvePython connected to Resolve
(`--resolve MODE`), so nothing compiled loads into Resolve. That needs Preferences > System >
General > External scripting using: Local. MediaPipe goes in without OpenCV, matplotlib and
sounddevice, which the skin segmenter never uses.

The script is flagged destructive, so MagicScript asks for its "I understand" tick on every
run, Preview and Collect included: MagicScript can only make the tick depend on a yes/no box,
not on a choice. Apply passes `--confirmed`, so the engine's own window does not open.
SetCDL still writes into the layer the node editor shows, hence the warning in the dialog.

Several scenes in one run: flag every clip of a scene in that scene's colour (scene 1 Blue,
scene 2 Cyan...), grade the Linear node of one hero per scene and give that hero the Green
flag as well (Green is the hero flag; pick another in the dialog). Select the whole timeline
and run. Clips with no scene flag are left as they are. The run stops if a scene has no
hero or two, or a clip carries two scene colours. Each scene gets its own table and folder
(`scene_01_Blue/`...). Collect always uses the playhead hero.

Without scene flags, flagged heroes still work the old way: each shot goes to the hero it
shares most with (colours and their brightness against the frame's median), its two
neighbours on each side voting, and a shot with the clip colour of exactly one hero goes to
that hero. On a real 214-clip episode that mixed scenes, so prefer the flags.

### From the Scripts menu

Install it twice in
`%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\`:

| Saved as | Does |
|---|---|
| `Shot Match Preview.py` | prints the values, saves a CSV and a before/after contact sheet to `~/Code/ShotMatch/`. Writes nothing into the grade. |
| `Shot Match Apply.py` | the same, then writes Gain into each shot's Linear node. The hero is left as it is |
| `Shot Match Collect.py` | on a scene you matched by hand: measures what each Linear node does and saves it to `~/Code/ShotMatch/collect_*/`. Writes nothing into the grade |
| `Shot Match Collect Final.py` | the same, on a finished scene, plus each clip with its whole grade on (`final/`), to see what the finished grade lines up. Writes nothing into the grade |

The file decides from its own name : only a name containing "Apply" writes. Output appears in
Workspace > Console; the first line says PREVIEW, APPLY or COLLECT.

Collect exports each clip twice, Linear node off then on, with every other node of layers 3
and 4 off both times, so only the Linear node is measured. Its Gain, Gamma and Offset per
channel are fitted to the pair (within 0.01 of the wheels on a real 21.1 scene). One Offset
unit is only 0.0073 linear, so an untouched wheel would read anywhere from 24.9 to 25.3:
Offset is reported as used only when it sits 0.25 unit or more from 25 and clearly explains
the frame better; otherwise it reads "not used". A node with curves or saturation is flagged. It saves the
stills with the node off, the hero with it on (`hero_graded.tif`) and `truth.json`, zips
them, keeps only the zip and opens Explorer on it.

`~/Code/ShotMatch/` stays small : Preview and Apply delete their stills (12 MB a clip)
once solved and keep the CSV, the contact sheet and the list of clips written. At the start
of every run, runs older than 30 days are deleted (`KEEP_DAYS`). Only the names the script
creates are touched; anything else in that folder is left alone. Each collected scene is one
more scene to score and tune the solver on:

```
python shot_match.py --bench FOLDER [FOLDER ...]    # solver vs hand, per shot and overall
```

What it does to the project while it runs :

- exports the middle frame of each clip with `ExportFrame` (21.1.2), without moving the playhead, plus two smaller frames (at 20 % and 80 % of the clip) that the solver pools with it; on older versions it moves the playhead to the middle frame only, and back;
- prints its progress and the time left in the Console every 10 s;
- switches off every node of layers 3 and 4 and of the group Post-Clip graph (the hero's
  Linear node stays on), exports a still, then switches them back on. A node you
  had switched off yourself stays off (Resolve 21.2 and later ; before, the API could not read
  it and the node came back on);
- Apply only : **show layer 3 in the node editor before running.** `SetCDL` has no layer
  argument and writes into whichever layer is on screen (run from layer 4, it wrote node 1
  of layer 4). The 21.1 API has no call to pick or read that layer, so after the solve a
  window asks you to confirm layer 3 is showing. Cancel, or closing it, writes nothing.
  Without that window (run from a terminal) nothing is written.
- Apply only : `SetCDL` replaces the Linear node's wheels. Lift, Gamma or Gain set by hand
  in that node are lost, and Resolve cannot undo it. Duplicate the timeline first.

A clip is skipped unless it has exactly one node labelled `Linear` in layer 3.

Tested on Resolve Studio 21.1 : `SetCDL` with the Linear node's index lands on layer 3, and
Slope maps one to one onto Gain R/G/B. A CDL Offset does not reach the Offset wheel (it is
folded into Gain), so the script writes Offset 0 and Power 1.

How it matches : exposure from the surfaces both shots share (pixels grouped by colour, each
group votes how many stops apart the shots are), pulled 40 % towards skin when both frames
show skin. Skin comes from MediaPipe's multiclass selfie segmenter; without MediaPipe it
matches on surfaces only. White balance from the same colour groups, and only half of its
shift from the hero is applied (`WB_SHARE`) : part of what differs is the set, not the light.
In Color Assistant, shots matched on a face take their balance from the face, and the same half
of its shift.
Tuned on two scenes against hand matches, the half on a hand grade of 1,032 shots.

Shots of one camera angle get one Gain, as in a hand first pass: shots whose thumbnails (black bars left out)
correlate above 0.9 form a group and take its median Gain, or the hero's own Gain when the
hero is in it. A shot solved more than ⅓ stop from its group keeps its own value (the light
moved). The hero is also exported with its Linear node off, to measure its Gain, Gamma and Offset:
shots are solved under the hero's Gamma and Offset. Apply writes all three through
`SetCDL`: the shot's Gain as Slope, the hero's Offset as CDL Offset, its Gamma as Power.
Which wheels Resolve shows them on is up to Resolve (a CDL Offset does not move the Offset
wheel), so after writing, Apply exports each shot with only its Linear node on and checks
on the image that the node does what was intended; a gap over 0.05 stop is reported.

Bench, three scenes and 32 shots matched by hand : 31 within ⅓ stop, exposure error RMS
0.18 stop, white balance RMS 0.07 stop.

```
python shot_match.py --stills FOLDER    # offline, on DaVinci Intermediate TIFFs, one named *HERO*
```

### Needs

Resolve Studio 21.0.4 or later (for `Timeline.GetSelectedClips()`), Python 3.9 or later,
and `pip install numpy tifffile pillow mediapipe`. The skin model (16 MB) is downloaded to
`~/.shot_match/` on first run.

### Tests

```
python -m unittest tests.test_shot_match tests.test_shot_match_resolve tests.test_magicscript -v
```

The first builds a hero and a shot one stop brighter and slightly warmer, framed
differently, and checks the solver gives the inverse gain. The second runs the Resolve side
against a fake Resolve : which nodes are off at export, the playhead and nodes restored,
and Gain written to the shot only in apply mode; Collect measuring a known hand Gain and
the bench scoring it. The third checks the MagicScript wrapper passes the dialog's settings
to the engine and relays its lines and errors.

## timeline_inventory.py

Read-only inventory of a timeline and a scene map built from it, with no flags. `read_timeline`
lists every video clip with its camera, source recording and timecode (getters only, nothing
is written to Resolve). `build_scene_map` groups the clips into recordings (same source file),
cameras and scenes (recordings whose shooting times touch or overlap, whatever the cut order).
Clips with no time-of-day timecode take the vote of their timeline neighbours.

```
python timeline_inventory.py INVENTORY.json
```

Standard library only. Tests : `python3 -m unittest tests.test_timeline_inventory -v`
