"""Fleet-level diagnostic metrics for UAM-count sweeps.

These helpers compute the new communication diagnostics after a simulator run.
They do not alter simulator pass/fail classification, serving-BS selection,
handover, latency, drop, or traffic motion.
"""

from __future__ import annotations

from statistics import mean

from uam_sim.channel_diagnostics import (
    APPLICATION_FREQUENCY_MHZ,
    C2_FREQUENCY_MHZ,
    distance_3d_m,
    path_loss_3gpp_los_db,
    rsrp_dbm,
)


RESOURCE_MAPPINGS = ("c2_only", "joint_c2_app_on_c2", "split_c2_app")
RSRP_C2_BAD_DBM = -100.0
RSRP_C2_GOOD_DBM = -70.0


def percentile(values: list[float], q: float) -> float:
    """Return a linearly interpolated percentile."""
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * float(q)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def clipped_linear_quality(value: float, fail_value: float, good_value: float) -> float:
    """Map a larger-is-better value to [0, 1]."""
    if good_value <= fail_value:
        raise ValueError("good_value must be greater than fail_value")
    raw = (float(value) - float(fail_value)) / (float(good_value) - float(fail_value))
    return max(0.0, min(1.0, raw))


def load_quality(utilization: float) -> float:
    """Diagnostic load quality: continuous 1-utilization curve clipped to [0, 1]."""
    return max(0.0, min(1.0, 1.0 - float(utilization)))


def rsrp_quality(rsrp_dbm_value: float) -> float:
    """Diagnostic C2 RSRP quality using fixed -100/-70 dBm bounds."""
    return clipped_linear_quality(
        rsrp_dbm_value,
        fail_value=RSRP_C2_BAD_DBM,
        good_value=RSRP_C2_GOOD_DBM,
    )


def traffic_rates_bps(config: dict) -> dict:
    """Return separated C2 and application demand rates for one UAM."""
    traffic = config["traffic"]
    adsb_rate = traffic.get(
        "adsb_rate_bps",
        traffic.get("bsm_size_bytes", 300) * 8 * traffic.get("bsm_rate_hz", 10),
    )
    c2_command_rate = traffic.get("c2_command_rate_bps", 10_000)
    hotl_telemetry_rate = traffic.get("c2_telemetry_hotl_bps", traffic.get("hotl_rate_bps", 35_000))
    hwtl_video_rate = traffic.get("c2_telemetry_hwtl_bps", traffic.get("hwtl_rate_bps", 6_000_000))

    return {
        "c2_rate_bps": float(adsb_rate + c2_command_rate + hotl_telemetry_rate),
        "app_hwtl_rate_bps": float(hwtl_video_rate),
    }


def calibrate_rsrp_quality(
    simulation_result: dict,
    *,
    rs_eirp_dbm: float = 46.0,
    rx_gain_dbi: float = 0.0,
    system_loss_db: float = 0.0,
    fail_quantile: float = 0.05,
    good_quantile: float = 0.75,
) -> dict:
    """Calibrate C2 RSRP quality from a baseline run distribution."""
    samples = _collect_link_samples(
        simulation_result,
        rs_eirp_dbm=rs_eirp_dbm,
        rx_gain_dbi=rx_gain_dbi,
        system_loss_db=system_loss_db,
    )
    rsrp_values = [sample["rsrp_5ghz_dbm"] for sample in samples]
    fail_value = percentile(rsrp_values, fail_quantile)
    good_value = percentile(rsrp_values, good_quantile)
    if good_value <= fail_value:
        good_value = fail_value + 1e-6
    return {
        "fail_quantile": fail_quantile,
        "good_quantile": good_quantile,
        "rsrp_c2_fail_dbm": fail_value,
        "rsrp_c2_good_dbm": good_value,
    }


