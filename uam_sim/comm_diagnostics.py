"""Communication-quality diagnostics for UAM simulator runs.

These helpers compute per-UAM communication quality, diagnostic effective
headway, and required spacing without feeding those values back into the
motion law yet.
"""

from __future__ import annotations


def clip_unit(value: float) -> float:
    """Clamp a floating-point value to the closed interval [0, 1]."""
    return max(0.0, min(1.0, float(value)))


def percentile(values: list[float], q: float) -> float:
    """Return a simple order-statistic percentile for a non-empty list."""
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    idx = int(round((len(ordered) - 1) * float(q)))
    idx = max(0, min(len(ordered) - 1, idx))
    return ordered[idx]


def rtt_quality(rtt_ms: float, tau_good_ms: float, tau_fail_ms: float) -> float:
    """Map RTT to a unitless quality score in [0, 1]."""
    denom = float(tau_fail_ms) - float(tau_good_ms)
    if denom <= 0.0:
        raise ValueError("tau_fail_ms must be greater than tau_good_ms")
    return clip_unit(1.0 - ((float(rtt_ms) - float(tau_good_ms)) / denom))


def load_quality(load_factor: float, load_good: float, load_fail: float) -> float:
    """Map serving-BS load to a unitless quality score in [0, 1]."""
    denom = float(load_fail) - float(load_good)
    if denom <= 0.0:
        raise ValueError("load_fail must be greater than load_good")
    return clip_unit(1.0 - ((float(load_factor) - float(load_good)) / denom))


def communication_quality(
    *,
    has_serving_bs: bool,
    rtt_ms: float,
    drop_indicator: float,
    load_factor: float,
    handoff_indicator: float,
    weights: dict,
    tau_good_ms: float,
    tau_fail_ms: float,
    load_good: float,
    load_fail: float,
) -> float:
    """Compute multi-indicator communication quality for one UAM and step."""
    if not has_serving_bs:
        return 0.0

    q_rtt = rtt_quality(rtt_ms, tau_good_ms=tau_good_ms, tau_fail_ms=tau_fail_ms)
    q_drop = 1.0 - clip_unit(drop_indicator)
    q_load = load_quality(load_factor, load_good=load_good, load_fail=load_fail)
    q_handoff = 1.0 - clip_unit(handoff_indicator)

    return clip_unit(
        float(weights["rtt"]) * q_rtt
        + float(weights["drop"]) * q_drop
        + float(weights["load"]) * q_load
        + float(weights["handoff"]) * q_handoff
    )


def effective_headway_s(q_value: float, tmin_s: float, tmax_s: float) -> float:
    """Compute diagnostic effective headway from communication quality."""
    return float(tmin_s) + (float(tmax_s) - float(tmin_s)) * (1.0 - clip_unit(q_value))


def required_spacing_m(speed_mps: float, teff_s: float, s0_m: float) -> float:
    """Compute diagnostic required spacing in meters."""
    return float(s0_m) + max(0.0, float(speed_mps)) * float(teff_s)
