#!/usr/bin/env python3
"""Render the original OSRS DB runestone badge and platform icon containers.

Run: python3 branding/generate_logo.py (with Pillow 11.3.0 installed)
RuneScape Plain 11: https://github.com/RuneStar/fonts (CC0; see ../NOTICE.txt).
The typeface is the only input asset; the stonework and micro-glyphs are original.
"""

from io import BytesIO
from pathlib import Path
from random import Random
import struct

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
FONT = HERE.parent / "payload/osrs-dashboard/assets/osrs-plain-11.ttf"
ROWS = ("OSRS", "DB")
N = 1024
BG = "#111315"
SURFACE = "#191c1e"
GOLD = "#e5ba72"
PARCHMENT = "#ece8de"


def outline(inset, clip):
    a, b = inset, N - inset
    return [(a + clip, a), (b - clip, a), (b, a + clip), (b, b - clip),
            (b - clip, b), (a + clip, b), (a, b - clip), (a, a + clip)]


def vertical(height, start, end):
    """An evenly spaced color ramp for bevels, stone, or parchment."""
    ramp = Image.new("RGB", (1, height))
    a, b = ImageColor.getrgb(start), ImageColor.getrgb(end)
    ramp.putdata([tuple(round(x + (y - x) * n / max(1, height - 1))
                        for x, y in zip(a, b)) for n in range(height)])
    return ramp


def lettering(size, widen, string, tracking):
    font = ImageFont.truetype(str(FONT), size)
    image = Image.new("L", (N, size + 64))
    draw = ImageDraw.Draw(image)
    x = 25
    for char in string:
        draw.text((x, 30), char, fill=255, font=font)
        x += font.getlength(char) + tracking
    image = image.filter(ImageFilter.MaxFilter(widen))
    return image.crop(image.getbbox())


def draw_letters(im, string, y, size, weight, tracking):
    mask = lettering(size, weight, string, tracking)
    x = (N - mask.width) // 2
    # Keep padding around the mask so outer letters cast the same shadow as inner ones.
    pad = 8
    padded = Image.new("L", (mask.width + 2 * pad, mask.height + 2 * pad))
    padded.paste(mask, (pad, pad))
    rim = padded.filter(ImageFilter.MaxFilter(2 * pad + 1))
    im.paste("#0c0907", (x + 8 - pad, y + 12 - pad), rim)
    im.paste("#845e35", (x + 4, y + 6), mask)
    im.paste(vertical(mask.height, PARCHMENT, GOLD).resize(mask.size), (x, y), mask)


def master():
    im = vertical(N, "#353639", BG).resize((N, N)).convert("RGBA")
    d = ImageDraw.Draw(im)
    rim = outline(35, 142)
    rim_inner = outline(53, 134)
    for i, tone in enumerate(("#79736a", "#615d58", "#343132", "#231f1e",
                              "#0b0c0d", "#211f1e", "#494745", "#6e6860")):
        j = (i + 1) % len(rim)
        d.polygon((rim[i], rim[j], rim_inner[j], rim_inner[i]), fill=tone)
    d.polygon(rim_inner, fill="#343334")
    d.polygon(outline(81, 116), fill="#101213")
    d.line(outline(89, 113) + [outline(89, 113)[0]], fill="#67513a", width=6)
    inset = Image.new("L", (N, N))
    ImageDraw.Draw(inset).polygon(outline(97, 106), fill=255)
    stone = vertical(N, "#373431", SURFACE).resize((N, N))
    grains = Image.new("RGB", (N, N), "#808080")
    g = ImageDraw.Draw(grains)
    rng = Random(1977)
    for _ in range(5800):
        x, y = rng.randrange(N), rng.randrange(N)
        t = rng.choice((117, 121, 125, 131, 135, 141))
        g.rectangle((x, y, x + rng.choice((1, 2, 4, 8)), y + rng.choice((1, 2, 3))), fill=(t, t, t))
    im.paste(ImageChops.add(stone, grains, offset=-128), (0, 0), inset)

    # Cut marks in the stone are kept to the perimeter, away from the copy.
    for points in (
        [(104, 355), (136, 373), (130, 397), (147, 414)],
        [(244, 107), (253, 132), (228, 149), (221, 175)],
        [(907, 360), (871, 379), (880, 405)],
        [(916, 702), (879, 715), (870, 745), (857, 757)],
        [(179, 814), (199, 797), (196, 770)],
        [(745, 910), (732, 879), (761, 849)],
    ):
        d.line([(x, y + 4) for x, y in points], fill="#46413a", width=4)
        d.line(points, fill="#1b1b1a", width=5, joint="curve")

    # Antique-brass angle inlays echo the clipped silhouette.
    for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        def orient(points):
            return [(x if sx == 1 else N - x, y if sy == 1 else N - y) for x, y in points]

        d.polygon(orient([(105, 263), (105, 216), (216, 105), (263, 105),
                          (222, 125), (125, 222)]), fill="#776045")
        d.line(orient([(112, 225), (225, 112)]), fill="#a17a4b", width=4)
        d.polygon(orient([(156, 185), (172, 168), (183, 170), (181, 181), (165, 197)]), fill=GOLD)

    # An abstract index-tab mark: a split lozenge between two stepped rules.
    for y, extent in ((188, 80), (834, 64)):
        d.line([(512 - 38 - extent, y + 6), (474, y + 6)], fill="#6c5135", width=5)
        d.line([(550, y + 6), (550 + extent, y + 6)], fill="#6c5135", width=5)
        d.line([(512 - 31 - extent, y), (481, y)], fill="#b08a54", width=3)
        d.line([(543, y), (543 + extent, y)], fill="#b08a54", width=3)
        d.polygon([(512, y - 16), (536, y), (512, y + 16), (488, y)], fill=GOLD)
        d.polygon([(512, y - 6), (522, y), (512, y + 6), (502, y)], fill="#392d21")

    draw_letters(im, ROWS[0], 275, 300, 17, 9)
    draw_letters(im, ROWS[1], 524, 336, 17, 12)
    # Supersample the cut-corner matte without blurring the full-size face.
    large = Image.new("L", (N * 2, N * 2))
    ImageDraw.Draw(large).polygon([(x * 2, y * 2) for x, y in rim], fill=255)
    im.putalpha(large.resize((N, N), Image.Resampling.LANCZOS))
    return im


