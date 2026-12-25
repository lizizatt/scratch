# Boat navigation metrics ledger

| Stage | Run ID | Held-out cases (multi-leg) | Mission score | Success | Collision / CPA unsafe | Mean final range | Mean speed | Energy | Directness |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 — Nominal baseline | `20261225_084415` | 206 (69) | 0.0502 | 2/206 (0.97%) | 0% / 0% | 1360.34 m | 2.443 m/s | 0.7334 | 0.4907 |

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

The [JSON ledger](metrics_ledger.json) reserves `vessel_generalization` for Stage 2 per-class scores, robustness gap, and tail risk; `sailing` for Stage 3 VMG and upwind metrics; and `colregs` for Stage 4 compliance scores.
