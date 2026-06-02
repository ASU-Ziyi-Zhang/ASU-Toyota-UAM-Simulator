#!/usr/bin/env python3
"""Generate N-sweep diagnostic curves for the new communication metrics."""

from __future__ import annotations

import argparse
import csv
import html
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from uam_sim.config import default_config, validate_config  # noqa: E402
from uam_sim.engine import run_simulation  # noqa: E402
from uam_sim.n_sweep_metrics import (  # noqa: E402
    RESOURCE_MAPPINGS,
    RSRP_C2_BAD_DBM,
    RSRP_C2_GOOD_DBM,
    summarize_new_metrics,
)


DEFAULT_OUTPUT_DIR = (
    REPO_ROOT
    / "plans"
    / "uam_simulator_revision_2026_05_31"
    / "08_n_sweep_new_metrics"
)

RESULT_FIELDS = [
    "num_uams",
    "resource_mapping",
    "seed",
    "duration_s",
    "c2_capacity_mbps",
    "app_capacity_mbps",
    "density_uams_per_km_lane",
    "path_loss_5ghz_p05",
    "path_loss_5ghz_median",
    "path_loss_5ghz_p95",
    "rsrp_5ghz_p05",
    "rsrp_5ghz_median",
    "rsrp_5ghz_p95",
    "path_loss_3p6ghz_p05",
    "path_loss_3p6ghz_median",
    "path_loss_3p6ghz_p95",
    "rsrp_3p6ghz_p05",
    "rsrp_3p6ghz_median",
    "rsrp_3p6ghz_p95",
    "c2_utilization_mean",
    "c2_utilization_p95",
    "c2_utilization_max",
    "app_utilization_mean",
    "app_utilization_p95",
    "app_utilization_max",
    "q_rsrp_c2_p05",
    "q_rsrp_c2_median",
    "q_load_c2_p05",
    "q_load_c2_median",
    "Q_C2_p05",
    "Q_C2_median",
    "mean_total_c2_demand_mbps",
    "mean_total_app_demand_mbps",
    "avg_rtt_ms",
    "p95_rtt_ms",
    "max_rtt_ms",
    "drop_rate",
    "total_msgs_dropped",
    "total_msgs_processed",
    "min_separation_time_s",
    "mean_min_separation_time_s",
    "total_separation_violations",
    "min_soc",
    "mean_final_soc",
]


def _parse_ints(value: str) -> list[int]:
    return [int(item.strip()) for item in value.split(",") if item.strip()]


def _parse_mappings(value: str) -> list[str]:
    mappings = [item.strip() for item in value.split(",") if item.strip()]
    unknown = [item for item in mappings if item not in RESOURCE_MAPPINGS]
    if unknown:
        raise ValueError(f"Unknown resource mappings: {unknown}")
    return mappings


def _lambda_per_hour_from_hwtl_percent(expected_hwtl_percent: float, mean_duration_s: float) -> float:
    """Convert desired steady-state HWTL fraction into HOTL->HWTL switch rate.

    For alternating HOTL waiting time Exp(lambda) and HWTL duration D:
        fraction = D / (1/lambda + D) = lambda*D / (1 + lambda*D)
    """
    fraction = max(0.0, min(0.999999, float(expected_hwtl_percent) / 100.0))
    if fraction <= 0.0:
        return 0.0
    duration = max(float(mean_duration_s), 1e-9)
    return 3600.0 * fraction / (duration * (1.0 - fraction))


def _apply_base_station_layout(cfg: dict, args: argparse.Namespace) -> None:
    corridor_length = float(cfg["corridors"][0]["length_m"])
    num_bs = int(args.num_bs)
    spacing = float(args.bs_spacing_m)
    if spacing <= 0.0:
        spacing = corridor_length / (num_bs + 1)
    if spacing * num_bs > corridor_length:
        raise ValueError(
            f"Base-station layout exceeds corridor: num_bs={num_bs}, "
            f"bs_spacing_m={spacing}, corridor_length={corridor_length}."
        )
    base_stations = []
    for i in range(num_bs):
        x = spacing * (i + 1)
        base_stations.append({
            "id": f"BS{i+1:02d}",
            "position": [x, float(args.bs_lateral_offset_m)],
            "coverage_good_radius_m": float(args.coverage_good_m),
            "coverage_degraded_radius_m": float(args.coverage_degraded_m),
            "capacity_bps": 100_000_000,
            "buffer_capacity_msgs": 500,
        })
    cfg["base_stations"] = base_stations


