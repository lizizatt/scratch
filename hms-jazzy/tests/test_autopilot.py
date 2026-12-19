from dataclasses import replace

from hms_jazzy.autopilot import RLHeadingHold, load_weights
from hms_jazzy.config import SimulationConfig
from hms_jazzy.navigation import NavigationSample, heading_error
from hms_jazzy.physics import Simulator


def test_policy_uses_wrapped_heading_and_yaw_rate():
    actor = RLHeadingHold(5, 0.3, load_weights())
    nav = NavigationSample(0, 0, 0, 0, 0, 355, 0, None, 0)
    turning = actor.update(nav, 0.1)
    damping = actor.update(replace(nav, yaw_rate_deg_s=180), 0.1)
    assert turning.port > turning.starboard
    assert damping.port < damping.starboard


def test_policy_acquires_heading_and_moves_in_default_waves():
    sim = Simulator(SimulationConfig())
    target = 60
    actor = RLHeadingHold(target, 0.4, load_weights())
    for _ in range(80):
        sim.step(actor.update(sim.navigation, 0.1), 10)
    assert abs(heading_error(target, sim.truth.heading_deg)) < 10
    assert sim.truth.east_m > 1
