"""Remove uniform background from the generated app icon; crop to content bbox.

Stdlib only. Flood-fill starts at image borders, so interior white bubbles
stay opaque. Connectivity-based: a white halo connected to a white background
would be eaten -- keep --tol below the halo/background contrast.
"""

import argparse
import struct
import sys
import zlib
from collections import deque
from pathlib import Path


def read_png(path: Path):
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        sys.exit("not a PNG")
    pos, idat, w, h, ctype = 8, b"", 0, 0, 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if tag == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or ctype not in (2, 6) or interlace:
                sys.exit("unsupported PNG: need 8-bit RGB/RGBA, non-interlaced")
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    bpp = 3 if ctype == 2 else 4
    stride = w * bpp
    rows: list[bytearray] = []
    prev = bytearray(stride)
    p = 0
    for _ in range(h):
        f = raw[p]
        p += 1
        line = bytearray(raw[p : p + stride])
        p += stride
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        rows.append(line)
        prev = line
    return w, h, bpp, rows


def chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", default="assets/icon_raw.png")
    ap.add_argument("--out", dest="dst", default="assets/icon.png")
    ap.add_argument(
        "--tol",
        type=float,
        default=32.0,
        help="RGB distance to background seed; lower = keep halo",
    )
    ap.add_argument(
        "--pad", type=float, default=0.06, help="square canvas padding ratio"
    )
    ap.add_argument("--feather", action="store_true", help="1px semi-transparent edge")
    args = ap.parse_args()

    w, h, bpp, rows = read_png(Path(args.src))

    def px(x: int, y: int) -> tuple:
        o = x * bpp
        return rows[y][o], rows[y][o + 1], rows[y][o + 2]

    corners = [px(0, 0), px(w - 1, 0), px(0, h - 1), px(w - 1, h - 1)]
    bg = tuple(sum(c[i] for c in corners) / 4.0 for i in range(3))

    def dist(x: int, y: int) -> float:
        r, g, b = px(x, y)
        return ((r - bg[0]) ** 2 + (g - bg[1]) ** 2 + (b - bg[2]) ** 2) ** 0.5

    keep = bytearray(b"\x01" * (w * h))
    dq: deque = deque()

    def seed(x: int, y: int) -> None:
        i = y * w + x
        if keep[i] and dist(x, y) <= args.tol:
            keep[i] = 0
            dq.append((x, y))

    for x in range(w):
        seed(x, 0)
        seed(x, h - 1)
    for y in range(h):
        seed(0, y)
        seed(w - 1, y)
    while dq:
        x, y = dq.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            i = ny * w + nx
            if 0 <= nx < w and 0 <= ny < h and keep[i] and dist(nx, ny) <= args.tol:
                keep[i] = 0
                dq.append((nx, ny))

    alpha = bytearray(255 if keep[i] else 0 for i in range(w * h))
    if args.feather:
        soft = bytearray(alpha)
        for y in range(1, h - 1):
            row = y * w
            for x in range(1, w - 1):
                i = row + x
                if alpha[i] and not (
                    alpha[i - 1] and alpha[i + 1] and alpha[i - w] and alpha[i + w]
                ):
                    soft[i] = 178
        alpha = soft

    opaque = [i for i, v in enumerate(alpha) if v]
    if not opaque:
        sys.exit("everything matched background; lower --tol")
    x0, x1 = min(i % w for i in opaque), max(i % w for i in opaque)
    y0, y1 = min(i // w for i in opaque), max(i // w for i in opaque)
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    side = int(max(bw, bh) * (1.0 + 2.0 * args.pad))
    ox, oy = (side - bw) // 2, (side - bh) // 2

    out_rows = []
    for y in range(side):
        row = bytearray(side * 4)
        sy = y - oy
        for x in range(side):
            sx = x - ox
            if 0 <= sx < bw and 0 <= sy < bh:
                si = (y0 + sy) * w + (x0 + sx)
                r, g, b = px(x0 + sx, y0 + sy)
                o = x * 4
                row[o : o + 4] = bytes((r, g, b, alpha[si]))
        out_rows.append(row)

    raw = b"".join(b"\x00" + bytes(r) for r in out_rows)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    dst = Path(args.dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(png)
    removed = 100.0 * (1 - sum(alpha) / (255.0 * w * h))
    print(
        f"bg={tuple(round(c) for c in bg)} removed={removed:.1f}% "
        f"bbox={bw}x{bh} -> {dst} ({side}x{side})"
    )


if __name__ == "__main__":
    main()
