/**
 * boat_nav_rl_interface.h
 *
 * Stable C ABI between RL training (Python) and the vehicle control stack.
 * Must match prepare.pack_observation() flat layout (schema v7).
 * Version bumps require BNRL_SCHEMA_VERSION increment and ONNX re-export.
 * v6: appends the final destination and its validity flag after the active waypoint.
 * v7: appends three log-ratio plant features at indices 89..91.
 * v8: speed limit 30 knots (was 8 m/s), which rescales the speed and relative
 *     velocity features and action[1]; yaw rate is speed limited above 8 m/s.
 * Sailing mode has its own layout (BNRL_SAILING_*, matches sailing.pack_sailing_obs)
 * and leaves the powered-boat schema unchanged.
 */
#ifndef BOAT_NAV_RL_INTERFACE_H
#define BOAT_NAV_RL_INTERFACE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define BNRL_MAX_CONTACTS 8
#define BNRL_SCHEMA_VERSION 8

/** Powered-boat speed range: action[1] in [-1, 1] maps to [0, BNRL_V_MAX_MPS]. */
#define BNRL_V_MAX_MPS (30.0 * 1852.0 / 3600.0)
/**
 * Up to this speed the yaw rate is capped at max_yaw_rate_rps. Above it the cap is
 * max_yaw_rate_rps * BNRL_TURN_REF_SPEED_MPS / speed (constant lateral acceleration).
 */
#define BNRL_TURN_REF_SPEED_MPS 8.0

/** Per-contact: bearing(2) + range(1) + rel_cog(2) + rel_vel_body(2) + radius(1) = 8 */
#define BNRL_CONTACT_OBS_DIM 8

/**
 * Flat obs row-major layout (matches prepare.pack_observation):
 *   own(6) + water_current(3) + contacts(8*8) + mask(8)
 *       + goal(3) + has_goal(1) + dest(3) + has_dest(1) + plant(3) = 92
 *
 * own[0..5]:   heading/pi, speed/V_MAX, yaw_rate/YAW_MAX, pos_x/POS_SCALE, pos_y/POS_SCALE, sway/V_MAX
 * current[6..8]: speed/CURRENT_MAX, sin(direction), cos(direction)
 * contact i base 9+i*8:
 *   bearing_sin, bearing_cos, range/RANGE_SCALE,
 *   rel_cog_sin, rel_cog_cos (contact COG relative to own bow),
 *   rel_vel_fwd/REL_VEL_SCALE, rel_vel_stbd/REL_VEL_SCALE (body-frame ground rel vel),
 *   radius/RADIUS_SCALE
 * mask[73..80]: 1.0 if contact slot active
 * goal[81..83]: active waypoint bearing_sin, bearing_cos, range/RANGE_SCALE
 * has_goal[84]: 1.0 if goal fields valid
 * dest[85..87]: final destination bearing_sin, bearing_cos, range/RANGE_SCALE
 * has_dest[88]: 1.0 if destination fields valid
 * plant[89..91]: heading time constant, speed time constant, max yaw rate
 *   each encoded as clamp(log(max(value, 1e-3) / nominal) / 2, -1, 1)
 *   nominal values: 3 s, 4 s, and 15 degrees/s in rad/s
 */
#define BNRL_OBS_OWN_DIM 6
#define BNRL_OBS_CURRENT_DIM 3
#define BNRL_OBS_GOAL_DIM 3
#define BNRL_OBS_DEST_DIM 3
#define BNRL_OBS_PLANT_DIM 3
#define BNRL_OBS_MASK_OFFSET (BNRL_OBS_OWN_DIM + BNRL_OBS_CURRENT_DIM + BNRL_MAX_CONTACTS * BNRL_CONTACT_OBS_DIM)
#define BNRL_OBS_GOAL_OFFSET (BNRL_OBS_MASK_OFFSET + BNRL_MAX_CONTACTS)
#define BNRL_OBS_HAS_GOAL_OFFSET (BNRL_OBS_GOAL_OFFSET + BNRL_OBS_GOAL_DIM)
#define BNRL_OBS_DEST_OFFSET (BNRL_OBS_HAS_GOAL_OFFSET + 1)
#define BNRL_OBS_HAS_DEST_OFFSET (BNRL_OBS_DEST_OFFSET + BNRL_OBS_DEST_DIM)
#define BNRL_OBS_PLANT_OFFSET (BNRL_OBS_HAS_DEST_OFFSET + 1)
#define BNRL_OBS_FLAT_LEN (BNRL_OBS_PLANT_OFFSET + BNRL_OBS_PLANT_DIM)

