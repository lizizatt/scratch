#!/usr/bin/env python3
"""Generate the standalone slot machine UI mockup HTML file.

Reads mockups/slot_machine_mockup.src.html (the hand-edited source) and
assets/icons/*.png, and writes mockups/slot_machine_mockup.html with the
icon PNGs inlined as base64 data URIs. This keeps the generated mockup a
single self-contained file with no relative-path image loading, which some
embedded browser previews don't resolve correctly for local files.

Edit slot_machine_mockup.src.html, then re-run this script -- don't hand
edit the generated slot_machine_mockup.html, it gets overwritten.

Usage:
    python tools/build_slot_mockup.py
"""
import base64
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
ICONS_DIR = ROOT / "assets" / "icons"
SRC_HTML = ROOT / "mockups" / "slot_machine_mockup.src.html"
OUT_HTML = ROOT / "mockups" / "slot_machine_mockup.html"
MARKER = "/*__ICON_DATA__*/"


def main():
    icon_data = {}
    for png in sorted(ICONS_DIR.glob("*.png")):
        b64 = base64.b64encode(png.read_bytes()).decode("ascii")
        icon_data[png.stem] = f"data:image/png;base64,{b64}"

    src = SRC_HTML.read_text(encoding="utf-8")
    if MARKER not in src:
        raise SystemExit(f"Marker {MARKER!r} not found in {SRC_HTML}")

    # json.dumps gives us a safe JS object-literal body (quoted keys/values).
    obj_body = json.dumps(icon_data)[1:-1]  # strip outer { }
    out = src.replace(MARKER, obj_body)
    OUT_HTML.write_text(out, encoding="utf-8")
    print(f"Wrote {OUT_HTML.relative_to(ROOT)} with {len(icon_data)} embedded icons "
          f"({sum(len(v) for v in icon_data.values())} bytes of base64)")


if __name__ == "__main__":
    main()
