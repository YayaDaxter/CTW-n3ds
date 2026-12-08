"""export_public.py - copy the publishable part of the project into an EMPTY folder (the future public repository)
and check the copy.  Standard library only.  Nothing leaves the computer: no git, no network.

    python3 -I tools/export_public.py OUT_DIR [--docs DIR] [--allowlist FILE] [--rom ROM] [--words FILE]
    python3 -I tools/export_public.py OUT_DIR --check-only

  OUT_DIR      must not exist or must be empty (refused otherwise).  With --check-only: an existing export; nothing
               is copied or written, the checks run on what is there (and MANIFEST.txt, if present, is compared)
  --docs DIR   the public pages (README.md, LICENSE, docs/, .github/ ...): copied to the ROOT of the export.
               Default: public/ in the project folder; a missing folder is reported and the export goes on.  A file
               there replaces an allowlisted file with the same export path (said in the output)
  --allowlist  default builder/release_allowlist.txt (--check-only: the export's own copy when it has one)
  --rom ROM    default game/rom/ctw.nds; without the ROM the content scan (d) is SKIPPED and says so
  --words FILE default .private/scrub_words.txt (git-ignored, optional): one private word per line

The allowlist: one glob per line, relative to the project folder ("*" stays inside a folder, "**" crosses them),
"#" starts a comment, "SRC -> DST" exports under another path (DST ending in "/" = into that folder), a leading
"!" lists the files AND allows them past the binary / extension ban (b).  A line that matches no file is an error.

Checks, all on the copy; every offender is listed, the export FAILS (exit 1) unless all pass; nothing is deleted:
  (a) a deny list of folders, names and extensions, independent of the allowlist: no "!" gets past it
  (b) no file over 1 MB; a binary file or a banned extension (.bin, pictures, archives ...) only when "!"-listed
  (c) private strings in every file and file name: local paths (the home / volumes / temp folder prefixes), this
      computer's account name and home folder, every word of the words file - reported as file:line
  (d) game content: no non-trivial 32-byte window of any exported file (and of the hex / C byte literals in text
      files, and of the recipe's literal runs) may occur in the user's ROM or in builder/data/rom_delta.bin.
      Trivial windows are skipped exactly as builder/tests/test_no_rom_content.py does (one or two distinct byte
      values, or at most 4 non-zero bytes)
  (e) OUT_DIR/MANIFEST.txt: path, size, SHA-256 per file, sorted - written only when (a)-(d) pass

Exit code: 0 all checks passed, 1 offenders, 2 wrong use."""
import getpass
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
W = 32                                               # window of the content scan (test_no_rom_content.py)
MAX_SIZE = 1 << 20
MANIFEST = "MANIFEST.txt"
JUNK_NAMES = {".ds_store"}                           # never copied, never an error in a glob or in --docs
JUNK_DIRS = {"__pycache__"}
GENERATED = ("gitinfo.h", "*_shbin.h")               # build outputs next to the sources: skipped by a glob, with a note