def _make_config(args: argparse.Namespace, num_uams: int, seed: int) -> dict:
    cfg = default_config()
    cfg["scenario_name"] = f"N-sweep new metrics N={num_uams} seed={seed}"
    cfg["experiment_mode"] = "communication_primary"
    cfg["simulation"]["t_end"] = float(args.duration_s)
    cfg["simulation"]["random_seed"] = int(seed)
    cfg["uams"]["num_uams"] = int(num_uams)
    cfg["uams"]["speed_mps"] = [float(args.speed_min), float(args.speed_max)]
    cfg["uams"]["T_sep_min_s"] = float(args.t_sep_min_s)
    cfg["thresholds"]["sep_time_min_s"] = float(args.sep_time_min_s)
    cfg["corridors"][0]["num_lanes"] = int(args.num_lanes)
    cfg["mode_switch"]["mean_hwtl_duration_s"] = float(args.mean_hwtl_duration_s)
    cfg["mode_switch"]["lambda_per_hour"] = _lambda_per_hour_from_hwtl_percent(
        args.expected_hwtl_percent,
        args.mean_hwtl_duration_s,
    )
    cfg["mode_switch"]["expected_hwtl_percent"] = float(args.expected_hwtl_percent)
    cfg["battery"]["capacity_kwh"] = float(args.battery_capacity_kwh)
    cfg["battery"]["cruise_power_kw"] = float(args.cruise_power_kw)
    cfg["battery"]["hover_power_kw"] = float(args.hover_power_kw)
    cfg["battery"]["cruise_speed_mps"] = float(args.cruise_speed_mps)
    cfg["battery"]["hover_speed_mps"] = float(args.hover_speed_mps)
    cfg["battery"]["accel_power_factor"] = float(args.accel_power_factor)
    app_rate_bps = float(args.app_rate_mbps) * 1_000_000.0
    cfg["traffic"]["c2_telemetry_hwtl_bps"] = app_rate_bps
    cfg["traffic"]["hwtl_rate_bps"] = app_rate_bps
    _apply_base_station_layout(cfg, args)
    cfg["constraints"]["enable_density_validation"] = False
    cfg["constraints"]["enable_separation_constraint"] = False
    cfg["communication_dynamics"]["use_teff_for_spacing"] = False
    return cfg


def _run_rows(args: argparse.Namespace) -> tuple[list[dict], dict]:
    n_values = _parse_ints(args.n_values)
    seeds = _parse_ints(args.seeds)
    mappings = _parse_mappings(args.resource_mappings)
    rows = []
    calibration = {
        "rsrp_c2_bad_dbm": RSRP_C2_BAD_DBM,
        "rsrp_c2_good_dbm": RSRP_C2_GOOD_DBM,
        "rsrp_c2_fail_dbm": RSRP_C2_BAD_DBM,
        "diagnostic": "fixed_bounds",
    }

    for seed in seeds:
        for num_uams in n_values:
            cfg = _make_config(args, num_uams, seed)
            validate_config(cfg)
            result = run_simulation(cfg)
            for mapping in mappings:
                row = summarize_new_metrics(
                    result,
                    resource_mapping=mapping,
                    c2_capacity_mbps=args.c2_capacity_mbps,
                    app_capacity_mbps=args.app_capacity_mbps,
                    rsrp_c2_fail_dbm=calibration["rsrp_c2_bad_dbm"],
                    rsrp_c2_good_dbm=calibration["rsrp_c2_good_dbm"],
                    rs_eirp_dbm=args.rs_eirp_dbm,
                    rx_gain_dbi=args.rx_gain_dbi,
                    system_loss_db=args.system_loss_db,
                )
                rows.append({field: row[field] for field in RESULT_FIELDS})
            print(f"completed N={num_uams} seed={seed}", flush=True)

    return rows, calibration


def _write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=RESULT_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _fmt(value: float, digits: int = 3) -> str:
    return f"{float(value):.{digits}f}"


def _tick_values(v_min: float, v_max: float, count: int = 5) -> list[float]:
    if count <= 1 or v_max == v_min:
        return [v_min]
    return [v_min + (v_max - v_min) * i / (count - 1) for i in range(count)]


def _group_rows(rows: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row["resource_mapping"]), []).append(row)
    for mapping_rows in grouped.values():
        mapping_rows.sort(key=lambda row: (int(row["seed"]), int(row["num_uams"])))
    return grouped


