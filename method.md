# Method

This document summarizes the method implemented in the UAM N-sweep interactive dashboard. It keeps only the method that is currently active in the codebase. Later experimental items such as final corridor-capacity estimation, communication-aware adaptive headway feedback, SINR, PER, and threshold-based pass/fail decisions are intentionally excluded.

## 1. Current Scope

The dashboard is a diagnostic simulator. It answers how link-budget quantities, resource utilization, C2 diagnostic quality, separation time, and SOC change when UAM count or selected parameters are varied.

The current implementation does not output MAX UAM and does not classify final corridor capacity. Separation and SOC are reported as operating-state diagnostics. Traffic dynamics are not yet coupled to communication-derived thresholds because path-loss, RSRP, and resource thresholds have not been confirmed.

## 2. Corridor and Base Stations

The corridor is modeled as a one-dimensional route with length:

```text
L = 80,000 m
```

Each UAM has a longitudinal corridor position:

```text
x_i(t) in [0, L]
```

Base stations are placed along the corridor. If the user does not specify base-station spacing, the dashboard distributes `M` base stations evenly:

```text
x_j^BS = L * j / (M + 1),  j = 1, ..., M
```

Each base station has a lateral offset `y_j^BS`. The UAM altitude is the corridor altitude.

The 3D UAM-to-BS distance is:

```text
d_ij(t) = sqrt((x_j^BS - x_i(t))^2 + (y_j^BS)^2 + h^2)
```

where:

| Symbol | Meaning |
|---|---|
| `x_i(t)` | UAM longitudinal position |
| `x_j^BS` | BS longitudinal position |
| `y_j^BS` | BS lateral offset |
| `h` | UAM corridor altitude |

## 3. Carrier Frequencies

The dashboard uses two carrier frequencies as path-loss inputs:

| Resource | Carrier frequency |
|---|---:|
| C2 band | `5.0 GHz` |
| Application / n78 band | `3.6 GHz` |

These are carrier frequencies in the path-loss formula. They are not capacity values.

## 4. Path Loss

The current implementation uses the path-loss formula requested by the project stakeholder:

```text
PL_dB = 28 + 22 log10(d_m) + 20 log10(f_GHz)
```

where:

| Term | Meaning |
|---|---|
| `d_m` | 3D UAM-to-BS distance in meters |
| `f_GHz` | carrier frequency in GHz |

Therefore the dashboard computes:

```text
PL_5GHz(t)   = 28 + 22 log10(d_ij(t)) + 20 log10(5.0)
PL_3p6GHz(t) = 28 + 22 log10(d_ij(t)) + 20 log10(3.6)
```

## 5. RSRP Proxy

RSRP is derived from path loss by a simple diagnostic link budget:

```text
RSRP_dBm = RS_EIRP_dBm + RX_gain_dBi - PL_dB - system_loss_dB
```

Default assumptions:

| Parameter | Default |
|---|---:|
| `RS_EIRP_dBm` | `46 dBm` |
| `RX_gain_dBi` | `0 dBi` |
| `system_loss_dB` | `0 dB` |

This is a diagnostic RSRP proxy. If calibrated RS power, antenna gain, or system-loss assumptions become available, these terms can be replaced directly.

## 6. Serving BS and Link Samples

The link diagnostic is computed from simulator spatial snapshots. For each UAM snapshot:

1. Compute distance from the UAM to every BS.
2. Use the simulator's current serving BS when available.
3. If no serving BS is available, fall back to the nearest BS.
4. Compute 5 GHz and 3.6 GHz path loss and RSRP against that link BS.

Important: the current dashboard does not yet replace the simulator's core serving-BS logic with RSRP-max association. RSRP is computed as a diagnostic link-budget output.

## 7. Traffic Demand

The method separates C2 traffic from application traffic.

C2 demand per UAM is:

```text
R_C2 = R_ADSB + R_C2_command + R_HOTL_telemetry
```

Current default values:

```text
R_ADSB = bsm_size_bytes * 8 * bsm_rate_hz
       = 300 bytes * 8 * 10 Hz
       = 24,000 bps

R_C2_command = 10,000 bps
R_HOTL_telemetry = 35,000 bps

R_C2 = 69,000 bps per UAM
```

Application demand is generated only by HWTL UAMs:

```text
R_app = app_rate_mbps * 1,000,000 bps
```

Current default:

```text
R_app = 6 Mbps per HWTL UAM
```

## 8. HWTL Fraction

The dashboard exposes expected HWTL fleet fraction as a user-facing parameter. Internally this is converted into a HOTL-to-HWTL switching rate.

For alternating HOTL waiting time and HWTL duration `D`, the steady-state HWTL fraction is:

```text
f = lambda * D / (1 + lambda * D)
```

Solving for hourly switching rate:

```text
lambda_per_hour = 3600 * f / (D * (1 - f))
```

where:

| Term | Meaning |
|---|---|
| `f` | expected HWTL fleet fraction |
| `D` | mean HWTL duration in seconds |
| `lambda_per_hour` | HOTL-to-HWTL switching rate per hour |

