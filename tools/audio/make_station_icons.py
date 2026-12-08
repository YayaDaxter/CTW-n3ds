"""make_station_icons.py OUT_DIR [--size WxH] [--only NN,NN] [--add NN=LABEL,...] : the icons of the port's extra radio stations.

The port (game/port3ds/source/radioicon.c) draws OUT_DIR/iconNN.bin over the in-car HUD's station icon while extra
station NN (a30..a49) plays - the game itself only knows its five stations and shows station 5's icon then.  These
are our own simple badges: a rounded plate in a colour of the station's own, a darker rim and the station's short
name in a small pixel font drawn here (no logos, nothing taken from the games).

File format (radioicon.c ricon_init): "CTWI", u16 width, u16 height (little endian), then width * height pixels of
4 bytes R, G, B, A, row 0 on top.  Also OUT_DIR/icons_preview.png: all icons side by side, 4x enlarged.

--size WxH: the icon size, default 32x24.  The port centres the icon on the HUD station sprite's point, which is
the centre of the 40x40 station button (bottom screen 1,150 - 41,190), and clips it to that button.  The game's
own station graphics there are 9x8 .. 23x10 (20x21 for "off"; port trace "radio icon: station index N"), so
32x24 is a little larger than they are and leaves the button's rim visible.
--add NN=LABEL[,NN=LABEL...]: a badge for a station this script has no entry for (or another label for one it has):
NN = the file number 30..49, LABEL = up to about 8 letters / digits / spaces (the 3x5 font below has A-Z, 0-9, '-');
the plate colour is taken from a fixed list by NN.  With --add and no --only, only the added icons are made.
A station without any iconNN.bin gets the port's own grey plate with its number (radioicon.c default_icon).
Run with the project's venv: .venv/bin/python -I tools/audio/make_station_icons.py OUT_DIR"""
import struct
import sys
from pathlib import Path

from PIL import Image

# file number -> (label, plate colour); the labels are the station names of tools/audio/stations_test30.txt
# (30..42) and of builder/profiles/default.json (43..46), shortened to fit
STATIONS = {
    30: ('ANVIL', (150, 40, 40)),
    31: ('CHINA', (200, 60, 30)),
    32: ('DFA', (40, 120, 200)),
    33: ('KHALIL', (190, 140, 30)),
    34: ('TORT', (60, 140, 80)),
    35: ('TOTH', (130, 60, 170)),
    36: ('MASS B', (30, 150, 60)),
    37: ('EBM', (70, 70, 90)),
    38: ('VLADI FM', (40, 70, 160)),
    39: ('IF99', (220, 110, 20)),
    40: ('JOURNEY', (40, 150, 160)),
    41: ('CLASSIC', (160, 110, 60)),
    42: ('JNR', (120, 30, 90)),
    # the four long mod stations (builder profile optional_stations, named 2026-12-08)
    43: ('BROKER', (90, 110, 30)),
    44: ('VICE FM', (190, 40, 130)),
    45: ('K109', (95, 70, 210)),
    46: ('LIB ROCK', (125, 50, 15)),
}

# plate colours for stations added with --add (by file number)
ADD_COLOURS = [(90, 100, 40), (170, 60, 110), (50, 110, 130), (180, 90, 50), (90, 70, 150), (40, 130, 110),
               (150, 130, 40)]

# a 3x5 pixel font of our own: each glyph is 5 rows of 3 bits ('#' = ink)
FONT_SRC = {
    'A': ['.#.', '#.#', '###', '#.#', '#.#'], 'B': ['##.', '#.#', '##.', '#.#', '##.'],
    'C': ['.##', '#..', '#..', '#..', '.##'], 'D': ['##.', '#.#', '#.#', '#.#', '##.'],
    'E': ['###', '#..', '##.', '#..', '###'], 'F': ['###', '#..', '##.', '#..', '#..'],
    'G': ['.##', '#..', '#.#', '#.#', '.##'], 'H': ['#.#', '#.#', '###', '#.#', '#.#'],
    'I': ['###', '.#.', '.#.', '.#.', '###'], 'J': ['..#', '..#', '..#', '#.#', '.#.'],
    'K': ['#.#', '#.#', '##.', '#.#', '#.#'], 'L': ['#..', '#..', '#..', '#..', '###'],
    'M': ['#.#', '###', '###', '#.#', '#.#'], 'N': ['##.', '#.#', '#.#', '#.#', '#.#'],
    'O': ['.#.', '#.#', '#.#', '#.#', '.#.'], 'P': ['##.', '#.#', '##.', '#..', '#..'],
    'Q': ['.#.', '#.#', '#.#', '##.', '.##'], 'R': ['##.', '#.#', '##.', '#.#', '#.#'],
    'S': ['.##', '#..', '.#.', '..#', '##.'], 'T': ['###', '.#.', '.#.', '.#.', '.#.'],
    'U': ['#.#', '#.#', '#.#', '#.#', '###'], 'V': ['#.#', '#.#', '#.#', '#.#', '.#.'],
    'W': ['#.#', '#.#', '###', '###', '#.#'], 'X': ['#.#', '#.#', '.#.', '#.#', '#.#'],
    'Y': ['#.#', '#.#', '.#.', '.#.', '.#.'], 'Z': ['###', '..#', '.#.', '#..', '###'],
    '0': ['###', '#.#', '#.#', '#.#', '###'], '1': ['.#.', '##.', '.#.', '.#.', '###'],
    '2': ['##.', '..#', '.#.', '#..', '###'], '3': ['##.', '..#', '.#.', '..#', '##.'],
    '4': ['#.#', '#.#', '###', '..#', '..#'], '5': ['###', '#..', '##.', '..#', '##.'],
    '6': ['.##', '#..', '###', '#.#', '###'], '7': ['###', '..#', '.#.', '.#.', '.#.'],
    '8': ['###', '#.#', '###', '#.#', '###'], '9': ['###', '#.#', '###', '..#', '##.'],
    '-': ['...', '...', '###', '...', '...'], ' ': ['...', '...', '...', '...', '...'],
}
GW, GH = 3, 5


