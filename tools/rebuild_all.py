"""rebuild_all.py - one entry for the whole build: runs the steps of builder/manifest.json in order and writes
build-out/BUILDINFO-<tag>.json (tool versions, git commit, SHA-256 of every input and output, per-step result).

    python3 -I tools/rebuild_all.py [--group build|full|cia|audio|user] [--tag TAG] [--set VAR=VALUE ...]
                                    [--only ID,ID] [--werror] [--list]

  --group build   what game/port3ds/build.sh runs on every build: ROM + symbol map checks, git info, mkimg, freeze,
                  recipe apply == mkimg byte for byte, no-ROM-content test, both builds, relocation/shader checks
  --group full    (default) the same from clean object files, plus the profile test
  --group cia     (opt-in) group build, then the .cia files: build-out/CTW-port-TAG.cia (console) and
                  CTW-port-emu-TAG.cia (Azahar), each followed by its exheader check (builder/ctwbuild/exheader.py);
                  --set BANNER=FILE names a finished .bnr (default build/banner.bnr; missing -> flat 2D banner)
  --group audio   the music sets (needs --set WAD=<mounted PSP ISO>/PSP_GAME/USRDIR/WAD; output under {OUT})
  --group user    the builder's own path only (ROM check + recipe apply)
  --tag TAG       BUILDINFO-TAG.json (default: dev); a console test build uses its name, e.g. --tag test30
  --werror        a compiler warning fails the build

Exit code 0 when every step passed.  Standard library only (mkimg.py itself runs in .venv: numpy, capstone).
Test30: until test29 build.sh piped mkimg through "| tail -2", which hid a failing mkimg; the build now stops at
the first failing step and says which."""
import datetime
import glob
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "builder" / "manifest.json"


_HASHED = {}


def sha256_file(p):
    """cached per path and modification: the ROM is an input of five steps"""
    st = os.stat(p)
    key = (os.path.realpath(p), st.st_size, st.st_mtime_ns)
    if key in _HASHED:
        return _HASHED[key]
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    _HASHED[key] = h.hexdigest()
    return _HASHED[key]


def sha256_tree(d):
    """one hash for a folder: relative path + file hash of every file, sorted"""
    h = hashlib.sha256()
    for p in sorted(x for x in Path(d).rglob("*") if x.is_file() and "__pycache__" not in x.parts):
        h.update(str(p.relative_to(d)).encode() + b"\0" + bytes.fromhex(sha256_file(p)))
    return h.hexdigest()


def hash_path(spec):
    """{path: sha256} for a file, a folder (tree hash), a glob or an 'aNN' pattern; missing -> None"""
    out = {}
    pat = spec.replace("aNN", "a[0-9][0-9]")
    paths = sorted(glob.glob(str(ROOT / pat))) if any(c in pat for c in "*?[") else [str(ROOT / pat)]
    for p in paths:
        rel = os.path.relpath(p, ROOT)
        if os.path.isdir(p):
            out[rel + "/"] = sha256_tree(p)
        elif os.path.isfile(p):
            out[rel] = sha256_file(p)
        else:
            out[rel] = None
    return out


def cmd_out(args, cwd=None):
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=60)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def git_info():
    commit = cmd_out(["git", "rev-parse", "HEAD"], ROOT)
    if not commit:
        return {"commit": None, "short": "nogit", "dirty": False, "branch": None}
    status = cmd_out(["git", "status", "--porcelain"], ROOT) or ""
    return {"commit": commit, "short": commit[:7], "dirty": bool(status.strip()),
            "branch": cmd_out(["git", "rev-parse", "--abbrev-ref", "HEAD"], ROOT),
            "changed": [l[3:] for l in status.splitlines()][:50]}


