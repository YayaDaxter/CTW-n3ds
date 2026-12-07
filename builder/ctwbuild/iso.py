"""Read files out of a PSP disc image without mounting it: plain ISO9660 (.iso) and the compressed CSO v1 form
(.cso, 'CISO': a table of raw-deflate blocks).  Standard library only.

    with iso.open_image(path) as img:
        img.disc_id()                      'ULUS10490' (PSP_GAME/PARAM.SFO, DISC_ID)
        img.listdir('PSP_GAME/USRDIR/WAD') {NAME: (lba, size)}; names upper case, without the ';1' version
        img.extract('PSP_GAME/USRDIR/WAD/RADIO1.AT3', dst)

Only what the builder needs: the primary volume descriptor, single-extent files, no Joliet / Rock Ridge / UDF (a
UMD image has plain upper-case ISO9660 names)."""
import struct
import zlib
from pathlib import Path

SECTOR = 2048


class IsoError(Exception):
    pass


class _Plain:
    def __init__(self, path):
        self.f = open(path, "rb")
        self.f.seek(0, 2)
        self.size = self.f.tell()

    def read(self, off, n):
        self.f.seek(off)
        return self.f.read(n)

    def close(self):
        self.f.close()


class _Cso:
    """CSO v1: 'CISO', u32 header size, u64 uncompressed size, u32 block size, u8 version, u8 index shift, then
    (blocks + 1) u32 offsets; bit 31 set = the block is stored, else raw deflate"""

    def __init__(self, path):
        self.f = open(path, "rb")
        head = self.f.read(24)
        if len(head) < 24 or head[:4] != b"CISO":
            raise IsoError("not a CSO image")
        self.size, self.block = struct.unpack_from("<QI", head, 8)
        ver, self.shift = head[20], head[21]
        if ver > 1 or self.block == 0 or self.block % SECTOR:
            raise IsoError(f"unsupported CSO image (version {ver}, block {self.block})")
        n = (self.size + self.block - 1) // self.block
        raw = self.f.read(4 * (n + 1))
        if len(raw) != 4 * (n + 1):
            raise IsoError("the CSO index is cut short")
        self.index = struct.unpack(f"<{n + 1}I", raw)
        self.cache = (-1, b"")

    def _block(self, i):
        if self.cache[0] == i:
            return self.cache[1]
        a, b = self.index[i], self.index[i + 1]
        start, end = (a & 0x7FFFFFFF) << self.shift, (b & 0x7FFFFFFF) << self.shift
        self.f.seek(start)
        data = self.f.read(end - start)
        if not a & 0x80000000:
            try:
                data = zlib.decompressobj(-15).decompress(data, self.block)
            except zlib.error as e:
                raise IsoError(f"CSO block {i} does not decompress ({e})")
        data = data[:self.block].ljust(self.block, b"\0")
        self.cache = (i, data)
        return data

    def read(self, off, n):
        out = bytearray()
        n = max(0, min(n, self.size - off))
        while n > 0:
            i, o = divmod(off, self.block)
            piece = self._block(i)[o:o + n]
            out += piece
            off += len(piece)
            n -= len(piece)
        return bytes(out)

    def close(self):
        self.f.close()


class Image:
    def __init__(self, path):
        path = Path(path)
        with open(path, "rb") as f:
            magic = f.read(4)
        self.dev = _Cso(path) if magic == b"CISO" else _Plain(path)
        self.kind = "cso" if magic == b"CISO" else "iso"
        try:
            pvd = self.dev.read(16 * SECTOR, SECTOR)
            if len(pvd) < SECTOR or pvd[1:6] != b"CD001" or pvd[0] != 1:
                raise IsoError("not a disc image (no ISO9660 volume descriptor)")
            self.volume = pvd[40:72].decode("ascii", "replace").strip()
            self.root = self._record(pvd[156:190])
        except IsoError:
            self.dev.close()
            raise
        self._dirs = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        self.dev.close()

    @staticmethod
    def _record(r):
        lba, size = struct.unpack_from("<I4xI", r, 2)
        return lba, size, bool(r[25] & 2)

    def _dir(self, lba, size):
        """{NAME: (lba, size, is_dir)} of one directory extent"""
        key = (lba, size)
        if key in self._dirs:
            return self._dirs[key]
        if size > 16 << 20:
            raise IsoError("a directory of the disc image is implausibly large")
        data = self.dev.read(lba * SECTOR, size)
        out, p = {}, 0
        while p < len(data):
            n = data[p]
            if n == 0:                                     # records never cross a sector: skip to the next one
                p = (p // SECTOR + 1) * SECTOR
                continue
            r = data[p:p + n]
            p += n
            if len(r) < 34:
                break
            name = r[33:33 + r[32]]
            if name in (b"\0", b"\1"):
                continue
            name = name.decode("ascii", "replace").split(";")[0].rstrip(".").upper()
            out[name] = self._record(r)
        self._dirs[key] = out
        return out

    def _walk(self, path):
        lba, size, is_dir = self.root
        for part in [p for p in str(path).replace("\\", "/").split("/") if p]:
            if not is_dir:
                return None
            e = self._dir(lba, size).get(part.upper())
            if e is None:
                return None
            lba, size, is_dir = e
        return lba, size, is_dir

    def listdir(self, path):
        e = self._walk(path)
        if e is None or not e[2]:
            return {}
        return {k: (v[0], v[1]) for k, v in self._dir(e[0], e[1]).items() if not v[2]}

    def size_of(self, path):
        e = self._walk(path)
        return None if e is None or e[2] else e[1]

    def read_file(self, path, limit=None):
        e = self._walk(path)
        if e is None or e[2]:
            raise IsoError(f"{path}: not in the disc image")
        return self.dev.read(e[0] * SECTOR, e[1] if limit is None else min(limit, e[1]))

    def extract(self, path, dst):
        e = self._walk(path)
        if e is None or e[2]:
            raise IsoError(f"{path}: not in the disc image")
        off, left = e[0] * SECTOR, e[1]
        with open(dst, "wb") as f:
            while left > 0:
                b = self.dev.read(off, min(left, 1 << 20))
                if not b:
                    raise IsoError(f"{path}: the disc image is cut short")
                f.write(b)
                off += len(b)
                left -= len(b)
        return e[1]

    def sfo(self):
        """the string / integer entries of PSP_GAME/PARAM.SFO"""
        try:
            b = self.read_file("PSP_GAME/PARAM.SFO", 1 << 16)
        except IsoError:
            return {}
        if b[:4] != b"\0PSF" or len(b) < 20:
            return {}
        keys, vals, n = struct.unpack_from("<3I", b, 8)
        out = {}
        for i in range(n):
            if 20 + 16 * i + 16 > len(b):
                break
            ko, fmt, ln, _mx, do = struct.unpack_from("<HHIII", b, 20 + 16 * i)
            key = b[keys + ko:b.index(b"\0", keys + ko)].decode("ascii", "replace")
            v = b[vals + do:vals + do + ln]
            out[key] = struct.unpack_from("<I", v)[0] if fmt == 0x0404 and len(v) >= 4 else \
                v.split(b"\0")[0].decode("utf-8", "replace")
        return out

    def disc_id(self):
        return str(self.sfo().get("DISC_ID", ""))


def open_image(path):
    try:
        return Image(path)
    except OSError as e:
        raise IsoError(f"{Path(path).name}: {e}")
