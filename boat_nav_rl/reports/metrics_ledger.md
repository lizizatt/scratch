# Boat navigation metrics ledger

| Stage | Run ID | Held-out cases (multi-leg) | Mission score | Success | Collision / CPA unsafe | Mean final range | Mean speed | Energy | Directness |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 — Nominal baseline | `20261225_084415` | 206 (69) | 0.0502 | 2/206 (0.97%) | 0% / 0% | 1360.34 m | 2.443 m/s | 0.7334 | 0.4907 |
| 1 — Goal-relative + multi-leg | `20261225_094448` | 206 (69) | 0.7353 | 120/206 (58.25%) | 0% / 0% | 54.39 m | 4.516 m/s | 0.4595 | 0.2912 |
| 1 — Same, `approach_slow` = 0 | `20261225_101301` | 206 (69) | 0.8749 | 201/206 (97.57%) | 0% / 0% | 22.52 m | 5.405 m/s | 0.3588 | 0.6200 |
| 2 — Vessel generalization (nominal USV) | `20261225_121828` | 206 (69) | 0.8609 | 202/206 (98.06%) | 0% / 0% | 27.25 m | 5.613 m/s | 0.3275 | 0.6209 |
| 3 — Sailing (see below) | `20261225_125036_sailing` | 155 (15 two-leg) | — | 155/155 (100%) | — | — | — | — | — |

Fresh PPO run on a Tesla T4 with 512 batched CUDA environments, 1,327,616 steps, a 90 s training budget, and 94.0 s elapsed before final evaluation. The fixed 3-DOF nominal plant uses 3 s heading and 4 s speed time constants and a 15°/s yaw-rate cap. No plant jitter, current, or traffic was used. Zero collisions and unsafe CPA events are not evidence of traffic safety. The low success rate is a baseline measurement, not a readiness claim.

Metrics come from the run's `metrics.json` and `eval_traces.json`. Final range is to the **active waypoint at episode end**, which can differ from the destination on incomplete multi-leg missions. CPA unsafe is measured at episode end; directness is the mean of the evaluator's per-episode directness factor.

ONNX Runtime verified finite `(1, 2)` actions from `(1, 89)` schema v6 inputs against deterministic SB3 PPO predictions for all 206 held-out initial observations. Maximum absolute difference: `5.960464477539062e-07`.

To repeat the run from `boat_nav_rl/` after installing CUDA PyTorch and the training dependencies (including `rich` for the progress bar):

```sh
python prepare.py
PLANT_MODEL=3dof VECENV_BACKEND=gpu DYNAMICS_JITTER=0 ROBUST_EVAL_ENABLED=0 CURRENT_ENABLED=0 EVAL_EPISODES=0 EVAL_WORKERS=4 OMP_NUM_THREADS=1 \
  python train.py --mode navigate --device cuda --n-envs 512 --budget 90 --no-dynamics-jitter --notes stage1_nominal_baseline
python scripts/export_onnx.py <run_id>
```

## Goal-relative action and multi-leg training

Both new runs use a heading action relative to the active-waypoint bearing, train on full waypoint missions, and have a 900 s budget on the same hardware, plant and held-out set as the baseline. The exported ONNX graph adds the goal bearing, so it still outputs absolute heading; it matched the PPO policy plus bearing on all 206 initial observations (maximum normalized difference `2.98e-07`).

`20261225_094448` kept the default rewards and stopped just outside the 50 m goal zone in many missions (for example at 58 m, speed 0), consistent with farming the `approach_slow` bonus. `20261225_101301` sets `approach_slow` to 0. Training is unseeded, and a 600 s run with default rewards also reached 201/206, so the default-reward failure is intermittent rather than certain.

The evaluator stops every episode at 330 steps, although multi-leg missions allow up to 630. One of the five failures of `20261225_101301` (`multi_leg_3x_12`) succeeds at step 397 without that cap. The table reports the capped evaluator.

