#!/usr/bin/env python3
"""
Bake all firmware/simulator visual assets into src/generated/slot_assets.h:
  1. 5 pre-shaded 256x128 RGB565 card-slot tiles (matching paintReelAtlas)
  2. 800x480 Blender mechanical internals (RGB565, 0.72x darkened)
  3. 800x480 Blender additive light mask (uint8)
  4. Exact 3D perspective ray-cylinder LUT for the 3 drums (tight bounding boxes)
  5. JetBrains Mono anti-aliased 4-bit bitmap fonts (Bold 24, Bold 16, Italic 16)

Run from neo-slot-machine/ or repo root:
  python neo-slot-machine/tools/bake_firmware_assets.py
"""
import math
import pathlib
import struct
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "src" / "generated"
OUT_PATH = OUT_DIR / "slot_assets.h"

W, H = 800, 480
W3D, H3D = 320, 192
TEX_W, TEX_H = 256, 128
ICON_NAMES = ["helix", "reboot", "endline", "neotropolis", "resistance"]

# Exact 3D camera & cylinder geometry from mockups/slot_machine_mockup.html
CAM_Z = 6.1
FOV_Y = math.radians(30.0)
TAN_HALF_Y = math.tan(FOV_Y / 2.0)
ASPECT = W / H
REEL_X_OFFSETS = [-1.36, 0.0, 1.36]
CYL_RADIUS = 1.45
CYL_WIDTH = 1.14
CYL_RIM_INNER = 1.24


def rgb888_to_rgb565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def lerp_color(c0, c1, t):
    t = max(0.0, min(1.0, t))
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


def multi_stop_grad(stops, t):
    t = max(0.0, min(1.0, t))
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t <= t1:
            local = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            return lerp_color(c0, c1, local)
    return stops[-1][1]


