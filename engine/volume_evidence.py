"""Isolated 15m / 1H abnormal-volume evidence. Does not change formal pushes."""
from __future__ import annotations

from typing import Any

from engine.event_time import parent_1h_period_start_ms, parse_utc
from engine.x_signals import MIN_15M_ABNORMAL_VOLUME, MIN_1H_ABNORMAL_VOLUME

# Unchanged old baseline; do not retune here.
DEFAULT_MIN_VOLUME_RATIO = 1.8

SOURCE_15M = "15m_volume"
SOURCE_1H = "1h_volume"
SOURCE_CROSS = "cross_tf_corroboration"


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _volume_ratio(bar: dict[str, Any] | None) -> float:
    if not bar:
        return 0.0
    return _float(bar.get("volume")) / max(_float(bar.get("vol_sma20"), 0.0), 1e-9)


def _event_time(bar: dict[str, Any] | None, fallback: Any = None) -> Any:
    if not bar:
        return fallback
    return bar.get("close_time") or bar.get("open_time") or fallback


def close_status_of(bar: dict[str, Any] | None, *, default: str = "unknown") -> str:
    if not bar:
        return default
    raw = bar.get("close_status") or bar.get("bar_status")
    if raw in {"closed", "forming", "unknown"}:
        return str(raw)
    if bar.get("is_closed") is True:
        return "closed"
    if bar.get("is_closed") is False or bar.get("forming") is True:
        return "forming"
    return default


def detect_timeframe_volume(
    bar: dict[str, Any] | None,
    *,
    timeframe: str,
    close_status: str | None = None,
    event_time: Any = None,
    min_volume_ratio: float = DEFAULT_MIN_VOLUME_RATIO,
    min_abs_volume: float | None = None,
    trigger_timeframe: str | None = None,
) -> dict[str, Any]:
    """Detect abnormal volume on a single timeframe. Thresholds stay at the old baseline."""
    tf = timeframe.lower()
    if min_abs_volume is None:
        min_abs_volume = MIN_1H_ABNORMAL_VOLUME if tf in {"1h", "1H", "60", "60m"} else MIN_15M_ABNORMAL_VOLUME
    status = close_status or close_status_of(bar)
    volume = _float(bar.get("volume") if bar else 0.0)
    ratio = _volume_ratio(bar)
    abs_ok = volume > float(min_abs_volume)
    ratio_ok = ratio >= float(min_volume_ratio)
    # Independent completion on this timeframe requires both of THIS timeframe's tests.
    abnormal = bool(bar) and abs_ok and ratio_ok
    stamp = event_time if event_time is not None else _event_time(bar)
    return {
        "abnormal": abnormal,
        "timeframe": tf,
        "trigger_timeframe": (trigger_timeframe or tf),
        "evidence_timeframe": tf,
        "event_time": stamp,
        "close_status": status,
        "source": SOURCE_1H if tf in {"1h", "60", "60m"} else SOURCE_15M if tf in {"15m", "15"} else f"{tf}_volume",
        "volume": volume,
        "volume_ratio": round(ratio, 3),
        "abs_ok": abs_ok,
        "ratio_ok": ratio_ok,
        "min_abs_volume": float(min_abs_volume),
        "min_volume_ratio": float(min_volume_ratio),
    }


def _ms(value: Any) -> int | None:
    dt = parse_utc(value)
    if dt is None:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        if number < 1_000_000_000:
            return None
        return number if number > 10_000_000_000 else number * 1000
    return int(dt.timestamp() * 1000)


def time_associated(event_15m_time: Any, period_1h_time: Any) -> bool:
    """Fallback time link when only stamps exist: 15m event in the parent 1H period of the 15m stamp."""
    event_ms = _ms(event_15m_time)
    period_ms = _ms(period_1h_time)
    if event_ms is None or period_ms is None:
        return False
    start = parent_1h_period_start_ms(event_ms)
    end = start + 3_600_000
    return start < event_ms <= end and start < period_ms <= end


def event_in_parent_1h(event_15m_time: Any, bar_1h: dict[str, Any] | None) -> bool:
    if not bar_1h:
        return False
    event_ms = _ms(event_15m_time)
    if event_ms is None:
        return False
    open_ms = _ms(bar_1h.get("open_time"))
    close_ms = _ms(bar_1h.get("close_time"))
    if open_ms is not None and close_ms is not None:
        return open_ms < event_ms <= close_ms
    if open_ms is not None:
        return open_ms < event_ms <= open_ms + 3_600_000
    if close_ms is not None:
        return close_ms - 3_600_000 < event_ms <= close_ms
    return False


def location_associated(
    bar: dict[str, Any] | None,
    area: tuple[float, float] | list[float] | None,
    *,
    pad: float = 0.0,
) -> bool:
    """True when the bar intersects an explicit structural area. No area => not associated."""
    if not bar or not area or len(area) < 2:
        return False
    low, high = float(min(area[0], area[1])), float(max(area[0], area[1]))
    bar_low = _float(bar.get("low"))
    bar_high = _float(bar.get("high"))
    return bar_high >= (low - pad) and bar_low <= (high + pad)


