import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

import prepare as P
from eval_parallel import EvalResult
from eval_runner import run_vessel_generalization_eval
from scripts import eval_vessel_generalization


def _result(mission=0.8, success=0.75):
    return EvalResult(metrics={
        "mean_mission_score": mission,
        "nav_score_strict": 0.5,
        "success_rate": success,
        "successful_episodes": round(success * 100),
        "eval_scenarios": 100,
        "collision_rate": 0.1,
        "cpa_unsafe_rate": 0.15,
        "avg_final_goal_range_m": 25.0,
        "mean_speed_mps": 3.5,
        "mean_energy_score": 0.7,
        "directness_score": 0.8,
    }, traces=[])


class TestVesselGeneralizationEval(unittest.TestCase):
    @mock.patch("eval_runner.run_eval")
    def test_named_classes_full_eval_and_seeded_monte_carlo_summary(self, run_eval):
        model = mock.Mock()
        scores = {
            "cargo_ship": (0.6, 0.5),
            "freighter": (0.7, 0.6),
            "nominal_usv": (0.9, 1.0),
            "patrol_craft": (0.85, 0.9),
            "jetski": (0.8, 0.8),
        }
        run_eval.side_effect = [
            *(_result(*scores[name]) for name in P.VESSEL_CLASS_PLANTS),
            _result(0.4, 0.25),
            _result(0.8, 0.75),
        ]

        report = run_vessel_generalization_eval(
            model, "avoid", mc_samples=2, mc_scenarios=12, workers=3, current_enabled=False,
        )

        self.assertEqual(list(report["per_class"]), list(P.VESSEL_CLASS_PLANTS))
        self.assertEqual(report["per_class"]["nominal_usv"], {
            "plant": P.PLANT_NOMINAL,
            "mission_score": 0.9,
            "nav_score_strict": 0.5,
            "success_rate": 1.0,
            "successful_episodes": 100,
            "eval_scenarios": 100,
            "collision_rate": 0.1,
            "cpa_unsafe_rate": 0.15,
            "mean_final_range_m": 25.0,
            "mean_speed_mps": 3.5,
            "energy_score": 0.7,
            "directness_score": 0.8,
        })
        class_calls = [
            mock.call(model, "avoid", eval_plant=P.plant_from_dict(params), current_enabled=False,
                      collect_traces=False, workers=3)
            for params in P.VESSEL_CLASS_PLANTS.values()
        ]
        draws = [P.sample_plant_params(np.random.default_rng(9100 + i)) for i in range(2)]
        mc_calls = [
            mock.call(model, "avoid", max_scenarios=12, sample_seed=8100 + i,
                      eval_plant=plant, current_enabled=False, collect_traces=False, workers=3)
            for i, plant in enumerate(draws)
        ]
        self.assertEqual(run_eval.call_args_list, class_calls + mc_calls)
        self.assertEqual(report["nominal_mission_score"], 0.9)
        self.assertEqual(report["nominal_success_rate"], 1.0)
        self.assertEqual(report["mean_class_mission_score"], 0.77)
        self.assertEqual(report["mean_class_success_rate"], 0.76)
        self.assertEqual(report["worst_class"], {"name": "cargo_ship", "mission_score": 0.6, "success_rate": 0.5})
        self.assertEqual(report["robustness_gap_mission_score"], 0.13)
        self.assertEqual(report["robustness_gap_success_rate"], 0.24)
        self.assertEqual(report["monte_carlo"], {
            "samples": 2,
            "scenarios_per_sample": 12,
            "mean_mission_score": 0.6,
            "std_mission_score": 0.2,
            "p10_mission_score": 0.44,
            "mean_success_rate": 0.5,
            "std_success_rate": 0.25,
            "p10_success_rate": 0.3,
            "min_success_rate": 0.25,
            "draws": [
                {"plant": draws[0].to_dict(), "mission_score": 0.4, "success_rate": 0.25},
                {"plant": draws[1].to_dict(), "mission_score": 0.8, "success_rate": 0.75},
            ],
        })
        self.assertEqual(report["tail_risk"], {
            "p10_mission_score": 0.44,
            "p10_success_rate": 0.3,
            "worst_class_name": "cargo_ship",
            "worst_class_mission_score": 0.6,
            "worst_class_success_rate": 0.5,
        })
        json.dumps(report, allow_nan=False)

    @mock.patch("eval_runner.run_eval", return_value=_result())
    def test_zero_monte_carlo_samples_only_runs_named_classes(self, run_eval):
        report = run_vessel_generalization_eval(mock.Mock(), mc_samples=0)
        self.assertEqual(run_eval.call_count, len(P.VESSEL_CLASS_PLANTS))
        self.assertEqual(run_eval.call_args.args[1], "navigate")
        self.assertEqual(report["monte_carlo"]["draws"], [])
        self.assertIsNone(report["monte_carlo"]["min_success_rate"])
        self.assertIsNone(report["tail_risk"]["p10_success_rate"])
        json.dumps(report, allow_nan=False)

    @mock.patch("eval_runner.run_eval")
    def test_invalid_monte_carlo_counts_fail_before_rollouts(self, run_eval):
        with self.assertRaisesRegex(ValueError, "mc_samples"):
            run_vessel_generalization_eval(mock.Mock(), mc_samples=-1)
        with self.assertRaisesRegex(ValueError, "mc_scenarios"):
            run_vessel_generalization_eval(mock.Mock(), mc_scenarios=0)
        run_eval.assert_not_called()

    @mock.patch("eval_runner.run_eval", return_value=_result())
    @mock.patch.object(eval_vessel_generalization.PPO, "load")
    def test_cli_loads_checkpoint_and_writes_report(self, load, run_eval):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            args = ["eval_vessel_generalization.py", "run", "--mode", "all", "--mc-samples",
                    "0", "--mc-scenarios", "12", "--workers", "2"]
            stdout = io.StringIO()
            with mock.patch.object(P, "RUNS_DIR", Path(tmp)), mock.patch.object(sys, "argv", args):
                with redirect_stdout(stdout):
                    eval_vessel_generalization.main()
            report = json.loads((run_dir / "vessel_generalization.json").read_text(encoding="utf-8"))

        load.assert_called_once_with(str(run_dir / "model"), device="cpu")
        self.assertEqual(run_eval.call_count, len(P.VESSEL_CLASS_PLANTS))
        self.assertEqual(run_eval.call_args.args, (load.return_value, "all"))
        self.assertEqual(run_eval.call_args.kwargs["workers"], 2)
        self.assertEqual(report["monte_carlo"]["scenarios_per_sample"], 12)
        self.assertIn("cargo_ship", stdout.getvalue())
        self.assertIn("75.00%", stdout.getvalue())

    @mock.patch("eval_runner.run_eval", return_value=_result())
    @mock.patch.object(eval_vessel_generalization.PPO, "load")
    def test_cli_infers_mode_and_current_with_no_explicit_mode(self, load, run_eval):
        cases = [
            (None, [], "navigate", None),
            ({"mode": "avoid", "current_enabled": False}, [], "avoid", False),
            ({"mode": "avoid", "current_enabled": True}, ["--mode", "all"], "all", True),
        ]
        for saved, options, mode, current_enabled in cases:
            with self.subTest(saved=saved, options=options), tempfile.TemporaryDirectory() as tmp:
                run_dir = Path(tmp) / "run"
                run_dir.mkdir()
                if saved is not None:
                    (run_dir / "metrics.json").write_text(json.dumps(saved), encoding="utf-8")
                args = ["eval_vessel_generalization.py", "run", "--mc-samples", "0", *options]
                run_eval.reset_mock()
                with mock.patch.object(P, "RUNS_DIR", Path(tmp)), mock.patch.object(sys, "argv", args):
                    with redirect_stdout(io.StringIO()):
                        eval_vessel_generalization.main()
                self.assertEqual(run_eval.call_count, len(P.VESSEL_CLASS_PLANTS))
                self.assertEqual(run_eval.call_args.args, (load.return_value, mode))
                self.assertIs(run_eval.call_args.kwargs["current_enabled"], current_enabled)
