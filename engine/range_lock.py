"""Range / balance gate.

Same-box cooldown for formal alerts attaches to the IFVG / OTE / POC
location used by that formal, not to an oscillation-box detector.
This module keeps a compatibility payload (`active` / `box_*` /
`accepted_breakout` / `cluster`) so existing callers can still pass a
range_lock object. It no longer builds or consumes an auto-range
indicator payload.
"""
from __future__ import annotations

from typing import Any

from engine.trend_config import TREND_ENGINE_CONFIG


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _avg(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def build_range_lock_context(
    klines_1h: list[dict[str, Any]],
    htf_ctx: dict[str, Any],
    liq: dict[str, Any],
    msb: dict[str, Any],
    matrix: dict[str, Any],
    aux: dict[str, Any],
    vp: dict[str, Any] | None = None,
    ict: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility shell. Oscillation-box detection is no longer consumed."""
    _ = (htf_ctx, liq, msb, matrix, aux, vp, ict)
    latest = klines_1h[-1] if klines_1h else {}
    close = _f(latest.get("close"))
    atr = max(_f(latest.get("atr"), max(abs(close) * 0.004, 1.0)), 1e-9)
    volumes = [_f(k.get("volume"), 0.0) for k in klines_1h[-14:]] if klines_1h else []

    return {
        "active": False,
        "reason": "range_lock_inactive",
        "box_low": None,
        "box_high": None,
        "box_mid": None,
        "box_width_pct": 0.0,
        "box_width_atr": 0.0,
        "lower_touches": 0,
        "upper_touches": 0,
        "edge_touches": 0,
        "cluster": "",
        "directional_breakout": False,
        "accepted_breakout": "none",
        "box_position": "unknown",
        "value_acceptance": False,
        "ict_ob_conflict": False,
        "ict_ob_source": (ict or {}).get("source", "none") if isinstance(ict, dict) else "none",
        "latest_volume_ratio": (volumes[-1] / max(_avg(volumes[:-1]), 1e-9)) if len(volumes) >= 3 else 1.0,
        "last_event": None,
        "pending_break": None,
        "approx": True,
        "atr": atr,
    }


def is_strong_sweep_reversal(
    side: str,
    latest: dict[str, Any],
    prev2_close: float,
    zone: tuple[float, float],
    atr: float,
    aux: dict[str, Any],
    range_lock: dict[str, Any] | None = None,
) -> bool:
    """Allow rare post-waterfall strong reclaim trials (legacy behavior)."""
    range_lock = range_lock or {}
    cfg = TREND_ENGINE_CONFIG["range_lock"]
    open_ = _f(latest.get("open"))
    close = _f(latest.get("close"))
    high = _f(latest.get("high"))
    low = _f(latest.get("low"))
    z_low, z_high = zone
    impulse = (close - float(prev2_close)) / max(float(atr), 1e-9)
    volume_ratio = float(aux.get("volume_ratio", 1.0) or 1.0)

    strong_reversal_atr = float(cfg.get("strong_reversal_atr", 1.35))
    min_vol = float(cfg.get("strong_reversal_volume_ratio", 1.15))
    box_low = _f(range_lock.get("box_low"), z_low)
    box_high = _f(range_lock.get("box_high"), z_high)

    if side == "lower":
        swept_low = low <= min(z_low, box_low) - atr * 0.10
        reclaimed = close >= z_high and close > open_
        return swept_low and reclaimed and impulse >= strong_reversal_atr and volume_ratio >= min_vol

    if side == "upper":
        swept_high = high >= max(z_high, box_high) + atr * 0.10
        rejected = close <= z_low and close < open_
        return swept_high and rejected and impulse <= -strong_reversal_atr and volume_ratio >= min_vol

    return False


def attach_range_lock_fields(decision: dict[str, Any], range_lock: dict[str, Any] | None) -> dict[str, Any]:
    if not range_lock:
        return decision
    out = dict(decision)
    out["range_lock_active"] = bool(range_lock.get("active", False))
    if range_lock.get("active", False):
        out["range_lock_cluster"] = range_lock.get("cluster", "")
        out["range_lock_box_low"] = range_lock.get("box_low")
        out["range_lock_box_high"] = range_lock.get("box_high")
        out["range_lock_width_atr"] = range_lock.get("box_width_atr")
    return out