def hex_rgb(s):
    s = s.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def render_card_slot_tile(icon_name):
    """Reproduces paintReelAtlas() for a single 256x128 card-slot tile."""
    img = Image.new("RGBA", (TEX_W, TEX_H), (0, 0, 0, 255))
    px = img.load()

    # 1) Outer machined dark-chrome bezel/frame (diagonal gradient)
    chrome_stops = [
        (0.00, hex_rgb("#191f28")),
        (0.22, hex_rgb("#465160")),
        (0.45, hex_rgb("#748294")),
        (0.65, hex_rgb("#3b4553")),
        (0.85, hex_rgb("#5d6a7b")),
        (1.00, hex_rgb("#161b23")),
    ]
    for y in range(TEX_H):
        for x in range(TEX_W):
            t = (x / TEX_W + y / TEX_H) * 0.5
            r, g, b = multi_stop_grad(chrome_stops, t)
            if y >= 2 and y < TEX_H - 2 and (y - 2) % 4 == 0:
                r = min(255, int(r + (255 - r) * 0.04))
                g = min(255, int(g + (255 - g) * 0.04))
                b = min(255, int(b + (255 - b) * 0.04))
            px[x, y] = (r, g, b, 255)

    draw = ImageDraw.Draw(img, "RGBA")
    # Dark recessed seam between adjacent cylinder faces (no bright horizontal glint)
    draw.rectangle([0, 0, TEX_W - 1, 0], fill=(16, 20, 26, 170))
    draw.rectangle([0, TEX_H - 2, TEX_W - 1, TEX_H - 1], fill=(0, 0, 0, 230))

    # 2) Dark recessed groove + gold & blue-twined filigree border
    padX, padY = 11, 5
    draw.rectangle([padX - 1, padY - 1, TEX_W - padX, TEX_H - padY], fill=(4, 6, 8, 255))

    trim_stops = [
        (0.00, hex_rgb("#8f6012")),
        (0.28, hex_rgb("#f5cc5c")),
        (0.50, hex_rgb("#fff0a8")),
        (0.74, hex_rgb("#c99022")),
        (1.00, hex_rgb("#754c0a")),
    ]
    bw = TEX_W - 2 * padX
    bh = TEX_H - 2 * padY
    for y in range(padY, TEX_H - padY):
        for x in range(padX, TEX_W - padX):
            t = ((x - padX) / bw + (y - padY) / bh) * 0.5
            r, g, b = multi_stop_grad(trim_stops, t)
            px[x, y] = (r, g, b, 255)

    # Twine Cherenkov-blue enamel filigree strands through the gold border
    for x in range(padX + 4, TEX_W - padX - 4, 12):
        draw.rectangle([x, padY, x + 4, padY + 1], fill=hex_rgb("#1868b8") + (255,))
        draw.rectangle([x + 6, padY + bh - 2, x + 10, padY + bh - 1], fill=hex_rgb("#1868b8") + (255,))
        draw.rectangle([x + 2, padY + 1, x + 4, padY + 1], fill=hex_rgb("#48c4ff") + (255,))
        draw.rectangle([x + 8, padY + bh - 3, x + 10, padY + bh - 3], fill=hex_rgb("#48c4ff") + (255,))
    for y in range(padY + 4, padY + bh - 4, 12):
        draw.rectangle([padX, y, padX + 1, y + 4], fill=hex_rgb("#1868b8") + (255,))
        draw.rectangle([TEX_W - padX - 2, y + 6, TEX_W - padX - 1, y + 10], fill=hex_rgb("#1868b8") + (255,))
        draw.rectangle([padX + 1, y + 2, padX + 1, y + 4], fill=hex_rgb("#48c4ff") + (255,))
        draw.rectangle([TEX_W - padX - 3, y + 8, TEX_W - padX - 3, y + 10], fill=hex_rgb("#48c4ff") + (255,))
    for fx, fy in [(padX, padY), (TEX_W - padX - 3, padY), (padX, padY + bh - 3), (TEX_W - padX - 3, padY + bh - 3)]:
        draw.rectangle([fx, fy, fx + 2, fy + 2], fill=hex_rgb("#38b6ff") + (255,))

    # 3) Inner recessed shiny piano-black card well
    wellX, wellY = padX + 3, padY + 3
    wellW, wellH = TEX_W - 2 * wellX, TEX_H - 2 * (padY + 3)
    well_stops = [
        (0.00, hex_rgb("#020305")),
        (0.18, hex_rgb("#070b11")),
        (0.50, hex_rgb("#0d131d")),
        (0.84, hex_rgb("#06090e")),
        (1.00, hex_rgb("#020305")),
    ]
    for y in range(wellY, wellY + wellH):
        r, g, b = multi_stop_grad(well_stops, (y - wellY) / wellH)
        for x in range(wellX, wellX + wellW):
            # Subtle glossy diagonal sheen (kept faint so 256-color quantization stays smooth)
            st = ((x - wellX) / wellW + (y - wellY) / wellH) * 0.5
            alpha = 0.0
            if 0.42 <= st <= 0.50:
                alpha = 0.015 + (st - 0.42) / 0.08 * 0.015
            elif 0.50 < st <= 0.58:
                alpha = 0.030 - (st - 0.50) / 0.08 * 0.018
            if alpha > 0:
                sr = int(r + (255 - r) * alpha)
                sg = int(g + (255 - g) * alpha)
                sb = int(b + (255 - b) * alpha)
                px[x, y] = (sr, sg, sb, 255)
            else:
                px[x, y] = (r, g, b, 255)

    draw.rectangle([wellX, wellY, wellX + wellW - 1, wellY + 1], fill=(0, 0, 0, 235))
    draw.rectangle([wellX, wellY, wellX + 1, wellY + wellH - 1], fill=(0, 0, 0, 235))
    draw.rectangle([wellX, wellY + wellH - 1, wellX + wellW - 1, wellY + wellH - 1], fill=(255, 255, 255, 20))

    # 4) Chrome & gold-tipped retaining clips
    clipY, clipH = TEX_H // 2 - 12, 24
    for side in (0, 1):
        cx = 3 if side == 0 else TEX_W - 16
        draw.rectangle([cx - 1, clipY - 1, cx + 12, clipY + clipH], fill=(8, 11, 15, 255))
        draw.rectangle([cx, clipY, cx + 11, clipY + clipH - 1], fill=(108, 120, 136, 255))
        gx = cx + 10 if side == 0 else cx
        draw.rectangle([gx, clipY + 4, gx + 1, clipY + clipH - 5], fill=(201, 150, 44, 255))

    # Corner rivets
    for rx, ry in [(6, 5), (TEX_W - 6, 5), (6, TEX_H - 5), (TEX_W - 6, TEX_H - 5)]:
        draw.ellipse([rx - 3, ry - 3, rx + 3, ry + 3], fill=(16, 21, 28, 255))
        draw.ellipse([rx - 2, ry - 2, rx + 2, ry + 2], fill=(138, 150, 166, 255))
        draw.rectangle([rx - 1, ry, rx + 1, ry], fill=(34, 41, 51, 255))

    # 5) Centered icon artwork
    icon_w, icon_h = 194, 114
    ix, iy = (TEX_W - icon_w) // 2, (TEX_H - icon_h) // 2
    icon_img = Image.open(ROOT / "assets" / "icons" / f"{icon_name}.png").convert("RGBA")
    icon_img = icon_img.resize((icon_w, icon_h), Image.Resampling.LANCZOS)

    if icon_name == "neotropolis":
        foil = Image.new("RGBA", (icon_w, icon_h), (0, 0, 0, 0))
        fp = foil.load()
        foil_stops = [
            (0.00, hex_rgb("#b87a14")),
            (0.28, hex_rgb("#ffd95e")),
            (0.50, hex_rgb("#fff2a6")),
            (0.72, hex_rgb("#e0a224")),
            (1.00, hex_rgb("#9c630c")),
        ]
        for y in range(icon_h):
            for x in range(icon_w):
                r, g, b = multi_stop_grad(foil_stops, (x / icon_w + y / icon_h) * 0.5)
                fp[x, y] = (r, g, b, 184)
        fdraw = ImageDraw.Draw(foil, "RGBA")
        for k in range(24):
            fc = (255, 248, 204, 41) if k % 2 == 0 else (110, 66, 0, 41)
            rx, ry = (k * 37) % icon_w, (k * 23) % icon_h
            fdraw.rectangle([rx, ry, rx + 17, ry + 8], fill=fc)
        ip = icon_img.load()
        for y in range(icon_h):
            for x in range(icon_w):
                ir, ig, ib, ia = ip[x, y]
                if ia > 0:
                    fr, fg, fb, fa = fp[x, y]
                    a = fa / 255.0
                    ip[x, y] = (
                        int(ir * (1 - a) + fr * a),
                        int(ig * (1 - a) + fg * a),
                        int(ib * (1 - a) + fb * a),
                        ia,
                    )
    elif icon_name == "resistance":
        chrome = Image.new("RGBA", (icon_w, icon_h), (0, 0, 0, 0))
        cp = chrome.load()
        silver_stops = [
            (0.00, hex_rgb("#7c8898")),
            (0.28, hex_rgb("#dde7f2")),
            (0.48, hex_rgb("#ffffff")),
            (0.70, hex_rgb("#b8c6d8")),
            (1.00, hex_rgb("#687484")),
        ]
        for y in range(icon_h):
            for x in range(icon_w):
                r, g, b = multi_stop_grad(silver_stops, (x / icon_w + y / icon_h) * 0.5)
                cp[x, y] = (r, g, b, 242)
        ip = icon_img.load()
        for y in range(icon_h):
            for x in range(icon_w):
                ir, ig, ib, ia = ip[x, y]
                if ia > 0:
                    cr, cg, cb, ca = cp[x, y]
                    a = ca / 255.0
                    ip[x, y] = (
                        int(ir * (1 - a) + cr * a),
                        int(ig * (1 - a) + cg * a),
                        int(ib * (1 - a) + cb * a),
                        ia,
                    )

    # Tight self-emissive bloom behind the icon so icons feel illuminated without spilling a grey cloud
    bloom = icon_img.filter(ImageFilter.GaussianBlur(2.5))
    bp = bloom.load()
    for y in range(icon_h):
        for x in range(icon_w):
            r, g, b, a = bp[x, y]
            if a > 0:
                bp[x, y] = (min(255, int(r * 1.25)), min(255, int(g * 1.25)), min(255, int(b * 1.25)), min(255, int(a * 0.35)))
    img.alpha_composite(bloom, (ix, iy))
    img.alpha_composite(icon_img, (ix, iy))

    # Bake subtle front-lit emboss relief, resize to 128x128, and quantize to 256 colors
    # so all 5 tiles fit in 80 KB of 0-wait-state internal SRAM on ESP32-S3.
    rgb = img.convert("RGB")
    rp = rgb.load()
    lum = [[(rp[x, y][0] * 0.3 + rp[x, y][1] * 0.59 + rp[x, y][2] * 0.11) / 255.0 for x in range(TEX_W)] for y in range(TEX_H)]
    emb_img = Image.new("RGB", (TEX_W, TEX_H))
    ep = emb_img.load()
    for y in range(TEX_H):
        ym = max(0, y - 1)
        yp = min(TEX_H - 1, y + 1)
        for x in range(TEX_W):
            xm = max(0, x - 1)
            xp = min(TEX_W - 1, x + 1)
            dx = (lum[y][xm] - lum[y][xp]) * 1.1
            dy = (lum[ym][x] - lum[yp][x]) * 0.8
            emb = 1.0 if (y < 4 or y > TEX_H - 5) else max(0.84, min(1.12, 1.0 + dx * -0.15 + dy * 0.18))
            r, g, b = rp[x, y]
            ep[x, y] = (min(255, int(r * emb)), min(255, int(g * emb)), min(255, int(b * emb)))

    small = emb_img.resize((128, 128), Image.Resampling.LANCZOS)
    q = small.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    raw_pal = q.getpalette()[: 256 * 3]
    pal565 = [rgb888_to_rgb565(raw_pal[i * 3], raw_pal[i * 3 + 1], raw_pal[i * 3 + 2]) for i in range(256)]
    idx_bytes = list(q.tobytes())
    return pal565, idx_bytes


