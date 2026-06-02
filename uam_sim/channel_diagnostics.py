"""Path-loss and RSRP diagnostics for simulator outputs.

This module is intentionally diagnostic-only.  It computes link-budget traces
from recorded UAM positions and does not change serving-BS selection,
handover, throughput, drop, or capacity logic.
"""

from __future__ import annotations

import math
from statistics import median


C2_FREQUENCY_MHZ = 5000.0
APPLICATION_FREQUENCY_MHZ = 3600.0
DEFAULT_RS_EIRP_DBM = 46.0
DEFAULT_RX_GAIN_DBI = 0.0
DEFAULT_SYSTEM_LOSS_DB = 0.0


TRACE_FIELDS = [
    "time_s",
    "uam_id",
    "position_m",
    "velocity_mps",
    "serving_bs_id",
    "nearest_bs_id",
    "distance_to_serving_bs_m",
    "path_loss_5ghz_db",
    "rsrp_5ghz_dbm",
    "path_loss_3p6ghz_db",
    "rsrp_3p6ghz_dbm",
    "serving_bs_load_factor",
]


def path_loss_3gpp_los_db(distance_m: float, frequency_mhz: float) -> float:
    """Return the requested 3GPP-style LOS path loss in dB.

    Formula:
        PL_dB = 28 + 22 log10(d_m) + 20 log10(f_GHz)
    """
    if distance_m <= 0.0:
        raise ValueError("distance_m must be positive")
    if frequency_mhz <= 0.0:
        raise ValueError("frequency_mhz must be positive")
    frequency_ghz = float(frequency_mhz) / 1000.0
    return 28.0 + 22.0 * math.log10(float(distance_m)) + 20.0 * math.log10(frequency_ghz)


def fspl_db(distance_m: float, frequency_mhz: float) -> float:
    """Backward-compatible alias for the active path-loss model."""
    return path_loss_3gpp_los_db(distance_m, frequency_mhz)


def rsrp_dbm(
    path_loss_db: float,
    *,
    rs_eirp_dbm: float = DEFAULT_RS_EIRP_DBM,
    rx_gain_dbi: float = DEFAULT_RX_GAIN_DBI,
    system_loss_db: float = DEFAULT_SYSTEM_LOSS_DB,
) -> float:
    """Return diagnostic RSRP proxy in dBm from a simple link budget."""
    return (
        float(rs_eirp_dbm)
        + float(rx_gain_dbi)
        - float(path_loss_db)
        - float(system_loss_db)
    )


def distance_3d_m(uam_position_m: float, bs_cfg: dict, corridor_altitude_m: float) -> float:
    """Return 3D UAM-to-BS distance using corridor x, BS lateral offset, altitude."""
    bs_x, bs_y = bs_cfg["position"]
    dx = float(bs_x) - float(uam_position_m)
    dy = float(bs_y)
    dz = float(corridor_altitude_m)
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def select_representative_uam_id(snapshots: list[dict], requested_uam_id: str = "UAM001") -> str:
    """Pick requested UAM if present; otherwise use the first active UAM in snapshots."""
    seen = []
    for snapshot in snapshots:
        for uam in snapshot.get("uams", []):
            uid = str(uam["id"])
            if uid == requested_uam_id:
                return uid
            seen.append(uid)
    if not seen:
        raise ValueError("No active UAM snapshots are available")
    return seen[0]