def tool_versions(group):
    gcc = cmd_out(["arm-none-eabi-gcc", "--version"])
    if gcc is None and os.environ.get("DEVKITARM"):
        gcc = cmd_out([os.path.join(os.environ["DEVKITARM"], "bin", "arm-none-eabi-gcc"), "--version"])
    pkgs = None
    for pm in ("dkp-pacman", "/opt/devkitpro/pacman/bin/pacman"):
        q = cmd_out([pm, "-Q"])
        if q:
            pkgs = dict(l.split(" ", 1) for l in q.splitlines() if " " in l)
            break
    v = {"arm-none-eabi-gcc": gcc.splitlines()[0] if gcc else None, "dkp-pacman -Q": pkgs,
         "python": sys.version.split()[0], "platform": platform.platform(),
         "venv python": cmd_out([str(ROOT / ".venv" / "bin" / "python"), "--version"]),
         "git": cmd_out(["git", "--version"])}
    if group == "audio":
        ff = cmd_out([str(ROOT / "tools" / "ffmpeg" / "ffmpeg"), "-hide_banner", "-version"])
        v["ffmpeg"] = ff.splitlines()[0] if ff else None
        v["clang"] = (cmd_out(["clang", "--version"]) or "").splitlines()[:1]
        d = ROOT / "tools" / "audio" / "dspenc"
        v["dspenc sha256"] = sha256_file(d) if d.exists() else None
    return v


def write_gitinfo(path, g):
    date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    text = ("/* generated by tools/rebuild_all.py (step gitinfo) - not in git */\n"
            f'#define CTW_GIT "{g["short"]}"\n#define CTW_GIT_DIRTY {1 if g["dirty"] else 0}\n'
            f'#define CTW_BUILD_DATE "{date}"\n')
    p = ROOT / path
    if not p.exists() or p.read_text() != text:
        p.write_text(text)
    return f'{g["short"]}{"-dirty" if g["dirty"] else ""} {date}'


def subst(s, var):
    for k, v in var.items():
        s = s.replace("{" + k + "}", v)
    return s


def profile_args(ref, var):
    prof = json.loads((ROOT / var["PROFILE"]).read_text(encoding="utf-8"))
    node = prof
    for k in ref.split("."):
        node = node[k]
    return [subst(a, var) for a in node]


def run_step(step, var, args):
    """(ok, info) - prints the step's output as it comes"""
    kind = step.get("kind")
    info = {"id": step["id"]}
    if kind == "sha256":
        f = ROOT / subst(step["file"], var)
        got = sha256_file(f) if f.exists() else None
        info["sha256"] = got
        if got != step["sha256"]:
            print(f"  {f}: SHA-256 {got}, expected {step['sha256']}")
            return False, info
        print(f"  {os.path.relpath(f, ROOT)}: SHA-256 ok")
        return True, info
    if kind == "gitinfo":
        info["build_id"] = write_gitinfo(subst(step["outputs"][0], var), args["git"])
        print(f"  build {info['build_id']}")
        return True, info
    if kind == "copy":
        src, dst = ROOT / subst(step["from"], var), ROOT / subst(step["to"], var)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        ok = src.read_bytes() == dst.read_bytes()
        print(f"  {os.path.relpath(src, ROOT)} -> {os.path.relpath(dst, ROOT)}{'' if ok else ' COPY DIFFERS'}")
        return ok, info
    cwd = ROOT / subst(step.get("cwd", "."), var)
    cmd = []
    for a in step["run"]:
        if a.startswith("@profile:"):
            cmd += profile_args(a[9:], var)
            continue
        a = subst(a, var)
        if step.get("glob") and any(c in a for c in "*?["):
            hits = sorted(glob.glob(a, root_dir=cwd))
            if not hits:
                print(f"  no file matches {a}")
                return False, info
            cmd += hits
        else:
            cmd.append(a)
    if cmd and cmd[0] == "{PY}":
        cmd[0] = sys.executable
    env = dict(os.environ)
    env.update({k: str(ROOT / subst(v, var)) for k, v in step.get("env", {}).items()})
    info["cmd"] = cmd
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace")
    lines = []
    for line in p.stdout:
        sys.stdout.write("  " + line)
        sys.stdout.flush()
        lines.append(line)
    rc = p.wait()
    info["rc"] = rc
    warn = [l.strip() for l in lines if "warning:" in l]
    if warn:
        info["warnings"] = warn[:50]
    ok = rc == 0
    if ok and step.get("expect") and not any(step["expect"] in l for l in lines):
        print(f"  expected '{step['expect']}' in the output")
        ok = False
    if ok and warn and args["werror"]:
        print(f"  {len(warn)} compiler warning(s) (--werror)")
        ok = False
    return ok, info