def _mean_by_n(rows: list[dict], mapping: str, field: str) -> list[tuple[int, float]]:
    by_n: dict[int, list[float]] = {}
    for row in rows:
        if row["resource_mapping"] != mapping:
            continue
        by_n.setdefault(int(row["num_uams"]), []).append(float(row[field]))
    return [(n, sum(values) / len(values)) for n, values in sorted(by_n.items())]


def _svg_lines(series: list[dict], title: str, x_label: str, y_label: str) -> str:
    series = [item for item in series if item["points"]]
    if not series:
        return f'<p class="note">No data available for {html.escape(title)}.</p>'
    width = 760
    height = 360
    pad_l = 88
    pad_r = 28
    pad_t = 36
    pad_b = 76
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    all_x = [x for item in series for x, _ in item["points"]]
    all_y = [y for item in series for _, y in item["points"]]
    x_min, x_max = min(all_x), max(all_x)
    y_min, y_max = min(all_y), max(all_y)

    def sx(x):
        return pad_l + ((x - x_min) / (x_max - x_min) * plot_w if x_max > x_min else plot_w / 2)

    def sy(y):
        return pad_t + plot_h - ((y - y_min) / (y_max - y_min) * plot_h if y_max > y_min else plot_h / 2)

    unique_x = sorted(set(all_x))
    x_ticks = unique_x if len(unique_x) <= 12 else _tick_values(x_min, x_max, 6)
    y_ticks = _tick_values(y_min, y_max, 6)
    axes = []
    for tick in x_ticks:
        x = sx(tick)
        axes.append(
            f'<line x1="{x:.2f}" y1="{pad_t}" x2="{x:.2f}" y2="{pad_t + plot_h}" stroke="#e5e7eb" stroke-width="1"/>'
            f'<line x1="{x:.2f}" y1="{pad_t + plot_h}" x2="{x:.2f}" y2="{pad_t + plot_h + 5}" stroke="#555"/>'
            f'<text x="{x:.2f}" y="{pad_t + plot_h + 20}" text-anchor="middle" font-size="10" fill="#4b5563">{_fmt(tick, 0)}</text>'
        )
    for tick in y_ticks:
        y = sy(tick)
        axes.append(
            f'<line x1="{pad_l}" y1="{y:.2f}" x2="{pad_l + plot_w}" y2="{y:.2f}" stroke="#e5e7eb" stroke-width="1"/>'
            f'<line x1="{pad_l - 5}" y1="{y:.2f}" x2="{pad_l}" y2="{y:.2f}" stroke="#555"/>'
            f'<text x="{pad_l - 8}" y="{y + 3:.2f}" text-anchor="end" font-size="10" fill="#4b5563">{_fmt(tick)}</text>'
        )

    parts = []
    legend = []
    for idx, item in enumerate(series):
        points = " ".join(f"{sx(x):.2f},{sy(y):.2f}" for x, y in item["points"])
        dash = f' stroke-dasharray="{item["dash"]}"' if item.get("dash") else ""
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{item["color"]}" stroke-width="2.4"{dash}/>'
        )
        y = 18 + idx * 16
        legend.append(
            f'<line x1="{width - 210}" y1="{y - 4}" x2="{width - 190}" y2="{y - 4}" stroke="{item["color"]}" stroke-width="2.4"/>'
            f'<text x="{width - 182}" y="{y}" font-size="12">{html.escape(item["label"])}</text>'
        )

    return f"""
<svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}">
  <rect x="0" y="0" width="{width}" height="{height}" fill="#fff"/>
  <text x="{pad_l}" y="22" font-size="15" font-weight="700">{html.escape(title)}</text>
  {''.join(legend)}
  {''.join(axes)}
  <line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{pad_l + plot_w}" y2="{pad_t + plot_h}" stroke="#555"/>
  <line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="#555"/>
  {''.join(parts)}
  <text x="{pad_l + plot_w / 2:.2f}" y="{height - 20}" text-anchor="middle" font-size="12" font-weight="600">{html.escape(x_label)}</text>
  <text x="18" y="{pad_t + plot_h / 2:.2f}" transform="rotate(-90 18 {pad_t + plot_h / 2:.2f})" text-anchor="middle" font-size="12" font-weight="600">{html.escape(y_label)}</text>
</svg>
"""