def text_width(s, scale):
    return (len(s) * (GW + 1) - 1) * scale


def draw_text(img, s, x0, y0, scale, ink, shadow):
    px = img.load()
    for dx, dy, col in ((1, 1, shadow), (0, 0, ink)):
        x = x0
        for ch in s:
            g = FONT_SRC.get(ch, FONT_SRC[' '])
            for gy, row in enumerate(g):
                for gx, c in enumerate(row):
                    if c != '#':
                        continue
                    for sy in range(scale):
                        for sx in range(scale):
                            X, Y = x + gx * scale + sx + dx, y0 + gy * scale + sy + dy
                            if 0 <= X < img.width and 0 <= Y < img.height and px[X, Y][3]:
                                px[X, Y] = col
            x += (GW + 1) * scale


def layout(label, w, h):
    """lines and scale that fit inside the plate (the 2 px rim on each side; the shadow may touch the rim)"""
    inner_w, inner_h = w - 4, h - 6
    for scale in (3, 2, 1):
        if text_width(label, scale) <= inner_w and GH * scale + scale <= inner_h:
            return [label], scale
        parts = label.split(' ')
        if len(parts) == 2 and max(text_width(p, scale) for p in parts) <= inner_w and \
                2 * GH * scale + 2 * scale + 1 <= inner_h:
            return parts, scale
    return [label[:max(1, (inner_w + 1) // (GW + 1))]], 1


def badge(label, colour, w, h):
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    px = img.load()
    r = max(3, min(w, h) // 5)                               # corner radius
    rim = tuple(c * 55 // 100 for c in colour) + (255,)
    light = tuple(min(255, c + (255 - c) * 35 // 100) for c in colour) + (255,)
    for y in range(h):
        for x in range(w):
            # distance outside the rounded rectangle (0 = inside), for a soft edge of one pixel
            cx = min(max(x + 0.5, r), w - r)
            cy = min(max(y + 0.5, r), h - r)
            d = ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5
            if d > r:
                continue
            a = 255 if d <= r - 1 else int(255 * (r - d))
            edge = d > r - 2.2 or x < 1 or y < 1 or x >= w - 1 or y >= h - 1
            if edge:
                c = rim
            elif y < h * 0.45:                                # a lighter upper half: a little depth
                c = light
            else:
                c = tuple(colour) + (255,)
            px[x, y] = c[:3] + (a,)
    lines, scale = layout(label, w, h)
    lh = GH * scale
    gap = scale + 1
    total = len(lines) * lh + (len(lines) - 1) * gap
    y = (h - total) // 2
    for line in lines:
        x = (w - text_width(line, scale)) // 2
        draw_text(img, line, x, y, scale, (255, 255, 255, 255), rim)
        y += lh + gap
    return img


def main():
    args = sys.argv[1:]
    size, only = '32x24', None
    if '--size' in args:
        i = args.index('--size')
        size = args[i + 1]
        del args[i:i + 2]
    if '--only' in args:
        i = args.index('--only')
        only = {int(v) for v in args[i + 1].split(',') if v.strip()}
        del args[i:i + 2]
    stations = dict(STATIONS)
    if '--add' in args:
        i = args.index('--add')
        added = set()
        for item in args[i + 1].split(','):
            n, _, label = item.partition('=')
            if not n.strip().isdigit() or not 30 <= int(n) <= 49 or not label.strip():
                sys.exit(f'--add: bad item "{item}" (want NN=LABEL, NN 30..49)')
            n, label = int(n), label.strip().upper()
            stations[n] = (label, STATIONS[n][1] if n in STATIONS else ADD_COLOURS[n % len(ADD_COLOURS)])
            added.add(n)
        only = only or added
        del args[i:i + 2]
    if len(args) != 1:
        print(__doc__)
        sys.exit(1)
    w, h = (int(v) for v in size.lower().split('x'))
    if not (8 <= w <= 64 and 8 <= h <= 64):
        sys.exit('--size: 8..64 pixels each way (radioicon.c ICON_MAX)')
    out = Path(args[0])
    out.mkdir(parents=True, exist_ok=True)
    made = []
    for n, (label, colour) in sorted(stations.items()):
        if only and n not in only:
            continue
        img = badge(label, colour, w, h)
        (out / f'icon{n:02d}.bin').write_bytes(b'CTWI' + struct.pack('<HH', w, h) + img.tobytes())
        made.append(img)
        print(f'icon{n:02d}.bin {w}x{h} "{label}"')
    if made:
        cols = min(len(made), 7)
        rows = (len(made) + cols - 1) // cols
        sheet = Image.new('RGBA', (cols * (w + 4) + 4, rows * (h + 4) + 4), (60, 60, 60, 255))
        for i, img in enumerate(made):
            sheet.alpha_composite(img, (4 + (i % cols) * (w + 4), 4 + (i // cols) * (h + 4)))
        sheet = sheet.resize((sheet.width * 4, sheet.height * 4), Image.NEAREST)
        sheet.save(out / 'icons_preview.png')
        print(f'{out / "icons_preview.png"}: {len(made)} icons')


if __name__ == '__main__':
    main()
