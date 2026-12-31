"""PPO policy head for adapting slow hulls without changing the reference on other plants."""

import math

import torch
from stable_baselines3.common.policies import ActorCriticPolicy
from stable_baselines3.common.torch_layers import MlpExtractor, create_mlp
from torch import nn

import prepare as P

_FREIGHTER_LOG_YAW = math.log(P.PLANT_FREIGHTER["max_yaw_rate_deg_s"] / 15.0) / 2.0
_CARGO_LOG_YAW = math.log(P.PLANT_CARGO_SHIP["max_yaw_rate_deg_s"] / 15.0) / 2.0
_NOMINAL_LOG_YAW = 0.0


class _SlowHullActionHead(nn.Module):
    def __init__(self, arch, activation, refine_jitter, freeze_adapted, refine_freighter, arrival_assist):
        super().__init__()
        self.arrival_assist = arrival_assist
        self.reference = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))
        self.adapted = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))
        self.reference.requires_grad_(False)
        if freeze_adapted:
            self.adapted.requires_grad_(False)
        self.jitter = None
        if refine_jitter:
            self.jitter = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))
        self.freighter = None
        if refine_freighter:
            self.freighter = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))

    def _assist_approach(self, obs, action, log_yaw):
        goal = P.OBS_GOAL_OFFSET
        distance = obs[:, goal + 2] * P.RANGE_SCALE_M
        heading = obs[:, 0] * math.pi
        alignment = (heading.sin() * obs[:, goal] + heading.cos() * obs[:, goal + 1]).clamp(0, 1)
        slow_weight = ((_NOMINAL_LOG_YAW - log_yaw[:, 0]) / 0.20).clamp(0, 1)
        clear = (obs[:, P.OBS_MASK_OFFSET:goal] == 0).all(dim=1)
        enabled = (
            (slow_weight > 0) & clear & (obs[:, P.OBS_HAS_GOAL_OFFSET] > 0.5)
            & (distance >= P.GOAL_SUCCESS_RANGE_M)
        )
        target_speed = ((distance - 27.0) * 0.085).clamp(0, 5)
        speed_floor = target_speed * slow_weight * alignment
        speed_span = P.V_MAX_MPS - P.V_MIN_MPS
        speed = P.V_MIN_MPS + (action[:, 1] + 1.0) * (0.5 * speed_span)
        turn = (target_speed - speed).clamp(0, 1) * slow_weight * ((distance - 29.0) / 12.0).clamp(0, 1)
        speed_action_floor = 2.0 * (speed_floor - P.V_MIN_MPS) / speed_span - 1.0
        assisted = torch.stack((action[:, 0] * (1 - turn), torch.maximum(action[:, 1], speed_action_floor)), dim=1)
        return torch.where(enabled[:, None], assisted, action)

    def forward(self, obs):
        log_yaw = obs[:, P.OBS_PLANT_OFFSET + 2 : P.OBS_PLANT_OFFSET + 3]
        blend = ((_FREIGHTER_LOG_YAW - log_yaw) / (_FREIGHTER_LOG_YAW - _CARGO_LOG_YAW)).clamp(0, 1)
        blend = torch.where(log_yaw <= _CARGO_LOG_YAW, torch.ones_like(blend), blend)
        strength = 1 - (1 - blend).pow(3)
        reference = self.reference(obs)
        adapted = self.adapted(obs)
        action = reference + strength * (adapted - reference)
        if self.jitter is not None:
            action = action + (4 * blend * (1 - blend)) * (self.jitter(obs) - adapted)
        if self.freighter is not None:
            approach = ((_NOMINAL_LOG_YAW - log_yaw) / (_NOMINAL_LOG_YAW - _FREIGHTER_LOG_YAW)).clamp(0, 1)
            weight = approach * (1 - blend)
            weight = weight.square() * (3 - 2 * weight)
            action = action + weight * (self.freighter(obs) - reference)
            action = torch.where(log_yaw >= _NOMINAL_LOG_YAW, reference, action)
        if self.arrival_assist:
            action = self._assist_approach(obs, action, log_yaw)
        return action


class SlowHullPolicy(ActorCriticPolicy):
    def __init__(
        self, *args, refine_jitter=False, freeze_adapted=None, refine_freighter=False, arrival_assist=False, **kwargs,
    ):
        self.refine_jitter = refine_jitter
        self.refine_freighter = refine_freighter
        self.arrival_assist = arrival_assist
        self.freeze_adapted = refine_jitter if freeze_adapted is None else freeze_adapted
        super().__init__(*args, **kwargs)

    def _get_constructor_parameters(self):
        return dict(super()._get_constructor_parameters(), refine_jitter=self.refine_jitter,
                    freeze_adapted=self.freeze_adapted, refine_freighter=self.refine_freighter,
                    arrival_assist=self.arrival_assist)

    def _build_mlp_extractor(self):
        self.mlp_extractor = MlpExtractor(
            self.features_dim, {"pi": [], "vf": self.net_arch["vf"]}, self.activation_fn, device=self.device,
        )

    def _build(self, lr_schedule):
        super()._build(lr_schedule)
        self.action_net = _SlowHullActionHead(
            self.net_arch["pi"], self.activation_fn, self.refine_jitter, self.freeze_adapted,
            self.refine_freighter, self.arrival_assist,
        )
        self.optimizer = self.optimizer_class(
            (p for p in self.parameters() if p.requires_grad), lr=lr_schedule(1), **self.optimizer_kwargs,
        )

    def initialize_from(self, reference, adapted=None):
        if self.refine_jitter:
            self.action_net.reference.load_state_dict(reference.action_net.reference.state_dict())
            self.action_net.adapted.load_state_dict(reference.action_net.adapted.state_dict())
            jitter = reference.action_net.jitter
            if jitter is None:
                jitter = reference.action_net.adapted
            self.action_net.jitter.load_state_dict(jitter.state_dict())
        else:
            actor = nn.Sequential(*reference.mlp_extractor.policy_net, reference.action_net)
            self.action_net.reference.load_state_dict(actor.state_dict())
            if adapted is not None:
                actor = nn.Sequential(*adapted.mlp_extractor.policy_net, adapted.action_net)
            self.action_net.adapted.load_state_dict(actor.state_dict())
        if self.action_net.freighter is not None:
            freighter = getattr(reference.action_net, "freighter", None)
            if freighter is None:
                freighter = self.action_net.reference
            self.action_net.freighter.load_state_dict(freighter.state_dict())
        self.mlp_extractor.value_net.load_state_dict(reference.mlp_extractor.value_net.state_dict())
        self.value_net.load_state_dict(reference.value_net.state_dict())
        with torch.no_grad():
            self.log_std.copy_(reference.log_std)