def build_channel_trace(
    simulation_result: dict,
    *,
    requested_uam_id: str = "UAM001",
    rs_eirp_dbm: float = DEFAULT_RS_EIRP_DBM,
    rx_gain_dbi: float = DEFAULT_RX_GAIN_DBI,
    system_loss_db: float = DEFAULT_SYSTEM_LOSS_DB,
) -> tuple[str, list[dict]]:
    """Build a per-snapshot channel trace for one representative UAM.

    Path loss and RSRP are computed against the current serving BS when one is
    present.  If the UAM has no serving BS in a snapshot, the nearest BS is used
    for diagnostic continuity and the serving BS field is reported as "NONE".
    """
    cfg = simulation_result["config"]
    metrics_dict = simulation_result["metrics"].to_dict()
    snapshots = metrics_dict.get("spatial_snapshots", [])
    target_uam_id = select_representative_uam_id(snapshots, requested_uam_id)

    corridor_cfg = cfg["corridors"][0]
    corridor_altitude_m = float(corridor_cfg["altitude_m"])
    base_stations = {str(bs["id"]): bs for bs in cfg["base_stations"]}

    rows = []
    for snapshot in snapshots:
        uam = next(
            (item for item in snapshot.get("uams", []) if str(item["id"]) == target_uam_id),
            None,
        )
        if uam is None:
            continue

        position_m = float(uam["pos"])
        distances = {
            bs_id: distance_3d_m(position_m, bs_cfg, corridor_altitude_m)
            for bs_id, bs_cfg in base_stations.items()
        }
        nearest_bs_id = min(distances, key=distances.get)
        serving_bs_id = str(uam.get("bs") or "NONE")
        link_bs_id = serving_bs_id if serving_bs_id in distances else nearest_bs_id
        link_distance_m = distances[link_bs_id]

        path_loss_5ghz = path_loss_3gpp_los_db(link_distance_m, C2_FREQUENCY_MHZ)
        path_loss_3p6ghz = path_loss_3gpp_los_db(link_distance_m, APPLICATION_FREQUENCY_MHZ)
        bs_loads = snapshot.get("bs_loads", {})
        serving_load = float(bs_loads.get(serving_bs_id, 0.0)) if serving_bs_id != "NONE" else 0.0

        rows.append({
            "time_s": round(float(snapshot["t"]), 3),
            "uam_id": target_uam_id,
            "position_m": round(position_m, 3),
            "velocity_mps": round(float(uam["vel"]), 6),
            "serving_bs_id": serving_bs_id,
            "nearest_bs_id": nearest_bs_id,
            "distance_to_serving_bs_m": round(link_distance_m, 6),
            "path_loss_5ghz_db": round(path_loss_5ghz, 6),
            "rsrp_5ghz_dbm": round(
                rsrp_dbm(
                    path_loss_5ghz,
                    rs_eirp_dbm=rs_eirp_dbm,
                    rx_gain_dbi=rx_gain_dbi,
                    system_loss_db=system_loss_db,
                ),
                6,
            ),
            "path_loss_3p6ghz_db": round(path_loss_3p6ghz, 6),
            "rsrp_3p6ghz_dbm": round(
                rsrp_dbm(
                    path_loss_3p6ghz,
                    rs_eirp_dbm=rs_eirp_dbm,
                    rx_gain_dbi=rx_gain_dbi,
                    system_loss_db=system_loss_db,
                ),
                6,
            ),
            "serving_bs_load_factor": round(serving_load, 6),
        })

    if not rows:
        raise ValueError(f"No snapshots found for representative UAM {target_uam_id}")
    return target_uam_id, rows


def summarize_trace(rows: list[dict]) -> dict:
    """Return min/median/max summary values for channel diagnostics."""
    if not rows:
        raise ValueError("rows must not be empty")

    def stats(field: str) -> dict:
        values = [float(row[field]) for row in rows]
        return {
            "min": min(values),
            "median": median(values),
            "max": max(values),
        }

    return {
        "sample_count": len(rows),
        "path_loss_5ghz_db": stats("path_loss_5ghz_db"),
        "rsrp_5ghz_dbm": stats("rsrp_5ghz_dbm"),
        "path_loss_3p6ghz_db": stats("path_loss_3p6ghz_db"),
        "rsrp_3p6ghz_dbm": stats("rsrp_3p6ghz_dbm"),
        "distance_to_serving_bs_m": stats("distance_to_serving_bs_m"),
        "serving_bs_load_factor": stats("serving_bs_load_factor"),
    }
