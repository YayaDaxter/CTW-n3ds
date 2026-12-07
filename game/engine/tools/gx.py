"""Nintendo DS geometry engine (GX) command interpreter + a small software rasterizer used to check it.

Feed it what the game writes:   gx.fifo(word)   for the GXFIFO (0x04000400..0x0400043F) and DMA display lists
                                gx.port(offset, word)   for the direct command ports (0x04000440..0x040005FF)
At SWAP_BUFFERS it freezes the polygons of the frame (gx.last_frame). The same interpreter is later ported to
C for the 3DS (clip-space vertices + per-eye shear + PICA200 draw calls).
"""
import collections

import numpy as np

PARAMS = {0x00: 0, 0x10: 1, 0x11: 0, 0x12: 1, 0x13: 1, 0x14: 1, 0x15: 0, 0x16: 16, 0x17: 12, 0x18: 16, 0x19: 12,
          0x1A: 9, 0x1B: 3, 0x1C: 3, 0x20: 1, 0x21: 1, 0x22: 1, 0x23: 2, 0x24: 1, 0x25: 1, 0x26: 1, 0x27: 1,
          0x28: 1, 0x29: 1, 0x2A: 1, 0x2B: 1, 0x30: 1, 0x31: 1, 0x32: 1, 0x33: 1, 0x34: 32, 0x40: 1, 0x41: 0,
          0x50: 1, 0x60: 1, 0x70: 3, 0x71: 2, 0x72: 1}


def s32(x):
    x &= 0xFFFFFFFF
    return x - (1 << 32) if x & 0x80000000 else x


def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def bgr555(c):
    return ((c & 31), ((c >> 5) & 31), ((c >> 10) & 31))


class Poly:
    __slots__ = ("verts", "attr", "tex", "pltt")

    def __init__(self, verts, attr, tex, pltt):
        self.verts, self.attr, self.tex, self.pltt = verts, attr, tex, pltt


