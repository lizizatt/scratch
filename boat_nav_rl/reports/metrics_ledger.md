# Boat navigation metrics ledger

| Stage | Run ID | Held-out cases (multi-leg) | Mission score | Success | Collision / CPA unsafe | Mean final range | Mean speed | Energy | Directness |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 — Nominal baseline | `20261225_084415` | 206 (69) | 0.0502 | 2/206 (0.97%) | 0% / 0% | 1360.34 m | 2.443 m/s | 0.7334 | 0.4907 |
| 1 — Goal-relative + multi-leg | `20261225_094448` | 206 (69) | 0.7353 | 120/206 (58.25%) | 0% / 0% | 54.39 m | 4.516 m/s | 0.4595 | 0.2912 |
| 1 — Same, `approach_slow` = 0 | `20261225_101301` | 206 (69) | 0.8749 | 201/206 (97.57%) | 0% / 0% | 22.52 m | 5.405 m/s | 0.3588 | 0.6200 |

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

The [JSON ledger](metrics_ledger.json) reserves `vessel_generalization` for Stage 2 per-class scores, robustness gap, and tail risk; `sailing` for Stage 3 VMG and upwind metrics; and `colregs` for Stage 4 compliance scores.
