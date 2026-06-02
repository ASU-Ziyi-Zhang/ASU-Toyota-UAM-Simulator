"""
Simulation engine for UAM corridor communication-transportation model.

Implements discrete-time simulation with:
  - UAM movement and car-following
  - Coverage computation and handoff
  - Traffic generation and M/M/1 queuing
  - Mode switching (HOTL <-> HWTL)
  - KPI recording
"""

import math
import random
import copy

from uam_sim.comm_diagnostics import communication_quality, effective_headway_s, required_spacing_m
from uam_sim.models import Corridor, Hub, UAM, BaseStation, CommGraph, Mode
from uam_sim.metrics import MetricsCollector


def run_simulation(config):
    """Run a single simulation scenario.

    Args:
        config: dict following the configuration schema (see config.py)

    Returns:
        dict with keys:
          "config"    - copy of the input config
          "metrics"   - MetricsCollector with all recorded data
          "final_state" - snapshot of final simulation state
    """
    cfg = copy.deepcopy(config)
    experiment_mode = cfg.get("experiment_mode", "traffic_safety")
    base_seed = cfg["simulation"]["random_seed"]
    rng_motion = random.Random(base_seed)
    rng_switch = random.Random(base_seed + 1)
    rng_network = random.Random(base_seed + 2)

    # --- Build world objects ---
    corridors = {c["id"]: Corridor(c) for c in cfg["corridors"]}
    hubs = [Hub(h) for h in cfg["hubs"]]
    base_stations = {bs_cfg["id"]: BaseStation(bs_cfg) for bs_cfg in cfg["base_stations"]}
    graph = CommGraph()

    # Add GCS node
    graph.add_node("GCS", "ground_control")

    # Add BS nodes
    for bs_id, bs in base_stations.items():
        graph.add_node(bs_id, "base_station",
                       x=bs.position_x, y=bs.position_y,
                       capacity_bps=bs.capacity_bps)
        # BS-GCS links (always up, high capacity)
        graph.add_edge(bs_id, "GCS", quality="good", rtt=0.01)
        graph.add_edge("GCS", bs_id, quality="good", rtt=0.01)

    # --- Spawn UAMs ---
    uam_cfg = cfg["uams"]
    diag_cfg = cfg.get("communication_diagnostics", {})
    num_uams = uam_cfg["num_uams"]
    speed_range = uam_cfg["speed_mps"]
    corridor_id = cfg["corridors"][0]["id"]
    corridor = corridors[corridor_id]
    num_lanes = corridor.num_lanes

    uams = {}
    if uam_cfg["spawn_pattern"] == "uniform":
        constraints_cfg = cfg.get("constraints", {})
        hard_density_validation = bool(
            constraints_cfg.get(
                "enable_density_validation",
                experiment_mode != "communication_primary",
            )
        )
        if hard_density_validation:
            _validate_uniform_density(
                num_uams, num_lanes, corridor, speed_range, uam_cfg["T_sep_min_s"]
            )
        # Spread UAMs uniformly along the corridor
        spacing = corridor.length_m / (num_uams + 1)
        for i in range(num_uams):
            uid = f"UA{i+1:03d}"
            pos = spacing * (i + 1)
            vel = rng_motion.uniform(speed_range[0], speed_range[1])
            lane = i % num_lanes
            uam = UAM(uid, corridor_id, lane, pos, vel)
            uam.spawned_at = cfg["simulation"]["t_start"]
            _initialize_mode_switch_state(uam, cfg["mode_switch"], rng_switch)
            uams[uid] = uam
    elif uam_cfg["spawn_pattern"] == "batch":
        # All UAMs start near origin hub
        for i in range(num_uams):
            uid = f"UA{i+1:03d}"
            pos = rng_motion.uniform(0, corridor.length_m * 0.1)
            vel = rng_motion.uniform(speed_range[0], speed_range[1])
            lane = i % num_lanes
            uam = UAM(uid, corridor_id, lane, pos, vel)
            uam.spawned_at = cfg["simulation"]["t_start"]
            _initialize_mode_switch_state(uam, cfg["mode_switch"], rng_switch)
            uams[uid] = uam
    else:
        # Poisson arrival: spawn over time (simplified: spawn all initially with random positions)
        for i in range(num_uams):
            uid = f"UA{i+1:03d}"
            pos = rng_motion.uniform(0, corridor.length_m)
            vel = rng_motion.uniform(speed_range[0], speed_range[1])
            lane = i % num_lanes
            uam = UAM(uid, corridor_id, lane, pos, vel)
            uam.spawned_at = cfg["simulation"]["t_start"]
            _initialize_mode_switch_state(uam, cfg["mode_switch"], rng_switch)
            uams[uid] = uam

    # --- Initial state validation and speed assignment ---
    T_sep_min = uam_cfg["T_sep_min_s"]
    _apply_cf_initial_speeds(uams, T_sep_min)
    teff_tmax_s = float(diag_cfg.get("teff_tmax_s", T_sep_min))
    s0_m = float(diag_cfg.get("s0_m", 0.0))
    for uam in uams.values():
        uam.diag_teff_s = teff_tmax_s
        uam.diag_sreq_m = required_spacing_m(uam.velocity_mps, uam.diag_teff_s, s0_m)

    # --- Metrics collector ---
    metrics = MetricsCollector(cfg)

    # --- Constraint flags ---
    constraints = cfg.get("constraints", {})
    enable_spacing = constraints.get("enable_spacing", True)
    enable_throughput = constraints.get("enable_throughput", True)
    enable_battery = constraints.get("enable_battery", True)

    # --- Car-following parameters (CTH-RV model) ---
    cf_cfg = uam_cfg.get("car_following", {})
    cf_k1 = cf_cfg.get("k1", 0.002)
    cf_k2 = cf_cfg.get("k2", 0.3)
    cf_max_accel = cf_cfg.get("max_accel_mps2", 2.0)
    cf_max_decel = cf_cfg.get("max_decel_mps2", 3.0)

    # --- Battery parameters ---
    bat_cfg = cfg.get("battery", {})
    bat_capacity_wh = bat_cfg.get("capacity_kwh", 115.0) * 1000  # Wh
    bat_cruise_power = bat_cfg.get("cruise_power_kw", 60.0) * 1000  # W
    bat_cruise_speed = bat_cfg.get("cruise_speed_mps", 50.0)
    bat_hover_power = bat_cfg.get("hover_power_kw", 150.0) * 1000  # W
    bat_hover_speed = bat_cfg.get("hover_speed_mps", 5.0)
    bat_accel_factor = bat_cfg.get("accel_power_factor", 0.5) * 1000  # W per (m/s²)²

    # --- Simulation parameters ---
    t_start = cfg["simulation"]["t_start"]
    t_end = cfg["simulation"]["t_end"]
    dt = cfg["simulation"]["dt"]
    record_interval = cfg["simulation"].get("record_interval", 1)

    traffic_cfg = cfg["traffic"]
    # Channel-based traffic: ADS-B + C2 Command + C2 Telemetry (mode-dependent)
    adsb_rate = traffic_cfg.get("adsb_rate_bps",
                                traffic_cfg.get("bsm_size_bytes", 300) * 8 * traffic_cfg.get("bsm_rate_hz", 10))
    c2_cmd_rate = traffic_cfg.get("c2_command_rate_bps", 10_000)
    c2_telem_hotl = traffic_cfg.get("c2_telemetry_hotl_bps", traffic_cfg.get("hotl_rate_bps", 35_000))
    c2_telem_hwtl = traffic_cfg.get("c2_telemetry_hwtl_bps", traffic_cfg.get("hwtl_rate_bps", 6_000_000))
    # Aggregate per-mode rates for BS load calculation
    bsm_rate_bps = adsb_rate + c2_cmd_rate  # always-on channels
    hotl_rate_bps = c2_telem_hotl
    hwtl_rate_bps = c2_telem_hwtl
    rtt_max = traffic_cfg["RTT_max_s"]

    handoff_cfg = cfg["handoff"]
    handoff_delay = handoff_cfg["delay_s"]
    handoff_p_drop = handoff_cfg["p_drop"]
    deterministic_handoff_drops = bool(handoff_cfg.get("deterministic_drops", False))

    ms_cfg = cfg["mode_switch"]
    thresholds = cfg["thresholds"]
    ext_load_cfg = cfg.get("external_load", {"enabled": False, "events": []})
    dyn_cfg = cfg.get("communication_dynamics", {})

    # Propagation delay approximation: speed of light, ~3.3 us/km
    SPEED_OF_LIGHT = 3e8

    step = 0
    t = t_start

    # --- Lane change config ---
    lc_cfg = cfg.get("lane_change", {"enabled": False})
    use_teff_for_spacing = bool(dyn_cfg.get("use_teff_for_spacing", False))
    effective_headway_lookup = (lambda u: u.diag_teff_s) if use_teff_for_spacing else None

    while t <= t_end:
        # ========================================
        # 0. MOBIL lane changes (before position update)
        # ========================================
        if lc_cfg.get("enabled", False) and any(c.num_lanes > 1 for c in corridors.values()):
            _update_lane_changes(uams, corridors, uam_cfg["T_sep_min_s"], dt, lc_cfg,
                                 cf_k1=cf_k1, cf_k2=cf_k2, cf_max_decel=cf_max_decel)

        # ========================================
        # 1. Update UAM positions (car-following)
        # ========================================
        _update_uam_positions(uams, corridors, dt, uam_cfg["T_sep_min_s"],
                              enable_spacing=enable_spacing,
                              t_current=t,
                              leader_profile=uam_cfg.get("leader_speed_profile", "constant"),
                              leader_period=uam_cfg.get("leader_oscillation_period_s", 120.0),
                              leader_min_speed=uam_cfg.get("leader_min_speed_mps", 5.0),
                              effective_headway_lookup=effective_headway_lookup,
                              cf_k1=cf_k1, cf_k2=cf_k2,
                              cf_max_accel=cf_max_accel, cf_max_decel=cf_max_decel)

        # ========================================
        # 1b. Battery discharge
        # ========================================
        if enable_battery:
            _update_battery(uams, dt, bat_capacity_wh,
                            bat_cruise_power, bat_cruise_speed,
                            bat_hover_power, bat_hover_speed,
                            bat_accel_factor)

        # ========================================
        # 2. Mode switching
        # ========================================
        _update_mode_switches(uams, ms_cfg, corridors, dt, t, rng_switch)

        # ========================================
        # 3. Coverage, serving BS assignment, handoff
        # ========================================
        _update_coverage_and_handoff(
            uams, base_stations, corridors, graph,
            handoff_delay, handoff_p_drop, dt, rng_network
        )

        # ========================================
        # 4. Traffic generation and queuing
        # ========================================
        # Compute external (terrestrial) load active at this time step
        ext_load_per_bs = _compute_external_load(t, ext_load_cfg, base_stations)

        _update_traffic_and_queuing(
            uams, base_stations, graph,
            bsm_rate_bps, hotl_rate_bps, hwtl_rate_bps,
            rtt_max, dt, rng_network, handoff_p_drop, SPEED_OF_LIGHT,
            ext_load_per_bs, enable_throughput=enable_throughput,
            deterministic_handoff_drops=deterministic_handoff_drops,
        )

        # ========================================
        # 4b. Effective-headway diagnostics
        # ========================================
        _update_effective_headway_diagnostics(
            uams, base_stations, diag_cfg
        )

        # ========================================
        # 5. Record KPIs
        # ========================================
        if step % record_interval == 0:
            metrics.record_step(
                t, uams, base_stations, graph, corridors, thresholds,
                ext_load_per_bs=ext_load_per_bs
            )

        t += dt
        step += 1

    # --- Finalize ---
    metrics.finalize(uams, base_stations, thresholds)

    return {
        "config": cfg,
        "metrics": metrics,
        "final_state": {
            "uams": {uid: _uam_snapshot(u) for uid, u in uams.items()},
            "base_stations": {bsid: _bs_snapshot(bs) for bsid, bs in base_stations.items()},
        },
    }


