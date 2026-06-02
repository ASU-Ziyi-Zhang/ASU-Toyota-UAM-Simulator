import unittest

from uam_sim.config import default_config, validate_config
from uam_sim.engine import run_simulation
from uam_sim.n_sweep_metrics import (
    RSRP_C2_BAD_DBM,
    RSRP_C2_GOOD_DBM,
    clipped_linear_quality,
    detailed_link_trace,
    load_quality,
    rsrp_quality,
    summarize_new_metrics,
    traffic_rates_bps,
)
from scripts.n_sweep_interactive_server import _html_page
from scripts.n_sweep_new_metrics import _make_config, build_arg_parser


class NSweepMetricsTests(unittest.TestCase):
    def test_n_sweep_defaults_and_app_rate_config(self):
        args = build_arg_parser().parse_args([])
        self.assertEqual(args.speed_min, 15.0)
        self.assertEqual(args.expected_hwtl_percent, 5.0)
        self.assertEqual(args.app_rate_mbps, 6.0)

        cfg = _make_config(args, num_uams=3, seed=42)
        self.assertEqual(cfg["traffic"]["c2_telemetry_hwtl_bps"], 6_000_000.0)
        self.assertEqual(cfg["traffic"]["hwtl_rate_bps"], 6_000_000.0)

        args = build_arg_parser().parse_args(["--app-rate-mbps", "10"])
        cfg = _make_config(args, num_uams=3, seed=42)
        self.assertEqual(cfg["traffic"]["c2_telemetry_hwtl_bps"], 10_000_000.0)
        self.assertEqual(cfg["traffic"]["hwtl_rate_bps"], 10_000_000.0)

    def test_interactive_page_contains_sensitivity_controls(self):
        page = _html_page()
        self.assertIn("Sensitivity Analysis", page)
        self.assertIn("Application Traffic Rate (Mbps / HWTL UAM)", page)
        self.assertIn("/api/sensitivity", page)

    def test_quality_functions_are_monotonic(self):
        self.assertLess(clipped_linear_quality(-80, -90, -60), clipped_linear_quality(-65, -90, -60))
        self.assertGreater(load_quality(0.2), load_quality(0.8))
        self.assertEqual(load_quality(0.0), 1.0)
        self.assertEqual(load_quality(0.5), 0.5)
        self.assertEqual(load_quality(1.0), 0.0)
        self.assertEqual(load_quality(1.2), 0.0)
        self.assertEqual(rsrp_quality(RSRP_C2_BAD_DBM), 0.0)
        self.assertEqual(rsrp_quality(-85.0), 0.5)
        self.assertEqual(rsrp_quality(RSRP_C2_GOOD_DBM), 1.0)
        self.assertEqual(rsrp_quality(-120.0), 0.0)
        self.assertEqual(rsrp_quality(-60.0), 1.0)

    def test_split_mapping_keeps_app_out_of_c2_utilization(self):
        cfg = default_config()
        cfg["experiment_mode"] = "communication_primary"
        cfg["constraints"]["enable_density_validation"] = False
        cfg["constraints"]["enable_separation_constraint"] = False
        cfg["simulation"]["t_end"] = 20.0
        cfg["simulation"]["random_seed"] = 42
        cfg["uams"]["num_uams"] = 25
        cfg["mode_switch"]["lambda_per_hour"] = 10.0
        validate_config(cfg)

        result = run_simulation(cfg)
        c2_only = summarize_new_metrics(
            result,
            resource_mapping="c2_only",
            c2_capacity_mbps=30,
            app_capacity_mbps=50,
        )
        split = summarize_new_metrics(
            result,
            resource_mapping="split_c2_app",
            c2_capacity_mbps=30,
            app_capacity_mbps=50,
        )
        joint = summarize_new_metrics(
            result,
            resource_mapping="joint_c2_app_on_c2",
            c2_capacity_mbps=30,
            app_capacity_mbps=50,
        )

        self.assertIn("avg_rtt_ms", split)
        self.assertIn("p95_rtt_ms", split)
        self.assertIn("max_rtt_ms", split)
        self.assertIn("drop_rate", split)
        self.assertIn("total_msgs_dropped", split)
        self.assertIn("total_msgs_processed", split)
        self.assertAlmostEqual(
            c2_only["c2_utilization_mean"],
            split["c2_utilization_mean"],
            places=9,
        )
        self.assertGreaterEqual(joint["c2_utilization_mean"], split["c2_utilization_mean"])

        load_limited = summarize_new_metrics(
            result,
            resource_mapping="split_c2_app",
            c2_capacity_mbps=30,
            app_capacity_mbps=50,
            rsrp_c2_fail_dbm=-1000,
            rsrp_c2_good_dbm=-999,
        )
        self.assertAlmostEqual(load_limited["Q_C2_p05"], load_limited["q_load_c2_p05"])

        joint_limited = summarize_new_metrics(
            result,
            resource_mapping="joint_c2_app_on_c2",
            c2_capacity_mbps=5,
            app_capacity_mbps=50,
        )
        split_limited = summarize_new_metrics(
            result,
            resource_mapping="split_c2_app",
            c2_capacity_mbps=5,
            app_capacity_mbps=50,
        )
        self.assertLessEqual(joint_limited["Q_C2_p05"], split_limited["Q_C2_p05"])

    def test_c2_demand_increases_with_n(self):
        rates = traffic_rates_bps(default_config())
        demand_25 = 25 * rates["c2_rate_bps"]
        demand_50 = 50 * rates["c2_rate_bps"]
        self.assertGreater(demand_50, demand_25)

    def test_detailed_trace_has_frequency_ordering(self):
        cfg = default_config()
        cfg["experiment_mode"] = "communication_primary"
        cfg["constraints"]["enable_density_validation"] = False
        cfg["constraints"]["enable_separation_constraint"] = False
        cfg["simulation"]["t_end"] = 10.0
        cfg["simulation"]["random_seed"] = 42
        cfg["uams"]["num_uams"] = 5
        validate_config(cfg)

        result = run_simulation(cfg)
        trace = detailed_link_trace(result)
        self.assertTrue(trace)
        sample = trace[0]
        self.assertGreater(sample["path_loss_5ghz_db"], sample["path_loss_3p6ghz_db"])
        self.assertLess(sample["rsrp_5ghz_dbm"], sample["rsrp_3p6ghz_dbm"])
        self.assertIn("position_m", sample)
        self.assertIn("velocity_mps", sample)


if __name__ == "__main__":
    unittest.main()