```sh
python prepare.py
PLANT_MODEL=3dof VECENV_BACKEND=gpu DYNAMICS_JITTER=0 ROBUST_EVAL_ENABLED=0 CURRENT_ENABLED=0 EVAL_EPISODES=0 EVAL_WORKERS=4 OMP_NUM_THREADS=1 \
  python train.py --mode navigate --device cuda --n-envs 512 --budget 900 --no-dynamics-jitter --reward-config experiments/stage1_nominal.json --notes stage1_goal_relative_no_approach_slow
python scripts/export_onnx.py <run_id>
```

## Vessel generalization

`20261225_121828` resumed `20261225_120606` on a Tesla T4 with 512 batched CUDA environments and a second 600 s budget. The resumed session recorded 5,833,216 steps in 603.7 s before final evaluation. SB3 resets its step counter on resume, so the two sessions sum to 12,382,208 steps and 1,207.1 s. The policy uses schema v7 (92 floats), including three log-ratio features for the plant. Training samples a shared jetski-to-cargo-ship scale with independent log-space jitter for each 3-DOF plant parameter, and keeps `approach_slow` at 0.

Each fixed plant ran all 206 held-out navigation cases, including 69 multi-leg cases. Current and traffic were disabled; zero collisions and unsafe CPA events are not evidence of traffic safety.

| Vessel class | Heading τ / Speed τ / Yaw cap (s / s / °/s) | Mission score | Strict nav | Success | Collision / CPA unsafe | Mean final range | Mean speed | Energy | Directness |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Cargo ship | 12 / 15 / 3.5 | 0.4609 | 0.2872 | 104/206 (50.49%) | 0% / 0% | 57.93 m | 3.948 m/s | 0.5689 | 0.3475 |
| Freighter | 8 / 10 / 6 | 0.7569 | 0.3987 | 183/206 (88.83%) | 0% / 0% | 32.85 m | 4.855 m/s | 0.4488 | 0.4136 |
| Nominal USV | 3 / 4 / 15 | 0.8609 | 0.3211 | 202/206 (98.06%) | 0% / 0% | 27.25 m | 5.613 m/s | 0.3275 | 0.6209 |
| Patrol craft | 1.5 / 2 / 22 | 0.8663 | 0.2812 | 202/206 (98.06%) | 0% / 0% | 22.47 m | 5.846 m/s | 0.2868 | 0.6478 |
| Jetski | 0.6 / 0.8 / 45 | 0.8383 | 0.2773 | 200/206 (97.09%) | 0% / 0% | 22.54 m | 5.874 m/s | 0.2856 | 0.5209 |

The class mean was 0.7567 mission score and 86.51% success. The robustness gap (nominal minus class mean) was +0.1042 mission score and +11.55 percentage points (pp) success. Cargo ship remained the weakest class (0.4609 mission score, 50.49% success), up from 39.32% success before the resume.

Monte Carlo evaluation used 10 seeded plant draws × 40 held-out cases per draw. Mission score mean / SD / p10 were 0.7961 / 0.1382 / 0.7558. Success mean / SD / p10 were 91.50% / 18.10 pp / 87.00%. The minimum draw reached 37.50% success; the p10 does not capture that outlier. Per-draw results are in the [JSON ledger](metrics_ledger.json).

ONNX Runtime 1.32.0 verified finite `(1, 2)` actions from `(1, 92)` schema v7 inputs against deterministic SB3 PPO plus the active-waypoint bearing. Verification covered all 206 held-out initial observations for each of the five plants (1,030 inputs; 69 distinct waypoint/destination cases per plant). The maximum absolute difference was `6.556510925292969e-07`.

To repeat from `boat_nav_rl/`, replace `parent_run_id` and `run_id` with the IDs printed by the fresh and resumed training commands, respectively. Training is unseeded.