def ray_intersect_cylinder(ox, oy, oz, dx, dy, dz, cx):
    """
    Analytic ray intersection with cylinder centered at (cx, 0, 0), axis X,
    radius CYL_RADIUS, width CYL_WIDTH, and side rims [CYL_RIM_INNER, CYL_RADIUS].
    Returns (t, hit_type, u, theta, nx, ny, nz, wx, wy, wz) or None.
    hit_type: 0 = outer drum, 1 = side rim
    """
    best_t = 1e9
    best = None

    # 1) Outer curved drum: (oy + t*dy)^2 + (oz + t*dz)^2 = R^2
    a = dy * dy + dz * dz
    if a > 1e-8:
        b = 2.0 * (oy * dy + oz * dz)
        c = oy * oy + oz * oz - CYL_RADIUS * CYL_RADIUS
        disc = b * b - 4.0 * a * c
        if disc >= 0.0:
            sq = math.sqrt(disc)
            for t in ((-b - sq) / (2.0 * a), (-b + sq) / (2.0 * a)):
                if t > 0.01 and t < best_t:
                    wx = ox + t * dx
                    if abs(wx - cx) <= CYL_WIDTH * 0.5:
                        wy = oy + t * dy
                        wz = oz + t * dz
                        nx, ny, nz = 0.0, wy / CYL_RADIUS, wz / CYL_RADIUS
                        if nx * dx + ny * dy + nz * dz < 0.0:
                            u = (wx - (cx - CYL_WIDTH * 0.5)) / CYL_WIDTH
                            # Matches cylinder mesh: y = -R*sin(th), z = R*cos(th)
                            th = math.atan2(-wy, wz)
                            if th < 0.0:
                                th += 2.0 * math.pi
                            best_t = t
                            best = (t, 0, u, th, nx, ny, nz, wx, wy, wz)

    # 2) Side rims at x = cx +/- CYL_WIDTH/2
    if abs(dx) > 1e-8:
        for side in (-1.0, 1.0):
            x_plane = cx + side * (CYL_WIDTH * 0.5)
            t = (x_plane - ox) / dx
            if t > 0.01 and t < best_t:
                wy = oy + t * dy
                wz = oz + t * dz
                r2 = wy * wy + wz * wz
                if CYL_RIM_INNER * CYL_RIM_INNER <= r2 <= CYL_RADIUS * CYL_RADIUS:
                    nx, ny, nz = side, 0.0, 0.0
                    if nx * dx + ny * dy + nz * dz < 0.0:
                        th = math.atan2(-wy, wz)
                        if th < 0.0:
                            th += 2.0 * math.pi
                        best_t = t
                        best = (t, 1, 0.0, th, nx, ny, nz, x_plane, wy, wz)

    return best


