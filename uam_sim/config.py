"""
Configuration schema and defaults for UAM corridor simulation.

Provides default_config() for a single SF-SJ corridor scenario
and validate_config() for basic sanity checks.
"""

import copy
import math


def default_config():
    """Return a default configuration dict for the SF-SJ corridor."""

    # SF-SJ corridor: ~80 km
    corridor_length = 80_000  # meters

    # Place base stations every ~5 km along the corridor
    num_bs = 16
    bs_spacing = corridor_length / (num_bs + 1)
    base_stations = []
    for i in range(num_bs):
        x = bs_spacing * (i + 1)
        base_stations.append({
            "id": f"BS{i+1:02d}",
            "position": [x, 500.0],  # 500m lateral offset from corridor
            "coverage_good_radius_m": 3000,
            "coverage_degraded_radius_m": 6000,
            "capacity_bps": 100_000_000,  # 100 Mbps per BS
            "buffer_capacity_msgs": 500,
        })

    return {
        "simulation": {
            "t_start": 0.0,
            "t_end": 600.0,        # 10 minutes for quick prototype runs
            "dt": 1.0,             # 1-second time step
            "random_seed": 42,
            "record_interval": 1,  # record metrics every N steps
        },
        # Experiment mode controls which constraints are hard feasibility gates.
        # traffic_safety: current all-constraints behavior.
        # communication_primary: separation/density are diagnostic; communication
        #                        constraints determine capacity.
        # coupled: reserved for communication-aware headway experiments.
        "experiment_mode": "traffic_safety",
        "corridors": [
            {
                "id": "SF-SJ",
                "length_m": corridor_length,
                "altitude_m": 300,
                "height_m": 33,
                "num_lanes": 1,
            }
        ],
        "hubs": [
            {"id": "SF", "corridor_id": "SF-SJ", "position_m": 0.0},
            {"id": "SJ", "corridor_id": "SF-SJ", "position_m": float(corridor_length)},
        ],
        "uams": {
            "num_uams": 25,
            "spawn_pattern": "uniform",  # "uniform", "batch", "poisson"
            "speed_mps": [40, 60],       # [min, max] m/s (~90-135 mph)
            "T_sep_min_s": 45.0,         # Comfortable time headway τ (s) — target gap = τ × v
            # CTH-RV car-following model: a = k1*(s - τ*v) + k2*(Δv)
            "car_following": {
                "k1": 0.002,            # gap stiffness (s⁻²)
                "k2": 0.3,              # relative-velocity damping (s⁻¹)
                "max_accel_mps2": 2.0,  # acceleration cap (m/s²)
                "max_decel_mps2": 3.0,  # deceleration cap (m/s²)
            },
            "leader_speed_profile": "constant",  # "constant" or "oscillating"
            "leader_oscillation_period_s": 120.0,  # full cycle period for oscillation
            "leader_min_speed_mps": 5.0,          # hover phase speed (near zero)
        },
        # MOBIL lane-change model (Kesting et al., 2007).
        # Active only when num_lanes > 1. Evaluated once per step per UAM.
        "lane_change": {
            "enabled": True,
            "politeness": 0.5,          # p ∈ [0, 1]; 0 = selfish, 1 = altruistic
            "delta_a_threshold": 0.2,   # m/s² — minimum acceleration gain to trigger change
            "safe_decel_max": 4.0,      # m/s² — max acceptable decel for new follower
            "min_gap_s": 10.0,          # s — minimum time-gap in target lane to allow change
        },
        "base_stations": base_stations,
        "traffic": {
            # Channel-based traffic model.
            # ADS-B:           broadcast position/velocity (all UAMs, always on)
            # C2 Command:      uplink command & control (all UAMs, always on)
            # C2 Telemetry:    downlink telemetry (HOTL) or video (HWTL)
            "adsb_rate_bps": 24_000,      # ADS-B Out: ~300 bytes × 10 Hz
            "c2_command_rate_bps": 10_000, # C2 uplink commands: ~10 kbps
            "c2_telemetry_hotl_bps": 35_000,   # 35 kbps HOTL telemetry
            "c2_telemetry_hwtl_bps": 6_000_000, # 6 Mbps HWTL video
            "RTT_max_s": 0.5,             # 500 ms max RTT
            # Legacy aliases (used internally for backward compat)
            "bsm_size_bytes": 300,
            "bsm_rate_hz": 10,
            "hotl_rate_bps": 35_000,
            "hwtl_rate_bps": 6_000_000,
        },
        "mode_switch": {
            "model": "poisson",           # "poisson" or "zone"
            "lambda_per_hour": 0.5,       # avg switches per UAM per hour
            "mean_hwtl_duration_s": 60,   # avg HWTL episode length
            "max_concurrent_hwtl": None,  # None = no limit
            # Zone-based trigger config (used when model="zone")
            "hot_zones": [
                {"corridor_id": "SF-SJ", "start_m": 0, "end_m": 5000, "switch_prob": 0.3},
                {"corridor_id": "SF-SJ", "start_m": 75000, "end_m": 80000, "switch_prob": 0.3},
            ],
        },
        "handoff": {
            "delay_s": 0.2,
            "p_drop": 0.1,
        },
        "thresholds": {
            "load_warning": 0.6,
            "load_critical": 0.85,
            "sep_time_min_s": 20.0,
            "ttc_min_s": 5.0,
            "soc_min": 0.20,            # 20% minimum state of charge for safety
        },
        # Modular constraint flags — disable individual constraint modules to isolate effects.
        # enable_spacing:      enforce time-based separation via car-following
        # enable_throughput:   apply BS capacity / M/M/1 queuing model
        # enable_battery:      SOC modeling (not yet implemented — placeholder)
        # enable_link_quality: path-loss / SNR link gating (not yet implemented — placeholder)
        "constraints": {
            "enable_spacing": True,
            "enable_separation_constraint": True,
            "enable_density_validation": True,
            "enable_throughput": True,
            "enable_battery": True,
            "enable_link_quality": False,
        },
        # Battery / energy model (Joby-class eVTOL).
        # Total vehicle mass ~2,200 kg, battery fraction 35% → ~770 kg battery.
        # Usable pack energy ≈ 150 Wh/kg × 770 kg ≈ 115 kWh.
        "battery": {
            "capacity_kwh": 115.0,            # usable pack energy (kWh)
            "mass_kg": 2200.0,                # total vehicle mass incl. battery
            "battery_fraction": 0.35,         # battery mass / total mass
            "cruise_power_kw": 60.0,          # power at optimal cruise (~50 m/s)
            "cruise_speed_mps": 50.0,         # reference speed for cruise_power_kw
            "hover_power_kw": 150.0,          # power at hover / very low speed
            "hover_speed_mps": 5.0,           # speed below which hover power dominates
            "accel_power_factor": 0.5,        # kW per (m/s²)² — acceleration penalty
        },
        # External (non-UAM terrestrial) load injected onto BS at specific times.
        # Simulates traffic surges from ground users sharing the same 5G infrastructure.
        # See: CascadeFailureScenario.docx §3.5 "Additional Load from Non-UAM Users"
        "external_load": {
            "enabled": False,
            "events": [
                # Example: stadium event surge at t=120-300s
                # {
                #   "t_start": 120.0,
                #   "t_end": 300.0,
                #   "bs_ids": "all",        # "all" or list of BS ID strings
                #   "load_bps": 8_000_000,  # 8 Mbps per BS
                #   "label": "Terrestrial surge (stadium event)",
                # }
            ],
        },
        "communication_diagnostics": {
            "enabled": True,
            "weights": {
                "rtt": 0.40,
                "drop": 0.25,
                "load": 0.20,
                "handoff": 0.15,
            },
            "tau_good_ms": 30.0,
            "tau_fail_ms": 500.0,
            "load_good": 0.50,
            "load_fail": 0.85,
            "teff_tmin_s": 20.0,
            "teff_tmax_s": 45.0,
            "s0_m": 0.0,
        },
        "communication_dynamics": {
            "use_teff_for_spacing": False,
            "headway_source": "previous_step_teff",
        },
    }


