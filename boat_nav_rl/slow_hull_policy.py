"""PPO policy head for adapting slow hulls without changing the reference on other plants."""

import math

import torch
from stable_baselines3.common.policies import ActorCriticPolicy
from stable_baselines3.common.torch_layers import MlpExtractor, create_mlp
from torch import nn

import prepare as P

_FREIGHTER_LOG_YAW = math.log(P.PLANT_FREIGHTER["max_yaw_rate_deg_s"] / 15.0) / 2.0
_CARGO_LOG_YAW = math.log(P.PLANT_CARGO_SHIP["max_yaw_rate_deg_s"] / 15.0) / 2.0


class _SlowHullActionHead(nn.Module):
    def __init__(self, arch, activation, refine_jitter, freeze_adapted):
        super().__init__()
        self.reference = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))
        self.adapted = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))
        self.reference.requires_grad_(False)
        if freeze_adapted:
            self.adapted.requires_grad_(False)
        self.jitter = None
        if refine_jitter:
            self.jitter = nn.Sequential(*create_mlp(P.OBS_DIM, 2, arch, activation))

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
        return action


class SlowHullPolicy(ActorCriticPolicy):
    def __init__(self, *args, refine_jitter=False, freeze_adapted=None, **kwargs):
        self.refine_jitter = refine_jitter
        self.freeze_adapted = refine_jitter if freeze_adapted is None else freeze_adapted
        super().__init__(*args, **kwargs)

    def _get_constructor_parameters(self):
        return dict(super()._get_constructor_parameters(), refine_jitter=self.refine_jitter,
                    freeze_adapted=self.freeze_adapted)

    def _build_mlp_extractor(self):
        self.mlp_extractor = MlpExtractor(
            self.features_dim, {"pi": [], "vf": self.net_arch["vf"]}, self.activation_fn, device=self.device,
        )

    def _build(self, lr_schedule):
        super()._build(lr_schedule)
        self.action_net = _SlowHullActionHead(
            self.net_arch["pi"], self.activation_fn, self.refine_jitter, self.freeze_adapted,
        )
        self.optimizer = self.optimizer_class(
            (p for p in self.parameters() if p.requires_grad), lr=lr_schedule(1), **self.optimizer_kwargs,
        )

    def initialize_from(self, reference, adapted=None):
        if self.refine_jitter:
            self.action_net.reference.load_state_dict(reference.action_net.reference.state_dict())
            self.action_net.adapted.load_state_dict(reference.action_net.adapted.state_dict())
            self.action_net.jitter.load_state_dict(reference.action_net.adapted.state_dict())
        else:
            actor = nn.Sequential(*reference.mlp_extractor.policy_net, reference.action_net)
            self.action_net.reference.load_state_dict(actor.state_dict())
            if adapted is not None:
                actor = nn.Sequential(*adapted.mlp_extractor.policy_net, adapted.action_net)
            self.action_net.adapted.load_state_dict(actor.state_dict())
        self.mlp_extractor.value_net.load_state_dict(reference.mlp_extractor.value_net.state_dict())
        self.value_net.load_state_dict(reference.value_net.state_dict())
        with torch.no_grad():
            self.log_std.copy_(reference.log_std)
