"""Tests for neoband_schema.py: corp normalization, documented-vs-legacy
field precedence/conflict handling, and safe-write classification.

Usage: python tools/test_neoband_schema.py
"""
import unittest

from analyze_tags import sector_range
from neoband_schema import (
    classify_block,
    normalize_corp,
    read_corp,
    safe_write_candidates,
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


# Sector 39 (user data) absolute blocks, for readability in fixtures below:
NAME = first_block(39)          # 240, "Username"
FIELD2 = first_block(39) + 1    # 241, "User Field 2" (generic)
REGISTRATION = first_block(39) + 2  # 242, "Registration" -- our legacy corp fallback
ALLEGIANCE_AFFIL = first_block(39) + 3  # 243, "Allegiance Affiliation" -- documented corp field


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


class TestReadCorpDocumentedField(unittest.TestCase):
    """Documented corp location: sector 39, block 3 ("Allegiance Affiliation"),
    NOT the dedicated allegiance sectors 36-38 (those hold per-allegiance
    shared stat fields, not an individual band's own membership)."""

    def test_endline_detected(self):
        result = read_corp(blocks_with({ALLEGIANCE_AFFIL: hex_text("Endline")}))
        self.assertEqual(result.corp, "Endline")
        self.assertEqual(result.source, "documented")
        self.assertFalse(result.conflict)

    def test_resistance_aliases_to_reboot(self):
        result = read_corp(blocks_with({ALLEGIANCE_AFFIL: hex_text("The Resistance")}))
        self.assertEqual(result.corp, "Reboot")
        self.assertEqual(result.documented_raw, "The Resistance")

    def test_helix_detected(self):
        result = read_corp(blocks_with({ALLEGIANCE_AFFIL: hex_text("Helix")}))
        self.assertEqual(result.corp, "Helix")

    def test_allegiance_sectors_36_38_are_not_consulted(self):
        # Writing to a dedicated allegiance sector (e.g. an Endline stat
        # field) must NOT be mistaken for "this band belongs to Endline".
        result = read_corp(blocks_with({first_block(36): hex_text("some stat")}))
        self.assertIsNone(result.corp)
        self.assertEqual(result.source, "none")


class TestReadCorpLegacyField(unittest.TestCase):
    def test_legacy_registration_field_used_when_no_documented_field_populated(self):
        result = read_corp(blocks_with({NAME: hex_text("Aurora"), REGISTRATION: hex_text("Reboot")}))
        self.assertEqual(result.corp, "Reboot")
        self.assertEqual(result.source, "legacy")
        self.assertEqual(result.legacy_raw, "Reboot")

    def test_legacy_resistance_alias(self):
        result = read_corp(blocks_with({REGISTRATION: hex_text("The Resistance")}))
        self.assertEqual(result.corp, "Reboot")

    def test_legacy_unrecognized_value_logs_but_returns_none(self):
        result = read_corp(blocks_with({REGISTRATION: hex_text("Faction9")}))
        self.assertIsNone(result.corp)
        self.assertEqual(result.source, "legacy")
        self.assertTrue(any("unrecognized" in n for n in result.notes))


class TestReadCorpPrecedenceAndConflicts(unittest.TestCase):
    def test_documented_wins_when_both_present_and_agree(self):
        result = read_corp(blocks_with({ALLEGIANCE_AFFIL: hex_text("Reboot"), REGISTRATION: hex_text("Reboot")}))
        self.assertEqual(result.corp, "Reboot")
        self.assertEqual(result.source, "documented")
        self.assertFalse(result.conflict)

    def test_documented_wins_and_conflict_logged_when_disagreeing(self):
        result = read_corp(blocks_with({ALLEGIANCE_AFFIL: hex_text("Helix"), REGISTRATION: hex_text("Endline")}))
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
        self.assertIn("Registration", classify_block(39, 2))
        self.assertIn("Allegiance Affiliation", classify_block(39, 3))
        # Every other sector-39 block is still a claimed (if generic) user field.
        self.assertIn("user field", classify_block(39, 1))
        self.assertIn("user field", classify_block(39, 14))

    def test_fully_provisioned_band_offers_nothing_in_claimed_sectors(self):
        # Sector 39 is entirely claimed by FIELD_MAP.user.fields (0-14), even
        # the still-generic "User Field N" placeholders -- there is no spare
        # region there, unlike our first (incorrect) pass at this spec.
        result = safe_write_candidates(
            blocks_with({NAME: hex_text("Aurora"), FIELD2: hex_text("0"), REGISTRATION: hex_text("Reboot")})
        )
        self.assertEqual(result, [])

    def test_empty_band_still_excludes_every_claimed_region(self):
        candidates = safe_write_candidates(blocks_with())
        sectors_offered = {sector for sector, _, _ in candidates}
        self.assertFalse(sectors_offered & {0, 16, 32, 33, 34, 35})
        self.assertFalse(sectors_offered & (set(range(1, 16)) | set(range(17, 32))))
        self.assertFalse(sectors_offered & {36, 37, 38})
        # Sector 39 is never offered either -- every block 0-14 is a named
        # FIELD_MAP field, so there's nothing left for us to claim as ours.
        self.assertNotIn(39, sectors_offered)
        self.assertEqual(candidates, [])


if __name__ == "__main__":
    unittest.main()