def build_reel_luts():
    """Precompute tight bounding box + exact ray-cylinder shading LUT per reel at W3D x H3D."""
    lx, ly, lz = -0.15, 0.18, 1.0
    ll = math.sqrt(lx * lx + ly * ly + lz * lz)
    lx, ly, lz = lx / ll, ly / ll, lz / ll

    luts = []
    for r_idx, cx in enumerate(REEL_X_OFFSETS):
        min_x, min_y = W3D, H3D
        max_x, max_y = -1, -1
        hits = {}
        for py in range(H3D):
            ndc_y = 1.0 - 2.0 * (py + 0.5) / H3D
            dy_dir = ndc_y * TAN_HALF_Y
            for px in range(W3D):
                ndc_x = 2.0 * (px + 0.5) / W3D - 1.0
                dx_dir = ndc_x * TAN_HALF_Y * ASPECT
                dz_dir = -1.0
                dl = math.sqrt(dx_dir * dx_dir + dy_dir * dy_dir + dz_dir * dz_dir)
                dx, dy, dz = dx_dir / dl, dy_dir / dl, dz_dir / dl
                res = ray_intersect_cylinder(0.0, 0.0, CAM_Z, dx, dy, dz, cx)
                if res is not None:
                    _, hit_type, u, th, nx, ny, nz, wx, wy, wz = res
                    # View vector V = normalize(cam - world) = -dir
                    vx, vy, vz = -dx, -dy, -dz
                    diff = max(0.0, nx * lx + ny * ly + nz * lz)
                    hx, hy, hz = lx + vx, ly + vy, lz + vz
                    hl = math.sqrt(hx * hx + hy * hy + hz * hz)
                    hx, hy, hz = hx / hl, hy / hl, hz / hl
                    ndoth = max(0.0, nx * hx + ny * hy + nz * hz)

                    def smoothstep(e0, e1, x):
                        t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
                        return t * t * (3.0 - 2.0 * t)

                    edgeAO = smoothstep(-1.35, -0.35, wy) * smoothstep(1.35, 0.35, wy)
                    light = (0.34 + 0.60 * diff) * (0.36 + 0.64 * edgeAO)
                    if hit_type == 1:
                        spec = (ndoth ** 42.0) * 0.70 * (0.35 + 0.65 * edgeAO)
                        fres = 0.0
                    else:
                        spec = (ndoth ** 52.0) * 0.16 * (0.35 + 0.65 * edgeAO)
                        ndotv = max(0.0, nx * vx + ny * vy + nz * vz)
                        fres = ((1.0 - ndotv) ** 2.5) * 0.14

                    theta_u16 = int(round((th / (2.0 * math.pi)) * 65536.0)) & 0xFFFF
                    u_7 = max(0, min(127, int(round(u * 127.0))))
                    u_rim = u_7 | (0x80 if hit_type == 1 else 0)
                    light_5 = max(0, min(31, int(round(light * 22.0))))  # 22 = 1.0x
                    spec_3 = max(0, min(7, int(round(spec * 7.0))))
                    light_spec = light_5 | (spec_3 << 5)
                    hits[(px, py)] = (theta_u16, u_rim, light_spec)
                    min_x = min(min_x, px)
                    max_x = max(max_x, px)
                    min_y = min(min_y, py)
                    max_y = max(max_y, py)

        # Compact per-row spans [x0, x1] storing only actual hit pixels (4 bytes/px)
        spans = []
        packed_px = []
        for py in range(min_y, max_y + 1):
            xs = [px for (px, y) in hits if y == py]
            if not xs:
                spans.append((py, 0, 0, len(packed_px)))
                continue
            rx0, rx1 = min(xs), max(xs)
            off = len(packed_px)
            for px in range(rx0, rx1 + 1):
                packed_px.append(hits.get((px, py), (0, 0, 0)))
            spans.append((py, rx0, rx1 - rx0 + 1, off))
        luts.append((min_y, max_y - min_y + 1, spans, packed_px))
        print(f"Reel {r_idx} LUT: y={min_y}..{max_y}, {len(packed_px)} span px ({len(packed_px)*4//1024} KB)")
    return luts


