"""Shared NeoBand tag schema logic: corp/faction normalization, dual-schema
corp detection (documented alleycatassetacquisitions/neoband-app layout, with
our own empirically-observed "legacy" layout as a fallback), and conservative
safe-write classification.

This is a reference spec/implementation -- not yet wired into firmware. It's
meant to be the basis for any future reader code (Python or C++) once we
actually build the on-device corp-detection feature, and is used today by
analyze_tags.py and test_neoband_schema.py.

See neo-slot-machine/README.md, "Reference: the real NeoBand registration
app", for the full writeup this implements and the reasoning behind it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from analyze_tags import sector_range

# ---------------------------------------------------------------------------
# Sector layout (documented, from alleycatassetacquisitions/neoband-app)
# ---------------------------------------------------------------------------
RESERVED_SECTORS = {0, 16, 32, 33, 34, 35}  # manufacturer / MAD / system -- never touch
FACTION_SECTORS = set(range(1, 16)) | set(range(17, 32))  # 30 factions, 3 fields each
ALLEGIANCE_SECTORS = {36: "Endline", 37: "Helix", 38: "The Resistance"}
USERNAME_SECTOR = 39
NAME_BLOCK = 0  # relative block within sector 39 -- same slot in both schemas

# Our own empirically-observed "legacy" layout (one real tag, UID 8B435C07):
# name/unknown/corp all packed into sector 39 alongside the documented
# username field, rather than corp living in a dedicated allegiance sector.
LEGACY_UNKNOWN_BLOCK = 1  # observed value "0" -- possibly a counter/level/team-index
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
    documented_raw: Optional[str] = None  # raw allegiance name implied by the populated sector
    legacy_raw: Optional[str] = None  # raw text found in the legacy sector-39 corp field
    conflict: bool = False  # True if both schemas were present and disagreed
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


def read_documented_corp(blocks: dict) -> tuple:
    """Per the neoband-app spec, allegiance is identified by *which* of
    sectors 36/37/38 has been written to, not by a name string stored there
    -- the sector number itself is the allegiance. Returns
    (raw_allegiance_name_or_None, notes).
    """
    assigned = [name for sector, name in ALLEGIANCE_SECTORS.items() if any(_sector_data_blocks(blocks, sector))]
    if not assigned:
        return None, []
    if len(assigned) > 1:
        return assigned[0], [f"multiple allegiance sectors populated: {assigned} -- using the first"]
    return assigned[0], []


def read_legacy_corp(blocks: dict) -> Optional[str]:
    """Our empirically-observed layout: corp/faction stored as free text in
    sector 39's 3rd data block, alongside the (documented-spec-compliant)
    username in block 0.
    """
    data = _sector_data_blocks(blocks, USERNAME_SECTOR)
    return data[LEGACY_CORP_BLOCK] if len(data) > LEGACY_CORP_BLOCK else None


def read_corp(blocks: dict) -> CorpReadResult:
    """Read a band's corp/faction, preferring the documented neoband-app
    schema and falling back to our legacy sector-39 field. If both are
    present and disagree, the documented value wins (it's the one the real
    registration app would actually honor) and the conflict is logged.
    Detecting nothing at all is a normal, fail-safe outcome -- never raises.
    """
    documented_raw, notes = read_documented_corp(blocks)
    legacy_raw = read_legacy_corp(blocks)
    documented_norm = normalize_corp(documented_raw)
    legacy_norm = normalize_corp(legacy_raw)

    if documented_raw is not None:
        conflict = legacy_raw is not None and legacy_norm != documented_norm
        if conflict:
            notes.append(f"conflict: documented allegiance {documented_raw!r} vs. legacy field {legacy_raw!r} -- using documented")
        if documented_norm is None:
            notes.append(f"documented allegiance sector populated but name unrecognized: {documented_raw!r}")
        return CorpReadResult(documented_norm, "documented", documented_raw, legacy_raw, conflict, notes)

    if legacy_raw is not None:
        if legacy_norm is None:
            notes.append(f"legacy corp field present but unrecognized: {legacy_raw!r}")
        return CorpReadResult(legacy_norm, "legacy", None, legacy_raw, False, notes)

    notes.append("no corp/faction detected (documented allegiance sectors empty, no legacy field) -- not an error, treat as no-faction")
    return CorpReadResult(None, "none", None, None, False, notes)


# ---------------------------------------------------------------------------
# Safe-write classification.
#
# IMPORTANT FINDING: once both schemas above are accounted for, EVERY sector
# of a fully-provisioned real NeoBand is spoken for -- 0/16/32-35 reserved by
# the vendor, 1-31 (skip 16) factions, 36-38 allegiances, 39 username+legacy
# fields. There is no dedicated, guaranteed-free region for our own data.
#
# Recommendation (see README): do NOT write slot-machine state (score,
# lucky-spin count, etc.) to real/production bands for this feature. Keep it
# in our own backend/session store keyed by UID, as the mockup does today.
# The classifier below exists only to support *opportunistic, best-effort*
# writes on test/unprovisioned bands, and must never be treated as a
# reserved region we're guaranteed to get.
#
# ONE EXCEPTION, found while writing the tests for this module: sector 39
# isn't actually fully packed. It has 16 blocks (15 data + 1 trailer, like
# every sector 32-39), and both schemas together only claim 3 of those 15
# data blocks (name/unknown/corp, relative blocks 0-2). The remaining 12
# blocks (absolute 243-254) aren't mentioned by the documented app or our
# own legacy scan at all. That's our actual proposed reserved region for
# future slot-machine data (score, lucky-spin count, etc.) -- see
# SLOT_MACHINE_REL_BLOCKS and slot_machine_region_status() below. It's still
# not *guaranteed* free forever (a future neoband-app version could start
# using it), so any writer must call slot_machine_region_status() fresh on
# every tap and back off the instant it reports anything already written
# there, rather than assuming yesterday's "empty" still holds.
# ---------------------------------------------------------------------------

# Relative blocks within sector 39 not claimed by the documented username
# field (0) or our legacy name/unknown/corp fields (0-2): 12 spare blocks.
SLOT_MACHINE_REL_BLOCKS = tuple(range(3, 15))


def classify_block(sector: int, rel_block: int) -> str:
    """Classify one non-trailer block by what it's *for*, per either schema,
    regardless of whether it currently holds data.
    """
    if sector in RESERVED_SECTORS:
        return "reserved (manufacturer/MAD/system -- never write)"
    if sector in FACTION_SECTORS:
        return "faction (may be claimed by real registration at any time)"
    if sector in ALLEGIANCE_SECTORS:
        return "allegiance (may be claimed by real registration at any time)"
    if sector == USERNAME_SECTOR:
        if rel_block == NAME_BLOCK:
            return "username (documented spec -- never write)"
        if rel_block == LEGACY_UNKNOWN_BLOCK:
            return "legacy unknown field (observed counter-like value -- treat as owned until confirmed)"
        if rel_block == LEGACY_CORP_BLOCK:
            return "legacy corp field (never write -- this is what we read)"
        if rel_block in SLOT_MACHINE_REL_BLOCKS:
            return "proposed slot-machine reserved block (unclaimed by either schema -- verify empty on every use)"
    return "unclassified"


def safe_write_candidates(blocks: dict) -> list:
    """Opportunistic, best-effort list of (sector, absolute_block,
    classification) for non-trailer blocks that are currently empty and not
    claimed by either schema -- even when empty, sectors in
    RESERVED_SECTORS/FACTION_SECTORS/ALLEGIANCE_SECTORS and the sector-39
    schema blocks are excluded, since they're reserved *concepts*, not just
    reserved because of current content.

    On a real band this will typically only ever return sector 39's spare
    blocks (see SLOT_MACHINE_REL_BLOCKS) -- that's the expected, fail-safe
    result, not a bug.
    """
    candidates = []
    for sector in range(40):
        if sector in RESERVED_SECTORS or sector in FACTION_SECTORS or sector in ALLEGIANCE_SECTORS:
            continue
        first, _ = sector_range(sector)
        data = _sector_data_blocks(blocks, sector)
        for i, text in enumerate(data):
            if text is not None:
                continue
            if sector == USERNAME_SECTOR and i in (NAME_BLOCK, LEGACY_UNKNOWN_BLOCK, LEGACY_CORP_BLOCK):
                continue
            candidates.append((sector, first + i, classify_block(sector, i)))
    return candidates


def slot_machine_region_status(blocks: dict) -> dict:
    """The actual safety check a future writer must run before touching our
    proposed reserved region (sector 39, blocks 243-254). Returns a dict with
    `free` (bool -- True only if every block in the region is empty right
    now), `occupied_blocks` (any absolute block numbers that already have
    data -- a writer must treat this as "someone/something else claimed this,
    never touch it again on this band"), and `notes` for logging.
    """
    first, _ = sector_range(USERNAME_SECTOR)
    data = _sector_data_blocks(blocks, USERNAME_SECTOR)
    occupied = [first + i for i in SLOT_MACHINE_REL_BLOCKS if i < len(data) and data[i] is not None]
    notes = []
    if occupied:
        notes.append(
            f"slot-machine reserved region has unexpected data in blocks {occupied} -- "
            "do not write here; some other feature/app version has claimed it"
        )
    return {"free": not occupied, "occupied_blocks": occupied, "notes": notes}
