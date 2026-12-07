"""Software 2D compositor for the Nintendo DS display engines (text BGs, OBJ, backdrop, master brightness).

It reads everything through a small `hw` adapter, so the same code can later be ported to C for the 3DS:
    hw.io16(off) / hw.io32(off)   registers (engine A at 0x000.., engine B at 0x1000..)
    hw.pal(off, n)                palette bytes (A: 0x000 BG, 0x200 OBJ; B: 0x400 BG, 0x600 OBJ)
    hw.oam(off, n)                OAM bytes     (A: 0x000, B: 0x400)
    hw.vram(addr, n)              bytes at a DS VRAM address (0 where nothing is mapped)
    hw.ext_bg(eng) / hw.ext_obj(eng)   extended palettes as bytes
usage: render_screens(hw) -> (top_rgb, bottom_rgb, info) with numpy uint8 (192, 256, 3) arrays
"""
import numpy as np

W, H = 256, 192
OBJ_SIZES = {0: [(8, 8), (16, 16), (32, 32), (64, 64)],
             1: [(16, 8), (32, 8), (32, 16), (64, 32)],
             2: [(8, 16), (8, 32), (16, 32), (32, 64)]}


def pal_to_rgb(raw):
    v = np.frombuffer(raw, dtype="<u2").astype(np.uint32)
    r, g, b = v & 31, (v >> 5) & 31, (v >> 10) & 31
    return np.stack([r, g, b], axis=-1).astype(np.uint8) * 8 | (np.stack([r, g, b], axis=-1).astype(np.uint8) >> 2)


def decode_tiles(raw, bpp8):
    d = np.frombuffer(raw, dtype=np.uint8)
    if bpp8:
        n = len(d) // 64
        return d[:n * 64].reshape(n, 8, 8)
    n = len(d) // 32
    d = d[:n * 32].reshape(n, 8, 4)
    t = np.empty((n, 8, 8), dtype=np.uint8)
    t[:, :, 0::2] = d & 15
    t[:, :, 1::2] = d >> 4
    return t