# ============================================================
# Initialization helpers
# ============================================================

def _validate_uniform_density(num_uams, num_lanes, corridor, speed_range, T_sep_min):
    """Raise ValueError if uniform-spaced UAMs exceed the maximum safe corridor density.

    For uniform spawn, UAMs interleave across lanes, so the intra-lane gap is:
        intra_lane_spacing = num_lanes × (L / (N + 1))

    The minimum safe spacing at the slowest design speed is v_min × τ_min.
    If the initial spacing is smaller than this, a follower's initial speed would
    have to be negative to maintain safety — an infeasible initial condition.
    """
    spacing_all = corridor.length_m / (num_uams + 1)
    intra_lane_spacing = num_lanes * spacing_all
    v_min = speed_range[0]
    min_required = v_min * T_sep_min
    if intra_lane_spacing < min_required:
        N_max = max(0, int(num_lanes * corridor.length_m / min_required) - 1)
        raise ValueError(
            f"Too many UAMs for corridor '{corridor.id}': "
            f"intra-lane spacing {intra_lane_spacing:.0f} m < "
            f"v_min × τ_min = {v_min:.0f} × {T_sep_min:.1f} = {min_required:.0f} m. "
            f"Reduce num_uams to ≤ {N_max}."
        )


def _uniform_density_ceiling(num_lanes, corridor, speed_range, T_sep_min):
    """Return the largest feasible UAM count for uniform spawning."""
    v_min = speed_range[0]
    min_required = v_min * T_sep_min
    return max(0, int(num_lanes * corridor.length_m / max(min_required, 1e-9)) - 1)


