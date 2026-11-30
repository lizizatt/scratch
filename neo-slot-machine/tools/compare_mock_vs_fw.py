#!/usr/bin/env python3
"""
Builds and runs the native C++ slot_renderer frame dumper, converts its
RGB565 PPM frames to PNG, and generates sim/build/side_by_side.html for
side-by-side visual comparison against mockups/slot_machine_mockup.html.

Usage:
  python neo-slot-machine/tools/compare_mock_vs_fw.py
"""
import base64
import pathlib
import subprocess
import sys
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "sim" / "build"
BUILD_DIR.mkdir(parents=True, exist_ok=True)


def run(cmd):
    print("+", " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True)


def main():
    run(["powershell", "-File", str(ROOT / "tools" / "build_slot_host.ps1")])
    run([str(BUILD_DIR / "slot_host_dump.exe"), str(BUILD_DIR)])

    imgs = {}
    for name in ("fw_idle", "fw_playing", "fw_jackpot"):
        png_path = BUILD_DIR / f"{name}.png"
        Image.open(BUILD_DIR / f"{name}.ppm").save(png_path)
        imgs[name] = "data:image/png;base64," + base64.b64encode(png_path.read_bytes()).decode("ascii")

    mock_rel = "../../mockups/slot_machine_mockup.html"
    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Mockup vs Firmware RGB565 Side-by-Side</title>
<style>
  body {{
    margin: 0; padding: 20px; background: #0c1016; color: #e2e8f0;
    font-family: system-ui, -apple-system, sans-serif;
  }}
  h1 {{ font-size: 18px; margin: 0 0 6px; }}
  p {{ margin: 0 0 18px; color: #94a3b8; font-size: 13px; }}
  .grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(800px, 1fr));
    gap: 18px;
  }}
  .card {{
    background: #131922; border: 1px solid #263142; border-radius: 10px;
    padding: 12px;
  }}
  .card h2 {{ font-size: 14px; margin: 0 0 10px; color: #9bd8ff; }}
  iframe, img {{
    display: block; width: 800px; height: 480px; border: 1px solid #222b38;
    border-radius: 6px; background: #000;
  }}
</style>
</head>
<body>
  <h1>NeoBand Slot Machine — WebGL Mockup vs. C++ RGB565 Firmware Renderer</h1>
  <p>Left: live WebGL mockup (<code>mockups/slot_machine_mockup.html</code>). Right: literal <code>src/slot_renderer.cpp</code> 800&times;480 RGB565 framebuffer output.</p>
  <div class="grid">
    <div class="card">
      <h2>Live WebGL Mockup (Interactive)</h2>
      <iframe src="{mock_rel}" title="WebGL Mockup"></iframe>
    </div>
    <div class="card">
      <h2>Firmware C++ RGB565 — Idle</h2>
      <img src="{imgs['fw_idle']}" alt="Firmware Idle">
    </div>
    <div class="card">
      <h2>Firmware C++ RGB565 — Logged In (Helix + Italic Notify)</h2>
      <img src="{imgs['fw_playing']}" alt="Firmware Playing">
    </div>
    <div class="card">
      <h2>Firmware C++ RGB565 — Major Jackpot (Lucky + Loot Toast)</h2>
      <img src="{imgs['fw_jackpot']}" alt="Firmware Jackpot">
    </div>
  </div>
</body>
</html>
"""
    out_html = BUILD_DIR / "side_by_side.html"
    out_html.write_text(html, encoding="utf-8")
    print(f"Wrote {out_html}")


if __name__ == "__main__":
    main()