# Hand-hinted, solid one-pixel strokes for the sizes that can't take scaled type.
MICRO = {
    "O": (".#.", "#.#", "#.#", "#.#", ".#."),
    "S": (".##", "#..", ".#.", "..#", "##."),
    "R": ("##.", "#.#", "##.", "#.#", "#.#"),

    "D": ("##.", "#.#", "#.#", "#.#", "##."),
    "B": ("##.", "#.#", "##.", "#.#", "##."),
}
SMALL = {
    "O": (".##.", "#..#", "#..#", "#..#", "#..#", "#..#", ".##."),
    "S": (".###", "#...", "#...", ".##.", "...#", "...#", "###."),
    "R": ("###.", "#..#", "#..#", "###.", "#.#.", "#..#", "#..#"),

    "D": ("###.", "#..#", "#..#", "#..#", "#..#", "#..#", "###."),
    "B": ("###.", "#..#", "#..#", "###.", "#..#", "#..#", "###."),
}


def micro_icon(n):
    im = Image.new("RGBA", (n, n))
    d = ImageDraw.Draw(im)
    # Use a full-width flat face at 16px to fit four 3px letters and their gaps.
    gap, inset = (2, 2) if n == 32 else (1, int(n == 24))
    k, m = n // 5, n - 1 - inset
    d.polygon([(inset + k, inset), (m - k, inset), (m, inset + k), (m, m - k),
               (m - k, m), (inset + k, m), (inset, m - k), (inset, inset + k)], fill="#776045")
    d.polygon([(inset + k, inset + 1), (m - k, inset + 1), (m, inset + k + 1), (m, m - k - 1),
               (m - k, m - 1), (inset + k, m - 1), (inset, m - k - 1), (inset, inset + k + 1)], fill=SURFACE)
    glyph = MICRO if n == 16 else SMALL
    h = len(glyph["O"])
    w = len(glyph["O"][0])
    y1, y2 = {16: (2, 9), 24: (4, 13), 32: (7, 18)}[n]
    for row, y0, color in zip(ROWS, (y1, y2), ("#f1dba9", GOLD)):
        x0 = (n - len(row) * (w + gap) + gap) // 2
        points = [(x0 + i * (w + gap) + x, y0 + y)
                  for i, char in enumerate(row) for y in range(h)
                  for x, point in enumerate(glyph[char][y]) if point == "#"]
        d.point([(x + int(n > 16), y + 1) for x, y in points], fill="#0c0907")
        d.point(points, fill=color)
    return im


def png(im):
    stream = BytesIO()
    im.save(stream, format="PNG", optimize=True)
    return stream.getvalue()


def ico(images):
    sizes = (16, 24, 32, 48, 64, 128, 256)
    entries, data = [], []
    offset = 6 + 16 * len(sizes)
    for n in sizes:
        im = images[n]
        if n == 256:
            blob = png(im)
        else:
            # Uncompressed 32-bit DIB and padded one-bit AND mask for Windows.
            pitch = ((n + 31) // 32) * 4
            bits = bytearray(pitch * n)
            alpha = im.getchannel("A")
            for y in range(n):
                for x in range(n):
                    if alpha.getpixel((x, y)) == 0:
                        bits[(n - 1 - y) * pitch + x // 8] |= 0x80 >> (x % 8)
            bgra = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
            blob = struct.pack("<IiiHHIIiiII", 40, n, 2 * n, 1, 32, 0, len(bgra), 0, 0, 0, 0) + bgra + bits
        entries.append(struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(blob), offset))
        data.append(blob)
        offset += len(blob)
    return struct.pack("<HHH", 0, 1, len(sizes)) + b"".join(entries + data)


def icns(images):
    # PNG representations for standard and Retina Finder/Dock sizes.
    chunks = []
    for tag, n in ((b"icp4", 16), (b"ic11", 32), (b"icp5", 32), (b"ic12", 64),
                   (b"icp6", 64), (b"ic07", 128), (b"ic13", 256), (b"ic08", 256),
                   (b"ic14", 512), (b"ic09", 512), (b"ic10", 1024)):
        blob = png(images[n])
        chunks.append(tag + struct.pack(">I", len(blob) + 8) + blob)
    body = b"".join(chunks)
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def main():
    large = master()
    images = {n: micro_icon(n) for n in (16, 24, 32)}
    images.update({n: large.resize((n, n), Image.Resampling.LANCZOS) for n in (48, 64, 128, 256, 512)})
    images[N] = large
    (HERE / "osrs-db.png").write_bytes(png(large))
    (HERE / "osrs-db.ico").write_bytes(ico(images))
    (HERE / "osrs-db.icns").write_bytes(icns(images))


if __name__ == "__main__":
    main()