# (a) never published, whatever the allowlist says.  Compared in lower case.
DENY_DIRS = {                                        # a folder with this name anywhere in the path
    "rom", "romfs", "oracle", "build", "build_emu", "build-out", "logs", "mods", "memory", "chat", "keys", "snaps",
    "audio_repro", ".venv", "venv", ".claude", ".private", ".git", "__pycache__",
    "stations",                                      # the embedded stations pack (third-party mod audio), unpacked
    "delta-in",                                      # where the CI fetches the optional ROM delta (rom_delta.bin)
}
DENY_PREFIXES = (                                    # path prefixes
    "game/ctw-native-", "game/engine/frames", "game/engine/viewer3d", "tools/azahar", "tools/ffmpeg", "tools/ctr",
    "tools/custom-install", "tools/gh", "tools/texrep", "tools/psp_survey", "docs/plan",
)
DENY_NAMES = (                                       # file name globs
    "claude.md", "memory.md", "handoff.md", "release_checklist.md", "installed_tools.md", "missions_test.md",
    "plan*.md", "symbols.csv", "syms.txt", "gtads-map.bin", "ctw_prep*.bin", "rom_delta.bin", "splash*.bin",
    "rec_credits.bin", "logo_black.bin", "hdcars.bin", "seed_save_100.sav", "gitinfo.h", "*_shbin.h", "log.txt",
    "trace.txt", "buildinfo-*.json", "banner_*.png", "home_*.png", "*.local.json", "scrub_words.txt", ".ds_store",
    "dspfirm.cdc", "boot9.bin", "movable.sed", ".env", ".env.*", "dspenc", "makerom", "bannertool", "ffmpeg",
    "stations-pack*",                                # the pack itself (ctw.py stations-pack), whatever its extension
)
DENY_EXT = {
    "nds", "iso", "cso", "sav", "snap", "cia", "3dsx", "elf", "smdh", "bnr", "cgfx", "bcwav", "cwav", "ctwa", "at3",
    "pak", "wad", "toc", "ppm", "raw", "pkl", "o", "d", "map", "a", "so", "dylib", "exe", "pyc", "shbin", "cdc",
    "sed", "dmg", "pkg",
}
# (b) allowed only on a "!" line
BANNED_EXT = {
    "bin", "dat", "png", "jpg", "jpeg", "gif", "bmp", "ico", "icns", "tga", "wav", "mp3", "ogg", "zip", "gz", "xz",
    "bz2", "tar", "7z", "pdf", "ttf", "otf",
}

HEX_RUN = re.compile(rb"(?:[0-9a-fA-F]{2}){%d,}" % W)
C_BYTES = re.compile(rb"(?:0[xX][0-9a-fA-F]{1,2}\s*,\s*){%d,}" % W)
C_BYTE = re.compile(rb"0[xX]([0-9a-fA-F]{1,2})")


class Usage(Exception):
    pass


# ---------------------------------------------------------------------------------------------- the allowlist

def glob_re(pat):
    """a glob as a regular expression over a posix path: * and ? stay inside one folder, ** crosses folders"""
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = pat.find("]", i + 1)
            if j < 0:
                out.append(re.escape(c))
                i += 1
            else:
                out.append("[" + pat[i + 1:j].replace("\\", "\\\\") + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


def read_allowlist(path):
    """[(line number, bang, src glob, dst or None)]"""
    rules = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        if not line:
            continue
        bang = line.startswith("!")
        if bang:
            line = line[1:].strip()
        src, sep, dst = line.partition(" -> ")
        src, dst = src.strip(), dst.strip()
        if not src or (sep and not dst) or src.startswith("/") or ".." in src.split("/") or \
                (dst and (dst.startswith("/") or ".." in dst.split("/"))):
            raise Usage(f"{path}:{n}: bad line")
        rules.append((n, bang, src, dst or None))
    return rules


def tree_files(top):
    """every file under top as (posix path relative to top, Path), junk skipped, symlinks listed (refused later)"""
    out = []
    for folder, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d.lower() not in JUNK_DIRS)
        for f in sorted(files):
            if f.lower() in JUNK_NAMES or f.lower().endswith(".pyc"):
                continue
            p = Path(folder) / f
            out.append((p.relative_to(top).as_posix(), p))
    return out


def expand(rules, root, problems):
    """{dst: (src Path, bang)} of the allowlist; the '!' patterns as they apply to export paths"""
    plan = {}
    for n, bang, src, dst in rules:
        found = [p for p in sorted(root.glob(src))
                 if (p.is_file() or p.is_symlink()) and p.name.lower() not in JUNK_NAMES
                 and not p.name.lower().endswith(".pyc") and not JUNK_DIRS & {x.lower() for x in p.parts}]
        gen = [p for p in found if any(glob_re(g).match(p.name.lower()) for g in GENERATED)]
        if gen and len(gen) < len(found):
            print(f"  note: generated, not exported: {', '.join(p.relative_to(root).as_posix() for p in gen)}")
            found = [p for p in found if p not in gen]
        if not found:
            problems.append(f"allowlist line {n}: '{src}' matches no file")
            continue
        if dst and not dst.endswith("/") and len(found) > 1:
            problems.append(f"allowlist line {n}: '{src}' matches {len(found)} files but '{dst}' is one file name")
            continue
        for p in found:
            rel = p.relative_to(root).as_posix()
            to = rel if not dst else dst + p.name if dst.endswith("/") else dst
            if to in plan and plan[to][0] != p:
                problems.append(f"allowlist line {n}: '{rel}' and '{plan[to][0].relative_to(root).as_posix()}' "
                                f"both export as '{to}'")
                continue
            plan[to] = (p, bang or (to in plan and plan[to][1]))
    return plan