class GX:
    def __init__(self):
        self.fifo_cmds = []          # unpacked commands waiting for parameters: [(cmd, nparams)]
        self.fifo_params = []
        self.cur = []                # command currently collecting parameters
        self.port_buf = {}
        self.mode = 0
        self.proj = np.eye(4)
        self.pos = np.eye(4)
        self.vec = np.eye(4)
        self.tex = np.eye(4)
        self.proj_stack = np.eye(4)
        self.pos_stack = [np.eye(4) for _ in range(32)]
        self.vec_stack = [np.eye(4) for _ in range(32)]
        self.sp = 0
        self.color = (31, 31, 31)
        self.normal = (0.0, 0.0, 0.0)
        self.texcoord = (0.0, 0.0)
        self.poly_attr = 0
        self.tex_param = 0
        self.pltt_base = 0
        self.dif, self.amb, self.spe, self.emi = (31, 31, 31), (0, 0, 0), (0, 0, 0), (0, 0, 0)
        self.use_vtx_color = False
        self.shine_table = False
        self.light_dir = [(0.0, 0.0, 0.0)] * 4
        self.light_col = [(0, 0, 0)] * 4
        self.vtx = (0.0, 0.0, 0.0)
        self.vtx_type = None
        self.vlist = []              # vertices of the current BEGIN..END group
        self.polys = []
        self.viewport = (0, 0, 255, 191)
        self.last_frame = None
        self.stats = {}
        self.frames_done = 0
        self.hist = collections.deque(maxlen=120)
        self.reported = False

    # ---- input ---------------------------------------------------------------------------------
    def fifo(self, w):
        w &= 0xFFFFFFFF
        self.hist.append(("F", w))
        if self.cur:
            self._param(w)
            return
        if not self.fifo_cmds:
            self.fifo_cmds = [(w >> (8 * i)) & 0xFF for i in range(4)]
            # trailing zero commands of a packed word are NOPs; a word of all zero is four NOPs
            while self.fifo_cmds and self.fifo_cmds[-1] == 0:
                self.fifo_cmds.pop()
            self._advance()
        else:
            self._param(w)

    def _advance(self):
        while self.fifo_cmds:
            c = self.fifo_cmds[0]
            n = PARAMS.get(c, 0)
            if n == 0:
                self.fifo_cmds.pop(0)
                self.exec(c, [])
                continue
            self.cur = []
            return

    def _param(self, w):
        c = self.fifo_cmds[0]
        self.cur.append(w)
        if len(self.cur) >= PARAMS.get(c, 0):
            self.fifo_cmds.pop(0)
            p, self.cur = self.cur, []
            self.exec(c, p)
            self._advance()

    def port(self, off, w):
        self.hist.append(("P", off, w & 0xFFFFFFFF))
        c = (off >> 2) & 0x7F
        if c not in PARAMS:
            return
        n = PARAMS[c]
        if n == 0:
            self.exec(c, [])
            return
        b = self.port_buf.setdefault(c, [])
        b.append(w & 0xFFFFFFFF)
        if len(b) >= n:
            self.port_buf[c] = []
            self.exec(c, b)

    # ---- matrices --------------------------------------------------------------------------------
    @staticmethod
    def _mat(p, kind):
        m = np.eye(4)
        v = [s32(x) / 4096.0 for x in p]
        if kind == 16:
            m = np.array(v).reshape(4, 4)
        elif kind == 12:
            m[0, :3], m[1, :3], m[2, :3], m[3, :3] = v[0:3], v[3:6], v[6:9], v[9:12]
        elif kind == 9:
            m[0, :3], m[1, :3], m[2, :3] = v[0:3], v[3:6], v[6:9]
        return m

    def _setcur(self, m):
        if self.mode == 0:
            self.proj = m
        elif self.mode == 1:
            self.pos = m
        elif self.mode == 2:
            self.pos = m
            self.vec = m.copy()
        else:
            self.tex = m

    def _mul(self, m):
        if self.mode == 0:
            self.proj = m @ self.proj
        elif self.mode == 1:
            self.pos = m @ self.pos
        elif self.mode == 2:
            self.pos = m @ self.pos
            self.vec = m @ self.vec
        else:
            self.tex = m @ self.tex

    # ---- command execution -----------------------------------------------------------------------
    def exec(self, c, p):
        self.stats[c] = self.stats.get(c, 0) + 1
        if c not in PARAMS and not self.reported:
            self.reported = True
            print(f"[gx] first unknown command {c:#x}; last events (F=fifo word, P=port):")
            for e in list(self.hist)[-70:]:
                print("    ", e[0], " ".join(f"{x:#x}" for x in e[1:]))
        if c == 0x10:
            self.mode = p[0] & 3
        elif c == 0x11:                                    # MTX_PUSH
            if self.mode == 0:
                self.proj_stack = self.proj.copy()
            elif self.mode in (1, 2):
                self.pos_stack[self.sp & 31] = self.pos.copy()
                self.vec_stack[self.sp & 31] = self.vec.copy()
                self.sp = (self.sp + 1) & 63
        elif c == 0x12:                                    # MTX_POP
            n = sx(p[0], 6)
            if self.mode == 0:
                self.proj = self.proj_stack.copy()
            elif self.mode in (1, 2):
                self.sp = (self.sp - n) & 63
                self.pos = self.pos_stack[self.sp & 31].copy()
                self.vec = self.vec_stack[self.sp & 31].copy()
        elif c == 0x13:                                    # MTX_STORE
            if self.mode == 0:
                self.proj_stack = self.proj.copy()
            elif self.mode in (1, 2):
                self.pos_stack[p[0] & 31] = self.pos.copy()
                self.vec_stack[p[0] & 31] = self.vec.copy()
        elif c == 0x14:                                    # MTX_RESTORE
            if self.mode == 0:
                self.proj = self.proj_stack.copy()
            elif self.mode in (1, 2):
                self.pos = self.pos_stack[p[0] & 31].copy()
                self.vec = self.vec_stack[p[0] & 31].copy()
        elif c == 0x15:
            self._setcur(np.eye(4))
        elif c in (0x16, 0x17):
            self._setcur(self._mat(p, 16 if c == 0x16 else 12))
        elif c in (0x18, 0x19, 0x1A):
            self._mul(self._mat(p, {0x18: 16, 0x19: 12, 0x1A: 9}[c]))
        elif c == 0x1B:                                    # MTX_SCALE (never touches the vector matrix)
            m = np.diag([s32(p[0]) / 4096.0, s32(p[1]) / 4096.0, s32(p[2]) / 4096.0, 1.0])
            if self.mode == 0:
                self.proj = m @ self.proj
            elif self.mode in (1, 2):
                self.pos = m @ self.pos
            else:
                self.tex = m @ self.tex
        elif c == 0x1C:                                    # MTX_TRANS
            m = np.eye(4)
            m[3, :3] = [s32(p[0]) / 4096.0, s32(p[1]) / 4096.0, s32(p[2]) / 4096.0]
            self._mul(m)
        elif c == 0x20:
            self.color = bgr555(p[0])
        elif c == 0x21:                                    # NORMAL: three signed 10 bit (1.9) values
            n = np.array([sx(p[0], 10), sx(p[0] >> 10, 10), sx(p[0] >> 20, 10)]) / 512.0
            self.normal = tuple(n @ self.vec[:3, :3])
            if self.poly_attr & 0xF:
                self._light()
        elif c == 0x22:
            s, t = sx(p[0], 16) / 16.0, sx(p[0] >> 16, 16) / 16.0
            if (self.tex_param >> 30) == 1:
                v = np.array([s, t, 1.0, 1.0]) @ self.tex
                s, t = v[0], v[1]
            self.texcoord = (s, t)
        elif c == 0x23:
            self._vtx(sx(p[0], 16) / 4096.0, sx(p[0] >> 16, 16) / 4096.0, sx(p[1], 16) / 4096.0)
        elif c == 0x24:
            self._vtx(sx(p[0], 10) / 64.0, sx(p[0] >> 10, 10) / 64.0, sx(p[0] >> 20, 10) / 64.0)
        elif c == 0x25:
            self._vtx(sx(p[0], 16) / 4096.0, sx(p[0] >> 16, 16) / 4096.0, self.vtx[2])
        elif c == 0x26:
            self._vtx(sx(p[0], 16) / 4096.0, self.vtx[1], sx(p[0] >> 16, 16) / 4096.0)
        elif c == 0x27:
            self._vtx(self.vtx[0], sx(p[0], 16) / 4096.0, sx(p[0] >> 16, 16) / 4096.0)
        elif c == 0x28:
            d = [sx(p[0], 10) / 4096.0, sx(p[0] >> 10, 10) / 4096.0, sx(p[0] >> 20, 10) / 4096.0]
            self._vtx(self.vtx[0] + d[0], self.vtx[1] + d[1], self.vtx[2] + d[2])
        elif c == 0x29:
            self.poly_attr = p[0]
        elif c == 0x2A:
            self.tex_param = p[0]
        elif c == 0x2B:
            self.pltt_base = p[0] & 0x1FFF
        elif c == 0x30:
            self.dif, self.amb = bgr555(p[0]), bgr555(p[0] >> 16)
            if p[0] & 0x8000:
                self.color = self.dif
        elif c == 0x31:
            self.spe, self.emi = bgr555(p[0]), bgr555(p[0] >> 16)
            self.shine_table = bool(p[0] & 0x8000)
        elif c == 0x32:
            i = p[0] >> 30
            n = np.array([sx(p[0], 10), sx(p[0] >> 10, 10), sx(p[0] >> 20, 10)]) / 512.0
            self.light_dir[i] = tuple(n @ self.vec[:3, :3])
        elif c == 0x33:
            self.light_col[p[0] >> 30] = bgr555(p[0])
        elif c == 0x40:
            self.vtx_type = p[0] & 3
            self.vlist = []
        elif c == 0x41:
            self.vtx_type = None
            self.vlist = []
        elif c == 0x50:
            self._swap()
        elif c == 0x60:
            self.viewport = (p[0] & 255, (p[0] >> 8) & 255, (p[0] >> 16) & 255, (p[0] >> 24) & 255)

    # ---- lighting + vertices ---------------------------------------------------------------------
    def _light(self):
        n = np.array(self.normal)
        r = np.array(self.emi, dtype=float)
        for i in range(4):
            if not (self.poly_attr >> i) & 1:
                continue
            lc = np.array(self.light_col[i], dtype=float) / 31.0
            ld = np.array(self.light_dir[i])
            diff = max(0.0, -float(ld @ n))
            r += np.array(self.dif) * lc * diff + np.array(self.amb) * lc
            h = ld + np.array([0.0, 0.0, -1.0])
            hn = np.linalg.norm(h)
            if hn > 0:
                spec = max(0.0, -float((h / hn) @ n)) ** 8 if not self.shine_table else 0.0
                r += np.array(self.spe) * lc * spec
        self.color = tuple(np.clip(r, 0, 31))

    def _vtx(self, x, y, z):
        self.vtx = (x, y, z)
        if self.vtx_type is None:
            return
        clip = np.array([x, y, z, 1.0]) @ self.pos @ self.proj
        self.vlist.append((clip, self.color, self.texcoord))
        t = self.vtx_type
        v = self.vlist
        attr = (self.poly_attr, self.tex_param, self.pltt_base)
        if t == 0 and len(v) % 3 == 0:
            self._emit(v[-3:], attr)
        elif t == 1 and len(v) % 4 == 0:
            q = v[-4:]
            self._emit([q[0], q[1], q[2]], attr)
            self._emit([q[0], q[2], q[3]], attr)
        elif t == 2 and len(v) >= 3:
            a, b, c = v[-3], v[-2], v[-1]
            self._emit([a, b, c] if len(v) % 2 == 1 else [b, a, c], attr)
        elif t == 3 and len(v) >= 4 and len(v) % 2 == 0:
            a, b, c, d = v[-4], v[-3], v[-2], v[-1]
            self._emit([a, b, d], attr)
            self._emit([a, d, c], attr)

    def _emit(self, tri, attr):
        self.polys.append((tri, attr))

    def _swap(self):
        self.last_frame = {"polys": self.polys, "viewport": self.viewport}
        self.polys = []
        self.vlist = []
        self.vtx_type = None
        self.sp = 0
        self.frames_done += 1