def _plot_block(title: str, body: str, svg: str) -> str:
    return f"""
<section>
  <h2>{html.escape(title)}</h2>
  <p>{html.escape(body)}</p>
  {svg}
</section>
"""


def _params_table(args: argparse.Namespace, calibration: dict) -> str:
    groups = [
        ("Sweep", [
            ("N values", args.n_values),
            ("Seeds", args.seeds),
            ("Resource mappings", args.resource_mappings),
            ("Duration", f"{args.duration_s} s"),
        ]),
        ("Traffic & Corridor", [
            ("Number of lanes", args.num_lanes),
            ("Speed min", f"{args.speed_min} m/s"),
            ("Speed max", f"{args.speed_max} m/s"),
            ("T_sep_min", f"{args.t_sep_min_s} s"),
            ("Separation diagnostic threshold", f"{args.sep_time_min_s} s"),
        ]),
        ("Mode Switching", [
            ("Expected HWTL fraction", f"{args.expected_hwtl_percent}%"),
            ("Derived lambda_per_hour", f"{_lambda_per_hour_from_hwtl_percent(args.expected_hwtl_percent, args.mean_hwtl_duration_s):.4f}"),
            ("mean_hwtl_duration_s", f"{args.mean_hwtl_duration_s} s"),
        ]),
        ("Base Stations", [
            ("Number of BS", args.num_bs),
            ("BS spacing", "auto-even" if float(args.bs_spacing_m) <= 0 else f"{args.bs_spacing_m} m"),
            ("BS lateral offset", f"{args.bs_lateral_offset_m} m"),
            ("Good coverage radius", f"{args.coverage_good_m} m"),
            ("Degraded coverage radius", f"{args.coverage_degraded_m} m"),
        ]),
        ("Communication Resources", [
            ("C2 capacity", f"{args.c2_capacity_mbps} Mbps / BS"),
            ("Application capacity", f"{args.app_capacity_mbps} Mbps / BS"),
            ("Application traffic rate", f"{args.app_rate_mbps} Mbps / HWTL UAM"),
            ("C2 carrier", "5.0 GHz"),
            ("Application carrier", "3.6 GHz"),
        ]),
        ("Battery", [
            ("Battery capacity", f"{args.battery_capacity_kwh} kWh"),
            ("Cruise power", f"{args.cruise_power_kw} kW"),
            ("Hover power", f"{args.hover_power_kw} kW"),
            ("Cruise speed reference", f"{args.cruise_speed_mps} m/s"),
            ("Hover speed threshold", f"{args.hover_speed_mps} m/s"),
            ("Accel power factor", args.accel_power_factor),
        ]),
        ("Link Budget / RSRP Diagnostic Bounds", [
            ("RS EIRP", f"{args.rs_eirp_dbm} dBm (reference-signal EIRP proxy; 46 dBm is about 40 W)"),
            ("RX gain", f"{args.rx_gain_dbi} dBi"),
            ("System loss", f"{args.system_loss_db} dB"),
            ("RSRP_bad", f"{calibration['rsrp_c2_bad_dbm']:.1f} dBm"),
            ("RSRP_good", f"{calibration['rsrp_c2_good_dbm']:.1f} dBm"),
        ]),
    ]
    sections = []
    for title, items in groups:
        rows = "".join(
            f"<tr><td>{html.escape(str(label))}</td><td><code>{html.escape(str(value))}</code></td></tr>"
            for label, value in items
        )
        sections.append(f"<div class=\"param-section\"><h3>{html.escape(title)}</h3><table>{rows}</table></div>")
    return "<div class=\"config-form\">" + "".join(sections) + "</div>"