def main():
    a = sys.argv[1:]

    def opt(name, default=None):
        if name in a:
            i = a.index(name)
            v = a[i + 1]
            del a[i:i + 2]
            return v
        return default

    group = opt("--group", "full")
    tag = opt("--tag", "dev")
    only = opt("--only")
    sets = []
    while "--set" in a:
        sets.append(opt("--set"))
    werror = "--werror" in a
    man = json.loads(MANIFEST.read_text(encoding="utf-8"))
    var = dict(man["vars"])
    for s in sets:
        k, v = s.split("=", 1)
        var[k] = v
    if not any(s.startswith("PY=") for s in sets):
        var["PY"] = "{PY}"                               # the interpreter running this script (run_step)
    var["TAG"] = tag                                     # group cia: build-out/CTW-port-{TAG}.cia
    steps = [s for s in man["steps"] if group in s["groups"]]
    if only:                                             # a mistyped id must not "succeed" with nothing done (review)
        missing = set(only.split(",")) - {s["id"] for s in steps}
        if missing:
            sys.exit(f"rebuild_all: unknown step id(s) {sorted(missing)} in group {group}")
        steps = [s for s in steps if s["id"] in only.split(",")]
    if not steps:
        sys.exit(f"rebuild_all: no steps in group {group}")
    listing = "--list" in a
    for flag in ("--werror", "--list"):
        while flag in a:
            a.remove(flag)
    if a:
        sys.exit(f"rebuild_all: unknown argument(s) {a}")
    if listing:
        for s in steps:
            print(f"{s['id']:22s} {s['what']}")
        return 0
    if group == "audio" and not var.get("WAD"):
        sys.exit("rebuild_all: --group audio needs --set WAD=<mounted ISO>/PSP_GAME/USRDIR/WAD")
    g = git_info()
    args = {"git": g, "werror": werror}
    info = {"tag": tag, "group": group, "started": datetime.datetime.now().isoformat(timespec="seconds"),
            "git": g, "tools": tool_versions(group), "vars": {k: v for k, v in var.items() if k != "PY"},
            "steps": [], "inputs": {}, "outputs": {}}
    t_all = time.time()
    result = "ok"
    for i, s in enumerate(steps):
        print(f"== [{i + 1}/{len(steps)}] {s['id']}: {s['what']}", flush=True)
        t0 = time.time()
        for spec in s.get("inputs", []):
            if spec != ".git" and "{" not in subst(spec, var):
                info["inputs"].update(hash_path(subst(spec, var)))
        ok, si = run_step(s, var, args)
        si["seconds"] = round(time.time() - t0, 2)
        si["ok"] = ok
        info["steps"].append(si)
        if not ok:
            result = f"FAILED at {s['id']}"
            print(f"== {result}", flush=True)
            break
        for spec in s.get("outputs", []):
            info["outputs"].update(hash_path(subst(spec, var)))
    info["result"] = result
    info["seconds"] = round(time.time() - t_all, 1)
    nwarn = sum(len(s.get("warnings", [])) for s in info["steps"])
    info["compiler_warnings"] = nwarn
    out = ROOT / var["OUT"] / f"BUILDINFO-{tag}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
    print(f"== {result}: {len(info['steps'])}/{len(steps)} steps, {nwarn} compiler warnings, {info['seconds']} s, "
          f"build {g['short']}{'-dirty' if g['dirty'] else ''} -> {os.path.relpath(out, ROOT)}")
    return 0 if result == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