def price_behavior_vs_area(
    bar: dict[str, Any] | None,
    area: tuple[float, float] | list[float] | None,
    *,
    pad: float = 0.0,
) -> str:
    """Price behavior versus an area. Not a formal direction and not close-vs-open confirmation."""
    if not bar or not area or len(area) < 2:
        return "no_area"
    low, high = float(min(area[0], area[1])), float(max(area[0], area[1]))
    close = _float(bar.get("close"))
    high_px = _float(bar.get("high"))
    low_px = _float(bar.get("low"))
    touched = high_px >= (low - pad) and low_px <= (high + pad)
    if not touched:
        if close > high + pad:
            return "away_above"
        if close < low - pad:
            return "away_below"
        return "away"
    mid = (low + high) / 2.0
    # Behavior vs the area, not candle color: close location after a touch.
    if close > high + pad:
        return "close_above"
    if close < low - pad:
        return "close_below"
    if close >= mid:
        return "close_upper_half"
    return "close_lower_half"


def direction_associated(
    bar: dict[str, Any] | None,
    area: tuple[float, float] | list[float] | None,
    *,
    pad: float = 0.0,
) -> bool:
    behavior = price_behavior_vs_area(bar, area, pad=pad)
    return behavior in {"close_above", "close_below", "close_upper_half", "close_lower_half"}


def associate_cross_tf(
    trigger: dict[str, Any],
    evidence: dict[str, Any],
    *,
    trigger_bar: dict[str, Any] | None = None,
    evidence_bar: dict[str, Any] | None = None,
    area: tuple[float, float] | list[float] | None = None,
) -> dict[str, Any]:
    """Explicit corroboration only. Never a mixed unlabeled OR of unlike thresholds."""
    time_ok = event_in_parent_1h(trigger.get("event_time"), evidence_bar) or time_associated(
        trigger.get("event_time"), evidence.get("event_time")
    )
    loc_ok = location_associated(trigger_bar or evidence_bar, area)
    dir_ok = direction_associated(trigger_bar or evidence_bar, area)
    return {
        "kind": SOURCE_CROSS,
        "source": SOURCE_CROSS,
        "trigger_timeframe": trigger.get("timeframe") or trigger.get("trigger_timeframe"),
        "evidence_timeframe": evidence.get("timeframe") or evidence.get("evidence_timeframe"),
        "event_time": trigger.get("event_time"),
        "close_status": {
            "trigger": trigger.get("close_status"),
            "evidence": evidence.get("close_status"),
        },
        "time_associated": bool(time_ok),
        "location_associated": bool(loc_ok),
        "direction_associated": bool(dir_ok),
        "direction_behavior": price_behavior_vs_area(trigger_bar or evidence_bar, area),
        "resonance": bool(time_ok and loc_ok and dir_ok),
        "trigger_abnormal": bool(trigger.get("abnormal")),
        "evidence_abnormal": bool(evidence.get("abnormal")),
    }


def optional_scheme_notes() -> dict[str, Any]:
    """Hidden / offline proposals only. Not applied to formal or Telegram paths."""
    return {
        "applied": False,
        "channel": "sidecar_optional",
        "severity_tiers": "optional_unapplied",
        "telegram_policy": "unchanged",
        "price_reaction_formula": "optional_unapplied",
        "note": "record_and_replay_only",
    }


def build_isolated_volume_evidence(
    *,
    bar_15m: dict[str, Any] | None,
    bar_1h: dict[str, Any] | None = None,
    close_status_15m: str | None = None,
    close_status_1h: str | None = None,
    area: tuple[float, float] | list[float] | None = None,
    event_time_15m: Any = None,
    event_time_1h: Any = None,
) -> dict[str, Any]:
    ev_15m = detect_timeframe_volume(
        bar_15m,
        timeframe="15m",
        close_status=close_status_15m,
        event_time=event_time_15m,
        min_abs_volume=MIN_15M_ABNORMAL_VOLUME,
        trigger_timeframe="15m",
    )
    ev_1h = detect_timeframe_volume(
        bar_1h,
        timeframe="1h",
        close_status=close_status_1h,
        event_time=event_time_1h,
        min_abs_volume=MIN_1H_ABNORMAL_VOLUME,
        trigger_timeframe="1h",
    )
    # Mixed unlike thresholds must not be claimed as one independent detection.
    unlabeled_or = {
        "claimed": False,
        "fifteen_m_abs_or_one_h_ratio": False,
        "note": "each_timeframe_detected_separately",
    }
    cross = associate_cross_tf(ev_15m, ev_1h, trigger_bar=bar_15m, evidence_bar=bar_1h, area=area)
    return {
        "15m": ev_15m,
        "1h": ev_1h,
        "cross_tf": cross,
        "unlabeled_or": unlabeled_or,
        "optional_schemes": optional_scheme_notes(),
        "structural_confirmation": False,
    }


def attach_volume_evidence(
    decision: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    """Attach sidecar evidence without changing should_alert or Telegram copy."""
    out = dict(decision)
    out["volume_evidence"] = evidence
    return out


__all__ = [
    "DEFAULT_MIN_VOLUME_RATIO",
    "SOURCE_15M",
    "SOURCE_1H",
    "SOURCE_CROSS",
    "associate_cross_tf",
    "attach_volume_evidence",
    "build_isolated_volume_evidence",
    "close_status_of",
    "detect_timeframe_volume",
    "direction_associated",
    "event_in_parent_1h",
    "location_associated",
    "optional_scheme_notes",
    "price_behavior_vs_area",
    "time_associated",
]
