#!/usr/bin/env python3
"""Copy a finished project to an archive drive, with checksums, and prove it is complete.

It never deletes and never overwrites. Clearing the source stays a manual decision.
Standard library only.

    python archive_copy.py copy PROJECT ARCHIVE_ROOT     PROJECT -> ARCHIVE_ROOT/PROJECT
    python archive_copy.py verify ARCHIVED_PROJECT       re-read against its checksums
    python archive_copy.py compare A B [--quick]         is everything in A also in B?

Exit code: 0 = complete, 1 = at least one problem, 2 = the command could not run.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import shutil
import sys
import unicodedata
from pathlib import Path

MANIFEST = "_CHECKSUMS.b2"       # same line format as b2sum
PART = ".archive-part"           # a copy in progress; never a finished file
BLOCK = 8 * 1024 * 1024
JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini"}
JUNK_DIRS = {"$recycle.bin", "system volume information", ".spotlight-v100", ".trashes",
             ".fseventsd"}


def scan(root: Path) -> tuple[dict[str, Path], list[str], int]:
    """Files by relative path, problems met while listing, and system files left out."""
    files: dict[str, Path] = {}
    problems: list[str] = []
    junk = 0

    def unreadable(e: OSError) -> None:
        problems.append(f"{e.filename} : folder unreadable ({e.strerror})")

    for here, dirs, names in os.walk(root, onerror=unreadable):
        base = Path(here)
        for d in list(dirs):
            p = base / d
            if d.lower() in JUNK_DIRS:
                dirs.remove(d)
                junk += 1
            elif p.is_symlink() or p.is_junction():
                dirs.remove(d)
                problems.append(f"{p.relative_to(root).as_posix()} : link to a folder, not followed")
        for n in names:
            p = base / n
            rel = p.relative_to(root).as_posix()
            if n.lower() in JUNK_FILES or n.startswith("._"):
                junk += 1
            elif rel == MANIFEST or n.endswith(PART):
                continue
            elif p.is_symlink():
                problems.append(f"{rel} : link to a file, not followed")
            else:
                files[rel] = p
    return files, problems, junk


def digest(path: Path) -> str:
    with path.open("rb") as f:
        h = hashlib.blake2b()
        while block := f.read(BLOCK):
            h.update(block)
    return h.hexdigest()


def read_manifest(folder: Path) -> dict[str, str]:
    path = folder / MANIFEST
    out: dict[str, str] = {}
    if path.exists():
        for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
            if not line:
                continue
            sums, sep, rel = line.partition("  ")
            if not sep or len(sums) != 128:
                raise RuntimeError(f"{path} : line {n} is damaged")
            out[rel] = sums
    return out


def write_manifest(folder: Path, sums: dict[str, str]) -> None:
    tmp = folder / (MANIFEST + PART)
    tmp.write_text("".join(f"{sums[r]}  {r}\n" for r in sorted(sums)), encoding="utf-8", newline="\n")
    os.replace(tmp, folder / MANIFEST)


def copy_file(src: Path, dst: Path) -> str:
    """Copy through a temporary name, re-read the copy, then give it its real name."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + PART)
    before = src.stat()
    h = hashlib.blake2b()
    with src.open("rb") as fi, tmp.open("wb") as fo:
        while block := fi.read(BLOCK):
            h.update(block)
            fo.write(block)
        fo.flush()
        os.fsync(fo.fileno())
    after = src.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise OSError("the source changed during the copy")
    if digest(tmp) != h.hexdigest():
        raise OSError("the copy does not match the source")
    os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
    if dst.exists():
        raise OSError("the destination appeared during the copy")
    os.rename(tmp, dst)
    return h.hexdigest()