/** Set in bnrl_observation_t.has_goal when goal fields are valid. */
#define BNRL_OBS_HAS_GOAL 1u

/** Set in bnrl_observation_t.has_dest when destination fields are valid. */
#define BNRL_OBS_HAS_DEST 1u

typedef struct {
    double timestamp_s;
    double heading_rad;       /* true heading, 0 = north, +CW */
    double speed_mps;         /* surge (through-water, along bow) */
    double yaw_rate_rps;
    double pos_x_m;           /* local frame, origin at episode reset */
    double pos_y_m;
    double sway_mps;          /* flat obs index 5 — starboard-positive sway */
    double current_speed_mps;
    double current_sin;
    double current_cos;
    uint32_t num_contacts;
    uint32_t has_goal;
    double goal_bearing_sin;
    double goal_bearing_cos;
    double goal_range_m;
    struct {
        double bearing_sin;
        double bearing_cos;
        double range_m;
        double rel_cog_sin;
        double rel_cog_cos;
        double rel_vel_fwd_mps;
        double rel_vel_stbd_mps;
        double radius_m;
    } contacts[BNRL_MAX_CONTACTS];
    uint32_t has_dest;
    double dest_bearing_sin;
    double dest_bearing_cos;
    double dest_range_m;
    /* 0/unset falls back to the nominal value for each field. */
    double tau_heading_s;
    double tau_speed_s;
    double max_yaw_rate_rps;
} bnrl_observation_t;

typedef struct {
    double desired_heading_rad;
    double desired_speed_mps;
} bnrl_action_t;

typedef struct {
    double total;
    double rule_applicability;
    double give_way_obligations;
    double stand_on_obligations;
    double cpa_margin;
    double speed_in_separation;
} bnrl_colregs_score_t;

typedef struct bnrl_vessel_state bnrl_vessel_state_t;

bnrl_vessel_state_t* bnrl_create(const char* config_json_path);

void bnrl_destroy(bnrl_vessel_state_t* state);

int bnrl_step(
    bnrl_vessel_state_t* state,
    const bnrl_action_t* action,
    bnrl_observation_t* obs_out,
    int* encounter_closed_out,
    bnrl_colregs_score_t* colregs_out
);

int bnrl_observation_to_flat(
    const bnrl_observation_t* obs,
    float out[BNRL_OBS_FLAT_LEN]
);

int bnrl_action_from_flat(
    bnrl_vessel_state_t* state,
    const float in[2],
    bnrl_action_t* action_out
);