def _initialize_mode_switch_state(uam, ms_cfg, rng):
    """Initialize per-UAM mode-switch runtime state."""
    model = ms_cfg.get("model", "poisson")
    if model == "poisson" and ms_cfg.get("lambda_per_hour", 0) > 0:
        lam = ms_cfg["lambda_per_hour"] / 3600.0
        uam.mode_switch_timer = rng.expovariate(lam) if lam > 0 else float("inf")
    else:
        uam.mode_switch_timer = float("inf")


def _apply_cf_initial_speeds(uams, T_sep_min):
    """Adjust initial UAM speeds to satisfy car-following constraints.

    For each lane, processes UAMs from leader (highest position) to last
    follower and caps each follower's speed at gap / τ_min so that the
    initial state satisfies the car-following law: v_i ≤ Δx_i / τ_min.
    The leader retains its randomly drawn free-flow speed.
    """
    lane_groups = {}
    for u in uams.values():
        lane_groups.setdefault((u.corridor_id, u.lane), []).append(u)
    for group in lane_groups.values():
        group.sort(key=lambda u: u.position_m, reverse=True)  # leader first
        for i in range(1, len(group)):
            gap = group[i - 1].position_m - group[i].position_m
            safe_speed = gap / max(T_sep_min, 1e-6)
            if group[i].velocity_mps > safe_speed:
                group[i].velocity_mps = safe_speed


def _pick_fixed_concurrent_round_robin(active_uams, needed, ms_cfg):
    """Pick HOTL UAMs in stable round-robin order for deterministic HWTL assignment."""
    if needed <= 0 or not active_uams:
        return []

    ordered = sorted(active_uams, key=lambda u: u.id)
    cursor = int(ms_cfg.get("_rr_cursor", 0)) % len(ordered)
    chosen = []

    for offset in range(len(ordered)):
        uam = ordered[(cursor + offset) % len(ordered)]
        if uam.mode == Mode.HOTL:
            chosen.append(uam)
            if len(chosen) >= needed:
                ms_cfg["_rr_cursor"] = (cursor + offset + 1) % len(ordered)
                return chosen

    ms_cfg["_rr_cursor"] = cursor
    return chosen


