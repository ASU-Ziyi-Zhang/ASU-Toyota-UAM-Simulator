# UAM N-Sweep Interactive Dashboard

This repository contains a standalone local dashboard for UAM communication diagnostics.

The dashboard does not estimate final corridor capacity or MAX UAM. It is a diagnostic tool for exploring how UAM count, base-station layout, communication resources, HWTL application traffic, traffic parameters, link budget, separation, and SOC change under the current simulator model.

## What It Runs

- N-sweep curves for path loss, RSRP, resource utilization, C2 diagnostic quality, separation, and SOC.
- Selected-N detailed path loss / RSRP traces.
- Animated corridor snapshots.
- Selected-N sensitivity analysis:
  - one-at-a-time parameter sweeps
  - tornado plot
  - 2D interaction heatmaps
  - key observations

For the implemented formulas and current modeling scope, see [method.md](method.md).

## Run

```powershell
python scripts\n_sweep_interactive_server.py --open
```

Then open the printed local URL, usually:

```text
http://127.0.0.1:8051
```

The dashboard uses only Python standard-library web serving. No Flask server is required.

## Optional Static Report

```powershell
python scripts\n_sweep_new_metrics.py --n-values 25,100,300 --duration-s 120
```

Outputs are written to:

```text
plans/uam_simulator_revision_2026_05_31/08_n_sweep_new_metrics/
```

## Main Diagnostic Metrics

| Metric | Meaning | How to read |
|---|---|---|
| `Q_C2_p05` | Conservative lower-tail C2 diagnostic quality. It is the 5th percentile of `Q_C2 = min(q_RSRP_C2, q_load_C2)`. | Range 0-1. Higher is better. Diagnostic only, not a pass/fail threshold. |
| `c2_utilization_p95` | 95th percentile C2 utilization across base-station/time samples. | Higher means stronger C2 resource pressure. |
| `rsrp_5ghz_median` | Median C2-band RSRP at 5 GHz from the diagnostic 3GPP-style LOS path-loss link budget. | Unit is dBm. Less negative is stronger. Mostly geometry-driven. |
| `min_separation_time_s` | Smallest observed separation time in the run. | Unit is seconds. Traffic-state diagnostic only. |
| `mean_final_soc` | Fleet-average SOC at simulation end. | Range 0-1. Higher means more battery remains. |

## Resource Mappings

| Mapping | Meaning |
|---|---|
| `c2_only` | Only C2 demand uses C2 capacity. Application demand is ignored. |
| `joint_c2_app_on_c2` | C2 demand and HWTL application demand share C2 capacity. |
| `split_c2_app` | C2 demand uses C2 capacity; HWTL application demand uses application capacity. |

For C2-side metrics, `c2_only` and `split_c2_app` should match because both place only `R_C2` on the C2 resource. The joint mapping is the stress case where application traffic can harm C2.

## Notes

- 5 GHz and 3.6 GHz are carrier frequencies used in the path-loss formula, not capacity values.
- Path loss uses `PL = 28 + 22log10(d_m) + 20log10(f_GHz)`.
- RSRP is a diagnostic proxy: `RSRP = RS EIRP + RX gain - path loss - system loss`.
- Current C2 quality uses fixed diagnostic RSRP bounds: `RSRP_bad=-100 dBm`, `RSRP_good=-70 dBm`.
- Traffic dynamics are not yet coupled to communication-derived thresholds because those thresholds have not been confirmed.
- Separation and SOC are shown as operating-state diagnostics, not hard communication constraints.