## 9. Resource Mappings

The dashboard compares three resource mappings.

### 9.1 `c2_only`

Only C2 demand is placed on the C2 resource:

```text
C2 demand at BS j = sum_i R_C2
App demand = 0
```

This is the pure C2 reference case.

### 9.2 `joint_c2_app_on_c2`

C2 demand and HWTL application demand share the C2 resource:

```text
C2 demand at BS j = sum_i R_C2 + sum_i,HWTL R_app
App demand = 0
```

This is the stress case that tests whether application traffic can harm C2 if both use the same C2 resource.

### 9.3 `split_c2_app`

C2 and application demand use separate resource pools:

```text
C2 demand at BS j = sum_i R_C2
App demand at BS j = sum_i,HWTL R_app
```

For C2-side metrics, `split_c2_app` should match `c2_only` because both put only `R_C2` on C2. Application pressure appears in `app_utilization_*`.

## 10. Resource Utilization

For each BS and time snapshot:

```text
U_C2,j(t) = C2_demand_j(t) / C2_capacity_j
```

For split application resources:

```text
U_app,j(t) = app_demand_j(t) / app_capacity_j
```

The dashboard reports fleet/time summary statistics such as:

```text
c2_utilization_mean
c2_utilization_p95
c2_utilization_max
app_utilization_mean
app_utilization_p95
app_utilization_max
```

The `p95` value is the 95th percentile across BS/time utilization samples. It is a high-tail load diagnostic.

## 11. Diagnostic C2 Quality

C2 quality is a bottleneck diagnostic:

```text
Q_C2 = min(q_RSRP_C2, q_load_C2)
```

The RSRP quality term is:

```text
q_RSRP_C2 = clip((RSRP_5GHz - RSRP_bad) / (RSRP_good - RSRP_bad), 0, 1)
```

Current diagnostic bounds:

```text
RSRP_bad  = -100 dBm
RSRP_good = -70 dBm
```

The load quality term is continuous:

```text
q_load_C2 = max(0, 1 - U_C2)
```

Thus:

```text
Q_C2 = min(q_RSRP_C2, max(0, 1 - U_C2))
```

The dashboard reports:

```text
Q_C2_p05
Q_C2_median
q_RSRP_C2_p05
q_load_C2_p05
```

`Q_C2_p05` is the 5th percentile of UAM/time quality samples. It is conservative and lower-tail oriented. It is not a pass/fail threshold.

## 12. Separation Diagnostics

Observed time separation is computed between consecutive UAMs in each lane:

```text
T_sep = gap / follower_speed
```

where:

```text
gap = x_leader - x_follower
```

The dashboard reports:

```text
min_separation_time_s
mean_min_separation_time_s
total_separation_violations
```

In the current N-sweep diagnostic mode, separation is not a communication hard stop. It is reported to show whether traffic-state stress appears before communication-resource stress.

## 13. SOC Diagnostics

The simulator tracks fleet battery state of charge. The dashboard reports:

```text
min_soc
mean_final_soc
```

`mean_final_soc` is the fleet-average SOC at the end of the simulation. `min_soc` is the lowest SOC observed across the run.

SOC is an operating-state diagnostic in the current dashboard.

## 14. N-Sweep Aggregation

For each UAM count `N`, seed, and resource mapping:

1. Run the simulator.
2. Collect spatial snapshots.
3. Compute link samples: distance, path loss, RSRP.
4. Compute per-BS C2 and app utilization.
5. Compute `q_RSRP_C2`, `q_load_C2`, and `Q_C2`.
6. Aggregate metrics using p05, median, p95, mean, max, and min summaries.

The dashboard plots these values against UAM count. The result is a diagnostic curve set, not a capacity decision.

## 15. Sensitivity Analysis

The sensitivity module runs selected-N diagnostics.

One-at-a-time sensitivity changes one parameter at a time while keeping all other page parameters fixed.

The tornado plot value for a parameter is:

```text
effect_size = max(target_metric over sweep) - min(target_metric over sweep)
```

The 2D heatmap value is:

```text
target_metric at selected N and seed after changing only the two heatmap parameters
```

The first dashboard version focuses on:

| Question | Parameters |
|---|---|
| Infrastructure sensitivity | BS count, C2 capacity, app capacity |
| Demand sensitivity | HWTL fraction, application traffic rate |
| Traffic sensitivity | speed minimum, headway |
| C2 formulation sensitivity | whether Q_C2 moves because of RSRP or load |

## 16. Explicit Non-Implemented Items

The following items are described in the broader research plan but are not active in this dashboard:

- Final MAX UAM or reliability-based corridor capacity.
- Threshold-based pass/fail classification for path loss, RSRP, or utilization.
- RSRP-based serving-BS association in the simulator core.
- Communication-aware adaptive headway feedback into traffic motion.
- SINR, interference, PER, handover reliability, or resource scheduling.
- Monte Carlo feasibility probability.

These are future modeling stages after Toyota reviews the channel and resource diagnostic ranges.