def copy(project: Path, root: Path, say=print) -> list[str]:
    dest = root / project.name
    if dest == project or project in dest.parents or dest in project.parents:
        raise RuntimeError("source and archive are inside each other")
    files, problems, junk = scan(project)
    if not files:
        raise RuntimeError(f"no file found in {project}")
    need = sum(p.stat().st_size for r, p in files.items() if not (dest / r).exists())
    free = shutil.disk_usage(root).free
    if need > free:
        raise RuntimeError(f"not enough space : {need / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free")
    sums = read_manifest(dest)
    copied = same = 0
    dest.mkdir(exist_ok=True)
    try:
        for n, (rel, src) in enumerate(files.items(), 1):
            dst = dest / rel
            say(f"[{n}/{len(files)}] {rel}")
            try:
                if dst.exists():
                    s = digest(src)
                    if not dst.is_file() or digest(dst) != s:
                        problems.append(f"{rel} : a different file is already in the archive, left as is")
                        continue
                    same += 1
                else:
                    s = copy_file(src, dst)
                    copied += 1
                sums[rel] = s
            except OSError as e:
                problems.append(f"{rel} : {e}")
    finally:                      # an interrupted run keeps the proof of what it finished
        write_manifest(dest, sums)
    say(f"{copied} copied, {same} already there and identical, {junk} system item(s) left out")
    return problems


def verify(folder: Path, say=print) -> list[str]:
    sums = read_manifest(folder)
    if not sums:
        raise RuntimeError(f"no {MANIFEST} in {folder} : nothing to verify against")
    problems = []
    for n, (rel, expected) in enumerate(sums.items(), 1):
        say(f"[{n}/{len(sums)}] {rel}")
        try:
            if digest(folder / rel) != expected:
                problems.append(f"{rel} : content changed since the archive was made")
        except FileNotFoundError:
            problems.append(f"{rel} : missing")
        except OSError as e:
            problems.append(f"{rel} : unreadable ({e})")
    files, listing, _ = scan(folder)
    problems += [f"{r} : no checksum, not verified (run copy again)" for r in files if r not in sums]
    problems += [f"{p.relative_to(folder).as_posix()} : left by an interrupted copy (run copy again)"
                 for p in folder.rglob("*" + PART)]
    return problems + listing


def compare(a: Path, b: Path, quick: bool, say=print) -> list[str]:
    fa, problems, _ = scan(a)
    fb, listing, _ = scan(b)
    if not fa:
        raise RuntimeError(f"no file found in {a}")
    # Windows drives ignore case, and a Mac may write é as two characters
    same = lambda r: unicodedata.normalize("NFC", r).lower()  # noqa: E731
    lower = {same(r): p for r, p in fb.items()}
    for n, (rel, pa) in enumerate(fa.items(), 1):
        say(f"[{n}/{len(fa)}] {rel}")
        pb = lower.get(same(rel))
        try:
            if pb is None:
                problems.append(f"{rel} : missing from {b}")
            elif pa.stat().st_size != pb.stat().st_size:
                problems.append(f"{rel} : different size")
            elif not quick and digest(pa) != digest(pb):
                problems.append(f"{rel} : same size, different content")
        except OSError as e:
            problems.append(f"{rel} : unreadable ({e})")
    say(f"{len(fa)} file(s) in A, {len(fb)} in B" + (", names and sizes only" if quick else ""))
    return problems + listing


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Archive copies with checksums. Never deletes.")
    ap.add_argument("--quiet", action="store_true", help="only the result")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("copy")
    c.add_argument("project", type=Path)
    c.add_argument("root", type=Path)
    v = sub.add_parser("verify")
    v.add_argument("folder", type=Path)
    d = sub.add_parser("compare")
    d.add_argument("a", type=Path)
    d.add_argument("b", type=Path)
    d.add_argument("--quick", action="store_true", help="names and sizes, without reading contents")
    a = ap.parse_args(argv)
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    say = (lambda *_: None) if a.quiet else print
    start = datetime.datetime.now()
    try:
        paths = [p.resolve() for p in vars(a).values() if isinstance(p, Path)]
        for p in paths:
            if not p.is_dir():
                raise RuntimeError(f"not a folder : {p}")
        if a.cmd == "copy":
            if not paths[0].name:
                raise RuntimeError("give a project folder, not a whole drive")
            problems = copy(*paths, say)
        elif a.cmd == "verify":
            problems = verify(paths[0], say)
        else:
            if paths[0] == paths[1]:
                raise RuntimeError("A and B are the same folder")
            problems = compare(*paths, a.quick, say)
    except (RuntimeError, OSError, UnicodeError) as e:
        print(f"Could not run : {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Stopped. Run the same command again to continue.", file=sys.stderr)
        return 2
    for p in problems:
        print(f"PROBLEM  {p}")
    took = str(datetime.datetime.now() - start).split(".")[0]
    print(f"{'INCOMPLETE : ' + str(len(problems)) + ' problem(s)' if problems else 'COMPLETE'} ({took})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