def _update_mode_switches_fixed_concurrent(uams, ms_cfg, dt, rng):
    """Maintain an exact concurrent HWTL count under deterministic or stochastic assignment."""
    active_uams = sorted(
        [u for u in uams.values() if u.active and not u.arrived],
        key=lambda u: u.id,
    )
    if not active_uams:
        return

    target_frac = max(0.0, min(1.0, float(ms_cfg.get("target_hwtl_frac", 0.0))))
    max_concurrent = ms_cfg.get("max_concurrent_hwtl")
    target_count = int(round(target_frac * len(active_uams)))
    target_count = max(0, min(target_count, len(active_uams)))
    if max_concurrent is not None:
        target_count = min(target_count, int(max_concurrent))

    deterministic = ms_cfg.get("assignment_policy", "stochastic") == "round_robin"
    mean_duration = max(float(ms_cfg.get("mean_hwtl_duration_s", 60.0)), max(dt, 1e-6))

    current_hwtl = []
    for uam in active_uams:
        if uam.mode != Mode.HWTL:
            continue
        uam.hwtl_remaining_s -= dt
        if uam.hwtl_remaining_s <= 0:
            uam.mode = Mode.HOTL
            uam.hwtl_remaining_s = 0.0
        else:
            current_hwtl.append(uam)

    if len(current_hwtl) > target_count:
        extras = len(current_hwtl) - target_count
        if deterministic:
            demote = sorted(current_hwtl, key=lambda u: (u.hwtl_remaining_s, u.id))[:extras]
        else:
            demote = rng.sample(current_hwtl, extras)
        for uam in demote:
            uam.mode = Mode.HOTL
            uam.hwtl_remaining_s = 0.0
        current_hwtl = [u for u in current_hwtl if u.mode == Mode.HWTL]

    needed = target_count - len(current_hwtl)
    if needed <= 0:
        return

    if deterministic:
        promote = _pick_fixed_concurrent_round_robin(active_uams, needed, ms_cfg)
    else:
        hotl_pool = [u for u in active_uams if u.mode == Mode.HOTL]
        if not hotl_pool:
            return
        promote = hotl_pool if needed >= len(hotl_pool) else rng.sample(hotl_pool, needed)

    for uam in promote:
        uam.mode = Mode.HWTL
        uam.hwtl_remaining_s = (
            mean_duration if deterministic else rng.expovariate(1.0 / mean_duration)
        )


# ============================================================
# Internal step functions
# ============================================================

def _update_lane_changes(uams, corridors, T_sep_min, dt, lc_cfg,
                         cf_k1=0.002, cf_k2=0.3, cf_max_decel=3.0):
    """MOBIL lane-change model (Kesting, Treiber, Helbing, 2007).

    For each UAM not in the lead position, evaluate whether switching to an
    adjacent lane improves its situation (incentive criterion) without
    endangering the new follower (safety criterion).

    Safety:    ã_new_follower  ≥  -b_safe
    Incentive: ã_self - a_self  ≥  Δa_th + p × (ã_new_follower - a_new_follower)
    where tilde denotes post-lane-change accelerations.
    """
    if not lc_cfg.get("enabled", True):
        return

    politeness = lc_cfg.get("politeness", 0.5)
    delta_a_th = lc_cfg.get("delta_a_threshold", 0.2)
    b_safe = lc_cfg.get("safe_decel_max", 4.0)
    min_gap_s = lc_cfg.get("min_gap_s", 10.0)

    # Build lane groups: (corridor_id, lane) -> sorted list (by position desc)
    lane_groups = {}
    for u in uams.values():
        if not u.active or u.arrived:
            continue
        key = (u.corridor_id, u.lane)
        lane_groups.setdefault(key, []).append(u)
    for g in lane_groups.values():
        g.sort(key=lambda u: u.position_m, reverse=True)

    # CTH-RV acceleration for MOBIL incentive evaluation
    def _cf_accel(uam, leader):
        """Return CTH-RV car-following acceleration (m/s²), clamped."""
        if leader is None:
            return 0.0  # free-flow
        s = leader.position_m - uam.position_m
        delta_v = leader.velocity_mps - uam.velocity_mps
        desired_gap = T_sep_min * uam.velocity_mps
        a = cf_k1 * (s - desired_gap) + cf_k2 * delta_v
        return max(-cf_max_decel, min(2.0, a))

    def _find_leader_and_follower(uam, lane_group):
        """Return (leader, follower) for uam in the given sorted group."""
        leader = None
        follower = None
        for i, u in enumerate(lane_group):
            if u.id == uam.id:
                if i > 0:
                    leader = lane_group[i - 1]
                if i < len(lane_group) - 1:
                    follower = lane_group[i + 1]
                break
        return leader, follower

    def _find_target_neighbours(uam, target_group):
        """Find new leader and new follower in target lane by position."""
        new_leader = None
        new_follower = None
        for u in target_group:
            if u.position_m >= uam.position_m:
                new_leader = u
            else:
                new_follower = u
                break
        return new_leader, new_follower

    changes = []  # collect (uam, new_lane) to apply after evaluation

    for key, group in lane_groups.items():
        corridor_id, lane = key
        corridor = corridors[corridor_id]
        num_lanes = corridor.num_lanes
        if num_lanes < 2:
            continue

        for uam in group:
            # Check adjacent lanes
            candidate_lanes = []
            if lane > 0:
                candidate_lanes.append(lane - 1)
            if lane < num_lanes - 1:
                candidate_lanes.append(lane + 1)

            current_leader, _ = _find_leader_and_follower(uam, group)
            a_self = _cf_accel(uam, current_leader)

            best_gain = -1.0
            best_lane = None

            for target_lane in candidate_lanes:
                tgt_key = (corridor_id, target_lane)
                tgt_group = lane_groups.get(tgt_key, [])

                new_leader, new_follower = _find_target_neighbours(uam, tgt_group)

                # Safety: check gap to new leader and new follower
                if new_leader is not None:
                    gap_leader = new_leader.position_m - uam.position_m
                    if gap_leader < uam.velocity_mps * min_gap_s:
                        continue  # not enough space ahead
                if new_follower is not None:
                    gap_follower = uam.position_m - new_follower.position_m
                    if gap_follower < new_follower.velocity_mps * min_gap_s:
                        continue  # not enough space behind

                # Acceleration after lane change
                a_self_new = _cf_accel(uam, new_leader)

                # New follower's decel if UAM inserts
                if new_follower is not None:
                    a_new_follower_after = _cf_accel(new_follower, uam)  # UAM becomes their leader
                    if a_new_follower_after < -b_safe:
                        continue  # safety criterion violated
                    # Current new follower's accel (with their current leader)
                    a_new_follower_before = _cf_accel(new_follower, new_leader)
                else:
                    a_new_follower_after = 0.0
                    a_new_follower_before = 0.0

                # MOBIL incentive criterion
                gain = (a_self_new - a_self) - politeness * (a_new_follower_before - a_new_follower_after)
                if gain >= delta_a_th and gain > best_gain:
                    best_gain = gain
                    best_lane = target_lane

            if best_lane is not None:
                changes.append((uam, best_lane))

    # Apply lane changes
    for uam, new_lane in changes:
        uam.lane = new_lane


