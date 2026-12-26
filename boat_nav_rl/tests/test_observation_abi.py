"""Golden-vector tests for observation ABI (Python pack_observation vs header layout)."""

import math
import unittest

import numpy as np

import prepare as P


class TestObservationAbi(unittest.TestCase):
    def test_schema_version_matches_header(self):
        self.assertEqual(P.OBS_SCHEMA_VERSION, 8)
        self.assertEqual(P.OBS_DIM, 92)

    def test_flat_layout_offsets_match_header(self):
        self.assertEqual(P.OBS_MASK_OFFSET, 73)
        self.assertEqual(P.OBS_GOAL_OFFSET, 81)
        self.assertEqual(P.OBS_HAS_GOAL_OFFSET, 84)
        self.assertEqual(P.OBS_DEST_OFFSET, 85)
        self.assertEqual(P.OBS_HAS_DEST_OFFSET, 88)
        self.assertEqual(P.OBS_PLANT_OFFSET, 89)
        self.assertEqual(P.OBS_PLANT_DIM, 3)
        self.assertEqual(P.OBS_DIM, P.OBS_PLANT_OFFSET + P.OBS_PLANT_DIM)

    def test_plant_log_ratios_and_clamping(self):
        plant = P.plant_from_dict(P.PLANT_CARGO_SHIP).to_plant()
        obs = P.pack_observation(P.VesselState(), 0.0, 100.0, True, [], 0.0, 0.0, plant=plant)
        np.testing.assert_allclose(
            obs[P.OBS_PLANT_OFFSET:], np.log([12.0 / 3.0, 15.0 / 4.0, 3.5 / 15.0]) / 2.0,
        )
        self.assertEqual(P.encode_plant_obs(3.0, 4.0, math.radians(15.0)), (0.0, 0.0, 0.0))
        self.assertEqual(P.encode_plant_obs(0.0, 100.0, 1e-6), (-1.0, 1.0, -1.0))

    def test_missing_plant_clears_reused_observation(self):
        buf = np.ones(P.OBS_DIM, dtype=np.float32)
        obs = P.pack_observation(P.VesselState(), 0.0, 100.0, True, [], 0.0, 0.0, out=buf)
        np.testing.assert_array_equal(obs[P.OBS_PLANT_OFFSET:], 0.0)

    def test_golden_vector_no_contacts(self):
        own = P.VesselState(
            x_m=100.0,
            y_m=-50.0,
            heading_rad=math.radians(30.0),
            speed_mps=4.0,
            yaw_rate_rps=0.05,
        )
        current = P.WaterCurrent(vx_mps=0.2, vy_mps=0.1)
        obs = P.pack_observation(
            own,
            goal_x=100.0,
            goal_y=450.0,
            has_goal=True,
            contacts=[],
            origin_x=100.0,
            origin_y=-50.0,
            current=current,
        )
        self.assertEqual(obs.shape, (P.OBS_DIM,))
        self.assertAlmostEqual(obs[0], math.radians(30.0) / math.pi, places=5)
        self.assertAlmostEqual(obs[1], 4.0 / P.SPEED_SCALE_MPS, places=5)
        self.assertAlmostEqual(obs[2], 0.05 / P.YAW_RATE_SCALE_RPS, places=5)
        self.assertAlmostEqual(obs[3], 0.0, places=5)
        self.assertAlmostEqual(obs[4], 0.0, places=5)
        self.assertAlmostEqual(obs[5], 0.0, places=5)  # zero sway
        self.assertAlmostEqual(obs[6], current.speed_mps / P.CURRENT_MAX_MPS, places=5)
        self.assertAlmostEqual(obs[7], math.sin(current.direction_rad), places=5)
        self.assertAlmostEqual(obs[8], math.cos(current.direction_rad), places=5)
        self.assertEqual(obs[P.OBS_MASK_OFFSET : P.OBS_GOAL_OFFSET].sum(), 0.0)
        g_brg, g_rng = P.bearing_range(own.x_m, own.y_m, 100.0, 450.0)
        self.assertAlmostEqual(obs[P.OBS_GOAL_OFFSET], math.sin(g_brg), places=5)
        self.assertAlmostEqual(obs[P.OBS_GOAL_OFFSET + 1], math.cos(g_brg), places=5)
        self.assertAlmostEqual(
            obs[P.OBS_GOAL_OFFSET + 2], min(g_rng / P.RANGE_SCALE_M, 1.0), places=5
        )
        self.assertAlmostEqual(obs[P.OBS_HAS_GOAL_OFFSET], 1.0, places=5)

    def test_distinct_waypoint_and_destination(self):
        obs = P.pack_observation(
            P.VesselState(), 0.0, 100.0, True, [], 0.0, 0.0,
            None, None, 3000.0, 0.0, True,
        )
        np.testing.assert_allclose(obs[P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET], [0, 1, 0.05, 1])
        np.testing.assert_allclose(obs[P.OBS_DEST_OFFSET:P.OBS_PLANT_OFFSET], [1, 0, 1, 1], atol=1e-7)

    def test_default_destination_falls_back_to_waypoint(self):
        obs = P.pack_observation(P.VesselState(), 80.0, 60.0, True, [], 0.0, 0.0, dest_x=7.0)
        np.testing.assert_array_equal(
            obs[P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET], obs[P.OBS_DEST_OFFSET:P.OBS_PLANT_OFFSET]
        )

    def test_destination_can_exist_without_waypoint(self):
        obs = P.pack_observation(
            P.VesselState(), 0.0, 0.0, False, [], 0.0, 0.0, dest_x=0.0, dest_y=200.0,
        )
        np.testing.assert_array_equal(obs[P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET], 0.0)
        np.testing.assert_allclose(obs[P.OBS_DEST_OFFSET:P.OBS_PLANT_OFFSET], [0, 1, 0.1, 1])

    def test_missing_destination_is_zeroed(self):
        buf = np.ones(P.OBS_DIM, dtype=np.float32)
        obs = P.pack_observation(
            P.VesselState(), 0.0, 100.0, True, [], 0.0, 0.0,
            out=buf, dest_x=10.0, dest_y=20.0, has_dest=False,
        )
        self.assertEqual(obs[P.OBS_HAS_GOAL_OFFSET], 1.0)
        np.testing.assert_array_equal(obs[P.OBS_DEST_OFFSET:P.OBS_PLANT_OFFSET], 0.0)
        obs = P.pack_observation(P.VesselState(), 0.0, 0.0, False, [], 0.0, 0.0)
        np.testing.assert_array_equal(obs[P.OBS_DEST_OFFSET:P.OBS_PLANT_OFFSET], 0.0)

    def test_explicit_destination_requires_both_coordinates(self):
        with self.assertRaisesRegex(ValueError, "requires both"):
            P.pack_observation(
                P.VesselState(), 0.0, 100.0, True, [], 0.0, 0.0, dest_x=10.0, has_dest=True,
            )

    def test_sway_slot_5(self):
        own = P.VesselState(heading_rad=0.0, speed_mps=4.0, sway_mps=-0.8)
        obs = P.pack_observation(own, 100.0, 0.0, True, [], 0.0, 0.0)
        self.assertAlmostEqual(obs[5], -0.8 / P.SPEED_SCALE_MPS, places=5)

    def test_own_velocity_includes_sway(self):
        own = P.VesselState(heading_rad=0.0, speed_mps=3.0, sway_mps=1.0)
        vx, vy = P.own_velocity(own)
        # heading north: surge -> +y, sway (starboard) -> +x
        self.assertAlmostEqual(vx, 1.0, places=6)
        self.assertAlmostEqual(vy, 3.0, places=6)

    def test_golden_vector_one_contact_relative_motion(self):
        own = P.VesselState(x_m=0.0, y_m=0.0, heading_rad=0.0, speed_mps=3.0)
        contact = P.ContactState(
            x_m=0.0,
            y_m=200.0,
            cog_rad=math.pi,
            sog_mps=2.0,
            speed_mps=2.0,
            radius_m=P.VESSEL_CLASSES["freighter"],
            vessel_class="freighter",
        )
        obs = P.pack_observation(own, 500.0, 0.0, True, [contact], 0.0, 0.0)
        base = P.OBS_OWN_DIM + P.OBS_CURRENT_DIM
        self.assertAlmostEqual(obs[P.OBS_MASK_OFFSET], 1.0, places=5)
        rel_cog_sin, rel_cog_cos, rel_fwd, rel_stbd = P.contact_relative_motion(
            own, contact
        )
        self.assertAlmostEqual(obs[base + 3], rel_cog_sin, places=5)
        self.assertAlmostEqual(obs[base + 4], rel_cog_cos, places=5)
        self.assertAlmostEqual(obs[base + 5], rel_fwd / P.REL_VEL_SCALE_MPS, places=5)
        self.assertAlmostEqual(obs[base + 6], rel_stbd / P.REL_VEL_SCALE_MPS, places=5)
        self.assertAlmostEqual(
            obs[base + 7],
            contact.radius_m / P.RADIUS_SCALE_M,
            places=5,
        )
        self.assertAlmostEqual(rel_fwd, -5.0, places=5)
        self.assertAlmostEqual(rel_stbd, 0.0, places=5)

    def test_relative_cog_rotates_with_own_heading(self):
        contact = P.ContactState(
            x_m=100.0,
            y_m=0.0,
            cog_rad=math.radians(90.0),
            sog_mps=4.0,
            speed_mps=4.0,
        )
        own_a = P.VesselState(heading_rad=0.0, speed_mps=3.0)
        own_b = P.VesselState(heading_rad=math.radians(90.0), speed_mps=3.0)
        _, cos_a, _, _ = P.contact_relative_motion(own_a, contact)
        _, cos_b, _, _ = P.contact_relative_motion(own_b, contact)
        self.assertAlmostEqual(cos_a, math.cos(math.radians(90.0)), places=5)
        self.assertAlmostEqual(cos_b, 1.0, places=5)

    def test_golden_vector_digest(self):
        """Regression fingerprint — update only when OBS layout changes intentionally."""
        own = P.VesselState(x_m=0.0, y_m=0.0, heading_rad=0.0, speed_mps=2.0)
        obs = P.pack_observation(own, 100.0, 0.0, True, [], 0.0, 0.0)
        digest = float(np.round(obs[:P.OBS_DEST_OFFSET], 4).sum())
        self.assertAlmostEqual(digest, 3.1796, places=3)
        self.assertAlmostEqual(float(np.round(obs, 4).sum()), 5.2296, places=3)


if __name__ == "__main__":
    unittest.main()