```sh
.venv/bin/python prepare.py
PLANT_MODEL=3dof VECENV_BACKEND=gpu DYNAMICS_JITTER=1 ROBUST_EVAL_ENABLED=0 CURRENT_ENABLED=0 EVAL_EPISODES=0 EVAL_WORKERS=4 OMP_NUM_THREADS=1 \
  .venv/bin/python train.py --mode navigate --device cuda --n-envs 512 --budget 600 --dynamics-jitter --reward-config experiments/stage1_nominal.json --notes stage2_vessel_generalization_v7
parent_run_id=20261225_120606
PLANT_MODEL=3dof VECENV_BACKEND=gpu DYNAMICS_JITTER=1 ROBUST_EVAL_ENABLED=0 CURRENT_ENABLED=0 EVAL_EPISODES=0 EVAL_WORKERS=4 OMP_NUM_THREADS=1 \
  .venv/bin/python train.py --mode navigate --device cuda --n-envs 512 --budget 600 --dynamics-jitter --reward-config experiments/stage1_nominal.json --resume "$parent_run_id" --notes stage2_vessel_generalization_v7_resumed
run_id=20261225_121828
OMP_NUM_THREADS=1 .venv/bin/python scripts/eval_vessel_generalization.py "$run_id" --workers 4
.venv/bin/python scripts/export_onnx.py "$run_id"
```

To check the export against the checkpoint:

```sh
OMP_NUM_THREADS=1 .venv/bin/python - "$run_id" <<'PY'
import json
import math
import sys
import numpy as np
import onnxruntime as ort
from stable_baselines3 import PPO
import prepare as P
from env import BoatNavEnv
from scenario_seeds import eval_seeds_for_mode

run_dir = P.RUNS_DIR / sys.argv[1]
meta = json.loads((run_dir / "policy.metadata.json").read_text())
assert (meta["obs_schema_version"], meta["obs_dim"], meta["action_dim"]) == (7, 92, 2)
session = ort.InferenceSession(str(run_dir / "policy.onnx"), providers=["CPUExecutionProvider"])
model = PPO.load(str(run_dir / "model"), device="cpu")
scenarios = eval_seeds_for_mode("navigate")
assert len(scenarios) == 206 and len(P.VESSEL_CLASS_PLANTS) == 5
max_diff = 0.0
for params in P.VESSEL_CLASS_PLANTS.values():
    env = BoatNavEnv(mode="navigate", training_randomize=False, current_enabled=False,
                     nominal_plant=P.plant_from_dict(params))
    for scenario in scenarios:
        obs, _ = env.reset(seed=scenario.seed, options={"scenario": scenario})
        row = obs.reshape(1, 92)
        action, _ = model.predict(row, deterministic=True)
        bearing = math.atan2(obs[P.OBS_GOAL_OFFSET], obs[P.OBS_GOAL_OFFSET + 1])
        heading, _ = P.action_to_command(action[0], bearing)
        expected = [[heading / math.pi, float(action[0, 1])]]
        actual, = session.run(["action"], {"obs": row})
        assert actual.shape == (1, 2) and np.isfinite(actual).all()
        np.testing.assert_allclose(actual, expected, atol=1e-6, rtol=0)
        max_diff = max(max_diff, float(np.abs(actual - expected).max()))
    env.close()
print(f"ONNX Runtime {ort.__version__}: {len(scenarios) * len(P.VESSEL_CLASS_PLANTS)} inputs, max abs diff {max_diff}")
PY
```

## Sailing

`20261225_125036_sailing` is a fresh PPO run of the sailing mode on a Tesla T4: 2048 batched CUDA environments, 18,483,200 steps in 601.5 s (torch 2.16.0+cu132), training seed 0. It uses its own observation layout (sailing schema v1, 19 floats) and action (heading offset from the waypoint bearing, sail trim). The powered-boat schema v7 and its results above are unaffected.

