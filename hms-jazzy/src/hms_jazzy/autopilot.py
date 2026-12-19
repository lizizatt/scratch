"""Sensor-only inference for the learned twin-thruster heading policy."""

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files

from .navigation import NavigationSample, ThrusterCommand, heading_error


@lru_cache(maxsize=1)
def load_weights() -> tuple[float, float]:
    model = json.loads(files("hms_jazzy").joinpath("heading_policy.json").read_text("utf-8"))
    weights = tuple(model["weights"])
    if model["version"] != 1 or len(weights) != 2 or not all(
        math.isfinite(value) and value > 0 for value in weights
    ):
        raise ValueError("invalid RL heading policy")
    return weights


@dataclass(frozen=True)
class RLHeadingHold:
    heading_deg: float
    throttle: float
    weights: tuple[float, float]

    def __post_init__(self) -> None:
        if not math.isfinite(self.heading_deg) or not -1 <= self.throttle <= 1:
            raise ValueError("invalid RL heading or throttle")

    def update(self, navigation: NavigationSample, dt_s: float) -> ThrusterCommand:
        error = heading_error(self.heading_deg, navigation.heading_deg)
        yaw = navigation.yaw_rate_deg_s
        steer, damp = self.weights
        turn = math.tanh((steer * error - damp * yaw) / 45.0)
        surge = max(-1 + abs(turn), min(1 - abs(turn), self.throttle))
        return ThrusterCommand(surge + turn, surge - turn)
