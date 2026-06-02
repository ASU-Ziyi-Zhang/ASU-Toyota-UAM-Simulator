#!/usr/bin/env python3
"""Interactive local server for N-sweep new-metric experiments.

Run:
    python scripts\n_sweep_interactive_server.py

Then open the printed local URL.  The server uses only the Python standard
library so it works even when Flask is not installed.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.n_sweep_new_metrics import (  # noqa: E402
    DEFAULT_OUTPUT_DIR,
    RESULT_FIELDS,
    _make_config,
    _parse_ints,
    _parse_mappings,
    _run_rows,
    _write_csv,
    _write_html,
    _write_summary,
)
from uam_sim.config import validate_config  # noqa: E402
from uam_sim.engine import run_simulation  # noqa: E402
from uam_sim.n_sweep_metrics import (  # noqa: E402
    RSRP_C2_BAD_DBM,
    RSRP_C2_GOOD_DBM,
    RESOURCE_MAPPINGS,
    detailed_link_trace,
    summarize_new_metrics,
)


DEFAULTS = {
    "n_values": "25,50,100,150,200,250,300,350,400,450,500,600",
    "seeds": "42",
    "resource_mappings": "c2_only,joint_c2_app_on_c2,split_c2_app",
    "duration_s": 600.0,
    "c2_capacity_mbps": 30.0,
    "app_capacity_mbps": 50.0,
    "app_rate_mbps": 6.0,
    "num_lanes": 1,
    "speed_min": 15.0,
    "speed_max": 60.0,
    "t_sep_min_s": 45.0,
    "sep_time_min_s": 20.0,
    "expected_hwtl_percent": 5.0,
    "mean_hwtl_duration_s": 60.0,
    "num_bs": 16,
    "bs_spacing_m": 0.0,
    "bs_lateral_offset_m": 500.0,
    "coverage_good_m": 3000.0,
    "coverage_degraded_m": 6000.0,
    "battery_capacity_kwh": 115.0,
    "cruise_power_kw": 60.0,
    "hover_power_kw": 150.0,
    "cruise_speed_mps": 50.0,
    "hover_speed_mps": 5.0,
    "accel_power_factor": 0.5,
    "rs_eirp_dbm": 46.0,
    "rx_gain_dbi": 0.0,
    "system_loss_db": 0.0,
}


def _coerce_params(payload: dict) -> SimpleNamespace:
    params = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in payload and payload[key] not in (None, ""):
            params[key] = payload[key]

    for key in (
        "duration_s",
        "c2_capacity_mbps",
        "app_capacity_mbps",
        "app_rate_mbps",
        "speed_min",
        "speed_max",
        "t_sep_min_s",
        "sep_time_min_s",
        "expected_hwtl_percent",
        "mean_hwtl_duration_s",
        "bs_spacing_m",
        "bs_lateral_offset_m",
        "coverage_good_m",
        "coverage_degraded_m",
        "battery_capacity_kwh",
        "cruise_power_kw",
        "hover_power_kw",
        "cruise_speed_mps",
        "hover_speed_mps",
        "accel_power_factor",
        "rs_eirp_dbm",
        "rx_gain_dbi",
        "system_loss_db",
    ):
        params[key] = float(params[key])
    params["num_lanes"] = int(params["num_lanes"])
    params["num_bs"] = int(params["num_bs"])
    params["output_dir"] = DEFAULT_OUTPUT_DIR
    return SimpleNamespace(**params)


def _save_outputs(args: SimpleNamespace, rows: list[dict], calibration: dict) -> None:
    args.output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(args.output_dir / "n_sweep_results.csv", rows)
    (args.output_dir / "n_sweep_results.json").write_text(
        json.dumps({"calibration": calibration, "rows": rows}, indent=2),
        encoding="utf-8",
    )
    _write_html(args.output_dir / "n_sweep_report.html", rows, calibration, args)
    _write_summary(args.output_dir / "summary.md", rows, calibration, args)


def _selected_run_payload(args: SimpleNamespace) -> dict:
    n_values = _parse_ints(args.n_values)
    seeds = _parse_ints(args.seeds)
    mappings = _parse_mappings(args.resource_mappings)
    selected_n = min(n_values, key=lambda value: (abs(value - 100), value))
    selected_seed = seeds[0]
    selected_mapping = "split_c2_app" if "split_c2_app" in mappings else mappings[0]

    cfg = _make_config(args, selected_n, selected_seed)
    validate_config(cfg)
    result = run_simulation(cfg)
    metrics = result["metrics"].to_dict()
    trace = detailed_link_trace(
        result,
        rs_eirp_dbm=args.rs_eirp_dbm,
        rx_gain_dbi=args.rx_gain_dbi,
        system_loss_db=args.system_loss_db,
    )
    return {
        "selected_n": selected_n,
        "selected_seed": selected_seed,
        "selected_mapping": selected_mapping,
        "trace": trace,
        "spatial_snapshots": metrics.get("spatial_snapshots", []),
        "time": metrics.get("time", []),
        "base_stations": [
            {
                "id": str(bs["id"]),
                "x": float(bs["position"][0]),
                "y": float(bs["position"][1]),
            }
            for bs in cfg["base_stations"]
        ],
        "corridor_length_m": float(cfg["corridors"][0]["length_m"]),
    }


OAT_SWEEPS = {
    "num_bs": {
        "label": "BS count",
        "values": [8, 12, 16, 20, 24],
    },
    "c2_capacity_mbps": {
        "label": "C2 capacity",
        "values": [10, 20, 30, 50, 80],
        "unit": "Mbps / BS",
    },
    "app_capacity_mbps": {
        "label": "Application capacity",
        "values": [20, 35, 50, 75, 100],
        "unit": "Mbps / BS",
    },
    "expected_hwtl_percent": {
        "label": "HWTL fleet fraction",
        "values": [1, 5, 10, 20],
        "unit": "%",
    },
    "app_rate_mbps": {
        "label": "Application traffic rate",
        "values": [1, 3, 6, 10],
        "unit": "Mbps / HWTL UAM",
    },
    "speed_min": {
        "label": "Speed min",
        "values": [10, 15, 20, 30],
        "unit": "m/s",
    },
    "t_sep_min_s": {
        "label": "Headway / T_sep_min",
        "values": [15, 30, 45, 60],
        "unit": "s",
    },
}

INTERACTION_SWEEPS = [
    {
        "id": "bs_count_x_c2_capacity",
        "label": "BS count x C2 capacity",
        "x_param": "num_bs",
        "x_label": "BS count",
        "x_values": [8, 12, 16, 20, 24],
        "y_param": "c2_capacity_mbps",
        "y_label": "C2 capacity Mbps / BS",
        "y_values": [10, 20, 30, 50, 80],
        "metric": "Q_C2_p05",
    },
    {
        "id": "hwtl_fraction_x_app_rate",
        "label": "HWTL fraction x app rate",
        "x_param": "expected_hwtl_percent",
        "x_label": "HWTL fraction %",
        "x_values": [1, 5, 10, 20],
        "y_param": "app_rate_mbps",
        "y_label": "App rate Mbps / HWTL UAM",
        "y_values": [1, 3, 6, 10],
        "metric": "Q_C2_p05",
    },
    {
        "id": "speed_x_headway",
        "label": "Speed min x headway",
        "x_param": "speed_min",
        "x_label": "Speed min m/s",
        "x_values": [10, 15, 20, 30],
        "y_param": "t_sep_min_s",
        "y_label": "Headway s",
        "y_values": [15, 30, 45, 60],
        "metric": "min_separation_time_s",
    },
]

SIMULATION_KEY_FIELDS = (
    "duration_s",
    "num_lanes",
    "speed_min",
    "speed_max",
    "t_sep_min_s",
    "sep_time_min_s",
    "expected_hwtl_percent",
    "mean_hwtl_duration_s",
    "num_bs",
    "bs_spacing_m",
    "bs_lateral_offset_m",
    "coverage_good_m",
    "coverage_degraded_m",
    "battery_capacity_kwh",
    "cruise_power_kw",
    "hover_power_kw",
    "cruise_speed_mps",
    "hover_speed_mps",
    "accel_power_factor",
    "app_rate_mbps",
)


def _with_overrides(args: SimpleNamespace, overrides: dict) -> SimpleNamespace:
    values = vars(args).copy()
    values.update(overrides)
    if "speed_min" in overrides and float(values["speed_min"]) >= float(values["speed_max"]):
        values["speed_max"] = float(values["speed_min"]) + 1.0
    if "num_bs" in overrides:
        values["bs_spacing_m"] = 0.0
    return SimpleNamespace(**values)


def _simulation_cache_key(args: SimpleNamespace, num_uams: int, seed: int) -> tuple:
    return (
        int(num_uams),
        int(seed),
        tuple((field, getattr(args, field)) for field in SIMULATION_KEY_FIELDS),
    )


def _cached_simulation(cache: dict, args: SimpleNamespace, num_uams: int, seed: int) -> dict:
    key = _simulation_cache_key(args, num_uams, seed)
    if key not in cache:
        cfg = _make_config(args, num_uams, seed)
        validate_config(cfg)
        cache[key] = run_simulation(cfg)
    return cache[key]


def _sensitivity_rows_for_point(
    cache: dict,
    args: SimpleNamespace,
    num_uams: int,
    seed: int,
) -> list[dict]:
    result = _cached_simulation(cache, args, num_uams, seed)
    rows = []
    for mapping in RESOURCE_MAPPINGS:
        row = summarize_new_metrics(
            result,
            resource_mapping=mapping,
            c2_capacity_mbps=args.c2_capacity_mbps,
            app_capacity_mbps=args.app_capacity_mbps,
            rsrp_c2_fail_dbm=RSRP_C2_BAD_DBM,
            rsrp_c2_good_dbm=RSRP_C2_GOOD_DBM,
            rs_eirp_dbm=args.rs_eirp_dbm,
            rx_gain_dbi=args.rx_gain_dbi,
            system_loss_db=args.system_loss_db,
        )
        rows.append(row)
    return rows


def _selected_sensitivity_n(payload: dict, args: SimpleNamespace) -> int:
    if payload.get("sensitivity_n") not in (None, ""):
        return int(payload["sensitivity_n"])
    n_values = _parse_ints(args.n_values)
    return min(n_values, key=lambda value: (abs(value - 100), value)) if n_values else 100


def _selected_sensitivity_seed(payload: dict, args: SimpleNamespace) -> int:
    if payload.get("sensitivity_seed") not in (None, ""):
        return int(payload["sensitivity_seed"])
    seeds = _parse_ints(args.seeds)
    return seeds[0] if seeds else 42


def _metric_rows(rows: list[dict], mapping: str, metric: str) -> list[float]:
    return [
        float(row[metric])
        for row in rows
        if row.get("resource_mapping") == mapping and metric in row
    ]


def _build_observations(
    baseline_rows: list[dict],
    tornado_rows: list[dict],
    heatmap_cells: list[dict],
    target_mapping: str,
    target_metric: str,
) -> list[str]:
    observations = [
        "These are diagnostic observations only; they do not define corridor capacity or MAX UAM.",
    ]
    if tornado_rows:
        top = tornado_rows[0]
        observations.append(
            f"Largest one-at-a-time effect on {target_metric} is {top['parameter_label']} "
            f"(range effect {top['effect']:.4f})."
        )
    q_by_mapping = {
        row["resource_mapping"]: float(row.get("Q_C2_p05", 0.0))
        for row in baseline_rows
    }
    joint = q_by_mapping.get("joint_c2_app_on_c2")
    split = q_by_mapping.get("split_c2_app")
    c2_only = q_by_mapping.get("c2_only")
    if joint is not None and split is not None and c2_only is not None:
        if joint < min(split, c2_only) - 1e-9:
            observations.append(
                "At the baseline point, joint C2+app has lower Q_C2 than split and c2_only, "
                "so application demand is coupling into C2 resource pressure."
            )
        else:
            observations.append(
                "At the baseline point, Q_C2 is similar across mappings; C2 degradation is not mainly caused by app resource coupling."
            )
    target_cells = [
        cell for cell in heatmap_cells
        if cell["mapping"] == target_mapping and cell["metric"] == target_metric
    ]
    if target_cells:
        worst = min(target_cells, key=lambda cell: float(cell["value"]))
        observations.append(
            f"Worst {target_metric} heatmap cell is {worst['interaction_label']} "
            f"at {worst['x_label']}={worst['x_value']}, {worst['y_label']}={worst['y_value']} "
            f"with value {float(worst['value']):.4f}."
        )
    return observations


def _run_sensitivity(payload: dict) -> dict:
    args = _coerce_params(payload)
    selected_n = _selected_sensitivity_n(payload, args)
    selected_seed = _selected_sensitivity_seed(payload, args)
    target_metric = str(payload.get("sensitivity_target_metric") or "Q_C2_p05")
    target_mapping = str(payload.get("sensitivity_target_mapping") or "joint_c2_app_on_c2")
    cache: dict = {}

    baseline_rows = _sensitivity_rows_for_point(cache, args, selected_n, selected_seed)
    oat_rows = []
    for parameter, spec in OAT_SWEEPS.items():
        for value in spec["values"]:
            point_args = _with_overrides(args, {parameter: value})
            rows = _sensitivity_rows_for_point(cache, point_args, selected_n, selected_seed)
            for row in rows:
                item = dict(row)
                item.update({
                    "sensitivity_parameter": parameter,
                    "parameter_label": spec["label"],
                    "parameter_value": value,
                    "parameter_unit": spec.get("unit", ""),
                })
                oat_rows.append(item)

    tornado_rows = []
    for parameter, spec in OAT_SWEEPS.items():
        values = _metric_rows(
            [row for row in oat_rows if row["sensitivity_parameter"] == parameter],
            target_mapping,
            target_metric,
        )
        if not values:
            continue
        tornado_rows.append({
            "parameter": parameter,
            "parameter_label": spec["label"],
            "metric": target_metric,
            "mapping": target_mapping,
            "min": min(values),
            "max": max(values),
            "effect": max(values) - min(values),
        })
    tornado_rows.sort(key=lambda row: row["effect"], reverse=True)

    heatmap_cells = []
    for interaction in INTERACTION_SWEEPS:
        for x_value in interaction["x_values"]:
            for y_value in interaction["y_values"]:
                point_args = _with_overrides(args, {
                    interaction["x_param"]: x_value,
                    interaction["y_param"]: y_value,
                })
                rows = _sensitivity_rows_for_point(cache, point_args, selected_n, selected_seed)
                for row in rows:
                    if row["resource_mapping"] != target_mapping:
                        continue
                    metric = interaction["metric"]
                    heatmap_cells.append({
                        "interaction_id": interaction["id"],
                        "interaction_label": interaction["label"],
                        "x_param": interaction["x_param"],
                        "x_label": interaction["x_label"],
                        "x_value": x_value,
                        "y_param": interaction["y_param"],
                        "y_label": interaction["y_label"],
                        "y_value": y_value,
                        "metric": metric,
                        "mapping": row["resource_mapping"],
                        "value": float(row[metric]),
                    })

    safe_params = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in vars(args).items()
    }
    return {
        "ok": True,
        "setup": {
            "selected_n": selected_n,
            "selected_seed": selected_seed,
            "target_metric": target_metric,
            "target_mapping": target_mapping,
            "baseline_params": safe_params,
            "oat_sweeps": OAT_SWEEPS,
            "interactions": INTERACTION_SWEEPS,
        },
        "baseline_rows": baseline_rows,
        "oat_rows": oat_rows,
        "tornado_rows": tornado_rows,
        "heatmap_cells": heatmap_cells,
        "observations": _build_observations(
            baseline_rows,
            tornado_rows,
            heatmap_cells,
            target_mapping,
            target_metric,
        ),
        "simulation_runs": len(cache),
    }


def _run_sweep(payload: dict) -> dict:
    args = _coerce_params(payload)
    rows, calibration = _run_rows(args)
    _save_outputs(args, rows, calibration)
    selected_run = _selected_run_payload(args)
    safe_params = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in vars(args).items()
    }
    return {
        "ok": True,
        "rows": rows,
        "calibration": calibration,
        "result_fields": RESULT_FIELDS,
        "output_dir": str(args.output_dir),
        "report_path": str(args.output_dir / "n_sweep_report.html"),
        "summary_path": str(args.output_dir / "summary.md"),
        "params": safe_params,
        "selected_run": selected_run,
    }


def _html_page() -> str:
    defaults_json = json.dumps(DEFAULTS)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>N-Sweep Interactive Runner</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 0; color: #1f2937; background: #f8fafc; }}
    header {{ padding: 20px 28px; background: #111827; color: #f9fafb; }}
    header h1 {{ margin: 0 0 6px 0; font-size: 24px; }}
    header p {{ margin: 0; color: #cbd5e1; max-width: 1000px; }}
    main {{ padding: 22px 28px 40px; }}
    .panel {{ background: #fff; border: 1px solid #d1d5db; border-radius: 8px; padding: 16px; margin-bottom: 18px; }}
    .config-form {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; }}
    .form-section {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px; background: #fafafa; }}
    .form-section h3 {{ margin: 0 0 10px 0; font-size: 15px; color: #334155; }}
    .form-group {{ display: grid; grid-template-columns: 1fr; gap: 4px; margin-bottom: 9px; }}
    label {{ font-size: 12px; font-weight: 700; color: #475569; }}
    input, select {{ padding: 7px 8px; border: 1px solid #cbd5e1; border-radius: 5px; font-size: 14px; background: #fff; }}
    .run-bar {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-top: 14px; }}
    button {{ border: 0; border-radius: 6px; padding: 9px 14px; font-weight: 700; cursor: pointer; }}
    #runBtn {{ background: #2563eb; color: white; }}
    #sensitivityBtn {{ background: #0f766e; color: white; }}
    .secondary {{ background: #e5e7eb; color: #111827; }}
    .status {{ color: #475569; font-size: 14px; }}
    .status.error {{ color: #dc2626; white-space: pre-wrap; }}
    .summary-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; }}
    .summary-card {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px; background: #f8fafc; }}
    .summary-card strong {{ display: block; font-size: 20px; color: #111827; }}
    .summary-card span {{ color: #64748b; font-size: 12px; }}
    .flow {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; margin-top: 10px; }}
    .flow-step {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px; background: #f8fafc; position: relative; }}
    .flow-step strong {{ display: block; color: #0f172a; margin-bottom: 4px; }}
    .flow-step span {{ color: #475569; font-size: 12px; line-height: 1.35; }}
    section.chart {{ margin-top: 26px; }}
    section.chart p {{ max-width: 980px; color: #475569; }}
    svg {{ border: 1px solid #d1d5db; background: white; max-width: 100%; height: auto; }}
    .motion-controls {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin: 8px 0 12px; }}
    .motion-controls input[type="range"] {{ min-width: 280px; flex: 1; }}
    .sensitivity-controls {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; margin: 10px 0 12px; }}
    .bar-row {{ display: grid; grid-template-columns: 170px 1fr 70px; gap: 8px; align-items: center; margin: 8px 0; }}
    .bar-track {{ height: 18px; background: #e5e7eb; border-radius: 999px; overflow: hidden; }}
    .bar-fill {{ height: 100%; background: #0f766e; }}
    .heatmap-grid {{ display: grid; gap: 2px; align-items: stretch; margin-top: 8px; max-width: 760px; }}
    .heatmap-cell {{ min-height: 34px; display: flex; align-items: center; justify-content: center; color: #0f172a; font-size: 11px; border: 1px solid rgba(15,23,42,0.08); }}
    .heatmap-label {{ font-size: 11px; color: #475569; display: flex; align-items: center; justify-content: center; min-height: 28px; }}
    .observation-list {{ margin: 8px 0 0 18px; color: #334155; }}
    .explain-table {{ margin: 12px 0 16px; overflow-x: auto; }}
    .explain-table table {{ min-width: 760px; }}
    .explain-table th, .explain-table td {{ text-align: left; vertical-align: top; }}
    .explain-table td:first-child {{ font-weight: 700; color: #0f172a; }}
    table {{ border-collapse: collapse; width: 100%; font-size: 12px; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 5px 7px; text-align: right; }}
    th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align: left; }}
    th {{ background: #f1f5f9; position: sticky; top: 0; }}
    .table-wrap {{ max-height: 360px; overflow: auto; }}
    details {{ border: 1px solid #d1d5db; border-radius: 8px; padding: 10px 14px; margin-top: 26px; background: #fafafa; }}
    summary {{ cursor: pointer; color: #0f172a; }}
    code {{ background: #f1f5f9; padding: 1px 4px; border-radius: 3px; }}
  </style>
</head>
<body>
  <header>
    <h1>N-Sweep Interactive Runner</h1>
    <p>Change parameters, run the new communication diagnostics, and inspect curves. This page does not report MAX UAM.</p>
  </header>
  <main>
    <section class="panel">
      <div class="config-form">
        <div class="form-section">
          <h3>Sweep</h3>
          <div class="form-group"><label>N values</label><input id="n_values"></div>
          <div class="form-group"><label>Seeds</label><input id="seeds"></div>
          <div class="form-group"><label>Resource mappings</label><input id="resource_mappings"></div>
          <div class="form-group"><label>Duration (s)</label><input type="number" id="duration_s" min="10" max="3600" step="10"></div>
        </div>
        <div class="form-section">
          <h3>Traffic & Corridor</h3>
          <div class="form-group"><label>Number of Lanes</label><input type="number" id="num_lanes" min="1" max="6" step="1"></div>
          <div class="form-group"><label>Speed Min (m/s)</label><input type="number" id="speed_min" min="1" max="120" step="1"></div>
          <div class="form-group"><label>Speed Max (m/s)</label><input type="number" id="speed_max" min="1" max="140" step="1"></div>
          <div class="form-group"><label>T_sep_min (s)</label><input type="number" id="t_sep_min_s" min="0.1" max="120" step="0.5"></div>
          <div class="form-group"><label>Separation Diagnostic Threshold (s)</label><input type="number" id="sep_time_min_s" min="0" max="120" step="1"></div>
        </div>
        <div class="form-section">
          <h3>Mode Switching</h3>
          <div class="form-group"><label>Expected HWTL Fleet Fraction (%)</label><input type="number" id="expected_hwtl_percent" min="0" max="95" step="0.1"></div>
          <div class="form-group"><label>Mean HWTL Duration (s)</label><input type="number" id="mean_hwtl_duration_s" min="1" max="1200" step="5"></div>
        </div>
        <div class="form-section">
          <h3>Base Stations</h3>
          <div class="form-group"><label>Number of Base Stations</label><input type="number" id="num_bs" min="1" max="60" step="1"></div>
          <div class="form-group"><label>BS Spacing (m, 0 = auto-even)</label><input type="number" id="bs_spacing_m" min="0" max="80000" step="100"></div>
          <div class="form-group"><label>BS Lateral Offset (m)</label><input type="number" id="bs_lateral_offset_m" min="0" max="10000" step="50"></div>
          <div class="form-group"><label>Good Coverage Radius (m)</label><input type="number" id="coverage_good_m" min="100" max="30000" step="100"></div>
          <div class="form-group"><label>Degraded Coverage Radius (m)</label><input type="number" id="coverage_degraded_m" min="100" max="50000" step="100"></div>
        </div>
        <div class="form-section">
          <h3>Communication Resources</h3>
          <div class="form-group"><label>C2 Capacity (Mbps / BS)</label><input type="number" id="c2_capacity_mbps" min="0.1" max="1000" step="0.1"></div>
          <div class="form-group"><label>Application Capacity (Mbps / BS)</label><input type="number" id="app_capacity_mbps" min="0.1" max="1000" step="0.1"></div>
          <div class="form-group"><label>Application Traffic Rate (Mbps / HWTL UAM)</label><input type="number" id="app_rate_mbps" min="0" max="1000" step="0.1"></div>
        </div>
        <div class="form-section">
          <h3>Battery / Energy</h3>
          <div class="form-group"><label>Battery Capacity (kWh)</label><input type="number" id="battery_capacity_kwh" min="1" max="1000" step="5"></div>
          <div class="form-group"><label>Cruise Power (kW)</label><input type="number" id="cruise_power_kw" min="1" max="1000" step="5"></div>
          <div class="form-group"><label>Hover Power (kW)</label><input type="number" id="hover_power_kw" min="1" max="1000" step="5"></div>
          <div class="form-group"><label>Cruise Speed Reference (m/s)</label><input type="number" id="cruise_speed_mps" min="1" max="150" step="1"></div>
          <div class="form-group"><label>Hover Speed Threshold (m/s)</label><input type="number" id="hover_speed_mps" min="0" max="50" step="1"></div>
          <div class="form-group"><label>Accel Power Factor</label><input type="number" id="accel_power_factor" min="0" max="20" step="0.1"></div>
        </div>
        <div class="form-section">
          <h3>Link Budget</h3>
          <div class="form-group"><label>RS EIRP (dBm)</label><input type="number" id="rs_eirp_dbm" min="-20" max="80" step="1"></div>
          <p style="font-size:12px;color:#64748b;margin:0 0 8px 0">RS EIRP is the assumed reference-signal equivalent isotropic radiated power used only for the diagnostic RSRP proxy. Default 46 dBm is about 40 W EIRP.</p>
          <p style="font-size:12px;color:#64748b;margin:0 0 8px 0">C2 quality uses fixed RSRP diagnostic bounds: RSRP_bad = -100 dBm and RSRP_good = -70 dBm.</p>
          <div class="form-group"><label>RX Gain (dBi)</label><input type="number" id="rx_gain_dbi" min="-30" max="50" step="1"></div>
          <div class="form-group"><label>System Loss (dB)</label><input type="number" id="system_loss_db" min="0" max="60" step="1"></div>
        </div>
      </div>
      <div class="run-bar">
        <button id="runBtn" onclick="runSweep()">Run N-Sweep</button>
        <button class="secondary" onclick="loadDefaults()">Reset Defaults</button>
        <span id="status" class="status"></span>
      </div>
    </section>

    <section id="flowPanel" class="panel" style="display:none"></section>
    <section id="summary" class="panel" style="display:none"></section>
    <section id="keyObservations" class="panel" style="display:none"></section>
    <section id="chartsTop" class="panel" style="display:none"></section>
    <section id="selectedPanel" class="panel" style="display:none"></section>
    <section id="chartsBottom" class="panel" style="display:none"></section>
    <section id="tablePanel" class="panel" style="display:none">
      <h2>Result Table</h2>
      <div id="table" class="table-wrap"></div>
    </section>
    <section id="sensitivityPanel" class="panel">
      <h2>Sensitivity Analysis</h2>
      <p>Run a selected-N diagnostic sweep after setting the main parameters above. This analysis changes one parameter, or one pair of parameters, while keeping the rest at the current page values.</p>
      <div class="explain-table">
        <table>
          <thead>
            <tr><th>Target metric / mapping</th><th>What it means</th><th>How to read it</th></tr>
          </thead>
          <tbody>
            <tr><td><code>Q_C2_p05</code></td><td>Conservative lower-tail C2 diagnostic quality. It is the 5th percentile of <code>Q_C2 = min(q_RSRP_C2, q_load_C2)</code>.</td><td>Range is 0-1. Higher is better. Use it to see whether the weak tail of C2 quality is limited by load or RSRP.</td></tr>
            <tr><td><code>c2_utilization_p95</code></td><td>95th percentile C2 resource utilization across BS/time samples.</td><td>Higher means heavier C2 resource pressure. In <code>joint_c2_app_on_c2</code>, app traffic also consumes C2 capacity.</td></tr>
            <tr><td><code>rsrp_5ghz_median</code></td><td>Median C2-band RSRP at 5 GHz from the diagnostic 3GPP-style LOS path-loss link budget.</td><td>Unit is dBm. Less negative is stronger. Mostly reflects geometry and BS association, not resource capacity.</td></tr>
            <tr><td><code>min_separation_time_s</code></td><td>Smallest observed separation time during the selected run.</td><td>Unit is seconds. Higher is safer. This is a traffic-state diagnostic, not a communication hard constraint.</td></tr>
            <tr><td><code>mean_final_soc</code></td><td>Fleet-average SOC at the end of the simulation.</td><td>Range is 0-1. Higher means more battery remains. Use this to check whether traffic settings create energy stress.</td></tr>
            <tr><td><code>c2_only</code></td><td>Only C2 demand uses the C2 resource; application demand is ignored.</td><td>Reference case for pure C2 resource pressure.</td></tr>
            <tr><td><code>joint_c2_app_on_c2</code></td><td>C2 demand and HWTL application demand share the C2 resource.</td><td>Use this to test whether application traffic can harm C2 when resources are coupled.</td></tr>
            <tr><td><code>split_c2_app</code></td><td>C2 demand uses C2 capacity, while HWTL application demand uses application capacity.</td><td>C2-side result should match <code>c2_only</code>; app pressure appears in <code>app_utilization_p95</code>.</td></tr>
          </tbody>
        </table>
      </div>
      <div class="sensitivity-controls">
        <div class="form-group"><label>Selected N</label><input type="number" id="sensitivity_n" min="1" max="5000" step="1" value="100"></div>
        <div class="form-group"><label>Seed</label><input type="number" id="sensitivity_seed" min="0" max="999999" step="1" value="42"></div>
        <div class="form-group"><label>Target Metric</label><select id="sensitivity_target_metric">
          <option value="Q_C2_p05">Q_C2_p05</option>
          <option value="c2_utilization_p95">c2_utilization_p95</option>
          <option value="rsrp_5ghz_median">rsrp_5ghz_median</option>
          <option value="min_separation_time_s">min_separation_time_s</option>
          <option value="mean_final_soc">mean_final_soc</option>
        </select></div>
        <div class="form-group"><label>Target Mapping</label><select id="sensitivity_target_mapping">
          <option value="joint_c2_app_on_c2">joint_c2_app_on_c2</option>
          <option value="split_c2_app">split_c2_app</option>
          <option value="c2_only">c2_only</option>
        </select></div>
      </div>
      <div class="run-bar">
        <button id="sensitivityBtn" onclick="runSensitivity()">Run Sensitivity Analysis</button>
        <span id="sensitivityStatus" class="status"></span>
      </div>
      <div id="sensitivityResults"></div>
    </section>
  </main>

<script>
const DEFAULTS = {defaults_json};
let LAST = null;
let SELECTED_PLAY = null;
const COLORS = {{
  c2_only: '#2563eb',
  joint_c2_app_on_c2: '#dc2626',
  split_c2_app: '#16a34a',
  app: '#f59e0b',
  ghz5: '#dc2626',
  ghz36: '#2563eb',
  qrsrp: '#7c3aed',
  qload: '#ea580c',
  qc2: '#111827',
  sep: '#7c3aed',
  soc: '#059669'
}};

function loadDefaults() {{
  Object.entries(DEFAULTS).forEach(([k, v]) => {{
    const el = document.getElementById(k);
    if (el) el.value = v;
  }});
}}

function collectParams() {{
  const payload = {{}};
  Object.keys(DEFAULTS).forEach(k => payload[k] = document.getElementById(k).value);
  return payload;
}}

async function runSweep() {{
  const btn = document.getElementById('runBtn');
  const status = document.getElementById('status');
  btn.disabled = true;
  status.className = 'status';
  status.textContent = 'Running... this may take 30-60 seconds for the default sweep.';
  try {{
    const res = await fetch('/api/run', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(collectParams())
    }});
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || 'Unknown error');
    LAST = data;
    renderAll(data);
    status.textContent = `Done. ${{data.rows.length}} result rows. Saved to ${{data.output_dir}}`;
  }} catch (err) {{
    status.className = 'status error';
    status.textContent = String(err.stack || err);
  }} finally {{
    btn.disabled = false;
  }}
}}

function meanByN(rows, mapping, field) {{
  const groups = new Map();
  rows.forEach(r => {{
    if (r.resource_mapping !== mapping) return;
    const n = Number(r.num_uams);
    if (!groups.has(n)) groups.set(n, []);
    groups.get(n).push(Number(r[field]));
  }});
  return [...groups.entries()].sort((a,b) => a[0]-b[0])
    .map(([n, vals]) => [n, vals.reduce((a,b)=>a+b,0)/vals.length]);
}}

function preferredMapping(rows) {{
  return rows.some(r => r.resource_mapping === 'split_c2_app') ? 'split_c2_app' : rows[0].resource_mapping;
}}

function fmt(v, d=3) {{
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(d) : String(v);
}}

function rangeText(rows, lowField, highField, digits=1, unit='') {{
  const lows = rows.map(r => Number(r[lowField])).filter(Number.isFinite);
  const highs = rows.map(r => Number(r[highField])).filter(Number.isFinite);
  if (!lows.length || !highs.length) return 'N/A';
  return `${{Math.min(...lows).toFixed(digits)}} to ${{Math.max(...highs).toFixed(digits)}}${{unit}}`;
}}

function tickValues(min, max, count=6, exactX=false, xs=[]) {{
  if (exactX && xs.length <= 12) return xs;
  if (max === min) return [min];
  return Array.from({{length: count}}, (_, i) => min + (max - min) * i / (count - 1));
}}

function svgLines(series, title, xLabel, yLabel) {{
  series = series.filter(s => s.points && s.points.length);
  if (!series.length) return '<p>No data for this plot.</p>';
  const w = 780, h = 370, pad = {{l: 92, r: 30, t: 38, b: 78}};
  const cw = w - pad.l - pad.r, ch = h - pad.t - pad.b;
  const xsAll = series.flatMap(s => s.points.map(p => p[0]));
  const ysAll = series.flatMap(s => s.points.map(p => p[1]));
  const xMin = Math.min(...xsAll), xMax = Math.max(...xsAll);
  const yMin = Math.min(...ysAll), yMax = Math.max(...ysAll);
  const sx = x => pad.l + (xMax === xMin ? cw/2 : (x - xMin)/(xMax - xMin)*cw);
  const sy = y => pad.t + ch - (yMax === yMin ? ch/2 : (y - yMin)/(yMax - yMin)*ch);
  const xUnique = [...new Set(xsAll)].sort((a,b)=>a-b);
  const xTicks = tickValues(xMin, xMax, 6, true, xUnique);
  const yTicks = tickValues(yMin, yMax, 6);
  let svg = `<svg viewBox="0 0 ${{w}} ${{h}}" role="img" aria-label="${{title}}">`;
  svg += `<rect x="0" y="0" width="${{w}}" height="${{h}}" fill="#fff"/>`;
  svg += `<text x="${{pad.l}}" y="23" font-size="15" font-weight="700">${{title}}</text>`;
  series.forEach((s, i) => {{
    const y = 18 + i * 16;
    svg += `<line x1="${{w-220}}" y1="${{y-4}}" x2="${{w-200}}" y2="${{y-4}}" stroke="${{s.color}}" stroke-width="2.4"/>`;
    svg += `<text x="${{w-192}}" y="${{y}}" font-size="12">${{s.label}}</text>`;
  }});
  xTicks.forEach(t => {{
    const x = sx(t);
    svg += `<line x1="${{x}}" y1="${{pad.t}}" x2="${{x}}" y2="${{pad.t+ch}}" stroke="#e5e7eb"/>`;
    svg += `<line x1="${{x}}" y1="${{pad.t+ch}}" x2="${{x}}" y2="${{pad.t+ch+5}}" stroke="#555"/>`;
    svg += `<text x="${{x}}" y="${{pad.t+ch+20}}" text-anchor="middle" font-size="10" fill="#4b5563">${{fmt(t,0)}}</text>`;
  }});
  yTicks.forEach(t => {{
    const y = sy(t);
    svg += `<line x1="${{pad.l}}" y1="${{y}}" x2="${{pad.l+cw}}" y2="${{y}}" stroke="#e5e7eb"/>`;
    svg += `<line x1="${{pad.l-5}}" y1="${{y}}" x2="${{pad.l}}" y2="${{y}}" stroke="#555"/>`;
    svg += `<text x="${{pad.l-8}}" y="${{y+3}}" text-anchor="end" font-size="10" fill="#4b5563">${{fmt(t)}}</text>`;
  }});
  svg += `<line x1="${{pad.l}}" y1="${{pad.t+ch}}" x2="${{pad.l+cw}}" y2="${{pad.t+ch}}" stroke="#555"/>`;
  svg += `<line x1="${{pad.l}}" y1="${{pad.t}}" x2="${{pad.l}}" y2="${{pad.t+ch}}" stroke="#555"/>`;
  series.forEach(s => {{
    const pts = s.points.map(([x,y]) => `${{sx(x).toFixed(2)}},${{sy(y).toFixed(2)}}`).join(' ');
    const dash = s.dash ? ` stroke-dasharray="${{s.dash}}"` : '';
    svg += `<polyline points="${{pts}}" fill="none" stroke="${{s.color}}" stroke-width="2.4"${{dash}}/>`;
  }});
  svg += `<text x="${{pad.l+cw/2}}" y="${{h-21}}" text-anchor="middle" font-size="12" font-weight="700">${{xLabel}}</text>`;
  svg += `<text x="18" y="${{pad.t+ch/2}}" transform="rotate(-90 18 ${{pad.t+ch/2}})" text-anchor="middle" font-size="12" font-weight="700">${{yLabel}}</text>`;
  svg += '</svg>';
  return svg;
}}

function chartBlock(title, body, svg) {{
  return `<section class="chart"><h2>${{title}}</h2><p>${{body}}</p>${{svg}}</section>`;
}}

function renderAll(data) {{
  renderFlow(data);
  renderSummary(data);
  renderRunObservations(data);
  renderTopCharts(data);
  renderSelectedRun(data);
  renderBottomCharts(data);
  renderTable(data);
}}

function renderFlow(data) {{
  const el = document.getElementById('flowPanel');
  el.style.display = '';
  el.innerHTML = `<h2>Metric Calculation Flow</h2>
    <p>This diagnostic run has no MAX UAM decision. It turns user parameters into simulator states, then derives geometry, link-budget, resource, legacy queue, and safety-state diagnostics.</p>
    <div class="flow">
      <div class="flow-step"><strong>1. Parameters</strong><span>N sweep, seed, speed range, HWTL %, BS layout, battery, C2/app capacities, RS EIRP.</span></div>
      <div class="flow-step"><strong>2. Simulator</strong><span>Generate UAM positions, velocities, HOTL/HWTL states, SOC, serving BS, handoff, queue samples.</span></div>
      <div class="flow-step"><strong>3. Geometry</strong><span>For each snapshot, compute UAM-to-serving-BS 3D distance from position, lateral offset, and altitude.</span></div>
      <div class="flow-step"><strong>4. Link Budget</strong><span>3GPP-style LOS path loss uses PL = 28 + 22log10(d_m) + 20log10(f_GHz). RSRP = RS EIRP + RX gain - PL - system loss.</span></div>
      <div class="flow-step"><strong>5. Resources</strong><span>Map R_C2 and R_app into c2_only, joint_c2_app_on_c2, or split_c2_app utilization.</span></div>
      <div class="flow-step"><strong>6. Curves</strong><span>Aggregate p05/median/p95 across fleet snapshots and plot diagnostics vs N plus selected-N time/position views.</span></div>
    </div>`;
}}

function renderSummary(data) {{
  const el = document.getElementById('summary');
  el.style.display = '';
  const rows = data.rows;
  const nVals = [...new Set(rows.map(r => r.num_uams))].sort((a,b)=>a-b);
  el.innerHTML = `
    <h2>Run Summary</h2>
    <div class="summary-grid">
      <div class="summary-card"><strong>${{nVals[0]}}-${{nVals[nVals.length-1]}}</strong><span>UAM count range</span></div>
      <div class="summary-card"><strong>${{rangeText(rows,'path_loss_5ghz_p05','path_loss_5ghz_p95',1,' dB')}}</strong><span>5 GHz path loss range</span></div>
      <div class="summary-card"><strong>${{rangeText(rows,'path_loss_3p6ghz_p05','path_loss_3p6ghz_p95',1,' dB')}}</strong><span>3.6 GHz path loss range</span></div>
      <div class="summary-card"><strong>${{rangeText(rows,'rsrp_5ghz_p05','rsrp_5ghz_p95',1,' dBm')}}</strong><span>5 GHz RSRP range</span></div>
      <div class="summary-card"><strong>${{rangeText(rows,'rsrp_3p6ghz_p05','rsrp_3p6ghz_p95',1,' dBm')}}</strong><span>3.6 GHz RSRP range</span></div>
    </div>
    <p>Static outputs were also written to <code>${{data.output_dir}}</code>.</p>`;
}}

function valueAtLargestN(rows, mapping, field) {{
  const points = meanByN(rows, mapping, field);
  return points.length ? points[points.length - 1][1] : NaN;
}}

function renderRunObservations(data) {{
  const el = document.getElementById('keyObservations');
  const rows = data.rows;
  if (!rows || !rows.length) {{
    el.style.display = 'none';
    return;
  }}
  el.style.display = '';
  const nVals = [...new Set(rows.map(r => Number(r.num_uams)))].sort((a,b)=>a-b);
  const minN = nVals[0], maxN = nVals[nVals.length - 1];
  const pl5Range = rangeText(rows, 'path_loss_5ghz_p05', 'path_loss_5ghz_p95', 1, ' dB');
  const rsrp5Range = rangeText(rows, 'rsrp_5ghz_p05', 'rsrp_5ghz_p95', 1, ' dBm');
  const jointUtil = valueAtLargestN(rows, 'joint_c2_app_on_c2', 'c2_utilization_p95');
  const splitUtil = valueAtLargestN(rows, 'split_c2_app', 'c2_utilization_p95');
  const jointQ = valueAtLargestN(rows, 'joint_c2_app_on_c2', 'Q_C2_p05');
  const splitQ = valueAtLargestN(rows, 'split_c2_app', 'Q_C2_p05');
  const minSep = Math.min(...rows.map(r => Number(r.min_separation_time_s)).filter(Number.isFinite));
  const minSoc = Math.min(...rows.map(r => Number(r.min_soc)).filter(Number.isFinite));
  const resourceText = Number.isFinite(jointUtil) && Number.isFinite(splitUtil)
    ? `At the largest N (${{maxN}}), joint C2+app p95 C2 utilization is ${{jointUtil.toFixed(3)}} while c2_only/split C2 utilization is ${{splitUtil.toFixed(3)}}. This directly indicates whether application traffic is creating extra C2 resource pressure.`
    : 'Resource utilization could not be summarized for the largest N.';
  const qualityText = Number.isFinite(jointQ) && Number.isFinite(splitQ)
    ? `At the largest N, Q_C2_p05 is ${{jointQ.toFixed(3)}} for joint C2+app and ${{splitQ.toFixed(3)}} for split C2/app. A lower joint value means application traffic is harming C2 only when it shares the C2 resource.`
    : 'C2 quality could not be summarized for the largest N.';
  el.innerHTML = `<h2>Key Observations from This Run</h2>
    <ul class="observation-list">
      <li><strong>Link budget:</strong> Across N=${{minN}}-${{maxN}}, 5 GHz path loss ranges ${{pl5Range}} and 5 GHz RSRP ranges ${{rsrp5Range}}. These curves are mainly geometry/BS-association diagnostics, so they should not be expected to rise monotonically with N.</li>
      <li><strong>Resource coupling:</strong> ${{resourceText}}</li>
      <li><strong>C2 quality:</strong> ${{qualityText}}</li>
      <li><strong>Traffic and SOC diagnostics:</strong> The minimum observed separation time is ${{Number.isFinite(minSep) ? minSep.toFixed(3) + ' s' : 'N/A'}}, and the minimum SOC is ${{Number.isFinite(minSoc) ? minSoc.toFixed(3) : 'N/A'}}. These are operating-state diagnostics, not communication hard constraints in this run.</li>
    </ul>`;
}}

function renderTopCharts(data) {{
  const rows = data.rows;
  const m = preferredMapping(rows);
  const el = document.getElementById('chartsTop');
  el.style.display = '';
  const blocks = [];
  blocks.push(chartBlock('Path Loss vs UAM Count', 'Geometry-driven metric. It is not expected to rise monotonically with N unless BS association or geometry changes.',
    svgLines([
      {{label:'5 GHz median', color:COLORS.ghz5, points:meanByN(rows,m,'path_loss_5ghz_median')}},
      {{label:'3.6 GHz median', color:COLORS.ghz36, points:meanByN(rows,m,'path_loss_3p6ghz_median')}}
    ], 'Path Loss vs N', 'UAM count N', 'path loss dB')));
  blocks.push(chartBlock('RSRP vs UAM Count', 'Less negative dBm is stronger. This is also mainly geometry-driven in the current model.',
    svgLines([
      {{label:'5 GHz median', color:COLORS.ghz5, points:meanByN(rows,m,'rsrp_5ghz_median')}},
      {{label:'3.6 GHz median', color:COLORS.ghz36, points:meanByN(rows,m,'rsrp_3p6ghz_median')}}
    ], 'RSRP vs N', 'UAM count N', 'RSRP dBm')));
  el.innerHTML = blocks.join('');
}}

function renderBottomCharts(data) {{
  const rows = data.rows;
  const m = preferredMapping(rows);
  const el = document.getElementById('chartsBottom');
  el.style.display = '';
  const appRate = data.params && data.params.app_rate_mbps !== undefined ? Number(data.params.app_rate_mbps) : 6;
  const blocks = [];
  blocks.push(`<section class="chart"><h2>How Utilization Is Computed</h2>
    <p><code>R_C2 = ADS-B + C2 command + HOTL telemetry = 69 kbps/UAM</code>. HWTL application/video demand is <code>R_app = ${{appRate.toFixed(2)}} Mbps/HWTL UAM</code>.</p>
    <p><code>c2_only</code>: blue line, <code>sum(R_C2) / C2 capacity</code>. Application demand is ignored for this case, so no app line belongs to c2_only.</p>
    <p><code>joint_c2_app_on_c2</code>: red line, <code>sum(R_C2 + R_app for HWTL UAMs) / C2 capacity</code>. The two capacity parameters are not added; only C2 capacity is used.</p>
    <p><code>split_c2_app</code>: green line is <code>sum(R_C2) / C2 capacity</code>; orange line is <code>sum(R_app for HWTL UAMs) / application capacity</code>.</p>
  </section>`);
  blocks.push(chartBlock('Utilization vs UAM Count', 'This is where N should have the clearest effect. Joint mapping puts app traffic onto C2; c2_only/split is the shared C2-side reference because both place only R_C2 on C2. App split shows application-resource utilization separately.',
    svgLines([
      {{label:'C2 joint', color:COLORS.joint_c2_app_on_c2, points:meanByN(rows,'joint_c2_app_on_c2','c2_utilization_p95')}},
      {{label:'C2 c2_only/split', color:COLORS.c2_only, dash:'5,4', points:meanByN(rows,'c2_only','c2_utilization_p95')}},
      {{label:'App split', color:COLORS.app, points:meanByN(rows,'split_c2_app','app_utilization_p95')}}
    ], 'P95 Resource Utilization vs N', 'UAM count N', 'utilization')));
  blocks.push(chartBlock('C2 Quality vs UAM Count', 'Q_C2_p05 compares resource mappings using fixed diagnostic RSRP bounds: q_RSRP = clip((RSRP - (-100)) / ((-70) - (-100)), 0, 1). If joint C2+app is lower than c2_only and split C2/app, application traffic is harming C2 only when it shares the C2 resource.',
    svgLines([
      {{label:'Q_C2: c2_only/split', color:COLORS.c2_only, dash:'5,4', points:meanByN(rows,'c2_only','Q_C2_p05')}},
      {{label:'Q_C2: joint C2+app', color:COLORS.joint_c2_app_on_c2, points:meanByN(rows,'joint_c2_app_on_c2','Q_C2_p05')}},
    ], 'C2 Quality vs N', 'UAM count N', 'quality 0-1')));
  blocks.push(chartBlock('Separation vs UAM Count', 'Diagnostic only. Traffic dynamics are not yet coupled to communication-derived thresholds because the path-loss/RSRP/resource thresholds have not been confirmed. Separation is therefore shown as an operating-state curve, not as a hard stop or a communication-driven feedback effect.',
    svgLines([
      {{label:'min separation', color:COLORS.sep, points:meanByN(rows,m,'min_separation_time_s')}},
      {{label:'mean min separation', color:'#a855f7', points:meanByN(rows,m,'mean_min_separation_time_s')}}
    ], 'Separation Time vs N', 'UAM count N', 'seconds')));
  blocks.push(chartBlock('SOC vs UAM Count', 'Operational-state diagnostic. This is not used as communication capacity in this report.',
    svgLines([
      {{label:'min SOC', color:COLORS.soc, points:meanByN(rows,m,'min_soc')}},
      {{label:'mean final SOC', color:'#10b981', points:meanByN(rows,m,'mean_final_soc')}}
    ], 'SOC vs N', 'UAM count N', 'SOC fraction')));
  const rttBlock = chartBlock('RTT vs UAM Count', 'RTT is a legacy queue/network diagnostic. The baseline is about 30 ms from backhaul plus queue delay; max RTT can sit near 130 ms when at least one UAM is in handoff because the legacy model adds a 100 ms handoff penalty.',
    svgLines([
      {{label:'avg RTT', color:COLORS.c2_only, points:meanByN(rows,m,'avg_rtt_ms')}},
      {{label:'max RTT', color:COLORS.joint_c2_app_on_c2, points:meanByN(rows,m,'max_rtt_ms')}}
    ], 'RTT vs N', 'UAM count N', 'RTT ms'));
  const dropBlock = chartBlock('Drop Rate vs UAM Count', 'Drop rate is a legacy queue/network diagnostic. It remains near zero until per-BS message arrivals exceed the fixed message buffer; after that overflow drops increase with N. This is not the new C2/app resource utilization model.',
    svgLines([
      {{label:'drop rate', color:COLORS.joint_c2_app_on_c2, points:meanByN(rows,m,'drop_rate')}}
    ], 'Drop Rate vs N', 'UAM count N', 'drop fraction'));
  blocks.push(`<details><summary><strong>Appendix: Legacy RTT and Drop Diagnostics</strong></summary><p>These legacy queue/network diagnostics are retained for inspection, but they are not part of the main communication-resource narrative.</p>${{rttBlock}}${{dropBlock}}</details>`);
  el.innerHTML = blocks.join('');
}}

function median(values) {{
  if (!values.length) return 0;
  const arr = values.map(Number).filter(Number.isFinite).sort((a,b)=>a-b);
  if (!arr.length) return 0;
  const mid = (arr.length - 1) / 2;
  const lo = Math.floor(mid), hi = Math.ceil(mid);
  return (arr[lo] + arr[hi]) / 2;
}}

function aggregateTrace(trace, xField, yField, binSize=0) {{
  const groups = new Map();
  trace.forEach(row => {{
    let x = Number(row[xField]);
    if (!Number.isFinite(x)) return;
    if (xField === 'position_m') x = x / 1000.0;
    const key = binSize > 0 ? Math.round(x / binSize) * binSize : x;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(Number(row[yField]));
  }});
  return [...groups.entries()]
    .sort((a,b)=>Number(a[0])-Number(b[0]))
    .map(([x, vals]) => [Number(x), median(vals)]);
}}

function renderSelectedRun(data) {{
  const panel = document.getElementById('selectedPanel');
  const selected = data.selected_run;
  if (!selected || !selected.trace || !selected.trace.length) {{
    panel.style.display = 'none';
    return;
  }}
  panel.style.display = '';
  const trace = selected.trace;
  const html = [];
  html.push(`<h2>Selected-N Detailed Diagnostics</h2>`);
  html.push(`<p>Selected run defaults to the N value closest to 100 to keep the motion view readable. Current selected run: <code>N=${{selected.selected_n}}</code>, <code>seed=${{selected.selected_seed}}</code>, <code>mapping=${{selected.selected_mapping}}</code>. These plots use all UAM link samples from spatial snapshots, aggregated by median at each time or position bin.</p>`);
  html.push(chartBlock('Path Loss vs Time for Selected N', '5 GHz and 3.6 GHz are overlaid. This view shows the repeated rise/fall as UAMs move relative to serving BSs.',
    svgLines([
      {{label:'5 GHz median', color:COLORS.ghz5, points:aggregateTrace(trace,'time_s','path_loss_5ghz_db')}},
      {{label:'3.6 GHz median', color:COLORS.ghz36, points:aggregateTrace(trace,'time_s','path_loss_3p6ghz_db')}}
    ], 'Path Loss vs Time', 'time s', 'path loss dB')));
  html.push(chartBlock('Path Loss vs Position for Selected N', 'Position is binned in 1 km intervals. This makes BS-to-BS geometry visible even when fleet-level path loss vs N is nearly flat.',
    svgLines([
      {{label:'5 GHz median', color:COLORS.ghz5, points:aggregateTrace(trace,'position_m','path_loss_5ghz_db', 1)}},
      {{label:'3.6 GHz median', color:COLORS.ghz36, points:aggregateTrace(trace,'position_m','path_loss_3p6ghz_db', 1)}}
    ], 'Path Loss vs Position', 'position km', 'path loss dB')));
  html.push(chartBlock('RSRP vs Time for Selected N', 'Less negative dBm means stronger received signal. 3.6 GHz should remain stronger under equal EIRP assumptions.',
    svgLines([
      {{label:'5 GHz median', color:COLORS.ghz5, points:aggregateTrace(trace,'time_s','rsrp_5ghz_dbm')}},
      {{label:'3.6 GHz median', color:COLORS.ghz36, points:aggregateTrace(trace,'time_s','rsrp_3p6ghz_dbm')}}
    ], 'RSRP vs Time', 'time s', 'RSRP dBm')));
  html.push(chartBlock('RSRP vs Position for Selected N', 'Position-binned RSRP is the direct counterpart of path loss vs position.',
    svgLines([
      {{label:'5 GHz median', color:COLORS.ghz5, points:aggregateTrace(trace,'position_m','rsrp_5ghz_dbm', 1)}},
      {{label:'3.6 GHz median', color:COLORS.ghz36, points:aggregateTrace(trace,'position_m','rsrp_3p6ghz_dbm', 1)}}
    ], 'RSRP vs Position', 'position km', 'RSRP dBm')));
  html.push(`<section class="chart">
    <h2>Animated Corridor View</h2>
    <p>UAM positions come from simulator spatial snapshots. Blue means HOTL, red means HWTL. BS color follows snapshot load: green low, orange medium, red high. Large gaps are expected in this traffic model: when a follower is already farther than the target CTH gap, it holds free-flow/cruise speed instead of accelerating to close the gap; CTH-RV control only takes over once the gap is at or below the target headway.</p>
    <div class="motion-controls">
      <button class="secondary" id="selectedPlayBtn" onclick="toggleSelectedPlay()">Play</button>
      <input type="range" id="selectedTimeSlider" min="0" max="0" value="0" oninput="renderSelectedMotion(Number(this.value))">
      <span id="selectedTimeLabel"></span>
    </div>
    <div id="selectedMotion"></div>
  </section>`);
  panel.innerHTML = html.join('');
  setupSelectedMotion(selected);
}}

function setupSelectedMotion(selected) {{
  const slider = document.getElementById('selectedTimeSlider');
  if (!slider || !selected.spatial_snapshots || !selected.spatial_snapshots.length) return;
  slider.max = selected.spatial_snapshots.length - 1;
  slider.value = 0;
  renderSelectedMotion(0);
}}

function toggleSelectedPlay() {{
  const btn = document.getElementById('selectedPlayBtn');
  const slider = document.getElementById('selectedTimeSlider');
  if (!LAST || !LAST.selected_run || !slider) return;
  if (SELECTED_PLAY) {{
    clearInterval(SELECTED_PLAY);
    SELECTED_PLAY = null;
    if (btn) btn.textContent = 'Play';
    return;
  }}
  if (btn) btn.textContent = 'Pause';
  SELECTED_PLAY = setInterval(() => {{
    let v = Number(slider.value) + 1;
    if (v > Number(slider.max)) v = 0;
    slider.value = v;
    renderSelectedMotion(v);
  }}, 120);
}}

function renderSelectedMotion(idx) {{
  if (!LAST || !LAST.selected_run) return;
  const selected = LAST.selected_run;
  const snaps = selected.spatial_snapshots || [];
  if (!snaps.length) return;
  idx = Math.max(0, Math.min(idx, snaps.length - 1));
  const snap = snaps[idx];
  const label = document.getElementById('selectedTimeLabel');
  if (label) label.textContent = `t = ${{Number(snap.t).toFixed(1)}} s`;

  const w = 820, h = 230;
  const pad = {{l: 52, r: 28, t: 36, b: 46}};
  const cw = w - pad.l - pad.r;
  const y0 = h / 2;
  const L = Number(selected.corridor_length_m || 80000);
  const sx = pos => pad.l + (Number(pos) / L) * cw;
  let svg = `<svg viewBox="0 0 ${{w}} ${{h}}" role="img" aria-label="Animated corridor">`;
  svg += `<rect x="0" y="0" width="${{w}}" height="${{h}}" fill="#fff"/>`;
  svg += `<text x="${{pad.l}}" y="24" font-size="15" font-weight="700">Corridor Motion Snapshot</text>`;
  svg += `<line x1="${{pad.l}}" y1="${{y0}}" x2="${{pad.l+cw}}" y2="${{y0}}" stroke="#cbd5e1" stroke-width="4"/>`;
  for (let i = 0; i <= 8; i++) {{
    const km = (L / 1000) * i / 8;
    const x = pad.l + cw * i / 8;
    svg += `<line x1="${{x}}" y1="${{y0+20}}" x2="${{x}}" y2="${{y0+26}}" stroke="#64748b"/>`;
    svg += `<text x="${{x}}" y="${{y0+42}}" text-anchor="middle" font-size="10" fill="#64748b">${{km.toFixed(0)}} km</text>`;
  }}
  (selected.base_stations || []).forEach(bs => {{
    const x = sx(bs.x);
    const load = Number((snap.bs_loads || {{}})[bs.id] || 0);
    const color = load > 0.85 ? '#dc2626' : (load > 0.6 ? '#f59e0b' : '#16a34a');
    svg += `<rect x="${{x-6}}" y="${{y0+12}}" width="12" height="12" fill="${{color}}" rx="2"><title>${{bs.id}} load=${{(load*100).toFixed(1)}}%</title></rect>`;
    svg += `<text x="${{x}}" y="${{y0+38}}" text-anchor="middle" font-size="9" fill="#64748b">${{bs.id.replace('BS','')}}</text>`;
  }});
  (snap.uams || []).forEach(uam => {{
    const x = sx(uam.pos);
    const lane = Number(uam.lane || 0);
    const y = y0 - 12 - lane * 16;
    const color = uam.mode === 'HWTL' ? '#dc2626' : '#2563eb';
    if (uam.bs) {{
      const bs = (selected.base_stations || []).find(item => item.id === uam.bs);
      if (bs) svg += `<line x1="${{x.toFixed(1)}}" y1="${{y}}" x2="${{sx(bs.x).toFixed(1)}}" y2="${{y0+12}}" stroke="${{color}}" stroke-width="0.45" opacity="0.24"/>`;
    }}
    svg += `<circle cx="${{x.toFixed(1)}}" cy="${{y}}" r="3.5" fill="${{color}}"><title>${{uam.id}} ${{uam.mode}} pos=${{Number(uam.pos).toFixed(0)}}m bs=${{uam.bs || 'NONE'}}</title></circle>`;
  }});
  svg += `<circle cx="${{pad.l}}" cy="56" r="4" fill="#2563eb"/><text x="${{pad.l+8}}" y="60" font-size="11" fill="#475569">HOTL</text>`;
  svg += `<circle cx="${{pad.l+62}}" cy="56" r="4" fill="#dc2626"/><text x="${{pad.l+70}}" y="60" font-size="11" fill="#475569">HWTL</text>`;
  svg += `<rect x="${{pad.l+128}}" y="52" width="9" height="9" fill="#16a34a" rx="2"/><text x="${{pad.l+142}}" y="60" font-size="11" fill="#475569">BS low load</text>`;
  svg += `<rect x="${{pad.l+224}}" y="52" width="9" height="9" fill="#f59e0b" rx="2"/><text x="${{pad.l+238}}" y="60" font-size="11" fill="#475569">medium</text>`;
  svg += `<rect x="${{pad.l+292}}" y="52" width="9" height="9" fill="#dc2626" rx="2"/><text x="${{pad.l+306}}" y="60" font-size="11" fill="#475569">high</text>`;
  svg += `<text x="${{pad.l+cw/2}}" y="${{h-8}}" text-anchor="middle" font-size="12" font-weight="700" fill="#475569">Corridor position</text>`;
  svg += '</svg>';
  const el = document.getElementById('selectedMotion');
  if (el) el.innerHTML = svg;
}}

function renderTable(data) {{
  const panel = document.getElementById('tablePanel');
  const table = document.getElementById('table');
  panel.style.display = '';
  const fields = ['num_uams','resource_mapping','path_loss_5ghz_median','rsrp_5ghz_median','c2_utilization_p95','app_utilization_p95','q_rsrp_c2_p05','q_load_c2_p05','Q_C2_p05','avg_rtt_ms','p95_rtt_ms','max_rtt_ms','drop_rate','min_separation_time_s','total_separation_violations','min_soc'];
  let html = '<table><thead><tr>' + fields.map(f => `<th>${{f}}</th>`).join('') + '</tr></thead><tbody>';
  data.rows.forEach(r => {{
    html += '<tr>' + fields.map(f => {{
      const v = r[f];
      return `<td>${{typeof v === 'number' ? fmt(v) : v}}</td>`;
    }}).join('') + '</tr>';
  }});
  html += '</tbody></table>';
  table.innerHTML = html;
}}

function collectSensitivityParams() {{
  const payload = collectParams();
  payload.sensitivity_n = document.getElementById('sensitivity_n').value;
  payload.sensitivity_seed = document.getElementById('sensitivity_seed').value;
  payload.sensitivity_target_metric = document.getElementById('sensitivity_target_metric').value;
  payload.sensitivity_target_mapping = document.getElementById('sensitivity_target_mapping').value;
  return payload;
}}

async function runSensitivity() {{
  const btn = document.getElementById('sensitivityBtn');
  const status = document.getElementById('sensitivityStatus');
  btn.disabled = true;
  status.className = 'status';
  status.textContent = 'Running selected-N sensitivity analysis...';
  try {{
    const res = await fetch('/api/sensitivity', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(collectSensitivityParams())
    }});
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || 'Unknown error');
    renderSensitivity(data);
    status.textContent = `Done. ${{data.oat_rows.length}} OAT rows, ${{data.heatmap_cells.length}} heatmap cells, ${{data.simulation_runs}} simulator runs.`;
  }} catch (err) {{
    status.className = 'status error';
    status.textContent = String(err.stack || err);
  }} finally {{
    btn.disabled = false;
  }}
}}

function sensitivityRows(data, parameter, mapping, metric) {{
  return data.oat_rows
    .filter(r => r.sensitivity_parameter === parameter && r.resource_mapping === mapping)
    .sort((a,b) => Number(a.parameter_value) - Number(b.parameter_value))
    .map(r => [Number(r.parameter_value), Number(r[metric])]);
}}

function sensitivityOatSeries(data, parameter, metric) {{
  if (metric === 'Q_C2_p05') {{
    return [
      {{label:'Q_C2_p05: c2_only/split', color:COLORS.c2_only, dash:'5,4', points:sensitivityRows(data, parameter, 'c2_only', metric)}},
      {{label:'Q_C2_p05: joint C2+app', color:COLORS.joint_c2_app_on_c2, points:sensitivityRows(data, parameter, 'joint_c2_app_on_c2', metric)}}
    ];
  }}
  if (metric === 'c2_utilization_p95') {{
    return [
      {{label:'C2 utilization p95: c2_only/split', color:COLORS.c2_only, dash:'5,4', points:sensitivityRows(data, parameter, 'c2_only', metric)}},
      {{label:'C2 utilization p95: joint C2+app', color:COLORS.joint_c2_app_on_c2, points:sensitivityRows(data, parameter, 'joint_c2_app_on_c2', metric)}},
      {{label:'App utilization p95: split', color:COLORS.app, points:sensitivityRows(data, parameter, 'split_c2_app', 'app_utilization_p95')}}
    ];
  }}
  return [
    {{label:`${{metric}}: all mappings`, color:COLORS.split_c2_app, points:sensitivityRows(data, parameter, 'split_c2_app', metric)}}
  ];
}}

function renderTornado(rows) {{
  if (!rows.length) return '<p>No tornado data.</p>';
  const maxEffect = Math.max(...rows.map(r => Number(r.effect)), 1e-9);
  let html = '<div>';
  rows.forEach(row => {{
    const width = Math.max(2, Number(row.effect) / maxEffect * 100);
    html += `<div class="bar-row">
      <div>${{row.parameter_label}}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${{width.toFixed(1)}}%"></div></div>
      <div>${{Number(row.effect).toFixed(4)}}</div>
    </div>`;
  }});
  html += '</div>';
  return html;
}}

function heatColor(value, min, max) {{
  const t = max === min ? 0.5 : (Number(value) - min) / (max - min);
  const hue = 8 + 140 * Math.max(0, Math.min(1, t));
  return `hsl(${{hue}}, 72%, 78%)`;
}}

function renderHeatmap(cells, interactionId) {{
  const subset = cells.filter(c => c.interaction_id === interactionId);
  if (!subset.length) return '<p>No heatmap data.</p>';
  const xs = [...new Set(subset.map(c => Number(c.x_value)))].sort((a,b)=>a-b);
  const ys = [...new Set(subset.map(c => Number(c.y_value)))].sort((a,b)=>a-b);
  const values = subset.map(c => Number(c.value));
  const min = Math.min(...values), max = Math.max(...values);
  const first = subset[0];
  const byKey = new Map(subset.map(c => [`${{Number(c.x_value)}}|${{Number(c.y_value)}}`, c]));
  let html = `<h3>${{first.interaction_label}}</h3><p>Each cell is <code>${{first.metric}}</code> for <code>${{first.mapping}}</code> after rerunning the selected-N diagnostic with only these two parameters changed. X axis: ${{first.x_label}}. Y axis: ${{first.y_label}}. All other page parameters are fixed at the baseline values.</p>`;
  html += `<div class="heatmap-grid" style="grid-template-columns: 92px repeat(${{xs.length}}, 1fr)">`;
  html += '<div class="heatmap-label"></div>';
  xs.forEach(x => html += `<div class="heatmap-label">${{x}}</div>`);
  ys.forEach(y => {{
    html += `<div class="heatmap-label">${{y}}</div>`;
    xs.forEach(x => {{
      const cell = byKey.get(`${{x}}|${{y}}`);
      const v = cell ? Number(cell.value) : NaN;
      const bg = Number.isFinite(v) ? heatColor(v, min, max) : '#f1f5f9';
      html += `<div class="heatmap-cell" style="background:${{bg}}">${{Number.isFinite(v) ? v.toFixed(3) : 'NA'}}</div>`;
    }});
  }});
  html += '</div>';
  return html;
}}

function renderSensitivity(data) {{
  const el = document.getElementById('sensitivityResults');
  const setup = data.setup;
  const metric = setup.target_metric;
  const mapping = setup.target_mapping;
  const blocks = [];
  blocks.push(`<section class="chart"><h2>Sensitivity Questions</h2>
    <div class="flow">
      <div class="flow-step"><strong>Question 1 - Infrastructure sensitivity</strong><span>How strongly do BS count and BS capacity move the communication bottleneck?</span></div>
      <div class="flow-step"><strong>Question 2 - Demand sensitivity</strong><span>Under what HWTL fraction and application-rate conditions does application traffic stress C2 or app resources?</span></div>
      <div class="flow-step"><strong>Question 3 - Traffic sensitivity</strong><span>Do speed and headway create an operational bottleneck before communication resources become binding?</span></div>
      <div class="flow-step"><strong>Question 4 - C2 quality formulation sensitivity</strong><span>When Q_C2 changes, is it driven by real load/RSRP changes or by the diagnostic normalization choice?</span></div>
    </div>
  </section>`);
  blocks.push(`<section class="chart"><h2>1. Parameter Sweep Setup</h2>
    <p>Selected N: <code>${{setup.selected_n}}</code>; seed: <code>${{setup.selected_seed}}</code>; target metric: <code>${{metric}}</code>; target mapping: <code>${{mapping}}</code>. One-at-a-time curves change one parameter only; heatmaps change one parameter pair only. All other values stay at the current page settings.</p>
    <p>For C2-side metrics, <code>c2_only</code> and <code>split_c2_app</code> are merged as <code>c2_only/split</code> because both put only R_C2 on the C2 resource. The separate <code>App utilization p95: split</code> line is added when the target is utilization.</p>
  </section>`);

  const oatCharts = Object.entries(setup.oat_sweeps).map(([parameter, spec]) => {{
    return chartBlock(spec.label, `One-at-a-time sweep for ${{spec.label}}. Unit: ${{spec.unit || 'count/value'}}.`,
      svgLines(sensitivityOatSeries(data, parameter, metric), `${{spec.label}} sensitivity`, spec.label, metric));
  }}).join('');
  blocks.push(`<section class="chart"><h2>2. One-at-a-time Sensitivity Curves</h2><p>Each plot changes one parameter while keeping the current page settings fixed. For Q_C2 or C2 utilization, the joint line tests whether application traffic harms C2 only when app traffic shares the C2 resource; the c2_only/split line is the C2-side reference.</p>${{oatCharts}}</section>`);

  blocks.push(`<section class="chart"><h2>3. Tornado Plot at Selected N</h2>
    <p>Each bar is a one-parameter effect size. It is computed as <code>max(${{metric}}) - min(${{metric}})</code> over that parameter's one-at-a-time sweep for <code>${{mapping}}</code>. Larger bars mean that changing that parameter moves the selected target metric more strongly.</p>
    ${{renderTornado(data.tornado_rows)}}
  </section>`);

  const heatmaps = [...new Set(data.heatmap_cells.map(c => c.interaction_id))]
    .map(id => renderHeatmap(data.heatmap_cells, id)).join('');
  blocks.push(`<section class="chart"><h2>4. 2D Interaction Heatmaps</h2>
    <p>The first two heatmaps use <code>Q_C2_p05</code>; speed x headway uses <code>min_separation_time_s</code>. The number inside each cell is the resulting metric value for that parameter pair at the selected N and seed. Color is relative within each heatmap: greener/higher means larger metric value, redder/lower means smaller metric value. These are diagnostic surfaces, not thresholds.</p>
    ${{heatmaps}}
  </section>`);

  blocks.push(`<section class="chart"><h2>5. Key Observations</h2>
    <ul class="observation-list">${{data.observations.map(item => `<li>${{item}}</li>`).join('')}}</ul>
  </section>`);
  el.innerHTML = blocks.join('');
}}

loadDefaults();
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, body_text: str) -> None:
        body = body_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send_html(_html_page())
            return
        self.send_error(404, "Not found")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in ("/api/run", "/api/sensitivity"):
            self.send_error(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if path == "/api/run":
                self._send_json(_run_sweep(payload))
            else:
                self._send_json(_run_sensitivity(payload))
        except Exception as exc:  # keep browser errors inspectable
            self._send_json({
                "ok": False,
                "error": str(exc),
                "traceback": traceback.format_exc(),
            }, status=500)

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.address_string()} - {fmt % args}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve interactive N-sweep runner.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8051)
    parser.add_argument("--open", action="store_true", help="Open the page in the default browser.")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}"
    print(f"N-sweep interactive server running at {url}")
    print("Press Ctrl+C to stop.")
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