def bake_font(ttf_path, size_px, name):
    font = ImageFont.truetype(str(ttf_path), size_px)
    ascent, descent = font.getmetrics()
    line_h = ascent + descent
    glyphs = []
    blob = bytearray()
    for code in range(32, 127):
        ch = chr(code)
        bbox = font.getbbox(ch)
        adv = int(round(font.getlength(ch)))
        if bbox is None:
            glyphs.append((0, 0, adv, 0, 0, len(blob)))
            continue
        x0, y0, x1, y1 = bbox
        gw = max(0, x1 - x0)
        gh = max(0, y1 - y0)
        if gw == 0 or gh == 0:
            glyphs.append((0, 0, adv, 0, 0, len(blob)))
            continue
        canvas = Image.new("L", (gw + 4, gh + 4), 0)
        d = ImageDraw.Draw(canvas)
        d.text((2 - x0, 2 - y0), ch, font=font, fill=255)
        cropped = canvas.crop((2, 2, 2 + gw, 2 + gh))
        cp = cropped.load()
        offset = len(blob)
        # Pack 4-bit alpha, 2 pixels per byte (high nibble = even x, low nibble = odd x)
        for yy in range(gh):
            for xx in range(0, gw, 2):
                a0 = cp[xx, yy] >> 4
                a1 = (cp[xx + 1, yy] >> 4) if (xx + 1 < gw) else 0
                blob.append((a0 << 4) | a1)
        glyphs.append((gw, gh, adv, x0, y0, offset))
    return name, line_h, glyphs, bytes(blob)


