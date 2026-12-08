"""
Generate the placeholder art shipped with the example_assets mod.

The engine has no image library dependency and neither should a game, so the
example art is produced here with nothing but ``zlib`` and ``struct`` from the
standard library. Run it only if you want to regenerate or resize the images:

    python3 mods/example_assets/make_assets.py

The generated files are committed, so running this is optional. Keeping the
generator in the repo means the example is reproducible and the art is obviously
not a hand-tuned binary blob nobody can edit.

Everything here is deliberately simple: a 16x16 "crate" texture and a 64x64 UI
icon, both PNG.
"""
import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
TEXTURE_PATH = os.path.join(HERE, "textures", "crate.png")
ICON_PATH = os.path.join(HERE, "ui", "example_icon.png")


def _chunk(tag, data):
    """Build one PNG chunk: length, tag, data, CRC32 of tag+data."""
    head = struct.pack(">I", len(data)) + tag
    return head + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(path, width, height, pixels):
    """Write an 8-bit RGBA PNG.

    :param path: Destination file
    :param width: Image width in pixels
    :param height: Image height in pixels
    :param pixels: Function (x, y) -> (r, g, b, a)
    """
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 (None) for each scanline
        for x in range(width):
            r, g, b, a = pixels(x, y)
            raw.extend((r & 0xFF, g & 0xFF, b & 0xFF, a & 0xFF))
    # 8-bit truecolour with alpha: bit depth 8, colour type 6.
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)
    print(f"wrote {os.path.relpath(path, HERE)} ({width}x{height}, {len(png)} bytes)")


# -- Crate texture -------------------------------------------------------------
# A wood crate: brown planks, darker frame, a light diagonal grain. Being a real
# image means the example exercises the whole path — PNG bytes served unmangled,
# decoded by the browser, used as a THREE material map.
PLANK = (150, 96, 52, 255)
PLANK_ALT = (134, 84, 45, 255)
FRAME = (92, 56, 28, 255)
GRAIN = (176, 120, 70, 255)
NAIL = (78, 84, 92, 255)


def crate_pixel(x, y):
    """Colour one pixel of the 16x16 crate."""
    # Outer frame: two pixels of darkness on every edge.
    if x < 2 or y < 2 or x > 13 or y > 13:
        return FRAME
    # Plank seams: horizontal bands separated by frame-coloured lines.
    if y in (5, 6, 10, 11):
        return FRAME
    # Nails in the corners of the frame.
    if (x, y) in ((2, 2), (13, 2), (2, 13), (13, 13)):
        return NAIL
    # A diagonal grain line across each plank.
    if (x + y) % 7 == 0:
        return GRAIN
    return PLANK if (y // 3) % 2 == 0 else PLANK_ALT


# -- UI icon -------------------------------------------------------------------
# A simple circular target mark, drawn with distance tests instead of a font so
# it needs no font file and looks the same everywhere.
def icon_pixel(x, y):
    """Colour one pixel of the 64x64 icon."""
    cx, cy = x - 31.5, y - 31.5
    d = (cx * cx + cy * cy) ** 0.5
    if d > 30.5:
        return (0, 0, 0, 0)  # transparent outside the disc
    if d > 26.5:
        return (24, 36, 60, 255)  # rim
    if d > 18.0:
        return (74, 144, 217, 255)  # body
    if d > 14.0:
        return (24, 36, 60, 255)  # inner ring
    if d > 5.0:
        return (235, 240, 250, 255)  # centre disc
    return (217, 74, 74, 255)  # bullseye


def main():
    write_png(TEXTURE_PATH, 16, 16, crate_pixel)
    write_png(ICON_PATH, 64, 64, icon_pixel)


if __name__ == "__main__":
    main()