def _update_uam_positions(uams, corridors, dt, T_sep_min, enable_spacing=True,
                          t_current=0.0, leader_profile="constant",
                          leader_period=120.0, leader_min_speed=5.0,
                          effective_headway_lookup=None,
                          cf_k1=0.002, cf_k2=0.3,
                          cf_max_accel=2.0, cf_max_decel=3.0):
    """Move UAMs forward using the CTH-RV (Constant Time Headway – Relative Velocity)
    car-following model.

    Follower acceleration:
        a = k1 * (s - τ * v) + k2 * Δv
    where:
        s   = space gap to the leader (m)
        τ   = comfortable time headway T_sep_min (s)
        v   = ego velocity (m/s)
        Δv  = v_leader − v_ego  (positive when leader is faster)
        k1  = gap stiffness (s⁻²)
        k2  = relative-velocity damping (s⁻¹)

    ACC-style interpretation used here:
      - if the follower still has more than the target headway, it remains in
        cruise control at its free-flow speed
      - once the gap shrinks to the target headway or below, car-following
        takes over and regulates around τ·v

    This avoids the non-physical behavior where a follower would actively
    accelerate just to compress a very large, already-safe gap down to τ·v.

    When enable_spacing=False, all UAMs move at free-flow speed (useful for
    isolating communication constraints from spacing effects).
    """
    lane_groups = {}
    for u in uams.values():
        if not u.active or u.arrived:
            continue
        key = (u.corridor_id, u.lane)
        lane_groups.setdefault(key, []).append(u)

    for key, group in lane_groups.items():
        corridor = corridors[key[0]]
        group.sort(key=lambda u: u.position_m, reverse=True)  # leader first

        for i, uam in enumerate(group):
            if i == 0 or not enable_spacing:
                # Leader (or spacing disabled): free-flow speed
                if i == 0 and leader_profile == "oscillating":
                    phase = (t_current % leader_period) / leader_period
                    v_max = uam.free_flow_speed
                    uam.velocity_mps = leader_min_speed + (v_max - leader_min_speed) * math.sin(phase * math.pi)
            else:
                leader = group[i - 1]
                s = leader.position_m - uam.position_m          # space gap (m)
                delta_v = leader.velocity_mps - uam.velocity_mps  # relative velocity (m/s)
                desired_headway_s = (
                    float(effective_headway_lookup(uam))
                    if effective_headway_lookup is not None
                    else T_sep_min
                )
                desired_gap = desired_headway_s * uam.velocity_mps
                if s > desired_gap:
                    # Cruise control region: the follower is already beyond the
                    # target headway, so it should hold free-flow speed instead
                    # of accelerating to collapse the safe gap.
                    v_new = uam.free_flow_speed
                else:
                    # CTH-RV acceleration
                    a = cf_k1 * (s - desired_gap) + cf_k2 * delta_v
                    a = max(-cf_max_decel, min(cf_max_accel, a))
                    v_new = uam.velocity_mps + a * dt

                # Non-negative speed; hard collision guard (follower cannot pass leader)
                v_new = max(0.0, v_new)
                v_new = min(v_new, max(0.0, (leader.position_m - uam.position_m) / dt))
                uam.velocity_mps = v_new

            uam.position_m += uam.velocity_mps * dt

            if uam.position_m >= corridor.length_m:
                uam.position_m = corridor.length_m
                uam.arrived = True


