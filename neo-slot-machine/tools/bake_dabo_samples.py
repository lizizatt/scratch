#!/usr/bin/env python3
"""
Bake docs/sfx/*.wav (DS9 Dabo peg-tick + end-cue samples, same files the
browser WASM sim plays) into propmaker_feather/src/generated/dabo_samples.h
as raw int16 PCM arrays for the RP2040 mixer to play directly from flash.

Run from neo-slot-machine/ or repo root:
  python neo-slot-machine/tools/bake_dabo_samples.py
"""
import pathlib
import wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
SFX_DIR = ROOT / "docs" / "sfx"
OUT_DIR = ROOT / "propmaker_feather" / "src" / "generated"
OUT_PATH = OUT_DIR / "dabo_samples.h"

SAMPLES = ["peg_tick_1", "peg_tick_2", "peg_tick_3", "peg_tick_4", "end_cue_1", "end_cue_2"]


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "// GENERATED FILE -- do not hand-edit. Run tools/bake_dabo_samples.py to regenerate.",
        "// Source: docs/sfx/*.wav (same files the browser WASM sim plays, see docs/index.html).",
        "#pragma once",
        "#include <stdint.h>",
        "",
    ]
    for name in SAMPLES:
        wav_path = SFX_DIR / f"{name}.wav"
        with wave.open(str(wav_path), "rb") as w:
            assert w.getnchannels() == 1, name
            assert w.getsampwidth() == 2, name
            rate = w.getframerate()
            frames = w.getnframes()
            raw = w.readframes(frames)
        samples = [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw), 2)]
        samples = [s - 65536 if s >= 32768 else s for s in samples]
        lines.append(f"#define DABO_{name.upper()}_RATE {rate}")
        lines.append(f"#define DABO_{name.upper()}_LEN {len(samples)}")
        lines.append(f"static const int16_t dabo_{name}[{len(samples)}] = {{")
        for i in range(0, len(samples), 16):
            lines.append("  " + ",".join(str(s) for s in samples[i:i + 16]) + ",")
        lines.append("};")
        lines.append("")
    OUT_PATH.write_text("\n".join(lines))
    print(f"wrote {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