def bang_patterns(rules):
    """the '!' lines as patterns over export paths (for --docs files and --check-only)"""
    out = []
    for _, bang, src, dst in rules:
        if bang:
            pat = src if not dst else dst + src.rsplit("/", 1)[-1] if dst.endswith("/") else dst
            out.append(glob_re(pat))
    return out


# ------------------------------------------------------------------------------------------------- the checks

def denied(rel):
    """why the deny list refuses this path, or None"""
    low = rel.lower()
    parts = low.split("/")
    name = parts[-1]
    for d in parts[:-1]:
        if d in DENY_DIRS:
            return f"folder '{d}/'"
    for pre in DENY_PREFIXES:
        if low.startswith(pre):
            return f"path '{pre}...'"
    for g in DENY_NAMES:
        if glob_re(g).match(name):
            return f"name '{g}'"
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if ext in DENY_EXT:
        return f"extension '.{ext}'"
    return None


def is_text(data):
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def private_needles(words_file):
    """[(label, bytes, ignore case)]: built here so that this file holds none of them literally"""
    sl = "/"
    out = [(p, p.encode(), False) for p in (sl + "Users" + sl, sl + "Volumes" + sl, sl + "private" + sl + "tmp")]
    names = set()
    for get in (getpass.getuser, lambda: Path.home().name, lambda: os.environ.get("USER", ""),
                lambda: os.environ.get("LOGNAME", "")):
        try:
            names.add(get().strip())
        except Exception:                            # no account database entry etc.: the other sources remain
            pass
    for nm in sorted(names):
        if len(nm) >= 4 and nm.lower() not in ("root", "user", "users", "admin", "runner", "build", "nobody"):
            out.append(("account name", nm.encode(), True))
    n_words = 0
    if words_file and Path(words_file).is_file():
        for line in Path(words_file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(("private word", line.encode(), True))
                n_words += 1
    return out, n_words


def scan_private(rel, data, text, needles):
    hits = []
    low = None
    for label, needle, nocase in needles:
        shown = label if label.startswith("/") else f"{label} '{needle.decode()}'"
        if (needle.lower() if nocase else needle) in (rel.lower().encode() if nocase else rel.encode()):
            hits.append(f"{rel}: [{shown}] in the file NAME")
        hay = data
        if nocase:
            if low is None:
                low = data.lower()
            hay, needle = low, needle.lower()
        if needle not in hay:
            continue
        if text:
            for n, line in enumerate(hay.split(b"\n"), 1):
                if needle in line:
                    orig = data.split(b"\n")[n - 1].decode("utf-8", "replace").strip()
                    hits.append(f"{rel}:{n}: [{shown}] {orig[:150]}")
        else:
            at = hay.find(needle)
            hits.append(f"{rel}: [{shown}] in binary data at +{at:#x}")
    return hits


def nontrivial(w):
    """test_no_rom_content.py's rule: skip one or two distinct byte values and at most 4 non-zero bytes"""
    return len(set(w)) > 2 and W - w.count(0) > 4


def literal_blobs(rel, data, text):
    """the byte strings of one exported file that must not be game bytes: the file itself, and for text files
    the bytes spelled as hex runs / C byte lists; for a prep recipe its literal runs (ctwbuild.recipe)"""
    out = [(rel, data)]
    if not text:
        return out
    for m in HEX_RUN.finditer(data):
        out.append((f"{rel} (hex literal at +{m.start():#x})", bytes.fromhex(m.group().decode())))
    for m in C_BYTES.finditer(data):
        out.append((f"{rel} (C byte list at +{m.start():#x})",
                    bytes(int(x, 16) for x in C_BYTE.findall(m.group()))))
    if rel.endswith(".json") and b'"ctw-prep-recipe"' in data:
        try:
            sys.path.insert(0, str(ROOT / "builder"))
            from ctwbuild import recipe as rcp
            for where, b in rcp.literal_runs(json.loads(data.decode("utf-8"))):
                out.append((f"{rel} (recipe literal {where})", bytes(b)))
        except Exception as e:                       # the hex runs above still cover the recipe's long literals
            print(f"  note: {rel}: recipe literal runs not decoded ({type(e).__name__}: {e})")
        finally:
            sys.path.pop(0)
    return out


def game_blobs(rom_path, notes):
    """[(name, bytes)] to search: the ROM (normalised by the builder when it is importable) and the ROM delta"""
    out = []
    rom = None
    try:
        sys.path.insert(0, str(ROOT / "builder"))
        from ctwbuild import rom as romcheck
        rom = bytes(romcheck.load(rom_path))
    except Exception as e:
        notes.append(f"builder/ctwbuild/rom.py not used ({type(e).__name__}: {e}): the ROM file is read as it is")
        rom = Path(rom_path).read_bytes()
    finally:
        sys.path.pop(0)
    out.append(("ROM", rom.rstrip(b"\xff")))         # the 0xFF padding after the used area holds no window
    raw = Path(rom_path).read_bytes()
    if raw[:0x8000] != rom[:0x8000] and raw[:4] != b"PK\x03\x04":
        out.append(("ROM file head (as dumped)", raw[:0x8000]))
    delta = ROOT / "builder" / "data" / "rom_delta.bin"
    if delta.is_file():
        out.append(("rom_delta.bin", delta.read_bytes()))
    else:
        notes.append("builder/data/rom_delta.bin is absent: not scanned against")
    return out


def scan_rom(files, rom_path, notes):
    """(d): offenders, and a line for the summary"""
    t0 = time.time()
    lits = []
    for rel, data, text in files:
        lits += literal_blobs(rel, data, text)
    wins = set()
    for _, b in lits:
        step = 1 if len(b) <= 4 << 20 else 4          # every offset; huge files (already offenders of (b)): step 4
        for i in range(0, len(b) - W + 1, step):
            w = b[i:i + W]
            if nontrivial(w):
                wins.add(w)
    found = {}
    scanned = 0
    for name, blob in game_blobs(rom_path, notes):
        scanned += len(blob)
        for i in range(len(blob) - W + 1):
            w = blob[i:i + W]
            if w in wins and w not in found:
                found[w] = f"{name} +{i:#x}"
    hits = []
    if found:
        per = {}
        for where, b in lits:                        # where each hit window sits in the export
            for i in range(len(b) - W + 1):
                w = b[i:i + W]
                if w in found:
                    per.setdefault(where, []).append((i, w))
        for where, lst in per.items():
            i, w = lst[0]
            names = sum(all(32 <= c < 127 for c in x) for _, x in lst)   # printable: names / strings, not code
            hits.append(f"{where}: {len(lst)} window(s) of game bytes ({names} of them printable text), first at "
                        f"+{i:#x} = {found[w]}: {w!r}")
    line = (f"{sum(len(b) for _, b in lits):,} bytes, {len(wins):,} non-trivial windows, {scanned:,} game bytes "
            f"searched, {len(found)} distinct windows hit, {time.time() - t0:.0f} s")
    return hits, line


def run_checks(out_dir, bangs, bang_dsts, rom_path, words_file):
    """all checks on the folder; returns (offenders by check, files [(rel, size, sha256)], notes)"""
    off = {"a": [], "b": [], "c": [], "d": []}
    notes = []
    files = []
    listing = []
    for rel, p in tree_files(out_dir):
        if rel == MANIFEST or rel.startswith(".git/"):
            continue
        if p.is_symlink():
            off["a"].append(f"{rel}: a symbolic link")
            continue
        data = p.read_bytes()
        text = is_text(data)
        files.append((rel, data, text))
        listing.append((rel, len(data), hashlib.sha256(data).hexdigest()))
        why = denied(rel)
        if why:
            off["a"].append(f"{rel}: deny list, {why}")
        if len(data) > MAX_SIZE:
            off["b"].append(f"{rel}: {len(data):,} bytes, over {MAX_SIZE:,}")
        ext = rel.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower() if "." in rel.rsplit("/", 1)[-1] else ""
        if (not text or ext in BANNED_EXT) and rel not in bang_dsts and not any(b.match(rel) for b in bangs):
            what = "binary content" if not text else f"extension '.{ext}'"
            off["b"].append(f"{rel}: {what} without a '!' line in the allowlist")
    for d in sorted({r.rsplit("/", 1)[0] for r, _, _ in files if "/" in r}):
        why = denied(d + "/x")                        # a denied folder name with only allowed-looking files in it
        if why and why.startswith("folder") and not any(o.startswith(d + "/") for o in off["a"]):
            off["a"].append(f"{d}/: deny list, {why}")
    needles, n_words = private_needles(words_file)
    notes.append(f"(c) patterns: {len(needles)} ({n_words} from the words file"
                 f"{'' if n_words else ' - none given: ' + str(words_file)})")
    for rel, data, text in files:
        off["c"] += scan_private(rel, data, text, needles)
    if rom_path and Path(rom_path).is_file():
        hits, line = scan_rom(files, rom_path, notes)
        off["d"] = hits
        notes.append("(d) " + line)
    else:
        notes.append(f"(d) SKIPPED: no ROM at {rom_path} - the export is NOT checked for game content")
    return off, sorted(listing), notes


# --------------------------------------------------------------------------------------------------- the copy

def copy_one(src, out_dir, rel):
    dst = out_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)                        # contents only: no owner, dates or extended attributes
    os.chmod(dst, 0o755 if os.access(src, os.X_OK) and src.read_bytes()[:2] == b"#!" else 0o644)


