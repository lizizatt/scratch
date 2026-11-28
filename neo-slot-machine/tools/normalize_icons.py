#!/usr/bin/env python3
"""Normalize slot-wheel icon artwork into clean transparent-background PNGs.

Input icons (assets/icons_raw/*) come from various sources with a solid
black or white background (no alpha channel), in mixed formats (webp/png/jpg)
and sizes. This script:

  1. Detects the background color by sampling a corner pixel.
  2. Chroma-keys it out to alpha, "despilling" anti-aliased edge pixels so no
     background color fringe remains (standard un-premultiply technique).
  3. Crops to the opaque content's bounding box (with a small padding).
  4. Pads to a square canvas and resizes to a fixed icon size.
  5. Saves as RGBA PNG into assets/icons/.

Usage:
    python tools/normalize_icons.py
    python tools/normalize_icons.py --size 256 --pad 24
"""
import argparse
import pathlib
import sys

from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
RAW_DIR = ROOT / "assets" / "icons_raw"
OUT_DIR = ROOT / "assets" / "icons"

# Below this distance from the detected background color, a pixel is fully
# transparent. Above it, fully opaque. Pixels in between (anti-aliased edges)
# get a smooth alpha ramp.
LOW_THRESH = 18.0
HIGH_THRESH = 60.0


def dist(a, b):
    return sum((a[i] - b[i]) ** 2 for i in range(3)) ** 0.5


def detect_background(im):
    """Sample a few corners (a couple pixels in, to dodge compression noise
    right at the border) and return the most common color."""
    w, h = im.size
    samples = []
    for x, y in [(2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3)]:
        samples.append(im.getpixel((x, y))[:3])
    # Most common sample wins; falls back to the first if all differ.
    return max(set(samples), key=samples.count)


def dechroma(im, bg):
    """Chroma-key `bg` out of `im` to alpha, despilling edge pixels so the
    recovered foreground color isn't tinted by the background."""
    w, h = im.size
    px = im.load()
    for y in range(h):
        for x in range(w):
            r, g, b, _ = px[x, y]
            d = dist((r, g, b), bg)
            if d <= LOW_THRESH:
                alpha = 0.0
            elif d >= HIGH_THRESH:
                alpha = 1.0
            else:
                alpha = (d - LOW_THRESH) / (HIGH_THRESH - LOW_THRESH)
            if alpha <= 0.0:
                px[x, y] = (0, 0, 0, 0)
                continue
            # Un-premultiply: orig = alpha*fg + (1-alpha)*bg -> solve for fg.
            nr = bg[0] + (r - bg[0]) / alpha
            ng = bg[1] + (g - bg[1]) / alpha
            nb = bg[2] + (b - bg[2]) / alpha
            clamp = lambda v: max(0, min(255, round(v)))
            px[x, y] = (clamp(nr), clamp(ng), clamp(nb), clamp(alpha * 255))
    return im


def crop_and_pad(im, pad, size):
    bbox = im.getbbox()  # relies on alpha channel for transparent bounds
    if bbox:
        im = im.crop(bbox)
    w, h = im.size
    side = max(w, h) + pad * 2
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(im, ((side - w) // 2, (side - h) // 2), im)
    return canvas.resize((size, size), Image.LANCZOS)


def process_one(path: pathlib.Path, size: int, pad: int) -> pathlib.Path:
    im = Image.open(path).convert("RGBA")
    # Trim a thin outer border first: some exports have a stray 1px
    # compression/encoding artifact line right at the edge that doesn't
    # quite match the real background color.
    w, h = im.size
    inset = 2
    if w > inset * 4 and h > inset * 4:
        im = im.crop((inset, inset, w - inset, h - inset))
    bg = detect_background(im)
    im = dechroma(im, bg)
    im = crop_and_pad(im, pad, size)
    out_path = OUT_DIR / (path.stem + ".png")
    im.save(out_path)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=256, help="output square icon size in px")
    ap.add_argument("--pad", type=int, default=20, help="transparent padding around content, pre-resize")
    ap.add_argument("files", nargs="*", help="specific raw files to process (default: all of assets/icons_raw/*)")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    targets = [pathlib.Path(f) for f in args.files] if args.files else sorted(RAW_DIR.iterdir())
    if not targets:
        print(f"No input files found in {RAW_DIR}", file=sys.stderr)
        return 1

    for src in targets:
        if not src.is_file():
            continue
        out = process_one(src, args.size, args.pad)
        print(f"{src.name} -> {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