def _update_battery(uams, dt, capacity_wh,
                    cruise_power, cruise_speed,
                    hover_power, hover_speed,
                    accel_factor):
    """Drain battery for each active UAM using a simple power model.

    Power model (watts):
        P(v, a) = P_speed(v) + P_accel(a)

    Speed component — linear interpolation between hover and cruise:
        if v ≤ v_hover:  P = P_hover
        if v ≥ v_cruise:  P = P_cruise
        else:             P = P_hover + (P_cruise - P_hover) * (v - v_hover) / (v_cruise - v_hover)

    Hovering consumes *more* power than cruise (P_hover > P_cruise)
    because a multirotor must generate all lift via thrust at low speed,
    whereas in forward flight the wing provides lift (Joby S4 is a tilt-rotor).

    Acceleration penalty:
        P_accel = accel_factor × a²

    Energy consumed in dt:
        E = P(v, a) × dt   (joules → Wh by /3600)

    SOC update:
        SOC -= E / capacity_wh
    """
    for uam in uams.values():
        if not uam.active or uam.arrived:
            continue

        v = uam.velocity_mps
        a = (v - uam.prev_velocity_mps) / max(dt, 0.01)

        # Speed-dependent power (hover → cruise interpolation)
        if v <= hover_speed:
            p_speed = hover_power
        elif v >= cruise_speed:
            p_speed = cruise_power
        else:
            frac = (v - hover_speed) / (cruise_speed - hover_speed)
            p_speed = hover_power + (cruise_power - hover_power) * frac

        # Acceleration penalty
        p_accel = accel_factor * a * a

        p_total = p_speed + p_accel  # watts
        energy_wh = p_total * dt / 3600.0
        uam.soc = max(0.0, uam.soc - energy_wh / max(capacity_wh, 1.0))

        # Store current velocity for next step's acceleration calc
        uam.prev_velocity_mps = v


def _update_mode_switches(uams, ms_cfg, corridors, dt, t, rng):
    """Handle HOTL <-> HWTL mode transitions."""
    model = ms_cfg["model"]
    if model == "fixed_concurrent":
        _update_mode_switches_fixed_concurrent(uams, ms_cfg, dt, rng)
        return

    max_concurrent = ms_cfg.get("max_concurrent_hwtl")

    # Count current HWTL
    current_hwtl = sum(1 for u in uams.values() if u.active and u.mode == Mode.HWTL)

    for uam in uams.values():
        if not uam.active or uam.arrived:
            continue

        if uam.mode == Mode.HWTL:
            # Check if HWTL episode ends
            uam.hwtl_remaining_s -= dt
            if uam.hwtl_remaining_s <= 0:
                uam.mode = Mode.HOTL
                uam.hwtl_remaining_s = 0.0
                current_hwtl -= 1
                # Reset switch timer
                if model == "poisson" and ms_cfg["lambda_per_hour"] > 0:
                    lam = ms_cfg["lambda_per_hour"] / 3600.0
                    uam.mode_switch_timer = rng.expovariate(lam)
            continue

        # HOTL mode: check for switch triggers
        if model == "poisson":
            if ms_cfg["lambda_per_hour"] <= 0:
                uam.mode_switch_timer = float("inf")
                continue
            uam.mode_switch_timer -= dt
            if uam.mode_switch_timer <= 0:
                # Check concurrent limit
                if max_concurrent is not None and current_hwtl >= max_concurrent:
                    # Defer: try again next step
                    uam.mode_switch_timer = dt
                    continue
                uam.mode = Mode.HWTL
                uam.hwtl_remaining_s = rng.expovariate(1.0 / ms_cfg["mean_hwtl_duration_s"])
                current_hwtl += 1
                # Timer will be reset when switching back to HOTL

        elif model == "zone":
            corridor = corridors.get(uam.corridor_id)
            if corridor is None:
                continue
            for zone in ms_cfg.get("hot_zones", []):
                if zone["corridor_id"] != uam.corridor_id:
                    continue
                if zone["start_m"] <= uam.position_m <= zone["end_m"]:
                    if rng.random() < zone["switch_prob"] * dt:
                        if max_concurrent is not None and current_hwtl >= max_concurrent:
                            continue
                        uam.mode = Mode.HWTL
                        uam.hwtl_remaining_s = rng.expovariate(
                            1.0 / ms_cfg["mean_hwtl_duration_s"]
                        )
                        current_hwtl += 1
                        break