class Engine:
    def __init__(self, hw, eng):
        self.hw, self.eng = hw, eng
        self.io = 0 if eng == 0 else 0x1000
        self.bg_base = 0x06000000 if eng == 0 else 0x06200000
        self.obj_base = 0x06400000 if eng == 0 else 0x06600000
        self.pal_off = 0 if eng == 0 else 0x400
        self.oam_off = 0 if eng == 0 else 0x400
        self.info = []

    # ---- background layers ----------------------------------------------------------------
    def text_bg(self, i, dispcnt, palrgb, extpal):
        hw = self.hw
        cnt = hw.io16(self.io + 8 + 2 * i)
        size = cnt >> 14
        wpx, hpx = ((256, 256), (512, 256), (256, 512), (512, 512))[size]
        bpp8 = bool(cnt & 0x80)
        char_addr = self.bg_base + ((dispcnt >> 24) & 7) * 0x10000 + ((cnt >> 2) & 15) * 0x4000
        scr_addr = self.bg_base + ((dispcnt >> 27) & 7) * 0x10000 + ((cnt >> 8) & 31) * 0x800
        tiles = decode_tiles(hw.vram(char_addr, 0x10000), bpp8)
        th, tw = hpx // 8, wpx // 8
        ents = np.zeros((th, tw), dtype=np.uint16)
        for by in range(th // 32):
            for bx in range(tw // 32):
                blk = bx + by * (tw // 32)
                raw = hw.vram(scr_addr + blk * 0x800, 0x800)
                ents[by * 32:(by + 1) * 32, bx * 32:(bx + 1) * 32] = np.frombuffer(raw, dtype="<u2").reshape(32, 32)
        idx = (ents & 0x3FF).astype(np.int64)
        idx[idx >= len(tiles)] = 0
        t = tiles[idx]                                   # (th, tw, 8, 8)
        hf = ((ents >> 10) & 1).astype(bool)[:, :, None, None]
        vf = ((ents >> 11) & 1).astype(bool)[:, :, None, None]
        t = np.where(hf, t[:, :, :, ::-1], t)
        t = np.where(vf, t[:, :, ::-1, :], t)
        pn = (ents >> 12).astype(np.int32)[:, :, None, None]
        img = t.transpose(0, 2, 1, 3).reshape(hpx, wpx)
        palsel = np.broadcast_to(pn, t.shape).transpose(0, 2, 1, 3).reshape(hpx, wpx)
        opaque = img != 0
        if bpp8:
            if dispcnt & (1 << 30) and extpal is not None:
                slot = i
                if i < 2 and cnt & 0x2000:
                    slot += 2
                col = extpal[slot * 0x2000 // 2 + palsel * 256 + img]
            else:
                col = palrgb[img]
        else:
            col = palrgb[palsel * 16 + img]
        hofs = hw.io16(self.io + 0x10 + 4 * i) & 0x1FF
        vofs = hw.io16(self.io + 0x12 + 4 * i) & 0x1FF
        rows = (np.arange(H) + vofs) % hpx
        cols = (np.arange(W) + hofs) % wpx
        return col[np.ix_(rows, cols)], opaque[np.ix_(rows, cols)], cnt & 3

    # ---- sprites ----------------------------------------------------------------------------
    def objects(self, dispcnt, palrgb_obj, extpal_obj):
        hw = self.hw
        oam = np.frombuffer(hw.oam(self.oam_off, 0x400), dtype="<u2").astype(np.int32)
        one_d = bool(dispcnt & 0x10)
        bound = (dispcnt >> 20) & 3
        out = []                                         # (priority, index, x0, y0, color(h,w,3), opaque(h,w))
        for n in range(128):
            a0, a1, a2 = int(oam[n * 4]), int(oam[n * 4 + 1]), int(oam[n * 4 + 2])
            affine = a0 & 0x100
            if not affine and a0 & 0x200:
                continue                                  # hidden
            mode = (a0 >> 10) & 3
            if mode == 3:
                continue                                  # bitmap OBJ (not used by CTW)
            shape = (a0 >> 14) & 3
            if shape == 3:
                continue
            w, h = OBJ_SIZES[shape][(a1 >> 14) & 3]
            bpp8 = bool(a0 & 0x2000)
            tile, prio, pbank = a2 & 0x3FF, (a2 >> 10) & 3, a2 >> 12
            # decode the object into an (h, w) array of palette indices
            idx = np.zeros((h, w), dtype=np.int32)
            tb = 64 if bpp8 else 32
            for ty in range(h // 8):
                for tx in range(w // 8):
                    if one_d:
                        addr = self.obj_base + (tile << (5 + bound)) + (ty * (w // 8) + tx) * tb
                    else:
                        addr = self.obj_base + tile * 32 + ty * 0x400 + tx * tb
                    idx[ty * 8:ty * 8 + 8, tx * 8:tx * 8 + 8] = decode_tiles(hw.vram(addr, tb), bpp8)[0]
            if bpp8:
                if dispcnt & (1 << 31) and extpal_obj is not None:
                    col = extpal_obj[pbank * 256 + idx]
                else:
                    col = palrgb_obj[idx]
            else:
                col = palrgb_obj[pbank * 16 + idx]
            opq = idx != 0
            x = a1 & 0x1FF
            if x >= 256:
                x -= 512
            y = a0 & 0xFF
            if y >= 160:
                y -= 256
            if not affine:
                if a1 & 0x1000:
                    col, opq = col[:, ::-1], opq[:, ::-1]
                if a1 & 0x2000:
                    col, opq = col[::-1], opq[::-1]
                out.append((prio, n, x, y, col, opq))
            else:
                g = (a1 >> 9) & 31
                pa, pb, pc, pd = [int(np.int16(oam[g * 16 + 3 + 4 * k])) for k in range(4)]
                dbl = bool(a0 & 0x200)
                bw, bh = (2 * w, 2 * h) if dbl else (w, h)
                yy, xx = np.mgrid[0:bh, 0:bw]
                dx, dy = xx - bw // 2, yy - bh // 2
                sx = ((pa * dx + pb * dy) >> 8) + w // 2
                sy = ((pc * dx + pd * dy) >> 8) + h // 2
                ok = (sx >= 0) & (sx < w) & (sy >= 0) & (sy < h)
                sxc, syc = np.clip(sx, 0, w - 1), np.clip(sy, 0, h - 1)
                out.append((prio, n, x, y, col[syc, sxc], opq[syc, sxc] & ok))
        return out

    # ---- whole engine ----------------------------------------------------------------------
    def render(self):
        hw = self.hw
        dispcnt = hw.io32(self.io)
        palbg = pal_to_rgb(hw.pal(self.pal_off, 0x200))
        palobj = pal_to_rgb(hw.pal(self.pal_off + 0x200, 0x200))
        mode = (dispcnt >> 16) & 3 if self.eng == 0 else (dispcnt >> 16) & 1
        img = np.zeros((H, W, 3), dtype=np.uint8)
        if mode == 0:
            img[:] = 255
            return img, ["display off"]
        if self.eng == 0 and mode == 2:
            bank = (hw.io32(0) >> 18) & 3
            raw = hw.vram(0x06800000 + bank * 0x20000, W * H * 2)
            return pal_to_rgb(raw).reshape(H, W, 3), ["vram direct"]
        info = []
        img[:] = palbg[0]
        bgmode = dispcnt & 7
        extbg = hw.ext_bg(self.eng) if dispcnt & (1 << 30) else None
        extobj = hw.ext_obj(self.eng) if dispcnt & (1 << 31) else None
        extbg_rgb = pal_to_rgb(extbg) if extbg is not None else None
        extobj_rgb = pal_to_rgb(extobj) if extobj is not None else None
        layers = []                                      # (priority, order, kind, payload)
        for i in range(4):
            if not dispcnt & (0x100 << i):
                continue
            if i == 0 and dispcnt & 8 and self.eng == 0:
                g = hw.gx3d()
                if g is None:
                    info.append("BG0=3D (no frame yet)")
                else:
                    info.append("BG0=3D")
                    layers.append((hw.io16(self.io + 8) & 3, 10, "bg", (g[..., :3], g[..., 3] > 0)))
                continue
            if i >= 2 and ((bgmode == 1 and i == 3) or bgmode >= 2):
                info.append(f"BG{i}=affine/ext(mode {bgmode}) skipped")
                continue
            col, opq, prio = self.text_bg(i, dispcnt, palbg, extbg_rgb)
            layers.append((prio, 10 - i, "bg", (col, opq)))
        if dispcnt & 0x1000:
            for (prio, n, x, y, col, opq) in self.objects(dispcnt, palobj, extobj_rgb):
                layers.append((prio, -n, "obj", (x, y, col, opq)))
        # painter: priority 3 first; at equal priority BGs (high index first) below OBJs (high index first)
        for prio, order, kind, p in sorted(layers, key=lambda l: (-l[0], 0 if l[2] == "bg" else 1, l[1])):
            if kind == "bg":
                col, opq = p
                img[opq] = col[opq]
            else:
                x, y, col, opq = p
                h, w = opq.shape
                x0, y0 = max(x, 0), max(y, 0)
                x1, y1 = min(x + w, W), min(y + h, H)
                if x1 <= x0 or y1 <= y0:
                    continue
                sub = opq[y0 - y:y1 - y, x0 - x:x1 - x]
                dst = img[y0:y1, x0:x1]
                dst[sub] = col[y0 - y:y1 - y, x0 - x:x1 - x][sub]
        # master brightness
        mb = hw.io16(self.io + 0x6C)
        f, m = min(mb & 31, 16), mb >> 14
        if m == 1 and f:
            img = (img.astype(np.int32) + ((255 - img.astype(np.int32)) * f >> 4)).astype(np.uint8)
        elif m == 2 and f:
            img = (img.astype(np.int32) - (img.astype(np.int32) * f >> 4)).astype(np.uint8)
        return img, info


def render_screens(hw):
    a, ia = Engine(hw, 0).render()
    b, ib = Engine(hw, 1).render()
    top, bot = (a, b) if hw.io16(0x304) & 0x8000 else (b, a)
    return top, bot, {"A": ia, "B": ib}


def save_png(path, top, bot):
    from PIL import Image
    Image.fromarray(np.concatenate([top, bot], axis=0)).save(path)
