"""Summarize logs/tags.jsonl: what is already used on each tag, so writes don't clobber it.

Usage: python tools/analyze_tags.py [path/to/tags.jsonl]
Works on the Classic dumps (blocks keyed by number) and Ultralight/NTAG dumps (keys 'P<n>').
"""
import json
import sys
from pathlib import Path

LOG = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "logs" / "tags.jsonl"

DATA_ACCESS = {
    (0, 0, 0): "R A|B, W A|B, inc/dec A|B (transport)",
    (0, 1, 0): "R A|B, W never",
    (1, 0, 0): "R A|B, W B",
    (1, 1, 0): "R A|B, W B, inc B, dec A|B (value)",
    (0, 0, 1): "R A|B, W never, dec A|B (value read-only)",
    (0, 1, 1): "R B, W B",
    (1, 0, 1): "R B, W never",
    (1, 1, 1): "never",
}
URI = ["", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:"]

# NeoBand schema observed on UID 8B435C07, sector 39 (blocks 240-242): a name,
# an unidentified single-char field, and a faction/corp name. Confirmed by the
# tag's owner: 240="Aurora" (their name), 242="Reboot" (their corp/faction,
# one of the game's 3 major corps). 241="0" is still unexplained -- maybe a
# level/score/team-index counter. Everything else on this tag was empty.
KNOWN_FIELDS = {
    240: "player name",
    241: "unknown (observed value '0' -- counter/level/team-index?)",
    242: "corp/faction name",
    8: "our WRITETEST probe scratch block (should read back empty)",
    9: "our tap-counter test field (src/main.cpp handleTapCounter, 4-byte LE count)",
}


def sector_range(s):
    return (s * 4, 4) if s < 32 else (128 + (s - 32) * 16, 16)


def sector_of(block):
    return block // 4 if block < 128 else 32 + (block - 128) // 16


def trailer_block(s):
    first, n = sector_range(s)
    return first + n - 1


def decode_access(trailer):
    b = bytes.fromhex(trailer)
    b6, b7, b8 = b[6], b[7], b[8]
    ok = (b6 & 0xF) == (~b7 >> 4 & 0xF) and (b6 >> 4) == (~b8 & 0xF) and (b7 & 0xF) == (~b8 >> 4 & 0xF)
    groups = []
    for i in range(4):
        groups.append(((b7 >> (4 + i)) & 1, (b8 >> i) & 1, (b8 >> (4 + i)) & 1))
    return ok, groups, b[9]


def is_value_block(h):
    b = bytes.fromhex(h)
    v, inv, v2 = b[0:4], b[4:8], b[8:12]
    return v == v2 and bytes(x ^ 0xFF for x in v) == inv and (b[12] ^ b[13] == 0xFF) and b[12] == b[14] and b[13] == b[15]


def printable(h):
    return "".join(chr(c) if 32 <= c < 127 else "." for c in bytes.fromhex(h))


def classic(rec):
    blocks = {int(k): v for k, v in rec["blocks"].items() if k.isdigit()}
    keys = {int(k): v for k, v in rec["keys"].items()}
    unreadable = set(rec["unreadable"])
    print(f"  keys that worked: " + ", ".join(f"S{s}:{t}={k}" for s, (t, k) in sorted(keys.items())))
    sectors = sorted({sector_of(b) for b in blocks} | set(keys))
    trailers = {trailer_block(s) for s in sectors}
    free = used = 0
    for s in sectors:
        first, n = sector_range(s)
        tb = first + n - 1
        info = []
        if tb in blocks:
            ok, groups, gpb = decode_access(blocks[tb])
            info.append(f"access {'valid' if ok else 'INVALID'} gpb={gpb:02X}")
        print(f"  S{s} (blocks {first}-{tb}) {'; '.join(info)}")
        for b in range(first, tb + 1):
            if b == tb:
                if tb in blocks:
                    kb = blocks[tb][20:32]
                    print(f"    B{b:3d} TRAILER keyA=(hidden) access={blocks[tb][12:18]} keyB={kb}")
                continue
            if b in unreadable:
                print(f"    B{b:3d} UNREADABLE with key used")
                continue
            if b not in blocks:
                print(f"    B{b:3d} not read")
                continue
            h = blocks[b]
            idx = b - first
            acc = ""
            if tb in blocks:
                ok, groups, _ = decode_access(blocks[tb])
                g = groups[idx if n == 4 else min(idx // 5, 3)]
                acc = DATA_ACCESS.get(g, "?")
            if h == "0" * 32:
                kind = "EMPTY"
                free += 1
            elif b == 0:
                kind = "manufacturer block"
            elif is_value_block(h):
                kind = f"VALUE block = {int.from_bytes(bytes.fromhex(h)[0:4], 'little', signed=True)}"
                used += 1
            else:
                kind = f"DATA  {printable(h)!r}"
                used += 1
            if b in KNOWN_FIELDS:
                kind += f"  <- {KNOWN_FIELDS[b]}"
            print(f"    B{b:3d} {h} {kind}  [{acc}]")
    print(f"  summary: {used} used data blocks, {free} empty data blocks")
    if free:
        safe = [b for b in blocks if blocks[b] == "0" * 32 and b not in trailers]
        print(f"  safe-to-write (empty, non-trailer) blocks: {len(safe)} e.g. {safe[:6]}")
    if 1 in blocks and 2 in blocks:
        mad = blocks[1] + blocks[2]
        aids = [mad[i : i + 4] for i in range(0, 32, 4)]
        print(f"  MAD (sector 0 blocks 1-2) AIDs: {aids}  -> {'MAD present' if any(a != '0000' for a in aids) else 'no MAD entries'}")


def ultralight(rec):
    pages = {int(k[1:]): v for k, v in rec["blocks"].items() if k.startswith("P")}
    mem = b"".join(bytes.fromhex(pages[p]) for p in sorted(pages))
    print(f"  {len(pages)} pages read; page 3 (capability container) = {pages.get(3)}")
    empty = [p for p in range(4, len(pages)) if pages[p] == "00000000"]
    print(f"  empty user pages: {len(empty)} of {max(len(pages) - 4, 0)}")
    i = 16
    while i < len(mem):
        t = mem[i]
        if t == 0x00:
            i += 1
            continue
        if t == 0xFE:
            print("  NDEF terminator TLV at byte", i)
            break
        ln = mem[i + 1]
        print(f"  TLV type 0x{t:02X} length {ln} at byte {i}")
        i += 2 + ln


def main():
    if not LOG.exists():
        sys.exit(f"{LOG} not found - scan a tag with virtual_joystick.py running first")
    seen = {}
    for line in LOG.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        seen.setdefault(rec["uid"], []).append(rec)
    for uid, recs in seen.items():
        rec = recs[-1]
        print(f"\nTAG {uid}  {rec['type']}  ATQA {rec['atqa']} SAK {rec['sak']}  ({len(recs)} scan(s), latest {rec['ts']})")
        if len(recs) > 1:
            first = recs[0]["blocks"]
            changed = [k for k, v in rec["blocks"].items() if first.get(k) != v]
            print(f"  blocks changed since first scan: {changed or 'none'}")
        if "Classic" in rec["type"]:
            classic(rec)
        elif "Ultralight" in rec["type"]:
            ultralight(rec)
        for n in rec["notes"]:
            print("  note:", n)


if __name__ == "__main__":
    main()