def _rerun_command(args: argparse.Namespace) -> str:
    return (
        "python scripts\\n_sweep_new_metrics.py "
        f"--n-values {args.n_values} "
        f"--seeds {args.seeds} "
        f"--resource-mappings {args.resource_mappings} "
        f"--duration-s {args.duration_s} "
        f"--c2-capacity-mbps {args.c2_capacity_mbps} "
        f"--app-capacity-mbps {args.app_capacity_mbps} "
        f"--app-rate-mbps {args.app_rate_mbps} "
        f"--num-lanes {args.num_lanes} "
        f"--speed-min {args.speed_min} "
        f"--speed-max {args.speed_max} "
        f"--t-sep-min-s {args.t_sep_min_s} "
        f"--sep-time-min-s {args.sep_time_min_s} "
        f"--expected-hwtl-percent {args.expected_hwtl_percent} "
        f"--mean-hwtl-duration-s {args.mean_hwtl_duration_s} "
        f"--num-bs {args.num_bs} "
        f"--bs-spacing-m {args.bs_spacing_m} "
        f"--bs-lateral-offset-m {args.bs_lateral_offset_m} "
        f"--coverage-good-m {args.coverage_good_m} "
        f"--coverage-degraded-m {args.coverage_degraded_m} "
        f"--battery-capacity-kwh {args.battery_capacity_kwh} "
        f"--cruise-power-kw {args.cruise_power_kw} "
        f"--hover-power-kw {args.hover_power_kw} "
        f"--cruise-speed-mps {args.cruise_speed_mps} "
        f"--hover-speed-mps {args.hover_speed_mps} "
        f"--accel-power-factor {args.accel_power_factor} "
        f"--rs-eirp-dbm {args.rs_eirp_dbm} "
        f"--rx-gain-dbi {args.rx_gain_dbi} "
        f"--system-loss-db {args.system_loss_db}"
    )