The boat follows a polar table (true wind 4–12 m/s, no boat speed inside ±40° of the wind), loses way gradually in the no-go zone, loses 15% of its speed on a gybe, and drifts with a current of up to 0.5 m/s in training. There is no leeway, traffic, gusting or wind shift, and the polar is a generic placeholder rather than a measured hull.

The held-out set has 155 fixed cases: single legs of 300 and 600 m at several angles to the wind and 4, 6, 8, 10 and 12 m/s, plus 15 windward-leeward courses. Success means coming within 50 m of the final mark within 900 s.

| Point of sail | Cases | Success | Course VMG (m/s) | VMG efficiency | Upwind VMG (m/s) / efficiency | Downwind VMG (m/s) / efficiency | Tacks / gybes per episode |
|---|---:|---:|---:|---:|---:|---:|---:|
| Upwind (mark 0–30° off the wind) | 50 | 100.0% | 2.03 | 0.939 | 1.88 / 0.937 | — | 2.12 / 0.04 |
| Close reach (60°) | 20 | 100.0% | 3.20 | 0.950 | — | — | 0.30 / 0.05 |
| Beam reach (90°) | 20 | 100.0% | 3.51 | 0.914 | — | — | 0.35 / 0.30 |
| Broad reach (135°) | 20 | 100.0% | 3.50 | 0.935 | — | — | 0.15 / 0.30 |
| Downwind (165–180°) | 30 | 100.0% | 2.84 | 0.948 | — | 2.79 / 0.953 | 0.03 / 1.47 |
| Windward-leeward (2 legs) | 15 | 100.0% | 2.17 | 0.927 | 1.88 / 0.937 | 2.75 / 0.941 | 2.40 / 1.53 |
| All | 155 | 100.0% | 2.73 | 0.937 | 1.89 / 0.937 | 2.73 / 0.956 | 1.03 / 0.53 |

*Course VMG* is course length divided by elapsed time. *VMG efficiency* is the polar-optimal time (instant tacks, no current) divided by the achieved time, 0 on failure. *Upwind / downwind VMG* is through-water speed made good toward or away from the wind while the mark is within 40° of dead upwind or 20° of dead downwind; efficiency compares it with the polar's best. Boat momentum can push a short sample slightly above 1.

| Controller | Success (all / upwind) | VMG efficiency (all / upwind) | Downwind-case VMG efficiency | Windward-leeward VMG efficiency |
|---|---:|---:|---:|---:|
| PPO | 100.0% / 100.0% | 0.937 / 0.939 | 0.948 | 0.927 |
| PPO, 0.4 m/s current | 100.0% / 100.0% | 0.934 / 0.947 | 0.938 | 0.914 |
| Scripted layline | 100.0% / 100.0% | 0.920 / 0.912 | 0.925 | 0.895 |
| Point at mark | 58.1% / 0.0% | 0.537 / 0.000 | 0.910 | 0.000 |

Both scripted controllers sail at full trim. The layline baseline (45° upwind, 150° downwind) also completes every case, so the learned policy's margin over hand-written rules is small.

ONNX Runtime 1.32.0 matched the PPO policy on 27,900 observations sampled every 10 s along the held-out trajectories, with and without current (maximum difference `1.43e-06`). The exported graph outputs absolute `heading/π` and a speed setpoint (trim × polar speed at that heading). Sailing checkpoints are saved as `sailing_model.zip` so the powered-boat UI does not load them.

```sh
OMP_NUM_THREADS=1 .venv/bin/python train.py --mode sailing --device cuda --n-envs 2048 --budget 600 --notes stage3-sailing-t4
run_id=<run_id printed by training>
.venv/bin/python -m scripts.export_onnx "$run_id"
```

Training also writes the evaluation above to `runs/<run_id>/sailing_metrics.json`.

The [JSON ledger](metrics_ledger.json) holds the full per-category sailing metrics under `sailing` and reserves `colregs` for Stage 4 compliance scores.