def _update_coverage_and_handoff(uams, base_stations, corridors, graph,
                                  handoff_delay, handoff_p_drop, dt, rng):
    """Determine coverage, assign serving BS, handle handoffs."""
    for uam in uams.values():
        if not uam.active:
            continue
        if uam.arrived:
            # Remove stale graph edges for UAMs that reached the destination
            if uam.serving_bs_id:
                graph.remove_edge(uam.id, uam.serving_bs_id)
                graph.remove_edge(uam.serving_bs_id, uam.id)
                uam.serving_bs_id = None
            continue

        corridor = corridors[uam.corridor_id]

        # Find all BS within coverage
        candidates = []
        for bs_id, bs in base_stations.items():
            dist = bs.distance_to(uam.position_m, corridor.altitude_m)
            quality = bs.coverage_quality(dist)
            if quality != "none":
                candidates.append((bs_id, dist, quality))

        if not candidates:
            # No coverage: disconnect
            if uam.serving_bs_id:
                graph.remove_edge(uam.id, uam.serving_bs_id)
                graph.remove_edge(uam.serving_bs_id, uam.id)
            uam.serving_bs_id = None
            uam.in_handoff = False
            continue

        # Sort by distance (nearest = strongest signal proxy)
        candidates.sort(key=lambda c: c[1])
        best_bs_id = candidates[0][0]
        best_quality = candidates[0][2]

        # Handle handoff timer
        if uam.in_handoff:
            uam.handoff_timer -= dt
            if uam.handoff_timer <= 0:
                uam.in_handoff = False
                uam.handoff_timer = 0.0
            continue

        prev_bs = uam.serving_bs_id

        # Hysteresis: only handoff if new BS is significantly closer
        if prev_bs and prev_bs != best_bs_id:
            prev_dist = base_stations[prev_bs].distance_to(
                uam.position_m, corridor.altitude_m
            )
            prev_quality = base_stations[prev_bs].coverage_quality(prev_dist)
            # Handoff if current BS lost coverage or new BS is 20% closer
            if prev_quality != "none" and candidates[0][1] > prev_dist * 0.8:
                best_bs_id = prev_bs
                best_quality = prev_quality

        if prev_bs != best_bs_id:
            # Trigger handoff
            uam.in_handoff = True
            uam.handoff_timer = handoff_delay
            # Remove old link
            if prev_bs:
                graph.remove_edge(uam.id, prev_bs)
                graph.remove_edge(prev_bs, uam.id)

        uam.serving_bs_id = best_bs_id

        # Update graph edges
        graph.add_node(uam.id, "uam", mode=uam.mode.value,
                       position=uam.position_m, lane=uam.lane)
        graph.add_edge(uam.id, best_bs_id, quality=best_quality)
        graph.add_edge(best_bs_id, uam.id, quality=best_quality)


def _compute_external_load(t, ext_load_cfg, base_stations):
    """Return dict {bs_id: extra_bps} for active external load events at time t."""
    result = {bs_id: 0.0 for bs_id in base_stations}
    if not ext_load_cfg.get("enabled", False):
        return result
    for event in ext_load_cfg.get("events", []):
        if event["t_start"] <= t <= event["t_end"]:
            target = event.get("bs_ids", "all")
            load = event.get("load_bps", 0)
            for bs_id in base_stations:
                if target == "all" or bs_id in target:
                    result[bs_id] = result.get(bs_id, 0) + load
    return result


def _update_traffic_and_queuing(uams, base_stations, graph,
                                 bsm_rate_bps, hotl_rate_bps, hwtl_rate_bps,
                                 rtt_max, dt, rng, handoff_p_drop,
                                 speed_of_light, ext_load_per_bs=None,
                                 enable_throughput=True,
                                 deterministic_handoff_drops=False):
    """Compute traffic load, queuing delays, message drops.

    ext_load_per_bs: dict {bs_id: additional_bps} representing non-UAM
    terrestrial users sharing the same 5G infrastructure.

    When enable_throughput=False, skip capacity/queuing — all links are
    assumed ideal (zero queue delay, no drops) regardless of load.
    """
    if ext_load_per_bs is None:
        ext_load_per_bs = {}

    for uam in uams.values():
        uam.diag_rtt_ms = 0.0
        uam.diag_drop_indicator = 0.0
        uam.diag_load_factor = 0.0
        uam.diag_handoff_indicator = 1.0 if uam.in_handoff else 0.0

    if not enable_throughput:
        # Ideal link: just record connectivity, no queuing or drops
        for bs in base_stations.values():
            bs.reset_step()
        for uam in uams.values():
            if not uam.active or uam.arrived or not uam.serving_bs_id:
                continue
            bs = base_stations.get(uam.serving_bs_id)
            if bs is None:
                continue
            bs.connected_uams.append(uam.id)
            uam.diag_load_factor = 0.0
            edge_key = (uam.id, uam.serving_bs_id)
            if edge_key in graph.edges:
                graph.edges[edge_key]["rtt"] = 0.01
                graph.edges[edge_key]["rtt_ok"] = True
                uam.diag_rtt_ms = 10.0
            edge_key_rev = (uam.serving_bs_id, uam.id)
            if edge_key_rev in graph.edges:
                graph.edges[edge_key_rev]["rtt"] = 0.01
                graph.edges[edge_key_rev]["rtt_ok"] = True
        return

    for bs in base_stations.values():
        bs.reset_step()

    for uam in uams.values():
        if not uam.active or uam.arrived or not uam.serving_bs_id:
            continue
        bs = base_stations.get(uam.serving_bs_id)
        if bs is None:
            continue

        bs.connected_uams.append(uam.id)

        if uam.mode == Mode.HWTL:
            uam_traffic = bsm_rate_bps + hwtl_rate_bps
        else:
            uam_traffic = bsm_rate_bps + hotl_rate_bps

        bs.arrival_rate_bps += uam_traffic

        bsm_msgs = max(1, int(10 * dt))
        control_msgs = max(1, int(dt * 10))
        total_msgs = bsm_msgs + control_msgs
        bs.total_msgs_arrived += total_msgs

        if uam.in_handoff:
            if deterministic_handoff_drops:
                dropped = max(0, min(total_msgs, int(round(total_msgs * handoff_p_drop))))
            else:
                dropped = sum(1 for _ in range(total_msgs) if rng.random() < handoff_p_drop)
            bs.msgs_dropped += dropped
            bs.msgs_processed += total_msgs - dropped
            if dropped > 0:
                uam.diag_drop_indicator = 1.0
        else:
            bs.msgs_processed += total_msgs

    # Apply external (non-UAM) load — adds to bandwidth utilisation but
    # not to the UAM message queue (terrestrial users have separate queues
    # in practice; here we model the bandwidth competition effect).
    for bs_id, bs in base_stations.items():
        ext = ext_load_per_bs.get(bs_id, 0)
        bs.arrival_rate_bps += ext

    for bs_id, bs in base_stations.items():
        bs.compute_queue_delay()
        if bs.total_msgs_arrived > bs.buffer_capacity_msgs:
            overflow = bs.total_msgs_arrived - bs.buffer_capacity_msgs
            bs.msgs_dropped += overflow
            bs.msgs_processed = max(0, bs.msgs_processed - overflow)
            bs.buffer_occupancy = bs.buffer_capacity_msgs
            for uam_id in bs.connected_uams:
                if uam_id in uams:
                    uams[uam_id].diag_drop_indicator = 1.0
        else:
            bs.buffer_occupancy = bs.total_msgs_arrived

    for uam in uams.values():
        if not uam.active or uam.arrived or not uam.serving_bs_id:
            continue
        bs = base_stations.get(uam.serving_bs_id)
        if bs is None:
            continue

        dx = bs.position_x - uam.position_m
        dy = bs.position_y
        dz = 300  # corridor altitude
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)

        prop_delay = dist / speed_of_light
        backhaul_delay = 0.01
        rtt = 2 * (prop_delay + bs.queue_delay_s + backhaul_delay)

        if uam.in_handoff:
            rtt += 0.1

        uam.diag_rtt_ms = rtt * 1000.0
        uam.diag_load_factor = bs.load_factor
        uam.diag_handoff_indicator = 1.0 if uam.in_handoff else 0.0
        edge_key = (uam.id, uam.serving_bs_id)
        if edge_key in graph.edges:
            graph.edges[edge_key]["rtt"] = rtt
            graph.edges[edge_key]["rtt_ok"] = rtt <= rtt_max
        edge_key_rev = (uam.serving_bs_id, uam.id)
        if edge_key_rev in graph.edges:
            graph.edges[edge_key_rev]["rtt"] = rtt
            graph.edges[edge_key_rev]["rtt_ok"] = rtt <= rtt_max


