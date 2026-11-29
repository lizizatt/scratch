"""Tests for neoband_schema.py: corp normalization, documented-vs-legacy
schema precedence/conflict handling, and safe-write classification.

Usage: python tools/test_neoband_schema.py
"""
import unittest

from analyze_tags import sector_range
from neoband_schema import (
    classify_block,
    normalize_corp,
    read_corp,
    safe_write_candidates,
    slot_machine_region_status,
)


def hex_text(s: str) -> str:
    """Encode a short ascii string as a 32-hex-char (16-byte) Classic block, NUL-padded."""
    b = s.encode("ascii")
    assert len(b) <= 16
    return (b + b"\x00" * (16 - len(b))).hex()


def blocks_with(by_block_number=None):
    """Build a `blocks` dict (absolute block -> hex) defaulting everything else empty."""
    return dict(by_block_number or {})


def first_block(sector: int) -> int:
    """First absolute data block of a sector (for building test fixtures)."""
    first, _ = sector_range(sector)
    return first


class TestNormalizeCorp(unittest.TestCase):
    def test_exact_names(self):
        self.assertEqual(normalize_corp("Reboot"), "Reboot")
        self.assertEqual(normalize_corp("Helix"), "Helix")
        self.assertEqual(normalize_corp("Endline"), "Endline")

    def test_resistance_aliases_to_reboot(self):
        self.assertEqual(normalize_corp("The Resistance"), "Reboot")
        self.assertEqual(normalize_corp("Resistance"), "Reboot")

    def test_case_and_whitespace_insensitive(self):
        self.assertEqual(normalize_corp("  rEbOoT  "), "Reboot")
        self.assertEqual(normalize_corp("THE RESISTANCE"), "Reboot")
        self.assertEqual(normalize_corp("hElIx"), "Helix")

    def test_unrecognized_and_empty_are_none_not_errors(self):
        self.assertIsNone(normalize_corp("Neotropolis"))
        self.assertIsNone(normalize_corp("Faction #6"))
        self.assertIsNone(normalize_corp(""))
        self.assertIsNone(normalize_corp(None))


class TestReadCorpDocumentedSchema(unittest.TestCase):
    def test_endline_sector_36_detected(self):
        result = read_corp(blocks_with({first_block(36): hex_text("some stat")}))
        self.assertEqual(result.corp, "Endline")
        self.assertEqual(result.source, "documented")
        self.assertFalse(result.conflict)

    def test_resistance_sector_38_aliases_to_reboot(self):
        result = read_corp(blocks_with({first_block(38) + 1: hex_text("W/L record")}))
        self.assertEqual(result.corp, "Reboot")
        self.assertEqual(result.documented_raw, "The Resistance")

    def test_helix_sector_37_detected(self):
        result = read_corp(blocks_with({first_block(37) + 2: hex_text("x")}))
        self.assertEqual(result.corp, "Helix")


class TestReadCorpLegacySchema(unittest.TestCase):
    def test_legacy_corp_field_used_when_no_allegiance_sector_populated(self):
        # sector 39 -> absolute blocks 240-255; block 242 is the legacy corp field
        result = read_corp(blocks_with({240: hex_text("Aurora"), 242: hex_text("Reboot")}))
        self.assertEqual(result.corp, "Reboot")
        self.assertEqual(result.source, "legacy")
        self.assertEqual(result.legacy_raw, "Reboot")

    def test_legacy_resistance_alias(self):
        result = read_corp(blocks_with({242: hex_text("The Resistance")}))
        self.assertEqual(result.corp, "Reboot")

    def test_legacy_unrecognized_value_logs_but_returns_none(self):
        result = read_corp(blocks_with({242: hex_text("Faction9")}))
        self.assertIsNone(result.corp)
        self.assertEqual(result.source, "legacy")
        self.assertTrue(any("unrecognized" in n for n in result.notes))


class TestReadCorpPrecedenceAndConflicts(unittest.TestCase):
    def test_documented_wins_when_both_present_and_agree(self):
        result = read_corp(blocks_with({first_block(38): hex_text("stat"), 242: hex_text("Reboot")}))
        self.assertEqual(result.corp, "Reboot")
        self.assertEqual(result.source, "documented")
        self.assertFalse(result.conflict)

    def test_documented_wins_and_conflict_logged_when_disagreeing(self):
        # Helix allegiance sector populated, but legacy field says Endline
        result = read_corp(blocks_with({first_block(37): hex_text("stat"), 242: hex_text("Endline")}))
        self.assertEqual(result.corp, "Helix")
        self.assertEqual(result.source, "documented")
        self.assertTrue(result.conflict)
        self.assertTrue(any("conflict" in n for n in result.notes))

    def test_neither_present_is_fail_safe_none(self):
        result = read_corp(blocks_with())
        self.assertIsNone(result.corp)
        self.assertEqual(result.source, "none")
        self.assertFalse(result.conflict)


class TestSafeWriteClassification(unittest.TestCase):
    def test_reserved_and_schema_sectors_classified(self):
        self.assertIn("reserved", classify_block(0, 1))
        self.assertIn("reserved", classify_block(16, 0))
        self.assertIn("faction", classify_block(5, 0))
        self.assertIn("allegiance", classify_block(37, 1))
        self.assertIn("username", classify_block(39, 0))
        self.assertIn("legacy unknown", classify_block(39, 1))
        self.assertIn("legacy corp", classify_block(39, 2))
        self.assertIn("proposed slot-machine reserved block", classify_block(39, 3))
        self.assertIn("proposed slot-machine reserved block", classify_block(39, 14))

    def test_fully_provisioned_band_only_offers_sector_39_spare_blocks(self):
        # Every faction/allegiance sector "claimed" conceptually regardless of
        # content, and sector 39's name/unknown/corp blocks are legacy-occupied
        # -- but its 12 spare blocks (243-254) are still genuinely unclaimed.
        result = safe_write_candidates(
            blocks_with({240: hex_text("Aurora"), 241: hex_text("0"), 242: hex_text("Reboot")})
        )
        self.assertEqual([b for _, b, _ in result], list(range(243, 255)))
        self.assertTrue(all(sector == 39 for sector, _, _ in result))

    def test_empty_band_still_excludes_reserved_and_schema_regions(self):
        candidates = safe_write_candidates(blocks_with())
        sectors_offered = {sector for sector, _, _ in candidates}
        self.assertFalse(sectors_offered & {0, 16, 32, 33, 34, 35})
        self.assertFalse(sectors_offered & (set(range(1, 16)) | set(range(17, 32))))
        self.assertFalse(sectors_offered & {36, 37, 38})
        # sector 39 IS offered, but only its 12 spare blocks (not name/unknown/corp)
        sector_39_blocks = sorted(b for sector, b, _ in candidates if sector == 39)
        self.assertEqual(sector_39_blocks, list(range(243, 255)))


class TestSlotMachineRegionStatus(unittest.TestCase):
    def test_free_when_untouched(self):
        status = slot_machine_region_status(blocks_with({240: hex_text("Aurora")}))
        self.assertTrue(status["free"])
        self.assertEqual(status["occupied_blocks"], [])

    def test_not_free_when_something_else_has_written_there(self):
        status = slot_machine_region_status(blocks_with({245: hex_text("surprise")}))
        self.assertFalse(status["free"])
        self.assertEqual(status["occupied_blocks"], [245])
        self.assertTrue(any("do not write" in n for n in status["notes"]))


if __name__ == "__main__":
    unittest.main()