def summarize_new_metrics(
    simulation_result: dict,
    *,
    resource_mapping: str,
    c2_capacity_mbps: float,
    app_capacity_mbps: float,
    rsrp_c2_fail_dbm: float = RSRP_C2_BAD_DBM,
    rsrp_c2_good_dbm: float = RSRP_C2_GOOD_DBM,
    rs_eirp_dbm: float = 46.0,
    rx_gain_dbi: float = 0.0,
    system_loss_db: float = 0.0,
) -> dict:
    """Return one fleet-level row of new diagnostic metrics."""
    if resource_mapping not in RESOURCE_MAPPINGS:
        raise ValueError(f"Unknown resource_mapping: {resource_mapping}")

    cfg = simulation_result["config"]
    metrics_dict = simulation_result["metrics"].to_dict()
    summary = metrics_dict["summary"]
    snapshots = metrics_dict.get("spatial_snapshots", [])
    rates = traffic_rates_bps(cfg)
    c2_rate_bps = rates["c2_rate_bps"]
    app_hwtl_rate_bps = rates["app_hwtl_rate_bps"]
    c2_capacity_bps = float(c2_capacity_mbps) * 1_000_000.0
    app_capacity_bps = float(app_capacity_mbps) * 1_000_000.0

    link_samples = _collect_link_samples(
        simulation_result,
        rs_eirp_dbm=rs_eirp_dbm,
        rx_gain_dbi=rx_gain_dbi,
        system_loss_db=system_loss_db,
    )
    by_time = _samples_by_time(link_samples)

    c2_util_samples = []
    app_util_samples = []
    q_rsrp_samples = []
    q_load_samples = []
    q_c2_samples = []
    total_c2_demand_by_step = []
    total_app_demand_by_step = []

    bs_ids = [str(bs["id"]) for bs in cfg["base_stations"]]
    for snapshot in snapshots:
        bs_c2_demand = {bs_id: 0.0 for bs_id in bs_ids}
        bs_app_demand = {bs_id: 0.0 for bs_id in bs_ids}
        snapshot_samples = by_time.get(float(snapshot["t"]), [])

        for sample in snapshot_samples:
            serving_bs_id = sample["serving_bs_id"]
            if serving_bs_id not in bs_c2_demand:
                continue
            app_rate = app_hwtl_rate_bps if sample["mode"] == "HWTL" else 0.0
            if resource_mapping == "c2_only":
                bs_c2_demand[serving_bs_id] += c2_rate_bps
            elif resource_mapping == "joint_c2_app_on_c2":
                bs_c2_demand[serving_bs_id] += c2_rate_bps + app_rate
            elif resource_mapping == "split_c2_app":
                bs_c2_demand[serving_bs_id] += c2_rate_bps
                bs_app_demand[serving_bs_id] += app_rate

        c2_utils = {
            bs_id: demand / c2_capacity_bps if c2_capacity_bps > 0.0 else 0.0
            for bs_id, demand in bs_c2_demand.items()
        }
        app_utils = {
            bs_id: demand / app_capacity_bps if app_capacity_bps > 0.0 else 0.0
            for bs_id, demand in bs_app_demand.items()
        }
        c2_util_samples.extend(c2_utils.values())
        app_util_samples.extend(app_utils.values())
        total_c2_demand_by_step.append(sum(bs_c2_demand.values()))
        total_app_demand_by_step.append(sum(bs_app_demand.values()))

        for sample in snapshot_samples:
            serving_bs_id = sample["serving_bs_id"]
            if serving_bs_id not in c2_utils:
                q_rsrp = 0.0
                q_load = 0.0
            else:
                q_rsrp = clipped_linear_quality(
                    sample["rsrp_5ghz_dbm"],
                    fail_value=rsrp_c2_fail_dbm,
                    good_value=rsrp_c2_good_dbm,
                )
                q_load = load_quality(c2_utils[serving_bs_id])
            q_rsrp_samples.append(q_rsrp)
            q_load_samples.append(q_load)
            q_c2_samples.append(min(q_rsrp, q_load))

    path_loss_5 = [sample["path_loss_5ghz_db"] for sample in link_samples]
    rsrp_5 = [sample["rsrp_5ghz_dbm"] for sample in link_samples]
    path_loss_36 = [sample["path_loss_3p6ghz_db"] for sample in link_samples]
    rsrp_36 = [sample["rsrp_3p6ghz_dbm"] for sample in link_samples]

    num_uams = int(cfg["uams"]["num_uams"])
    corridor = cfg["corridors"][0]
    density = num_uams / ((float(corridor["length_m"]) / 1000.0) * float(corridor.get("num_lanes", 1)))
    rtt_samples = [float(value) for value in metrics_dict.get("rtt_samples", [])]
    total_dropped = float(summary.get("total_msgs_dropped", 0.0))
    total_processed = float(summary.get("total_msgs_processed", 0.0))

    return {
        "num_uams": num_uams,
        "resource_mapping": resource_mapping,
        "seed": int(cfg["simulation"]["random_seed"]),
        "duration_s": float(cfg["simulation"]["t_end"]),
        "c2_capacity_mbps": float(c2_capacity_mbps),
        "app_capacity_mbps": float(app_capacity_mbps),
        "density_uams_per_km_lane": density,
        "path_loss_5ghz_p05": percentile(path_loss_5, 0.05),
        "path_loss_5ghz_median": percentile(path_loss_5, 0.50),
        "path_loss_5ghz_p95": percentile(path_loss_5, 0.95),
        "rsrp_5ghz_p05": percentile(rsrp_5, 0.05),
        "rsrp_5ghz_median": percentile(rsrp_5, 0.50),
        "rsrp_5ghz_p95": percentile(rsrp_5, 0.95),
        "path_loss_3p6ghz_p05": percentile(path_loss_36, 0.05),
        "path_loss_3p6ghz_median": percentile(path_loss_36, 0.50),
        "path_loss_3p6ghz_p95": percentile(path_loss_36, 0.95),
        "rsrp_3p6ghz_p05": percentile(rsrp_36, 0.05),
        "rsrp_3p6ghz_median": percentile(rsrp_36, 0.50),
        "rsrp_3p6ghz_p95": percentile(rsrp_36, 0.95),
        "c2_utilization_mean": mean(c2_util_samples) if c2_util_samples else 0.0,
        "c2_utilization_p95": percentile(c2_util_samples, 0.95),
        "c2_utilization_max": max(c2_util_samples) if c2_util_samples else 0.0,
        "app_utilization_mean": mean(app_util_samples) if app_util_samples else 0.0,
        "app_utilization_p95": percentile(app_util_samples, 0.95),
        "app_utilization_max": max(app_util_samples) if app_util_samples else 0.0,
        "q_rsrp_c2_p05": percentile(q_rsrp_samples, 0.05),
        "q_rsrp_c2_median": percentile(q_rsrp_samples, 0.50),
        "q_load_c2_p05": percentile(q_load_samples, 0.05),
        "q_load_c2_median": percentile(q_load_samples, 0.50),
        "Q_C2_p05": percentile(q_c2_samples, 0.05),
        "Q_C2_median": percentile(q_c2_samples, 0.50),
        "mean_total_c2_demand_mbps": (mean(total_c2_demand_by_step) / 1_000_000.0)
        if total_c2_demand_by_step
        else 0.0,
        "mean_total_app_demand_mbps": (mean(total_app_demand_by_step) / 1_000_000.0)
        if total_app_demand_by_step
        else 0.0,
        "avg_rtt_ms": (mean(rtt_samples) * 1000.0) if rtt_samples else 0.0,
        "p95_rtt_ms": percentile(rtt_samples, 0.95) * 1000.0 if rtt_samples else 0.0,
        "max_rtt_ms": max(rtt_samples) * 1000.0 if rtt_samples else 0.0,
        "drop_rate": float(summary.get("drop_rate", 0.0)),
        "total_msgs_dropped": int(total_dropped),
        "total_msgs_processed": int(total_processed),
        "min_separation_time_s": summary.get("min_separation_time_s", 0.0),
        "mean_min_separation_time_s": summary.get("mean_min_separation_time_s", 0.0),
        "total_separation_violations": summary.get("total_separation_violations", 0),
        "min_soc": summary.get("min_soc", 1.0),
        "mean_final_soc": summary.get("mean_final_soc", 1.0),
    }