def _write_html(path: Path, rows: list[dict], calibration: dict, args: argparse.Namespace) -> None:
    colors = {
        "c2_only": "#2563eb",
        "joint_c2_app_on_c2": "#dc2626",
        "split_c2_app": "#16a34a",
        "5GHz": "#dc2626",
        "3.6GHz": "#2563eb",
        "sep": "#7c3aed",
        "soc": "#059669",
    }
    preferred_mapping = "split_c2_app" if any(row["resource_mapping"] == "split_c2_app" for row in rows) else rows[0]["resource_mapping"]
    blocks = []
    blocks.append(_plot_block(
        "Path Loss vs UAM Count",
        "Median path loss is plotted against UAM count. The active model is the 3GPP-style LOS formula PL = 28 + 22log10(d_m) + 20log10(f_GHz). This metric is geometry-driven, so it is not expected to rise monotonically with N unless BS association or position distributions change.",
        _svg_lines([
            {"label": "5 GHz median", "color": colors["5GHz"], "points": _mean_by_n(rows, preferred_mapping, "path_loss_5ghz_median")},
            {"label": "3.6 GHz median", "color": colors["3.6GHz"], "points": _mean_by_n(rows, preferred_mapping, "path_loss_3p6ghz_median")},
        ], "Path Loss vs N", "UAM count N", "path loss dB"),
    ))
    blocks.append(_plot_block(
        "RSRP vs UAM Count",
        "Median RSRP is plotted against UAM count. Less negative dBm is stronger; 3.6 GHz should remain stronger than 5 GHz under equal EIRP assumptions.",
        _svg_lines([
            {"label": "5 GHz median", "color": colors["5GHz"], "points": _mean_by_n(rows, preferred_mapping, "rsrp_5ghz_median")},
            {"label": "3.6 GHz median", "color": colors["3.6GHz"], "points": _mean_by_n(rows, preferred_mapping, "rsrp_3p6ghz_median")},
        ], "RSRP vs N", "UAM count N", "RSRP dBm"),
    ))
    blocks.append(_plot_block(
        "Utilization vs UAM Count",
        "C2 utilization is compared across resource mappings. c2_only/split is the shared C2-side reference because both count only R_C2 on the C2 resource. App utilization is shown separately for split_c2_app.",
        _svg_lines([
            {"label": "C2 joint", "color": colors["joint_c2_app_on_c2"], "points": _mean_by_n(rows, "joint_c2_app_on_c2", "c2_utilization_p95")},
            {"label": "C2 c2_only/split", "color": colors["c2_only"], "dash": "5,4", "points": _mean_by_n(rows, "c2_only", "c2_utilization_p95")},
            {"label": "App split", "color": "#f59e0b", "points": _mean_by_n(rows, "split_c2_app", "app_utilization_p95")},
        ], "P95 Resource Utilization vs N", "UAM count N", "utilization"),
    ))
    blocks.append(_plot_block(
        "C2 Quality vs UAM Count",
        "Q_C2_p05 compares resource mappings using fixed diagnostic RSRP bounds: q_RSRP = clip((RSRP - (-100)) / ((-70) - (-100)), 0, 1). If joint_c2_app_on_c2 is lower than c2_only and split_c2_app, application traffic is harming C2 only when it shares the C2 resource.",
        _svg_lines([
            {"label": "Q_C2: c2_only/split", "color": colors["c2_only"], "dash": "5,4", "points": _mean_by_n(rows, "c2_only", "Q_C2_p05")},
            {"label": "Q_C2: joint C2+app", "color": colors["joint_c2_app_on_c2"], "points": _mean_by_n(rows, "joint_c2_app_on_c2", "Q_C2_p05")},
        ], "C2 Quality vs N", "UAM count N", "quality 0-1"),
    ))
    rtt_block = _plot_block(
        "RTT vs UAM Count",
        "RTT is a legacy queue/network diagnostic. The baseline is about 30 ms from backhaul plus queue delay; max RTT can sit near 130 ms when at least one UAM is in handoff because the legacy model adds a 100 ms handoff penalty.",
        _svg_lines([
            {"label": "avg RTT", "color": "#2563eb", "points": _mean_by_n(rows, preferred_mapping, "avg_rtt_ms")},
            {"label": "max RTT", "color": "#dc2626", "points": _mean_by_n(rows, preferred_mapping, "max_rtt_ms")},
        ], "RTT vs N", "UAM count N", "RTT ms"),
    )
    drop_block = _plot_block(
        "Drop Rate vs UAM Count",
        "Drop rate is a legacy queue/network diagnostic. It remains near zero until per-BS message arrivals exceed the fixed message buffer; after that overflow drops increase with N. This is not the new C2/app resource utilization model.",
        _svg_lines([
            {"label": "drop rate", "color": "#dc2626", "points": _mean_by_n(rows, preferred_mapping, "drop_rate")},
        ], "Drop Rate vs N", "UAM count N", "drop fraction"),
    )
    blocks.append(_plot_block(
        "Separation vs UAM Count",
        "Separation is diagnostic only in this sweep. Traffic dynamics are not yet coupled to communication-derived thresholds because the path-loss/RSRP/resource thresholds have not been confirmed. Lower min separation shows traffic-state stress as N rises.",
        _svg_lines([
            {"label": "min separation", "color": colors["sep"], "points": _mean_by_n(rows, preferred_mapping, "min_separation_time_s")},
            {"label": "mean min separation", "color": "#a855f7", "points": _mean_by_n(rows, preferred_mapping, "mean_min_separation_time_s")},
        ], "Separation Time vs N", "UAM count N", "seconds"),
    ))
    blocks.append(_plot_block(
        "SOC vs UAM Count",
        "SOC is included as an operational-state diagnostic. It is not used to define communication capacity in this report.",
        _svg_lines([
            {"label": "min SOC", "color": colors["soc"], "points": _mean_by_n(rows, preferred_mapping, "min_soc")},
            {"label": "mean final SOC", "color": "#10b981", "points": _mean_by_n(rows, preferred_mapping, "mean_final_soc")},
        ], "SOC vs N", "UAM count N", "SOC fraction"),
    ))
    appendix = f"""
<details>
  <summary><strong>Appendix: Legacy RTT and Drop Diagnostics</strong></summary>
  <p>These legacy queue/network diagnostics are retained for inspection, but they are not part of the main communication-resource narrative.</p>
  {rtt_block}
  {drop_block}
</details>
"""

    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>N-Sweep New Metrics</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 28px; color: #1f2937; }}
    p {{ max-width: 980px; line-height: 1.45; }}
    section {{ margin-top: 28px; }}
    svg {{ border: 1px solid #d1d5db; max-width: 100%; height: auto; }}
    code {{ background: #f3f4f6; padding: 1px 4px; border-radius: 3px; }}
    .note {{ background: #eef2ff; border-left: 4px solid #4f46e5; padding: 12px 14px; }}
    .config-form {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; max-width: 1180px; }}
    .param-section {{ border: 1px solid #d1d5db; border-radius: 8px; padding: 12px; background: #fafafa; }}
    .param-section h3 {{ margin: 0 0 8px 0; color: #334155; }}
    .flow {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; margin-top: 10px; max-width: 1180px; }}
    .flow-step {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px; background: #f8fafc; }}
    .flow-step strong {{ display: block; color: #0f172a; margin-bottom: 4px; }}
    .flow-step span {{ color: #475569; font-size: 12px; line-height: 1.35; }}
    table {{ width: 100%; border-collapse: collapse; }}
    td {{ border-top: 1px solid #e5e7eb; padding: 6px 4px; font-size: 13px; vertical-align: top; }}
    td:first-child {{ color: #475569; width: 48%; }}
    pre {{ white-space: pre-wrap; max-width: 1120px; background: #111827; color: #e5e7eb; padding: 12px; border-radius: 6px; }}
  </style>
</head>
<body>
  <h1>N-Sweep Diagnostic Curves After New Communication Model</h1>
  <p class="note">This report does not claim MAX UAM. It shows how diagnostic metrics change as UAM count N increases.</p>
  <p>RSRP quality uses fixed diagnostic bounds: <code>RSRP_bad = {calibration['rsrp_c2_bad_dbm']:.0f} dBm</code> and <code>RSRP_good = {calibration['rsrp_c2_good_dbm']:.0f} dBm</code>. These are normalization bounds, not pass/fail thresholds.</p>
  <section>
    <h2>Metric Calculation Flow</h2>
    <p>This diagnostic run has no MAX UAM decision. It turns user parameters into simulator states, then derives geometry, link-budget, resource, legacy queue, and safety-state diagnostics.</p>
    <div class="flow">
      <div class="flow-step"><strong>1. Parameters</strong><span>N sweep, seed, speed range, HWTL %, BS layout, battery, C2/app capacities, RS EIRP.</span></div>
      <div class="flow-step"><strong>2. Simulator</strong><span>Generate UAM positions, velocities, HOTL/HWTL states, SOC, serving BS, handoff, queue samples.</span></div>
      <div class="flow-step"><strong>3. Geometry</strong><span>Compute UAM-to-serving-BS 3D distance from corridor position, BS lateral offset, and altitude.</span></div>
      <div class="flow-step"><strong>4. Link Budget</strong><span>3GPP-style LOS path loss uses PL = 28 + 22log10(d_m) + 20log10(f_GHz). RSRP = RS EIRP + RX gain - PL - system loss.</span></div>
      <div class="flow-step"><strong>5. Resources</strong><span>Map R_C2 and R_app into c2_only, joint_c2_app_on_c2, or split_c2_app utilization.</span></div>
      <div class="flow-step"><strong>6. Curves</strong><span>Aggregate p05/median/p95 across fleet snapshots and plot diagnostics vs N.</span></div>
    </div>
  </section>
  <section>
    <h2>Resource Mapping Formulas</h2>
    <p><code>R_C2 = ADS-B + C2 command + HOTL telemetry = 69 kbps/UAM</code>. HWTL video/application demand is <code>R_app = {float(args.app_rate_mbps):.2f} Mbps/HWTL UAM</code>.</p>
    <p><code>c2_only</code>: C2 utilization = sum(R_C2) / C2 capacity; application utilization = 0.</p>
    <p><code>joint_c2_app_on_c2</code>: C2 utilization = sum(R_C2 + R_app for HWTL UAMs) / C2 capacity; application capacity is not used.</p>
    <p><code>split_c2_app</code>: C2 utilization = sum(R_C2) / C2 capacity; application utilization = sum(R_app for HWTL UAMs) / application capacity.</p>
    <p><code>q_RSRP = clip((RSRP - RSRP_bad) / (RSRP_good - RSRP_bad), 0, 1)</code> with fixed diagnostic bounds <code>-100/-70 dBm</code>. <code>Q_C2 = min(q_RSRP, q_load_diag)</code>, where <code>q_load_diag = max(0, 1 - utilization)</code>.</p>
  </section>
  <section>
    <h2>Run Parameters</h2>
    <p>These are the exact parameters used to generate this report. Change the command below to rerun the sweep with different values.</p>
    {_params_table(args, calibration)}
    <h3>Re-run Command</h3>
    <pre>{html.escape(_rerun_command(args))}</pre>
  </section>
  {''.join(blocks)}
  {appendix}
</body>
</html>
"""
    path.write_text(doc, encoding="utf-8")


def _write_summary(path: Path, rows: list[dict], calibration: dict, args: argparse.Namespace) -> None:
    n_values = sorted({int(row["num_uams"]) for row in rows})
    mappings = sorted({str(row["resource_mapping"]) for row in rows})
    lines = [
        "# N-Sweep New Metrics Summary",
        "",
        "This run reports diagnostic curves rather than MAX UAM.",
        "",
        f"- N values: `{n_values}`",
        f"- Resource mappings: `{mappings}`",
        f"- Duration: `{args.duration_s}` s",
        f"- C2 capacity: `{args.c2_capacity_mbps}` Mbps / BS",
        f"- Application capacity: `{args.app_capacity_mbps}` Mbps / BS",
        f"- Application traffic rate: `{args.app_rate_mbps}` Mbps / HWTL UAM",
        f"- Speed range: `{args.speed_min}` to `{args.speed_max}` m/s",
        f"- T_sep_min_s: `{args.t_sep_min_s}`",
        f"- Expected HWTL fraction: `{args.expected_hwtl_percent}`%",
        f"- Derived lambda_per_hour: `{_lambda_per_hour_from_hwtl_percent(args.expected_hwtl_percent, args.mean_hwtl_duration_s):.4f}`",
        f"- mean_hwtl_duration_s: `{args.mean_hwtl_duration_s}`",
        f"- Number of base stations: `{args.num_bs}`",
        f"- BS spacing: `{'auto-even' if float(args.bs_spacing_m) <= 0 else args.bs_spacing_m}`",
        f"- Battery capacity: `{args.battery_capacity_kwh}` kWh",
        f"- Cruise/hover power: `{args.cruise_power_kw}` / `{args.hover_power_kw}` kW",
        f"- RSRP diagnostic bounds: bad `{calibration['rsrp_c2_bad_dbm']:.1f}` dBm, good `{calibration['rsrp_c2_good_dbm']:.1f}` dBm",
        "",
        "Primary interpretation questions:",
        "",
        "- Does link quality change with N, or mainly with geometry and BS association?",
        "- Does C2 utilization rise with N?",
        "- Does application traffic harm C2 only in the joint C2+app mapping?",
        "- Does Q_C2 degrade because of RSRP or C2 load?",
        "- How do separation time and SOC evolve as diagnostic operating-state metrics?",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run N-sweep diagnostic curves for new metrics.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--n-values", default="25,50,100,150,200,250,300,350,400,450,500,600")
    parser.add_argument("--seeds", default="42")
    parser.add_argument("--resource-mappings", default="c2_only,joint_c2_app_on_c2,split_c2_app")
    parser.add_argument("--duration-s", type=float, default=600.0)
    parser.add_argument("--c2-capacity-mbps", type=float, default=30.0)
    parser.add_argument("--app-capacity-mbps", type=float, default=50.0)
    parser.add_argument("--app-rate-mbps", type=float, default=6.0)
    parser.add_argument("--num-lanes", type=int, default=1)
    parser.add_argument("--speed-min", type=float, default=15.0)
    parser.add_argument("--speed-max", type=float, default=60.0)
    parser.add_argument("--t-sep-min-s", type=float, default=45.0)
    parser.add_argument("--sep-time-min-s", type=float, default=20.0)
    parser.add_argument("--expected-hwtl-percent", type=float, default=5.0)
    parser.add_argument("--mean-hwtl-duration-s", type=float, default=60.0)
    parser.add_argument("--num-bs", type=int, default=16)
    parser.add_argument("--bs-spacing-m", type=float, default=0.0, help="0 means evenly distribute BSs along corridor.")
    parser.add_argument("--bs-lateral-offset-m", type=float, default=500.0)
    parser.add_argument("--coverage-good-m", type=float, default=3000.0)
    parser.add_argument("--coverage-degraded-m", type=float, default=6000.0)
    parser.add_argument("--battery-capacity-kwh", type=float, default=115.0)
    parser.add_argument("--cruise-power-kw", type=float, default=60.0)
    parser.add_argument("--hover-power-kw", type=float, default=150.0)
    parser.add_argument("--cruise-speed-mps", type=float, default=50.0)
    parser.add_argument("--hover-speed-mps", type=float, default=5.0)
    parser.add_argument("--accel-power-factor", type=float, default=0.5)
    parser.add_argument("--rs-eirp-dbm", type=float, default=46.0)
    parser.add_argument("--rx-gain-dbi", type=float, default=0.0)
    parser.add_argument("--system-loss-db", type=float, default=0.0)
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    rows, calibration = _run_rows(args)

    _write_csv(args.output_dir / "n_sweep_results.csv", rows)
    (args.output_dir / "n_sweep_results.json").write_text(
        json.dumps({"calibration": calibration, "rows": rows}, indent=2),
        encoding="utf-8",
    )
    _write_html(args.output_dir / "n_sweep_report.html", rows, calibration, args)
    _write_summary(args.output_dir / "summary.md", rows, calibration, args)
    print(json.dumps({
        "output_dir": str(args.output_dir),
        "rows": len(rows),
        "calibration": calibration,
    }, indent=2))


if __name__ == "__main__":
    main()
