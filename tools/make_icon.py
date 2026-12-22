"""Renders the app icon (ui/icon.png + ui/icon.ico) with the standard library only.

A rounded violet-to-rose tile with a white four-point sparkle.
Run:  python tools/make_icon.py
"""
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "ui"
SS = 4  # supersampling per axis


def lerp(a, b, t):
    return a + (b - a) * t


def mix(c1, c2, t):
    return tuple(lerp(a, b, t) for a, b in zip(c1, c2))


def sample(x, y):
    """x, y in [0,1]. Returns premultiplied-free RGBA floats 0..1."""
    # rounded square tile
    m, r = 0.04, 0.22
    cx = min(max(x, m + r), 1 - m - r)
    cy = min(max(y, m + r), 1 - m - r)
    if (x - cx) ** 2 + (y - cy) ** 2 > r * r:
        return (0, 0, 0, 0)
    # diagonal gradient: deep violet -> lilac -> rose
    t = (x + y) / 2
    c = mix((0.33, 0.24, 0.62), (0.62, 0.50, 0.95), min(t * 1.4, 1)) if t < 0.7 else \
        mix((0.62, 0.50, 0.95), (0.93, 0.55, 0.78), (t - 0.7) / 0.3)
    # glossy top highlight
    gl = max(0.0, 1 - ((x - 0.35) ** 2 / 0.25 + (y - 0.05) ** 2 / 0.09))
    c = mix(c, (1, 1, 1), 0.28 * gl)
    # sparkle: astroid |dx|^(2/3) + |dy|^(2/3) <= R^(2/3)
    dx, dy = abs(x - 0.5), abs(y - 0.52)
    R = 0.28
    v = dx ** (2 / 3) + dy ** (2 / 3)
    lim = R ** (2 / 3)
    if v <= lim:
        c = (1, 1, 1)
    else:
        glow = max(0.0, 1 - (v - lim) / 0.25)
        c = mix(c, (1, 0.96, 1), 0.35 * glow ** 2)
    # small companion sparkle
    dx2, dy2 = abs(x - 0.76), abs(y - 0.25)
    if dx2 ** (2 / 3) + dy2 ** (2 / 3) <= 0.085 ** (2 / 3):
        c = (1, 1, 1)
    return (*c, 1.0)


def render(size):
    rows = []
    for py in range(size):
        row = bytearray([0])  # PNG filter: none
        for px in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(SS):
                for sx in range(SS):
                    r, g, b, a = sample((px + (sx + .5) / SS) / size, (py + (sy + .5) / SS) / size)
                    acc[0] += r * a; acc[1] += g * a; acc[2] += b * a; acc[3] += a
            n = SS * SS
            a = acc[3] / n
            if a > 0:
                row += bytes(int(min(1, acc[i] / acc[3]) * 255 + .5) for i in range(3))
            else:
                row += b"\0\0\0"
            row.append(int(a * 255 + .5))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def make_ico(pngs):
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, blobs = b"", b""
    for size, data in pngs:
        s = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", s, s, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        blobs += data
    return header + entries + blobs


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    pngs = [(s, render(s)) for s in (256, 64, 48, 32, 16)]
    (OUT / "icon.png").write_bytes(pngs[0][1])
    (OUT / "icon.ico").write_bytes(make_ico(pngs))
    print("written", OUT / "icon.png", OUT / "icon.ico")
