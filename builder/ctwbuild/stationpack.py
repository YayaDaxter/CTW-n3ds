"""The embedded stations pack: the seven base stations of the radio mod (a36..a42: RADIO1..5, DFA, TOTH .at3,
about 69 MB, unchanged) as one folder a builder package may carry -

    stations/index.json      {"format": "ctw-builder-stations", "stations": [{slot, name, genre, file, bytes, sha1,
                             seconds}, ..]} - the same file the private Mac app has in Contents/Resources/stations
    stations/<FILE>.at3      the mod's files, byte for byte

`ctw.py stations-pack OUT.tar` (developer only: needs profiles/mod.local.json and the mod folder) writes that
folder as a plain tar and prints its SHA-256.  `ctw.py app --public ... --stations-pack DIR_OR_TAR` and `ctw.py
bundle --public ... --stations-pack DIR_OR_TAR` put it into a package to give away: the Mac app's
Contents/Resources/stations, files/stations of a Windows / Linux package (build.resources finds both), bundle.json
then says "stations_pack": true and names the slots.

The music is THIRD-PARTY (a fan mod of GTA IV / EFLC radio): it is never in the repository and never in the
export (tools/export_public.py refuses .at3 files, a stations folder and the pack by name).  One switch removes
it: build without --stations-pack (CI: clear the repository variable STATIONS_PACK_SHA256, public/docs/CI.md).

What a pack must be (check): index.json and the files it lists, nothing else - no folder, no link, no other
file; every listed file is there with the listed size and SHA-1 and has an .AT3 (RIFF) header with a length; the
slots are exactly SLOTS and each file is the catalog's file of that slot; index.json is, byte for byte, what
entry() / index_text() give for these files and the profile (no other key, names and genres as the profile's).
A tar (unpack) may hold only plain files named stations/<name>.

What check does NOT do: it does not know the mod's own bytes.  The sizes and SHA-1 it compares are the ones the
pack itself lists, so it proves the pack is whole and well-formed, not that the music is the mod's.  The content
is pinned in two other places: `ctw.py stations-pack` takes only files that match the private
profiles/mod.local.json, and the release build takes only a tar with the SHA-256 of the repository variable
STATIONS_PACK_SHA256.  A pack given by hand to `--stations-pack` is the giver's responsibility.  Standard
library only."""
import hashlib
import io
import json
import shutil
import tarfile
from pathlib import Path

from . import audio

B = Path(__file__).resolve().parents[1]
FORMAT = "ctw-builder-stations"
DIR = "stations"
INDEX = "index.json"
SLOTS = (36, 37, 38, 39, 40, 41, 42)
ASSET = "stations-pack.tar"                                # the file name the release build fetches
MAX_FILE = 64 << 20                                        # a base station is 7..14 MB; nothing bigger is one
MOD_RATE = 22050


class PackError(Exception):
    pass


def _hash(p, kind):
    h = hashlib.new(kind)
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def entry(station, path, size, sha1):
    """one index.json entry of a station file (station: its catalog entry)"""
    with open(path, "rb") as f:
        _b, secs = audio.estimate_bytes(f.read(4096), MOD_RATE)
    return {"slot": station["slot"], "name": station["name"], "genre": station["genre"], "file": Path(path).name,
            "bytes": size, "sha1": sha1, "seconds": round(secs, 1)}


def index_text(index):
    return json.dumps({"format": FORMAT, "stations": index}, indent=1, ensure_ascii=False) + "\n"


def read_index(folder):
    """the "stations" list of folder/index.json, or PackError"""
    p = Path(folder) / INDEX
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PackError(f"{p}: cannot read it ({e}): not a stations pack")
    if not isinstance(d, dict) or d.get("format") != FORMAT or not isinstance(d.get("stations"), list):
        raise PackError(f"{p}: not a '{FORMAT}' file")
    for i in d["stations"]:
        if not (isinstance(i, dict) and isinstance(i.get("slot"), int) and isinstance(i.get("file"), str)
                and isinstance(i.get("bytes"), int) and isinstance(i.get("sha1"), str)):
            raise PackError(f"{p}: an entry without slot / file / bytes / sha1")
    return d["stations"]


def listed(folder):
    """the file names index.json lists, [] when the folder is no pack"""
    try:
        return [i["file"] for i in read_index(folder)]
    except PackError:
        return []