def _update_effective_headway_diagnostics(uams, base_stations, diag_cfg):
    """Compute per-UAM diagnostic Q, T_eff, and required spacing."""
    enabled = bool(diag_cfg.get("enabled", True))
    raw_weights = diag_cfg.get("weights", {})
    weights = {
        "rtt": float(raw_weights.get("rtt", 0.40)),
        "drop": float(raw_weights.get("drop", 0.25)),
        "load": float(raw_weights.get("load", 0.20)),
        "handoff": float(raw_weights.get("handoff", 0.15)),
    }
    tau_good_ms = float(diag_cfg.get("tau_good_ms", 30.0))
    tau_fail_ms = float(diag_cfg.get("tau_fail_ms", 500.0))
    load_good = float(diag_cfg.get("load_good", 0.50))
    load_fail = float(diag_cfg.get("load_fail", 0.85))
    teff_tmin_s = float(diag_cfg.get("teff_tmin_s", 20.0))
    teff_tmax_s = float(diag_cfg.get("teff_tmax_s", 45.0))
    s0_m = float(diag_cfg.get("s0_m", 0.0))

    for uam in uams.values():
        if not uam.active or uam.arrived:
            continue

        has_serving_bs = uam.serving_bs_id is not None and uam.serving_bs_id in base_stations
        if enabled:
            q_value = communication_quality(
                has_serving_bs=has_serving_bs,
                rtt_ms=uam.diag_rtt_ms,
                drop_indicator=uam.diag_drop_indicator,
                load_factor=uam.diag_load_factor,
                handoff_indicator=uam.diag_handoff_indicator,
                weights=weights,
                tau_good_ms=tau_good_ms,
                tau_fail_ms=tau_fail_ms,
                load_good=load_good,
                load_fail=load_fail,
            )
        else:
            q_value = 0.0 if not has_serving_bs else 1.0

        teff_value = effective_headway_s(q_value, teff_tmin_s, teff_tmax_s)
        uam.diag_q = q_value
        uam.diag_teff_s = teff_value
        uam.diag_sreq_m = required_spacing_m(uam.velocity_mps, teff_value, s0_m)


def _uam_snapshot(uam):
    return {
        "id": uam.id,
        "position_m": uam.position_m,
        "velocity_mps": uam.velocity_mps,
        "mode": uam.mode.value,
        "serving_bs": uam.serving_bs_id,
        "lane": uam.lane,
        "active": uam.active,
        "soc": round(uam.soc, 4),
        "q": round(uam.diag_q, 4),
        "teff_s": round(uam.diag_teff_s, 4),
        "sreq_m": round(uam.diag_sreq_m, 4),
    }


def _bs_snapshot(bs):
    return {
        "id": bs.id,
        "load_factor": bs.load_factor,
        "queue_delay_s": bs.queue_delay_s,
        "connected_uams": list(bs.connected_uams),
        "msgs_dropped": bs.msgs_dropped,
    }