/*
 * Sailing mode (sailing schema v2). Angles: 0 = north, +CW; wind direction is where
 * the wind blows FROM. TWA = heading - wind_from, positive = starboard of the wind.
 * The policy assumes a waypoint; repeat it as the destination on the final leg.
 *
 * Flat obs:
 *   [0..1]   sin, cos of true wind angle (heading relative to wind_from)
 *   [2..3]   sin, cos of apparent wind angle off the bow
 *   [4]      apparent wind speed / WIND_SCALE (16 m/s)
 *   [5]      true wind speed / WIND_SCALE
 *   [6]      boat speed through water / BNRL_SAILING_SPEED_SCALE_MPS
 *   [7]      yaw rate / (15 degrees/s in rad/s)
 *   [8..9]   sin, cos of (waypoint bearing - wind_from)
 *   [10]     min(waypoint range / RANGE_SCALE, 1)
 *   [11]     min(waypoint range / 200 m, 1)
 *   [12..13] sin, cos of (destination bearing - wind_from)
 *   [14]     min(destination range / RANGE_SCALE, 1)
 *   [15..16] water current toward wind_from, and 90 degrees CW of it, / CURRENT_MAX
 *   [17..18] heel / HEEL_SCALE, pitch / PITCH_SCALE (radians)
 *   [19..20] heel rate / HEEL_RATE_SCALE, pitch rate / PITCH_RATE_SCALE (rad/s)
 *   [21]     wave height / WAVE_HEIGHT_SCALE (m)
 *   [22..23] sin, cos of (wave_from - wind_from)
 *   [24..25] sin, cos of wind_from (used only to form the absolute heading)
 *
 * ONNX action[0] = desired heading / pi (absolute). action[1] = desired speed mapped
 * from [0, BNRL_SAILING_SPEED_SCALE_MPS] to [-1, 1]; it is sail trim times the training polar speed at
 * the desired heading, so it is zero-speed in calm wind or inside the no-go zone
 * (|TWA| < 40 degrees).
 * Use the sailing speed scale when decoding a sailing ONNX action.
 */
#define BNRL_SAILING_SCHEMA_VERSION 2
#define BNRL_SAILING_OBS_WAYPOINT_OFFSET 8
#define BNRL_SAILING_OBS_DEST_OFFSET 12
#define BNRL_SAILING_OBS_WIND_FROM_OFFSET 24
#define BNRL_SAILING_OBS_FLAT_LEN 26
#define BNRL_SAILING_POLICY_FEATURES (BNRL_SAILING_OBS_FLAT_LEN - 2)
#define BNRL_SAILING_NO_GO_DEG 40
#define BNRL_SAILING_HEEL_SCALE 1.0471975511965976
#define BNRL_SAILING_PITCH_SCALE 0.5235987755982988
#define BNRL_SAILING_HEEL_RATE_SCALE 1.0
#define BNRL_SAILING_PITCH_RATE_SCALE 1.0
#define BNRL_SAILING_WAVE_HEIGHT_SCALE 2.0
#define BNRL_SAILING_SPEED_SCALE_MPS 8.0

typedef struct {
    double timestamp_s;
    double heading_rad;
    double speed_mps;             /* through water */
    double yaw_rate_rps;
    double true_wind_from_rad;
    double true_wind_speed_mps;
    double waypoint_bearing_rad;  /* absolute */
    double waypoint_range_m;
    double dest_bearing_rad;      /* absolute */
    double dest_range_m;
    double current_speed_mps;
    double current_toward_rad;
    double heel_rad;
    double pitch_rad;
    double heel_rate_rps;
    double pitch_rate_rps;
    double wave_height_m;
    double wave_from_rad;
} bnrl_sailing_observation_t;

int bnrl_sailing_observation_to_flat(
    const bnrl_sailing_observation_t* obs,
    float out[BNRL_SAILING_OBS_FLAT_LEN]
);

/*
 * Motorsailing mode shares the sailing observation layout. Use
 * bnrl_sailing_observation_to_flat to pack its observations.
 * ONNX action[0] = desired heading / pi (absolute, 0 = north, +CW).
 * action[1] = desired speed mapped from [0, BNRL_V_MAX_MPS] to [-1, 1].
 * action[2] = motor throttle in [0, 1] (0 = off).
 */
#define BNRL_MOTORSAILING_SCHEMA_VERSION BNRL_SAILING_SCHEMA_VERSION
#define BNRL_MOTORSAILING_OBS_FLAT_LEN BNRL_SAILING_OBS_FLAT_LEN
#define BNRL_MOTORSAILING_ACTION_DIM 3

typedef struct {
    double desired_heading_rad;
    double desired_speed_mps;
    double motor_throttle;
} bnrl_motorsailing_action_t;

int bnrl_motorsailing_action_from_flat(
    bnrl_vessel_state_t* state,
    const float in[BNRL_MOTORSAILING_ACTION_DIM],
    bnrl_motorsailing_action_t* action_out
);

#ifdef __cplusplus
}
#endif

#endif /* BOAT_NAV_RL_INTERFACE_H */