def manifest_text(listing):
    return "".join(f"{rel}\t{size}\t{sha}\n" for rel, size, sha in listing)


def summary(listing):
    per = {}
    for rel, size, _ in listing:
        parts = rel.split("/")
        key = "/".join(parts[:2]) if len(parts) > 2 else parts[0] if len(parts) == 2 else "(root)"
        n, s = per.get(key, (0, 0))
        per[key] = (n + 1, s + size)
    for key in sorted(per):
        print(f"  {key:<24} {per[key][0]:>4} files {per[key][1]:>10,} bytes")
    print(f"  {'TOTAL':<24} {len(listing):>4} files {sum(s for _, s, _ in listing):>10,} bytes")


def main(argv):
    opt = {"--docs": None, "--allowlist": None, "--rom": None, "--words": None}
    args, check_only = [], False
    it = iter(argv)
    for a in it:
        if a == "--check-only":
            check_only = True
        elif a in opt:
            opt[a] = next(it, None)
            if opt[a] is None:
                raise Usage(f"{a} needs a value")
        elif a.startswith("-"):
            raise Usage(f"unknown option {a}")
        else:
            args.append(a)
    if len(args) != 1:
        raise Usage("one OUT_DIR is needed")
    out_dir = Path(args[0]).resolve()
    rom_path = Path(opt["--rom"] or ROOT / "game" / "rom" / "ctw.nds")
    words = Path(opt["--words"] or ROOT / ".private" / "scrub_words.txt")
    problems, bang_dsts = [], set()

    if check_only:
        if not out_dir.is_dir():
            raise Usage(f"{out_dir} is not a folder")
        own = out_dir / "builder" / "release_allowlist.txt"
        allow = Path(opt["--allowlist"] or (own if own.is_file() else ROOT / "builder" / "release_allowlist.txt"))
        rules = read_allowlist(allow)
        print(f"checking {out_dir} (allowlist: {allow})")
    else:
        if out_dir == ROOT or ROOT in out_dir.parents:
            raise Usage("OUT_DIR must be outside the project folder")
        if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
            raise Usage(f"{out_dir} exists and is not empty: refused")
        allow = Path(opt["--allowlist"] or ROOT / "builder" / "release_allowlist.txt")
        rules = read_allowlist(allow)
        plan = expand(rules, ROOT, problems)
        docs = Path(opt["--docs"] or ROOT / "public")
        n_docs = 0
        if docs.is_dir():
            for rel, p in tree_files(docs):
                if rel in plan:
                    print(f"  note: {rel}: the --docs version replaces the allowlisted "
                          f"{plan[rel][0].relative_to(ROOT).as_posix()}")
                plan[rel] = (p, plan[rel][1] if rel in plan else False)
                n_docs += 1
        else:
            print(f"NOTE: the --docs folder {docs} is missing: no README / LICENSE / public pages in this export")
        for rel in sorted(plan):                     # refused BEFORE copying: nothing private reaches OUT_DIR
            src = plan[rel][0]
            why = denied(rel)
            if not why and ROOT in src.parents:      # a rename must not hide what the file is
                why = denied(src.relative_to(ROOT).as_posix())
            if src.is_symlink():
                why = "a symbolic link"
            if why:
                problems.append(f"{rel}: not copied, {why if why.startswith('a ') else 'deny list, ' + why}")
                del plan[rel]
        out_dir.mkdir(parents=True, exist_ok=True)
        for rel in sorted(plan):
            copy_one(plan[rel][0], out_dir, rel)
            if plan[rel][1]:
                bang_dsts.add(rel)
        print(f"copied {len(plan)} files into {out_dir} ({len(plan) - n_docs} by the allowlist {allow.name}, "
              f"{n_docs} from --docs)")

    off, listing, notes = run_checks(out_dir, bang_patterns(rules), bang_dsts, rom_path, words)
    if problems:
        off["a"] = problems + off["a"]
    man = out_dir / MANIFEST
    if check_only:
        if man.is_file():
            if man.read_text(encoding="utf-8") != manifest_text(listing):
                old = {l.split("\t")[0]: l for l in man.read_text(encoding="utf-8").splitlines()}
                new = {l.split("\t")[0]: l for l in manifest_text(listing).splitlines()}
                for rel in sorted(set(old) | set(new)):
                    if old.get(rel) != new.get(rel):
                        off["a"].append(f"{rel}: {'not in' if rel not in old else 'differs from'} {MANIFEST}"
                                        if rel in new else f"{rel}: in {MANIFEST} but not in the folder")
            else:
                notes.append(f"{MANIFEST} matches the folder")
        else:
            notes.append(f"no {MANIFEST} in the folder (an export that failed its checks, or not an export)")

    print("files by folder:")
    summary(listing)
    for n in notes:
        print("  " + n)
    titles = {"a": "(a) deny list / allowlist", "b": "(b) size and binary files", "c": "(c) private strings",
              "d": "(d) game content"}
    total = 0
    for k in "abcd":
        total += len(off[k])
        print(f"{titles[k]}: {'ok' if not off[k] else str(len(off[k])) + ' OFFENDER(S)'}")
        for o in off[k]:
            print("    " + o)
    if total:
        print(f"FAILED: {total} offender(s). Nothing was deleted; {out_dir} must NOT be published.")
        return 1
    if not check_only:
        man.write_text(manifest_text(listing), encoding="utf-8")
        print(f"(e) {man}: {len(listing)} files")
    skipped = any(n.startswith("(d) SKIPPED") for n in notes)
    print("PASSED" + (" - but WITHOUT the game content scan (no ROM)" if skipped else "") +
          f": read {MANIFEST} line by line before anything leaves this computer.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Usage as e:
        print(f"export_public.py: {e}\n", file=sys.stderr)
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        sys.exit(2)