def write_u16_array(f, name, data, cols=16):
    f.write(f"static const uint16_t {name}[{len(data)}] = {{\n")
    for i in range(0, len(data), cols):
        chunk = ", ".join(f"0x{v:04X}" for v in data[i : i + cols])
        f.write(f"  {chunk},\n")
    f.write("};\n\n")


def write_u8_array(f, name, data, cols=20):
    f.write(f"static const uint8_t {name}[{len(data)}] = {{\n")
    for i in range(0, len(data), cols):
        chunk = ", ".join(f"0x{v:02X}" for v in data[i : i + cols])
        f.write(f"  {chunk},\n")
    f.write("};\n\n")


def bake_jackpot_fx_frames():
    """
    Pre-renders 3B (Smooth Radial-Gradient Ring + Sweeping Light Curtains +
    Center-then-Outer Reel Spotlights) as a 20-frame 160x96 sparse sprite sheet,
    plus 5 44x28 Gaussian-bloomed icon masks (used for all 6 win conditions).
    """
    N_FRAMES = 20
    FW, FH = W3D // 2, H3D // 2  # 160x96 (half-res soft bloom)
    cx, cy = FW // 2, FH // 2
    frames = []

    for f_idx in range(N_FRAMES):
        p = (f_idx + 0.5) / N_FRAMES
        fade = max(0.0, 1.0 - p * 0.85)
        r_ring = 6.0 + p * 78.0
        ring_w = 8.0 + p * 5.0
        cur_x0 = cx - p * 75.0
        cur_x1 = cx + p * 75.0
        cur_w = 14.0

        # Reel spotlights: center first (0.04..0.54), then outer two together (0.28..0.84)
        def reel_pulse(t0, t1):
            lp = max(0.0, min(1.0, (p - t0) / (t1 - t0)))
            return math.sin(lp * math.pi) if 0.0 < lp < 1.0 else 0.0

        p_mid = reel_pulse(0.04, 0.54)
        p_out = reel_pulse(0.28, 0.84)
        r_mid = 13.0 + p_mid * 20.0
        r_out = 13.0 + p_out * 20.0
        rx_l, rx_m, rx_r = 32.0, 80.0, 128.0

        fr = []
        for y in range(FH):
            dy = y - cy
            dy2 = dy * dy
            for x in range(FW):
                # 1) Smooth radial-gradient growing ring
                d = math.hypot(x - cx, dy)
                ring_dist = abs(d - r_ring)
                v_ring = 0.0
                if ring_dist < ring_w:
                    t = 1.0 - ring_dist / ring_w
                    v_ring = (t * t) * max(0.0, 1.0 - p) * 235.0

                # 2) Outward sweeping light curtains
                v_cur = 0.0
                for gcx in (cur_x0, cur_x1):
                    cd = abs(x - gcx)
                    if cd < cur_w:
                        t = 1.0 - cd / cur_w
                        v_cur = max(v_cur, (t * t) * fade * 175.0)

                # 3) Center-then-outer reel spotlight blooms
                v_spot = 0.0
                if p_mid > 0.01:
                    dm = math.hypot(x - rx_m, dy)
                    if dm < r_mid:
                        t = 1.0 - dm / r_mid
                        v_spot = max(v_spot, (t * t) * p_mid * fade * 215.0)
                if p_out > 0.01:
                    for rx in (rx_l, rx_r):
                        do = math.hypot(x - rx, dy)
                        if do < r_out:
                            t = 1.0 - do / r_out
                            v_spot = max(v_spot, (t * t) * p_out * fade * 215.0)

                val = min(255, int(round(v_ring + v_cur + v_spot)))
                if val >= 10:
                    kind = 0 if (v_ring > 110 or v_spot > 120) else 1
                    fr.append((y * FW + x, val, kind))
        frames.append(fr)

    # 5 44x28 Gaussian-bloomed icon masks for center/outer icon flash
    IW, IH = 44, 28
    icon_masks = []
    for name in ICON_NAMES:
        im = Image.open(ROOT / "assets" / "icons" / f"{name}.png").convert("RGBA").resize((IW, IH), Image.Resampling.LANCZOS)
        alpha = im.split()[3]
        glow = alpha.filter(ImageFilter.GaussianBlur(1.4))
        ap = alpha.load()
        gp = glow.load()
        mask = [min(255, int(ap[x, y] * 0.75 + gp[x, y] * 0.65)) for y in range(IH) for x in range(IW)]
        icon_masks.append(mask)

    print(f"Baked {N_FRAMES} 3B frames ({sum(len(f) for f in frames)} sparse px) + 5 {IW}x{IH} icon bloom masks")
    return frames, icon_masks


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("Baking 5 card-slot tiles...")
    tiles = [render_card_slot_tile(name) for name in ICON_NAMES]

    print("Loading 400x240 Blender internals + light mask...")
    internals_img = Image.open(ROOT / "blender" / "render_internals.png").convert("RGB").resize((W3D, H3D), Image.Resampling.LANCZOS)
    ip = internals_img.load()
    internals_565 = []
    for y in range(H3D):
        for x in range(W3D):
            r, g, b = ip[x, y]
            # Match FS_SRC uLayerMode==1: bg * 0.72
            internals_565.append(rgb888_to_rgb565(int(r * 0.72), int(g * 0.72), int(b * 0.72)))

    mask_img = Image.open(ROOT / "blender" / "render_light_mask.png").convert("L").resize((W3D, H3D), Image.Resampling.LANCZOS)
    mp = mask_img.load()
    mask_u8 = [0 if mp[x, y] < 8 else mp[x, y] for y in range(H3D) for x in range(W3D)]

    print("Building 3D cylinder LUTs...")
    luts = build_reel_luts()

    print("Baking JetBrains Mono bitmap fonts...")
    fonts = [
        bake_font(ROOT / "assets" / "fonts" / "JetBrainsMono-Bold.ttf", 24, "JB_BOLD_48"),
        bake_font(ROOT / "assets" / "fonts" / "JetBrainsMono-Bold.ttf", 13, "JB_BOLD_24"),
        bake_font(ROOT / "assets" / "fonts" / "JetBrainsMono-Bold.ttf", 9, "JB_BOLD_16"),
        bake_font(ROOT / "assets" / "fonts" / "JetBrainsMono-Italic.ttf", 13, "JB_ITALIC_15"),
    ]

    print("Baking 3B (Smooth Gradient Ring + Sweeping Curtains + Icon Blooms)...")
    fx_frames, fx_icon_masks = bake_jackpot_fx_frames()

    print(f"Writing {OUT_PATH}...")
    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write("#pragma once\n")
        f.write("// Auto-generated by tools/bake_firmware_assets.py -- DO NOT EDIT.\n")
        f.write("#include <stdint.h>\n\n")
        f.write(f"#define SLOT_SCREEN_W {W}\n")
        f.write(f"#define SLOT_SCREEN_H {H}\n")
        f.write(f"#define SLOT_3D_W {W3D}\n")
        f.write(f"#define SLOT_3D_H {H3D}\n")
        f.write(f"#define SLOT_TILE_W {TEX_W}\n")
        f.write(f"#define SLOT_TILE_H {TEX_H}\n")
        f.write(f"#define SLOT_ICON_COUNT {len(ICON_NAMES)}\n\n")

        # 256-entry uint8 sine LUT (0..255 -> 0..255) for rim grain
        sin_lut = [int(round((math.sin(i / 256.0 * 2.0 * math.pi) * 0.5 + 0.5) * 255.0)) for i in range(256)]
        write_u8_array(f, "SLOT_SIN_LUT", sin_lut)

        for idx, (pal, idxs) in enumerate(tiles):
            write_u16_array(f, f"SLOT_TILE_PAL_{idx}", pal)
            write_u8_array(f, f"SLOT_TILE_IDX_{idx}", idxs)
        f.write("static const uint16_t * const SLOT_TILE_PALS[SLOT_ICON_COUNT] = {\n")
        f.write("  " + ", ".join(f"SLOT_TILE_PAL_{i}" for i in range(len(tiles))) + "\n};\n\n")
        f.write("static const uint8_t * const SLOT_TILE_IDXS[SLOT_ICON_COUNT] = {\n")
        f.write("  " + ", ".join(f"SLOT_TILE_IDX_{i}" for i in range(len(tiles))) + "\n};\n\n")

        write_u16_array(f, "SLOT_INTERNALS_BG", internals_565)
        write_u8_array(f, "SLOT_LIGHT_MASK", mask_u8)

        f.write("struct ReelLutPixel {\n")
        f.write("  uint16_t theta;\n")
        f.write("  uint8_t u_rim;\n")
        f.write("  uint8_t light_spec;\n")
        f.write("};\n\n")
        f.write("struct ReelRowSpan {\n")
        f.write("  uint16_t y, x0, w;\n")
        f.write("  uint32_t offset;\n")
        f.write("};\n\n")
        f.write("struct ReelLutBox {\n")
        f.write("  int16_t y0, h;\n")
        f.write("  const ReelRowSpan *spans;\n")
        f.write("  const ReelLutPixel *pixels;\n")
        f.write("};\n\n")

        for r_idx, (y0, bh, spans, packed_px) in enumerate(luts):
            f.write(f"static const ReelRowSpan REEL_SPANS_{r_idx}[{len(spans)}] = {{\n")
            for i in range(0, len(spans), 6):
                chunk = ", ".join(f"{{{sy},{sx0},{sw},{soff}}}" for (sy, sx0, sw, soff) in spans[i : i + 6])
                f.write(f"  {chunk},\n")
            f.write("};\n\n")
            f.write(f"static const ReelLutPixel REEL_LUT_{r_idx}[{len(packed_px)}] = {{\n")
            for i in range(0, len(packed_px), 8):
                chunk = ", ".join(f"{{{t},{ur},{ls}}}" for (t, ur, ls) in packed_px[i : i + 8])
                f.write(f"  {chunk},\n")
            f.write("};\n\n")

        f.write("static const ReelLutBox REEL_LUTS[3] = {\n")
        for r_idx, (y0, bh, spans, _) in enumerate(luts):
            f.write(f"  {{{y0}, {bh}, REEL_SPANS_{r_idx}, REEL_LUT_{r_idx}}},\n")
        f.write("};\n\n")

        f.write("struct BitmapGlyph {\n")
        f.write("  uint8_t w, h;\n")
        f.write("  int8_t adv, xoff, yoff;\n")
        f.write("  uint32_t offset;\n")
        f.write("};\n\n")
        f.write("struct BitmapFont {\n")
        f.write("  uint8_t lineH;\n")
        f.write("  const BitmapGlyph *glyphs;\n")
        f.write("  const uint8_t *bitmap;\n")
        f.write("};\n\n")

        for name, line_h, glyphs, blob in fonts:
            write_u8_array(f, f"{name}_BITMAP", blob)
            f.write(f"static const BitmapGlyph {name}_GLYPHS[95] = {{\n")
            for i in range(0, len(glyphs), 5):
                chunk = ", ".join(f"{{{gw},{gh},{adv},{xo},{yo},{off}}}" for (gw, gh, adv, xo, yo, off) in glyphs[i : i + 5])
                f.write(f"  {chunk},\n")
            f.write("};\n\n")
            f.write(f"static const BitmapFont {name} = {{{line_h}, {name}_GLYPHS, {name}_BITMAP}};\n\n")

        f.write("struct FxSparsePixel {\n")
        f.write("  uint16_t idx160;\n")
        f.write("  uint8_t val;\n")
        f.write("  uint8_t kind;\n")
        f.write("};\n\n")
        f.write(f"#define SLOT_FX_W {W3D // 2}\n")
        f.write(f"#define SLOT_FX_H {H3D // 2}\n")
        f.write(f"#define SLOT_FX_FRAMES {len(fx_frames)}\n")
        f.write("#define SLOT_FX_ICON_W 44\n")
        f.write("#define SLOT_FX_ICON_H 28\n")
        for f_idx, fr in enumerate(fx_frames):
            f.write(f"static const FxSparsePixel SLOT_FX_FRAME_{f_idx}[{len(fr)}] = {{\n")
            for i in range(0, len(fr), 8):
                chunk = ", ".join(f"{{{idx},{val},{kind}}}" for (idx, val, kind) in fr[i : i + 8])
                f.write(f"  {chunk},\n")
            f.write("};\n\n")
        f.write("static const FxSparsePixel * const SLOT_FX_PTRS[SLOT_FX_FRAMES] = {\n")
        f.write("  " + ", ".join(f"SLOT_FX_FRAME_{i}" for i in range(len(fx_frames))) + "\n};\n")
        f.write("static const uint16_t SLOT_FX_COUNTS[SLOT_FX_FRAMES] = {\n")
        f.write("  " + ", ".join(str(len(fr)) for fr in fx_frames) + "\n};\n\n")
        for idx, mask in enumerate(fx_icon_masks):
            write_u8_array(f, f"SLOT_FX_ICON_{idx}", mask)
        f.write("static const uint8_t * const SLOT_FX_ICONS[SLOT_ICON_COUNT] = {\n")
        f.write("  " + ", ".join(f"SLOT_FX_ICON_{i}" for i in range(len(fx_icon_masks))) + "\n};\n\n")

    print(f"Done! Header size: {OUT_PATH.stat().st_size / (1024 * 1024):.2f} MB")


if __name__ == "__main__":
    main()