def validate_config(config):
    """Validate configuration dict. Raises ValueError on problems."""
    errors = []

    sim = config.get("simulation", {})
    if sim.get("dt", 0) <= 0:
        errors.append("simulation.dt must be positive")
    if sim.get("t_end", 0) <= sim.get("t_start", 0):
        errors.append("simulation.t_end must be > t_start")

    experiment_mode = config.get("experiment_mode", "traffic_safety")
    if experiment_mode not in {"traffic_safety", "communication_primary", "coupled"}:
        errors.append(
            "experiment_mode must be 'traffic_safety', 'communication_primary', or 'coupled'"
        )

    corridors = config.get("corridors", [])
    if not corridors:
        errors.append("At least one corridor required")
    for c in corridors:
        if c.get("length_m", 0) <= 0:
            errors.append(f"Corridor {c.get('id')}: length_m must be positive")
        if c.get("num_lanes", 0) < 1:
            errors.append(f"Corridor {c.get('id')}: num_lanes must be >= 1")

    uams = config.get("uams", {})
    if uams.get("num_uams", 0) < 1:
        errors.append("uams.num_uams must be >= 1")
    speed = uams.get("speed_mps", [0, 0])
    if isinstance(speed, list) and len(speed) == 2:
        if speed[0] <= 0 or speed[1] < speed[0]:
            errors.append("uams.speed_mps must be [v_min, v_max] with 0 < v_min <= v_max")

    bs_list = config.get("base_stations", [])
    if not bs_list:
        errors.append("At least one base station required")
    for bs in bs_list:
        if bs.get("capacity_bps", 0) <= 0:
            errors.append(f"BS {bs.get('id')}: capacity_bps must be positive")

    traffic = config.get("traffic", {})
    if traffic.get("hwtl_rate_bps", 0) <= traffic.get("hotl_rate_bps", 0):
        errors.append("traffic.hwtl_rate_bps should be > hotl_rate_bps")

    ms_cfg = config.get("mode_switch", {})
    model = ms_cfg.get("model", "poisson")
    if model not in {"poisson", "zone", "fixed_concurrent"}:
        errors.append("mode_switch.model must be 'poisson', 'zone', or 'fixed_concurrent'")
    if model == "fixed_concurrent":
        target_frac = ms_cfg.get("target_hwtl_frac")
        if target_frac is None:
            errors.append("mode_switch.target_hwtl_frac is required for model='fixed_concurrent'")
        elif not (0.0 <= target_frac <= 1.0):
            errors.append("mode_switch.target_hwtl_frac must be between 0 and 1")
        if ms_cfg.get("mean_hwtl_duration_s", 0) <= 0:
            errors.append("mode_switch.mean_hwtl_duration_s must be positive for fixed_concurrent")

    diag_cfg = config.get("communication_diagnostics", {})
    weights = diag_cfg.get("weights", {})
    if weights:
        for key in ("rtt", "drop", "load", "handoff"):
            if weights.get(key, 0.0) < 0.0:
                errors.append(f"communication_diagnostics.weights.{key} must be non-negative")
        total_weight = sum(float(weights.get(key, 0.0)) for key in ("rtt", "drop", "load", "handoff"))
        if not math.isclose(total_weight, 1.0, rel_tol=1e-6, abs_tol=1e-6):
            errors.append("communication_diagnostics.weights must sum to 1.0")

    tau_good_ms = diag_cfg.get("tau_good_ms", 30.0)
    tau_fail_ms = diag_cfg.get("tau_fail_ms", 500.0)
    if tau_fail_ms <= tau_good_ms:
        errors.append("communication_diagnostics.tau_fail_ms must be > tau_good_ms")

    load_good = diag_cfg.get("load_good", 0.50)
    load_fail = diag_cfg.get("load_fail", 0.85)
    if load_fail <= load_good:
        errors.append("communication_diagnostics.load_fail must be > load_good")

    teff_tmin_s = diag_cfg.get("teff_tmin_s", 20.0)
    teff_tmax_s = diag_cfg.get("teff_tmax_s", 45.0)
    if teff_tmax_s < teff_tmin_s:
        errors.append("communication_diagnostics.teff_tmax_s must be >= teff_tmin_s")
    if diag_cfg.get("s0_m", 0.0) < 0.0:
        errors.append("communication_diagnostics.s0_m must be non-negative")

    dyn_cfg = config.get("communication_dynamics", {})
    headway_source = dyn_cfg.get("headway_source", "previous_step_teff")
    if headway_source not in {"previous_step_teff"}:
        errors.append("communication_dynamics.headway_source must be 'previous_step_teff'")

    uam_tsep = uams.get("T_sep_min_s", 45.0)
    if uam_tsep < 0.1:
        errors.append(
            f"uams.T_sep_min_s={uam_tsep:.2f} s is too small (must be >= 0.1 s)."
        )

    if errors:
        raise ValueError("Configuration errors:\n" + "\n".join(f"  - {e}" for e in errors))

    return True