# ---- texture decoding -------------------------------------------------------------------------------
def rgb_from555(a):
    a = np.asarray(a, dtype=np.uint32)
    r, g, b = a & 31, (a >> 5) & 31, (a >> 10) & 31
    return np.stack([(r << 3) | (r >> 2), (g << 3) | (g >> 2), (b << 3) | (b >> 2)], axis=-1).astype(np.uint8)


def decode_texture(tex_vram, pal_vram, param, pltt_base):
    """Return (h, w, 4) uint8 RGBA for a TEXIMAGE_PARAM, reading `tex_vram` / `pal_vram` byte buffers."""
    fmt = (param >> 26) & 7
    w, h = 8 << ((param >> 20) & 7), 8 << ((param >> 23) & 7)
    addr = (param & 0xFFFF) * 8
    n = w * h
    out = np.zeros((h, w, 4), dtype=np.uint8)
    if fmt == 0:
        return out
    pal = np.frombuffer(bytes(pal_vram), dtype="<u2")

    def palcol(idx, base_bytes):
        pi = base_bytes // 2 + idx.astype(np.int64)
        pi = np.clip(pi, 0, len(pal) - 1)
        return rgb_from555(pal[pi])

    if fmt == 7:                                          # direct color
        d = np.frombuffer(bytes(tex_vram[addr:addr + n * 2]), dtype="<u2").reshape(h, w)
        out[..., :3] = rgb_from555(d)
        out[..., 3] = np.where(d & 0x8000, 255, 0)
    elif fmt in (2, 3, 4):
        bpp = {2: 2, 3: 4, 4: 8}[fmt]
        raw = np.frombuffer(bytes(tex_vram[addr:addr + n * bpp // 8]), dtype=np.uint8)
        if bpp == 8:
            idx = raw
        elif bpp == 4:
            idx = np.stack([raw & 15, raw >> 4], axis=-1).reshape(-1)
        else:
            idx = np.stack([raw & 3, (raw >> 2) & 3, (raw >> 4) & 3, raw >> 6], axis=-1).reshape(-1)
        idx = idx[:n].reshape(h, w)
        base = pltt_base * (8 if fmt == 2 else 16)
        out[..., :3] = palcol(idx, base)
        out[..., 3] = 255
        if (param >> 29) & 1:
            out[..., 3] = np.where(idx == 0, 0, 255)
    elif fmt in (1, 6):                                   # A3I5 / A5I3
        raw = np.frombuffer(bytes(tex_vram[addr:addr + n]), dtype=np.uint8).reshape(h, w).astype(np.int32)
        if fmt == 1:
            idx, a = raw & 31, raw >> 5
            alpha = (a * 4 + a // 2) * 255 // 31
        else:
            idx, a = raw & 7, raw >> 3
            alpha = a * 255 // 31
        out[..., :3] = palcol(idx, pltt_base * 16)
        out[..., 3] = alpha
    elif fmt == 5:                                        # 4x4 compressed
        bw, bh = w // 4, h // 4
        data = np.frombuffer(bytes(tex_vram[addr:addr + bw * bh * 4]), dtype=np.uint8).reshape(bh, bw, 4)
        info_addr = 0x20000 + ((addr & 0x1FFFF) >> 1) + (0x40000 if addr >= 0x40000 else 0)
        info = np.frombuffer(bytes(tex_vram[info_addr:info_addr + bw * bh * 2]), dtype="<u2").reshape(bh, bw)
        for by in range(bh):
            for bx in range(bw):
                pi = int(info[by, bx])
                po = (pltt_base * 16 + (pi & 0x3FFF) * 4) // 2
                mode = pi >> 14
                pc = [int(pal[min(po + k, len(pal) - 1)]) for k in range(4)]
                col = np.array([[(c & 31), (c >> 5) & 31, (c >> 10) & 31] for c in pc], dtype=np.int32)
                if mode == 0:
                    pal4 = [col[0], col[1], col[2], None]
                elif mode == 1:
                    pal4 = [col[0], col[1], (col[0] + col[1]) // 2, None]
                elif mode == 2:
                    pal4 = [col[0], col[1], col[2], col[3]]
                else:
                    pal4 = [col[0], col[1], (col[0] * 5 + col[1] * 3) // 8, (col[0] * 3 + col[1] * 5) // 8]
                for ty in range(4):
                    row = int(data[by, bx, ty])
                    for tx in range(4):
                        k = (row >> (2 * tx)) & 3
                        c = pal4[k]
                        px = out[by * 4 + ty, bx * 4 + tx]
                        if c is None:
                            px[:] = 0
                        else:
                            px[0], px[1], px[2], px[3] = (c[0] << 3) | (c[0] >> 2), (c[1] << 3) | (c[1] >> 2), \
                                                          (c[2] << 3) | (c[2] >> 2), 255
    return out


# ---- software rasterizer (checking tool only) -----------------------------------------------------
def render_frame(frame, tex_vram, pal_vram, size=(256, 192), clear=(0, 0, 0, 0), cache=None, stats=None):
    W, H = size
    stats = stats if stats is not None else {}
    stats["total"] = len(frame["polys"])
    img = np.zeros((H, W, 4), dtype=np.float32)
    img[:] = clear
    zbuf = np.full((H, W), np.inf, dtype=np.float32)
    x1, y1, x2, y2 = frame["viewport"]
    vw, vh = x2 - x1 + 1, y2 - y1 + 1
    cache = cache if cache is not None else {}
    order = sorted(range(len(frame["polys"])), key=lambda i: (((frame["polys"][i][1][0] >> 16) & 31) != 31, i))
    for i in order:
        tri, (attr, tparam, pbase) = frame["polys"][i]
        alpha_p = (attr >> 16) & 31
        if alpha_p == 0:
            stats["wire"] = stats.get("wire", 0) + 1
            continue
        # near-plane rejection (a full clipper is not needed for this check)
        if any(v[0][3] <= 1e-6 or v[0][2] < -v[0][3] for v in tri):
            stats["nearclip"] = stats.get("nearclip", 0) + 1
            continue
        P = np.array([[v[0][0] / v[0][3], v[0][1] / v[0][3], v[0][2] / v[0][3], 1.0 / v[0][3]] for v in tri])
        scr = np.stack([x1 + (P[:, 0] + 1) * 0.5 * vw, (191 - y1) - (P[:, 1] + 1) * 0.5 * vh], axis=1)
        area = (scr[1, 0] - scr[0, 0]) * (scr[2, 1] - scr[0, 1]) - (scr[2, 0] - scr[0, 0]) * (scr[1, 1] - scr[0, 1])
        if area == 0:
            continue
        front = area < 0                                    # y is flipped: clockwise on screen = CCW in NDC
        if front and not attr & 0x80:
            stats["cull_front"] = stats.get("cull_front", 0) + 1
            continue
        if not front and not attr & 0x40:
            stats["cull_back"] = stats.get("cull_back", 0) + 1
            continue
        stats["drawn_try"] = stats.get("drawn_try", 0) + 1
        minx, maxx = max(int(np.floor(scr[:, 0].min())), 0), min(int(np.ceil(scr[:, 0].max())), W - 1)
        miny, maxy = max(int(np.floor(scr[:, 1].min())), 0), min(int(np.ceil(scr[:, 1].max())), H - 1)
        if maxx < minx or maxy < miny:
            continue
        ys, xs = np.mgrid[miny:maxy + 1, minx:maxx + 1]
        px, py = xs + 0.5, ys + 0.5
        d = area
        w0 = ((scr[1, 0] - px) * (scr[2, 1] - py) - (scr[2, 0] - px) * (scr[1, 1] - py)) / d
        w1 = ((scr[2, 0] - px) * (scr[0, 1] - py) - (scr[0, 0] - px) * (scr[2, 1] - py)) / d
        w2 = 1.0 - w0 - w1
        inside = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        if not inside.any():
            continue
        z = w0 * P[0, 2] + w1 * P[1, 2] + w2 * P[2, 2]
        zt = zbuf[miny:maxy + 1, minx:maxx + 1]
        vis = inside & (z < zt) & (z >= -1) & (z <= 1)
        if not vis.any():
            continue
        iw = w0 * P[0, 3] + w1 * P[1, 3] + w2 * P[2, 3]
        pw0, pw1, pw2 = w0 * P[0, 3] / iw, w1 * P[1, 3] / iw, w2 * P[2, 3] / iw
        col = (pw0[..., None] * np.array(tri[0][1], dtype=np.float32) +
               pw1[..., None] * np.array(tri[1][1], dtype=np.float32) +
               pw2[..., None] * np.array(tri[2][1], dtype=np.float32))
        rgb = col * (255.0 / 31.0)
        a = np.full(z.shape, alpha_p / 31.0, dtype=np.float32)
        if (tparam >> 26) & 7:
            key = (tparam, pbase)
            if key not in cache:
                cache[key] = decode_texture(tex_vram, pal_vram, tparam, pbase)
            tx = cache[key]
            th, tw = tx.shape[:2]
            s = sum(pw * v[2][0] for pw, v in zip((pw0, pw1, pw2), tri))
            t = sum(pw * v[2][1] for pw, v in zip((pw0, pw1, pw2), tri))
            ui = np.floor(s).astype(np.int64)
            vi = np.floor(t).astype(np.int64)

            def wrap(i, n, rep, flip):
                if rep:
                    if flip:
                        m = np.mod(i, 2 * n)
                        return np.where(m >= n, 2 * n - 1 - m, m)
                    return np.mod(i, n)
                return np.clip(i, 0, n - 1)
            ui = wrap(ui, tw, (tparam >> 16) & 1, (tparam >> 18) & 1)
            vi = wrap(vi, th, (tparam >> 17) & 1, (tparam >> 19) & 1)
            texel = tx[vi, ui].astype(np.float32)
            mode = (attr >> 4) & 3
            if mode == 1:                                    # decal
                ta = texel[..., 3:4] / 255.0
                rgb = texel[..., :3] * ta + rgb * (1 - ta)
            else:                                            # modulation
                rgb = rgb * texel[..., :3] / 255.0
            a = a * texel[..., 3] / 255.0
        vis &= a > 0.02
        dst = img[miny:maxy + 1, minx:maxx + 1]
        blend = vis & (a < 0.98)
        solid = vis & ~blend
        dst[solid, :3] = rgb[solid]
        dst[solid, 3] = 255
        if blend.any():
            ab = a[blend][:, None]
            dst[blend, :3] = rgb[blend] * ab + dst[blend, :3] * (1 - ab)
            dst[blend, 3] = np.maximum(dst[blend, 3], a[blend] * 255)
        zt[solid] = z[solid]
    return np.clip(img, 0, 255).astype(np.uint8)