def detailed_link_trace(
    simulation_result: dict,
    *,
    rs_eirp_dbm: float = 46.0,
    rx_gain_dbi: float = 0.0,
    system_loss_db: float = 0.0,
) -> list[dict]:
    """Return per-UAM link samples for selected-run diagnostic plots."""
    return _collect_link_samples(
        simulation_result,
        rs_eirp_dbm=rs_eirp_dbm,
        rx_gain_dbi=rx_gain_dbi,
        system_loss_db=system_loss_db,
    )


def _samples_by_time(samples: list[dict]) -> dict[float, list[dict]]:
    by_time: dict[float, list[dict]] = {}
    for sample in samples:
        by_time.setdefault(float(sample["time_s"]), []).append(sample)
    return by_time


def _collect_link_samples(
    simulation_result: dict,
    *,
    rs_eirp_dbm: float = 46.0,
    rx_gain_dbi: float = 0.0,
    system_loss_db: float = 0.0,
) -> list[dict]:
    cfg = simulation_result["config"]
    metrics_dict = simulation_result["metrics"].to_dict()
    corridor_altitude_m = float(cfg["corridors"][0]["altitude_m"])
    base_stations = {str(bs["id"]): bs for bs in cfg["base_stations"]}

    samples = []
    for snapshot in metrics_dict.get("spatial_snapshots", []):
        for uam in snapshot.get("uams", []):
            position_m = float(uam["pos"])
            distances = {
                bs_id: distance_3d_m(position_m, bs_cfg, corridor_altitude_m)
                for bs_id, bs_cfg in base_stations.items()
            }
            nearest_bs_id = min(distances, key=distances.get)
            serving_bs_id = str(uam.get("bs") or "NONE")
            link_bs_id = serving_bs_id if serving_bs_id in distances else nearest_bs_id
            distance_m = distances[link_bs_id]
            path_loss_5 = path_loss_3gpp_los_db(distance_m, C2_FREQUENCY_MHZ)
            path_loss_36 = path_loss_3gpp_los_db(distance_m, APPLICATION_FREQUENCY_MHZ)
            samples.append({
                "time_s": float(snapshot["t"]),
                "uam_id": str(uam["id"]),
                "position_m": position_m,
                "velocity_mps": float(uam.get("vel", 0.0)),
                "lane": int(uam.get("lane", 0)),
                "mode": str(uam["mode"]),
                "serving_bs_id": serving_bs_id,
                "nearest_bs_id": nearest_bs_id,
                "distance_m": distance_m,
                "path_loss_5ghz_db": path_loss_5,
                "rsrp_5ghz_dbm": rsrp_dbm(
                    path_loss_5,
                    rs_eirp_dbm=rs_eirp_dbm,
                    rx_gain_dbi=rx_gain_dbi,
                    system_loss_db=system_loss_db,
                ),
                "path_loss_3p6ghz_db": path_loss_36,
                "rsrp_3p6ghz_dbm": rsrp_dbm(
                    path_loss_36,
                    rs_eirp_dbm=rs_eirp_dbm,
                    rx_gain_dbi=rx_gain_dbi,
                    system_loss_db=system_loss_db,
                ),
            })
    if not samples:
        raise ValueError("No spatial snapshots are available for new-metric aggregation")
    return samples
