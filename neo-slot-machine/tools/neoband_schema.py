"""Shared NeoBand tag schema logic: corp/faction normalization, dual-schema
corp detection (documented alleycatassetacquisitions/neoband-app layout, with
our own empirically-observed "legacy" field placement as a fallback), and
conservative safe-write classification + reserved-region guard.

This is a reference spec/implementation -- not yet wired into firmware. It's
meant to be the basis for any future reader/writer code (Python or C++) once we
build the on-device corp-detection and on-card balance features, and is used
today by analyze_tags.py and test_neoband_schema.py.

See neo-slot-machine/README.md, "Reference: the real NeoBand registration
app", for the full writeup this implements, including two internal
inconsistencies found in the reference repo itself (keys.js vs. map.js
sector numbering, and a vestigial per-faction key scheme the live app
doesn't actually use), and why we claim the tail placeholder fields in
sector 39 (blocks 12-14) with a magic-header/empty-check guard for
networkless operation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from analyze_tags import sector_range

# ---------------------------------------------------------------------------
# Sector layout, from app/map.js's FIELD_MAP -- the table the live app
# actually addresses by, not just its README prose (which disagrees with its
# own keys.js about sector 16; map.js is correct/authoritative since it's
# what the UI and operations.js actually read/write against).
# ---------------------------------------------------------------------------
RESERVED_SECTORS = {0, 16, 32, 33, 34, 35}  # manufacturer / MAD / system -- never touch
FACTION_SECTORS = set(range(1, 16)) | set(range(17, 32))  # 30 factions, 3 fields (blocks 0-2) each
# 15 generic per-allegiance stat fields (blocks 0-14) each -- NOT where an
# individual band's own allegiance is recorded; see sector 39 fields below.
ALLEGIANCE_SECTORS = {36: "Endline", 37: "Helix", 38: "The Resistance"}
USERNAME_SECTOR = 39

# Sector 39 ("User Data") per FIELD_MAP.user.fields -- *every* block 0-14 is
# part of the documented spec, even the still-generic "User Field N"
# placeholders with no assigned meaning yet. Field titles, for reference:
#   block 0  "Username"               block 8  "User Field 9"
#   block 1  "User Field 2"           block 9  "User Field 10"
#   block 2  "Registration"          block 10  "User Field 11"
#   block 3  "Allegiance Affiliation" block 11  "User Field 12"
#   block 4  "User Field 5"          block 12  "User Field 13"
#   block 5  "User Field 6"          block 13  "User Field 14"
#   block 6  "User Field 7"          block 14  "User Field 15"
#   block 7  "User Field 8"
NAME_BLOCK = 0  # field1 "Username"
DOCUMENTED_CORP_BLOCK = 3  # field4 "Allegiance Affiliation" -- the documented
# location for a band's own corp/allegiance. NOTE: our one empirically-
# scanned real band (UID 8B435C07) instead had its corp value ("Reboot") in
# block 2 ("Registration"), with block 3 empty -- either an older app
# version/workflow wrote it there, or "Registration" is doing double duty.
# We treat this as a fallback, not a second valid schema of its own.
LEGACY_CORP_BLOCK = 2

# ---------------------------------------------------------------------------
# Corp/faction normalization. In our terms, "faction" and "corp" are the same
# thing: whichever of the game's named factions/allegiances is on a player's
# band. Reboot and The Resistance are the same in-game faction; "Reboot" is
# the external branding we always display regardless of which name a band
# actually has stored on it.
# ---------------------------------------------------------------------------
CORP_ALIASES = {
    "reboot": "Reboot",
    "the resistance": "Reboot",
    "resistance": "Reboot",
    "helix": "Helix",
    "endline": "Endline",
}


def normalize_corp(raw: Optional[str]) -> Optional[str]:
    """Case/whitespace-insensitive match against the 3 known corps.

    Returns None for anything unrecognized (including empty/None input) --
    this is a normal, expected outcome (an unassigned or unrecognized-faction
    band), not an error. Callers should log the raw value for diagnosis but
    must never fail a read/login because of it.
    """
    if not raw:
        return None
    return CORP_ALIASES.get(raw.strip().lower())


@dataclass
class CorpReadResult:
    corp: Optional[str]  # normalized corp ("Reboot"/"Helix"/"Endline"), or None if not detected
    source: str  # "documented", "legacy", or "none"
    documented_raw: Optional[str] = None  # raw text found in the documented Allegiance Affiliation field
    legacy_raw: Optional[str] = None  # raw text found in the legacy Registration-field fallback
    conflict: bool = False  # True if both fields were present and disagreed
    notes: list = field(default_factory=list)  # human-readable diagnostics, always safe to log


def _sector_data_blocks(blocks: dict, sector: int) -> list:
    """Decode every non-trailer block of a sector to ascii text (or None if
    empty/unreadable/not present), using the same `blocks` dict shape as
    tags.jsonl records (absolute block number -> 32-hex-char string, keys may
    be int or str).
    """
    first, n = sector_range(sector)
    out = []
    for i in range(n - 1):
        hexval = blocks.get(first + i, blocks.get(str(first + i)))
        if not hexval or hexval == "0" * len(hexval):
            out.append(None)
            continue
        raw = bytes.fromhex(hexval).rstrip(b"\x00")
        try:
            out.append(raw.decode("ascii") or None)
        except UnicodeDecodeError:
            out.append(None)
    return out


def read_documented_corp(blocks: dict) -> Optional[str]:
    """The documented location for a band's own corp/allegiance: sector 39,
    block 3 ("Allegiance Affiliation" in FIELD_MAP.user.fields.field4) --
    NOT the dedicated allegiance sectors (36-38), which hold per-allegiance
    shared stat fields, not individual membership records.
    """
    data = _sector_data_blocks(blocks, USERNAME_SECTOR)
    return data[DOCUMENTED_CORP_BLOCK] if len(data) > DOCUMENTED_CORP_BLOCK else None


def read_legacy_corp(blocks: dict) -> Optional[str]:
    """Fallback: our empirically-observed real band had its corp value one
    block earlier, in sector 39's "Registration" field (block 2).
    """
    data = _sector_data_blocks(blocks, USERNAME_SECTOR)
    return data[LEGACY_CORP_BLOCK] if len(data) > LEGACY_CORP_BLOCK else None


def read_corp(blocks: dict) -> CorpReadResult:
    """Read a band's corp/faction, preferring the documented Allegiance
    Affiliation field and falling back to the legacy Registration-field
    location. If both are present and disagree, the documented value wins
    (it's the field the current app actually intends for this) and the
    conflict is logged. Detecting nothing at all is a normal, fail-safe
    outcome -- never raises.
    """
    documented_raw = read_documented_corp(blocks)
    legacy_raw = read_legacy_corp(blocks)
    documented_norm = normalize_corp(documented_raw)
    legacy_norm = normalize_corp(legacy_raw)
    notes = []

    if documented_raw is not None:
        conflict = legacy_raw is not None and legacy_norm != documented_norm
        if conflict:
            notes.append(f"conflict: documented Allegiance Affiliation {documented_raw!r} vs. legacy Registration field {legacy_raw!r} -- using documented")
        if documented_norm is None:
            notes.append(f"Allegiance Affiliation field populated but unrecognized: {documented_raw!r}")
        return CorpReadResult(documented_norm, "documented", documented_raw, legacy_raw, conflict, notes)

    if legacy_raw is not None:
        if legacy_norm is None:
            notes.append(f"legacy Registration-field corp value unrecognized: {legacy_raw!r}")
        return CorpReadResult(legacy_norm, "legacy", None, legacy_raw, False, notes)

    notes.append("no corp/faction detected (Allegiance Affiliation and Registration fields both empty) -- not an error, treat as no-faction")
    return CorpReadResult(None, "none", None, None, False, notes)


# ---------------------------------------------------------------------------
# Safe-write classification & claimed slot-machine region.
#
# Networkless operation is critical to the slot machine's design, so we
# cannot rely on a backend DB to persist player state. While `app/map.js`
# defines `FIELD_MAP.user.fields` across all 15 data blocks of sector 39,
# blocks 4-14 (`User Field 5` .. `User Field 15`) are generic, unassigned
# placeholders.
#
# We claim the tail 3 placeholder fields — relative blocks 12-14 (absolute
# 252-254, `User Field 13` .. `User Field 15`) — as our slot-machine region.
# Picking the very end of sector 39 minimizes collision risk if `neoband-app`
# assigns new fields from the front before the event, and we will re-verify
# against `alleycatassetacquisitions/neoband-app` before the event.
#
# Safety invariant: every block we write MUST begin with `SLOT_MACHINE_MAGIC`
# ("DAME"), and any writer MUST call `slot_machine_region_status(blocks)` on
# every tap. If any block in our region contains non-empty data without our
# magic prefix, a writer MUST treat it as foreign data, back off immediately,
# and never overwrite it.
# ---------------------------------------------------------------------------

SLOT_MACHINE_REL_BLOCKS = (12, 13, 14)  # User Field 13..15 (abs 252-254)
SLOT_MACHINE_MAGIC = "DAME"


def classify_block(sector: int, rel_block: int) -> str:
    """Classify one non-trailer block by what it's *for*, per the documented
    FIELD_MAP and our claimed slot-machine region, regardless of whether it
    currently holds data.
    """
    if sector in RESERVED_SECTORS:
        return "reserved (manufacturer/MAD/system -- never write)"
    if sector in FACTION_SECTORS:
        return "faction field (part of FIELD_MAP -- never write)"
    if sector in ALLEGIANCE_SECTORS:
        return "allegiance stat field (part of FIELD_MAP -- never write)"
    if sector == USERNAME_SECTOR:
        if rel_block == NAME_BLOCK:
            return "username (FIELD_MAP field1 -- never write)"
        if rel_block == LEGACY_CORP_BLOCK:
            return "Registration field / legacy corp fallback (never write -- this is what we read)"
        if rel_block == DOCUMENTED_CORP_BLOCK:
            return "Allegiance Affiliation field (never write -- this is what we read)"
        if rel_block in SLOT_MACHINE_REL_BLOCKS:
            return "slot-machine claimed placeholder (User Field 13-15 -- verify empty or DAME magic before writing)"
        return "user field (part of FIELD_MAP, currently a generic placeholder -- avoid writing)"
    return "unclassified"


def safe_write_candidates(blocks: dict) -> list:
    """Return (sector, absolute_block, classification) for blocks in our
    claimed slot-machine region (`SLOT_MACHINE_REL_BLOCKS` in sector 39) that
    are currently empty or already carry our `SLOT_MACHINE_MAGIC` prefix.

    Every other sector/block (reserved, faction, allegiance, and the front
    user fields 0-11) is excluded. If any block in `SLOT_MACHINE_REL_BLOCKS`
    holds foreign (non-DAME) data, that block is excluded as unsafe.
    """
    candidates = []
    first, _ = sector_range(USERNAME_SECTOR)
    data = _sector_data_blocks(blocks, USERNAME_SECTOR)
    for i in SLOT_MACHINE_REL_BLOCKS:
        if i >= len(data):
            continue
        text = data[i]
        if text is None or text.startswith(SLOT_MACHINE_MAGIC):
            candidates.append((USERNAME_SECTOR, first + i, classify_block(USERNAME_SECTOR, i)))
    return candidates


def slot_machine_region_status(blocks: dict) -> dict:
    """Check whether our claimed slot-machine region (sector 39, relative
    blocks 12-14 / absolute 252-254) is safe to write.

    Returns a dict with:
      - `status`: "free" (all empty), "ours" (non-empty blocks all start with
        `SLOT_MACHINE_MAGIC`), or "conflict" (foreign data found).
      - `writable`: bool — True for "free" or "ours", False for "conflict".
      - `foreign_blocks`: list of absolute block numbers with non-DAME data.
      - `notes`: human-readable diagnostic messages.
    """
    first, _ = sector_range(USERNAME_SECTOR)
    data = _sector_data_blocks(blocks, USERNAME_SECTOR)
    ours = []
    foreign = []
    for i in SLOT_MACHINE_REL_BLOCKS:
        if i >= len(data) or data[i] is None:
            continue
        if data[i].startswith(SLOT_MACHINE_MAGIC):
            ours.append(first + i)
        else:
            foreign.append(first + i)

    if foreign:
        return {
            "status": "conflict",
            "writable": False,
            "foreign_blocks": foreign,
            "notes": [
                f"slot-machine region has foreign data in blocks {foreign} -- "
                "do not write here; another feature/app version has claimed it"
            ],
        }
    if ours:
        return {
            "status": "ours",
            "writable": True,
            "foreign_blocks": [],
            "notes": [],
        }
    return {
        "status": "free",
        "writable": True,
        "foreign_blocks": [],
        "notes": [],
    }