def check(folder, profile=None):
    """the index of the pack in folder, after every check of the module's text; PackError says what is wrong"""
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise PackError(f"{folder}: not a folder")
    index = read_index(folder)
    profile = profile or audio.load_profile(B / "profiles" / "default.json")
    cat = {s["slot"]: s for s in audio.catalog(profile)}
    slots = sorted(i["slot"] for i in index)
    if slots != list(SLOTS):
        raise PackError(f"{folder}: the pack holds the slots {slots}: it must hold exactly {list(SLOTS)} (the seven "
                        f"base stations of the mod, each once)")
    want = {}
    for i in index:
        s = cat.get(i["slot"])
        if not s or s["source"] != "mod" or not s["default"] or i["file"] != s["file"] + ".at3":
            raise PackError(f"{folder}: a{i['slot']} is listed as {i['file']}: not that station's file "
                            f"({s['file'] + '.at3' if s else 'no such station'})")
        want[i["file"]] = i
    have = sorted(p.name for p in folder.iterdir())
    extra = [n for n in have if n != INDEX and n not in want]
    if extra:
        raise PackError(f"{folder}: holds more than the pack ({', '.join(extra[:8])}): only {INDEX} and the "
                        f"{len(want)} listed files may be in it")
    for name, i in sorted(want.items()):
        p = folder / name
        if p.is_symlink() or not p.is_file():
            raise PackError(f"{p}: listed in {INDEX}, but it is missing or not a plain file")
        if p.stat().st_size != i["bytes"]:
            raise PackError(f"{p}: {p.stat().st_size} bytes, {INDEX} says {i['bytes']}")
        if _hash(p, "sha1") != i["sha1"]:
            raise PackError(f"{p}: its SHA-1 differs from {INDEX}")
        try:
            with open(p, "rb") as f:
                _ch, rate, total, _delay = audio.at3_info(f.read(4096))
        except (audio.AudioError, OSError) as e:
            raise PackError(f"{p}: {e}: not a station of the mod")
        if not total or not rate:
            raise PackError(f"{p}: an .AT3 header without a length: not a station of the mod")
    # index.json is exactly what entry() gives for these files and the profile: no other key, no other text
    made = index_text([entry(cat[i["slot"]], folder / i["file"], i["bytes"], i["sha1"])
                       for i in sorted(index, key=lambda i: i["slot"])])
    if (folder / INDEX).read_bytes().replace(b"\r\n", b"\n") != made.encode("utf-8"):
        raise PackError(f"{folder / INDEX}: not the index the builder writes for these files (a key, a name, a "
                        f"genre or a length differs from the profile and the files): make the pack again with "
                        f"`ctw.py stations-pack`")
    return index


def unpack(tar_path, dest):
    """unpack a pack tar into the new folder dest (-> dest/stations); only plain files stations/<name>"""
    dest = Path(dest)
    out = dest / DIR
    out.mkdir(parents=True)
    try:
        with tarfile.open(tar_path, "r:") as t:            # a plain tar: .at3 does not compress
            seen = set()
            for m in t:
                name = m.name[2:] if m.name.startswith("./") else m.name
                parts = name.split("/")
                if not m.isfile() or len(parts) != 2 or parts[0] != DIR or parts[1] in ("", ".", "..") \
                        or "\\" in parts[1] or parts[1] in seen:
                    raise PackError(f"{tar_path}: '{m.name}' is not a plain file {DIR}/<name>: not a stations pack")
                if m.size > MAX_FILE or len(seen) >= len(SLOTS) + 1:
                    raise PackError(f"{tar_path}: '{m.name}' is too much for a stations pack")
                seen.add(parts[1])
                with t.extractfile(m) as src, open(out / parts[1], "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
    except (tarfile.TarError, OSError, EOFError) as e:
        raise PackError(f"{tar_path}: cannot read it as a tar ({e})")
    return out


def source(path, tmp):
    """--stations-pack DIR_OR_TAR as a folder that holds index.json: the folder itself, its stations/ subfolder,
    or the tar unpacked into the new folder tmp"""
    p = Path(path).expanduser()
    if p.is_dir():
        return p if (p / INDEX).is_file() else p / DIR
    if p.is_file():
        return unpack(p, tmp)
    raise PackError(f"--stations-pack {path}: no such folder or file")


def embed(path, dest, tmp):
    """put the pack (--stations-pack path) into the new folder dest after checking it, check the copy as well;
    returns its index.  tmp: a new scratch folder (a tar is unpacked there)"""
    src = source(path, tmp)
    index = check(src)
    dest = Path(dest)
    dest.mkdir()
    for name in [INDEX] + [i["file"] for i in index]:
        shutil.copyfile(src / name, dest / name)
    if check(dest) != index:
        raise PackError(f"{dest}: the copy differs from its source")
    return index


def write_tar(out, files):
    """the pack as a tar: files = [(catalog entry, Path, {size, sha1})] (macapp.station_files).  The same input
    gives the same bytes (fixed order, times, owners); returns (its SHA-256, the index)"""
    files = sorted(files, key=lambda f: f[0]["slot"])
    index = [entry(s, p, ref["size"], ref["sha1"]) for s, p, ref in files]
    if sorted(i["slot"] for i in index) != list(SLOTS):
        raise PackError(f"the pack is the stations {list(SLOTS)}; got {sorted(i['slot'] for i in index)}")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    def member(name, size):
        m = tarfile.TarInfo(f"{DIR}/{name}")
        m.size, m.mode, m.mtime = size, 0o644, 0
        return m

    with tarfile.open(out, "w", format=tarfile.USTAR_FORMAT) as t:
        text = index_text(index).encode("utf-8")
        t.addfile(member(INDEX, len(text)), io.BytesIO(text))
        for _s, p, ref in sorted(files, key=lambda f: f[1].name):
            with open(p, "rb") as f:
                t.addfile(member(p.name, ref["size"]), f)
    return _hash(out, "sha256"), index
