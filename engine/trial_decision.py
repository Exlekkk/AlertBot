from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from engine.trend_config import TREND_ENGINE_CONFIG

NY_TZ = ZoneInfo("America/New_York")
MAIN_STORY_LOCATIONS = {
    "ifvg_zone",
    "imbalance_zone",
    "fibonacci_ote",
    "poc_zone",
}
HUNT_TOKENS = {
    "long": "sweep_sell_side_reclaim",
    "short": "sweep_buy_side_reject",
}
INVERSION_TOKENS = {
    "long": "imbalance_inverted_support",
    "short": "imbalance_inverted_resistance",
}
MW_TOKENS = (
    "m15_supply_reject_m_top",
    "h1_supply_reject_m_top",
    "h4_supply_reject_m_top",
    "m15_demand_reclaim_w_bottom",
    "h1_demand_reclaim_w_bottom",
    "h4_demand_reclaim_w_bottom",
)
# America/New_York 1H close windows as (start, end] in minutes from midnight.
NY_WINDOW_MINUTES = (
    (3 * 60, 4 * 60),
    (10 * 60, 11 * 60),
    (14 * 60, 15 * 60),
)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return default
        return number
    except (TypeError, ValueError):
        return default


def _zone(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    low = _f(value[0], float("nan"))
    high = _f(value[1], float("nan"))
    if math.isnan(low) or math.isnan(high):
        return None
    low, high = min(low, high), max(low, high)
    return (low, high) if high > low else None


def _distance_to_zone(close: float, value: Any) -> float | None:
    zone = _zone(value)
    if not zone:
        return None
    if zone[0] <= close <= zone[1]:
        return 0.0
    return min(abs(close - zone[0]), abs(close - zone[1]))


def _append_score(scores: dict[str, float], evidence: dict[str, list[str]], side: str, value: float, reason: str) -> None:
    scores[side] += value
    evidence[side].append(f"{reason}:{value:+.2f}")


def _score_token_value(reasons: list[str], tokens: tuple[str, ...] | list[str]) -> float:
    total = 0.0
    for row in reasons:
        for tok in tokens:
            if row.startswith(tok + ":") or row == tok:
                try:
                    total += float(row.split(":", 1)[1])
                except (IndexError, ValueError):
                    pass
                break
    return total


def _closed_1h_close_dt(latest: dict[str, Any]) -> datetime | None:
    """Return the closed 1H bar close time in America/New_York, or None if unknown."""
    raw_close = latest.get("close_time")
    raw_open = latest.get("open_time")
    ts = raw_close
    added_hour = False
    if ts in (None, ""):
        ts = raw_open
        added_hour = True
    try:
        value = int(ts)
    except (TypeError, ValueError):
        return None
    # Ignore bar-index placeholders used by some unit tests.
    if value < 1_000_000_000:
        return None
    if value > 10_000_000_000:
        seconds = value / 1000.0
    else:
        seconds = float(value)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
    if added_hour:
        dt = dt + timedelta(hours=1)
    return dt.astimezone(NY_TZ)


def in_ny_1h_close_window(latest: dict[str, Any]) -> bool:
    """True when the closed 1H close falls in a configured (start, end] NY window."""
    dt = _closed_1h_close_dt(latest)
    if dt is None:
        return False
    minutes = dt.hour * 60 + dt.minute + dt.second / 60.0 + dt.microsecond / 60_000_000.0
    return any(start < minutes <= end for start, end in NY_WINDOW_MINUTES)


def main_story_holds(side: str, zone_source: str, reasons: list[str]) -> bool:
    """Direction is the assessed side; require hunt or usable IFVG/FVG plus a POI location."""
    if side not in {"long", "short"}:
        return False
    location_ok = str(zone_source) in MAIN_STORY_LOCATIONS
    if not location_ok:
        return False
    reason_text = " ".join(reasons)
    hunt = HUNT_TOKENS[side] in reason_text
    usable_imbalance = INVERSION_TOKENS[side] in reason_text
    usable_location = str(zone_source) in {"ifvg_zone", "imbalance_zone"}
    return hunt or usable_imbalance or usable_location


def _box_context(
    close: float,
    range_lock: dict[str, Any],
    ict: dict[str, Any],
) -> tuple[bool, float | None, float | None, float | None, str]:
    # Box geometry may still be passed by callers; it is not a formal location source.
    _ = ict
    active = bool(range_lock.get("active", False))
    box_low = _f(range_lock.get("box_low"), float("nan"))
    box_high = _f(range_lock.get("box_high"), float("nan"))

    if math.isnan(box_low) or math.isnan(box_high) or box_high <= box_low:
        return active, None, None, None, "unknown"

    ratio = (close - box_low) / max(box_high - box_low, 1e-9)
    cfg = TREND_ENGINE_CONFIG["trial_decision"]
    if ratio < 0:
        position = "below_box"
    elif ratio > 1:
        position = "above_box"
    elif ratio <= float(cfg.get("range_lower_cut", 0.38)):
        position = "lower_edge"
    elif ratio >= float(cfg.get("range_upper_cut", 0.62)):
        position = "upper_edge"
    else:
        position = "middle"
    return active, box_low, box_high, ratio, position


def build_trial_context(
    klines_1h: list[dict[str, Any]],
    htf_ctx: dict[str, Any],
    liq: dict[str, Any],
    msb: dict[str, Any],
    matrix: dict[str, Any],
    aux: dict[str, Any],
    vp: dict[str, Any] | None = None,
    range_lock: dict[str, Any] | None = None,
    ict: dict[str, Any] | None = None,
    evidence_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build weighted 1H direction context for formal trial decisions.

    This layer intentionally does not require a fixed indicator checklist.
    Structure, location, acceptance and auxiliary evidence add or subtract
    weight; only risk/location/staleness become hard blocks later.
    """

    latest = klines_1h[-1]
    close = _f(latest.get("close"))
    atr = max(_f(latest.get("atr"), max(abs(close) * 0.004, 1.0)), 1e-9)
    vp = vp or {}
    range_lock = range_lock or {}
    ict = ict or {}
    evidence_bundle = evidence_bundle if isinstance(evidence_bundle, dict) else {}

    scores = {"long": 0.0, "short": 0.0}
    evidence = {"long": [], "short": []}

    # Keep OTE (fibonacci) as entry-location only; IFVG / sweep /
    # delta_profile / RAR carry structure weight via the evidence bundle below.
    _ = ict  # accepted for API compat; never scored
    ict_structure_event = "none"
    ict_structure_age = None

    matrix_direction = str(matrix.get("matrix_direction", "neutral"))
    matrix_source = str(matrix.get("source", "legacy"))
    # Dual-log / classic-swing channel weights deleted (not scored).
    _ = (matrix_direction, matrix_source)

    fibonacci = msb.get("fibonacci", {}) if isinstance(msb.get("fibonacci"), dict) else {}
    premium_discount = str(fibonacci.get("premium_discount", "unknown"))
    if premium_discount == "discount":
        _append_score(scores, evidence, "long", 0.5, "ote_discount_location")
        _append_score(scores, evidence, "short", -0.25, "short_in_discount")
    elif premium_discount == "premium":
        _append_score(scores, evidence, "short", 0.5, "ote_premium_location")
        _append_score(scores, evidence, "long", -0.25, "long_in_premium")
    fib_direction = str(fibonacci.get("trend", "neutral"))
    if fib_direction == "bull":
        _append_score(scores, evidence, "long", 0.75, "fibonacci_bull_swing")
        if fibonacci.get("in_ote"):
            _append_score(scores, evidence, "long", 1.25, "bullish_ote_location")
    elif fib_direction == "bear":
        _append_score(scores, evidence, "short", 0.75, "fibonacci_bear_swing")
        if fibonacci.get("in_ote"):
            _append_score(scores, evidence, "short", 1.25, "bearish_ote_location")

    # Old VP main-path scoring (reclaimed_val / vah / fvg_profile /
    # high_volume_pivots) removed. Profile weight comes only from evidence
    # delta_profile (or vp.delta_profile merge) below.

    rar_slope = _f(aux.get("rar_slope"))
    # Inertial fully peeled from trial scoring and phase detection.
    _ = aux.get("inertia_slope")
    if rar_slope >= 0.35:
        _append_score(scores, evidence, "long", 1.0, "rar_turn_up")
    elif rar_slope <= -0.35:
        _append_score(scores, evidence, "short", 1.0, "rar_turn_down")
    if aux.get("rar_above_trigger") and rar_slope >= 0:
        _append_score(scores, evidence, "long", 0.5, "rar_above_trigger")
    elif not aux.get("rar_above_trigger", True) and rar_slope <= 0:
        _append_score(scores, evidence, "short", 0.5, "rar_below_trigger")

    momentum = str(aux.get("momentum_desc", ""))
    if "偏强" in momentum or "买盘" in momentum or ("修复" in momentum and rar_slope > 0):
        _append_score(scores, evidence, "long", 1.5, "momentum_supports_long")
    if "偏弱" in momentum or "卖压" in momentum or "转弱" in momentum:
        _append_score(scores, evidence, "short", 1.5, "momentum_supports_short")

    # 1H formation/TAI temperature peeled; core-levels filter is soft lean only.
    # Prefer scanner evidence_bundle; fall back to aux side-channel.
    core = evidence_bundle.get("core_levels_filter") if isinstance(evidence_bundle.get("core_levels_filter"), dict) else {}
    if not core:
        core = aux.get("core_levels_filter") if isinstance(aux.get("core_levels_filter"), dict) else {}
    if core.get("allowed") and core.get("filter_only", True):
        if core.get("midline_event") == "reclaim_above_50":
            _append_score(scores, evidence, "long", 0.5, "core_levels_reclaim_50")
        elif core.get("midline_event") == "loss_below_50":
            _append_score(scores, evidence, "short", 0.5, "core_levels_loss_50")
        elif core.get("lean") == "bull" and not core.get("squeeze"):
            _append_score(scores, evidence, "long", 0.25, "core_levels_bull_lean")
        elif core.get("lean") == "bear" and not core.get("squeeze"):
            _append_score(scores, evidence, "short", 0.25, "core_levels_bear_lean")

    volume_flow = aux.get("volume_orderflow", {}) if isinstance(aux.get("volume_orderflow"), dict) else {}
    if volume_flow.get("downside_stop_run"):
        _append_score(scores, evidence, "long", 1.5, "volume_proxy_downside_stop_run_reclaim")
    if volume_flow.get("upside_stop_run"):
        _append_score(scores, evidence, "short", 1.5, "volume_proxy_upside_stop_run_reject")
    if volume_flow.get("accepted_breakout_up"):
        _append_score(scores, evidence, "long", 1.5, "volume_accepted_breakout_up")
    if volume_flow.get("accepted_breakout_down"):
        _append_score(scores, evidence, "short", 1.5, "volume_accepted_breakout_down")
    if volume_flow.get("absorption") == "sell_absorption_proxy":
        _append_score(scores, evidence, "long", 0.75, "sell_absorption_proxy")
    elif volume_flow.get("absorption") == "buy_absorption_proxy":
        _append_score(scores, evidence, "short", 0.75, "buy_absorption_proxy")

    h4 = str(htf_ctx.get("h4_direction", ""))
    htf_text = str(htf_ctx.get("text", ""))
    if h4 == "bull" or "偏多" in htf_text:
        _append_score(scores, evidence, "long", 0.75, "h4_bull_background")
    elif h4 == "bear" or "偏空" in htf_text:
        _append_score(scores, evidence, "short", 0.75, "h4_bear_background")

    # --- Candle-approx evidence: prefer scanner evidence_bundle; side-channels are fallback ---
    # Sweep weight: evidence.sweep only (liq.sweep_hunter is the merge target
    # of sweep_hunter). Legacy liq sellside/buyside +3.5 path hard-deleted.
    sweep_ctx = evidence_bundle.get("sweep") if isinstance(evidence_bundle.get("sweep"), dict) else {}
    if not sweep_ctx:
        sweep_ctx = liq.get("sweep_hunter") if isinstance(liq.get("sweep_hunter"), dict) else {}
    if sweep_ctx.get("swept") and sweep_ctx.get("recent_sweep_valid"):
        if sweep_ctx.get("side") == "sell_side" and sweep_ctx.get("reclaim_or_reject") == "reclaim":
            _append_score(scores, evidence, "long", 2.0, "sweep_sell_side_reclaim")
        elif sweep_ctx.get("side") == "buy_side" and sweep_ctx.get("reclaim_or_reject") == "reject":
            _append_score(scores, evidence, "short", 2.0, "sweep_buy_side_reject")

    delta = evidence_bundle.get("delta_profile") if isinstance(evidence_bundle.get("delta_profile"), dict) else {}
    if not delta:
        delta = vp.get("delta_profile") if isinstance(vp.get("delta_profile"), dict) else {}
    # Read bias only from delta_profile — never raw vp.vah/val/node fields.
    node_bias = str(delta.get("node_bias") or "neutral")
    va_pos = str(delta.get("value_area_pos") or "inside")
    if node_bias == "bull" and va_pos in {"inside", "above"}:
        _append_score(scores, evidence, "long", 1.0, "profile_node_bull")
    elif node_bias == "bear" and va_pos in {"inside", "below"}:
        _append_score(scores, evidence, "short", 1.0, "profile_node_bear")

    # Prefer evidence.ifvg (scanner canonical); fall back to range_lock.imbalance
    imbalance = evidence_bundle.get("ifvg") if isinstance(evidence_bundle.get("ifvg"), dict) else {}
    if not imbalance:
        imbalance = range_lock.get("imbalance") if isinstance(range_lock.get("imbalance"), dict) else {}
    nearest_imb = imbalance.get("nearest_active") if isinstance(imbalance.get("nearest_active"), dict) else None
    if nearest_imb and nearest_imb.get("inverted") and not nearest_imb.get("invalidated"):
        # inverted gap: direction 1 (bullish origin) acting as resistance after invert → short lean
        if int(nearest_imb.get("direction") or 0) == 1:
            _append_score(scores, evidence, "short", 1.25, "imbalance_inverted_resistance")
        elif int(nearest_imb.get("direction") or 0) == -1:
            _append_score(scores, evidence, "long", 1.25, "imbalance_inverted_support")

    # TF-local 供给拒收 + 小 M 顶 → 各周期独立最低权验证辅证（0.2），不当主催化剂抬 formal
    # Keys: structure_15m / structure_1h / structure_4h — never reuse another TF's result.
    for _m_key, _m_tag in (
        ("structure_15m", "m15_supply_reject_m_top"),
        ("structure_1h", "h1_supply_reject_m_top"),
        ("structure_4h", "h4_supply_reject_m_top"),
    ):
        _m_ctx = evidence_bundle.get(_m_key) if isinstance(evidence_bundle.get(_m_key), dict) else {}
        _m_active = bool(_m_ctx.get("active")) and bool(_m_ctx.get("supply_reject")) and bool(
            (_m_ctx.get("small_m_top") or {}).get("active")
        )
        if _m_active:
            _append_score(scores, evidence, "short", 0.2, _m_tag)

    # TF-local 需求回收 + 独立 W 底 → 各周期独立最低权验证辅证（0.2），不当主催化剂抬 formal
    # Keys: structure_15m_demand / structure_1h_demand / structure_4h_demand — not M mirrors.
    for _w_key, _w_tag in (
        ("structure_15m_demand", "m15_demand_reclaim_w_bottom"),
        ("structure_1h_demand", "h1_demand_reclaim_w_bottom"),
        ("structure_4h_demand", "h4_demand_reclaim_w_bottom"),
    ):
        _w_ctx = evidence_bundle.get(_w_key) if isinstance(evidence_bundle.get(_w_key), dict) else {}
        _w_active = bool(_w_ctx.get("active")) and bool(_w_ctx.get("demand_reclaim")) and bool(
            (_w_ctx.get("small_w_bottom") or {}).get("active")
        )
        if _w_active:
            _append_score(scores, evidence, "long", 0.2, _w_tag)

    # Dow HH/HL/LH/LL (1H primary): mid-low structure bonus — clearly below
    # main POI/RAR/Liquidity/IFVG/POC. Turn breaks may enter the stack only
    # with Liquidity/IFVG/POC; same-way BOS strengthen-only. Dow alone must
    # never push score across the formal line.
    structure_dow = evidence_bundle.get("structure_dow") if isinstance(evidence_bundle.get("structure_dow"), dict) else {}
    if structure_dow.get("active_short_evidence") and isinstance(structure_dow.get("break_hl"), dict):
        _append_score(scores, evidence, "short", 0.75, "dow_break_hl")
    if structure_dow.get("active_long_evidence") and isinstance(structure_dow.get("break_lh"), dict):
        _append_score(scores, evidence, "long", 0.75, "dow_break_lh")
    bos = structure_dow.get("bos_same_way") if isinstance(structure_dow.get("bos_same_way"), dict) else None
    if bos and bos.get("active") and bos.get("strengthen_only"):
        if bos.get("direction") == "up":
            _append_score(scores, evidence, "long", 0.35, "dow_bos_same_way_up")
        elif bos.get("direction") == "down":
            _append_score(scores, evidence, "short", 0.35, "dow_bos_same_way_down")

    # Soft confluence when 2+ structure candle-evidence tags agree (joint weight).
    # Pending-break, soft leans, and core_levels_* filter tags do NOT count —
    # core_levels remains soft filter-only weight, never structure confluence.
    _confluence_tokens = {
        "long": (
            "sweep_sell_side_reclaim",
            "profile_node_bull",
            "imbalance_inverted_support",
            "m15_demand_reclaim_w_bottom",
            "h1_demand_reclaim_w_bottom",
            "h4_demand_reclaim_w_bottom",
            "dow_break_lh",
        ),
        "short": (
            "sweep_buy_side_reject",
            "profile_node_bear",
            "imbalance_inverted_resistance",
            "m15_supply_reject_m_top",
            "h1_supply_reject_m_top",
            "h4_supply_reject_m_top",
            "dow_break_hl",
        ),
    }
    for _side, _tokens in _confluence_tokens.items():
        _hits = sum(1 for token in _tokens if any(token in r for r in evidence[_side]))
        if _hits >= 2:
            _append_score(scores, evidence, _side, 0.75, "evidence_confluence")

    # Oscillation-box location scores and mid-box threshold lifts are removed.
    # _box_context is retained only for compatibility fields on the context.
    range_active, box_low, box_high, box_ratio, box_position = _box_context(close, range_lock, ict)
    range_active = False

    price_impulse = _f(aux.get("price_impulse"))
    recent = klines_1h[-6:]
    recent_low = min(_f(k.get("low"), close) for k in recent)
    recent_high = max(_f(k.get("high"), close) for k in recent)
    long_extension_atr = max(0.0, close - recent_low) / atr
    short_extension_atr = max(0.0, recent_high - close) / atr
    if range_active:
        delta = scores["long"] - scores["short"]
        phase = "range_bullish" if delta >= 2.0 else "range_bearish" if delta <= -2.0 else "range_neutral"
    elif price_impulse <= -0.75 and rar_slope > 0:
        phase = "selloff_repair"
    elif price_impulse >= 0.75 and rar_slope < 0:
        phase = "rebound_pressure"
    elif scores["long"] > scores["short"]:
        phase = "trend_up"
    elif scores["short"] > scores["long"]:
        phase = "trend_down"
    else:
        phase = "undetermined"

    return {
        "market_phase": phase,
        "range_active": range_active,
        "box_low": box_low,
        "box_high": box_high,
        "box_ratio": box_ratio,
        "box_position": box_position,
        "range_cluster": str(range_lock.get("cluster", "")),
        "accepted_breakout": str(range_lock.get("accepted_breakout") or "none"),
        "ict_ob_coexist": False,
        "ict_ob_source": "deleted",
        "ict_bullish_active": False,
        "ict_bearish_active": False,
        "ict_bullish_distance_atr": None,
        "ict_bearish_distance_atr": None,
        "ict_structure_event": ict_structure_event,
        "ict_structure_event_age": ict_structure_age,
        "liquidity_bars_since": liq.get("bars_since_sweep"),
        "premium_discount": premium_discount,
        "fibonacci_trend": fib_direction,
        "in_ote": bool(fibonacci.get("in_ote", False)),
        "killzones": list((aux.get("killzone") or {}).get("active", [])) if isinstance(aux.get("killzone"), dict) else [],
        "orderflow_source": str(volume_flow.get("source", "none")),
        "is_true_orderflow": bool(volume_flow.get("is_true_orderflow", False)),
        "chart_framework_active": bool(
            bool(sweep_ctx) or bool(delta) or bool(imbalance) or bool(volume_flow)
        ),
        "evidence_bundle_keys": sorted(
            k for k, v in evidence_bundle.items()
            if k != "auto_range" and isinstance(v, dict) and v
        ),
        # Closed higher-timeframe context used by the initial long guard.
        "h4_direction": htf_ctx.get("h4_direction"),
        "h4_raw_direction": htf_ctx.get("h4_raw_direction"),
        # Structure evidence for formal trial eligibility.
        "structure_dow": {
            "trend": structure_dow.get("trend"),
            "active_long_evidence": bool(structure_dow.get("active_long_evidence")),
            "active_short_evidence": bool(structure_dow.get("active_short_evidence")),
            "reason": structure_dow.get("reason"),
        },
        "core_levels_lean": str(core.get("lean") or "neutral"),
        "scores": scores,
        "evidence": evidence,
        "price": close,
        "atr": atr,
        "price_impulse": price_impulse,
        "long_extension_atr": round(long_extension_atr, 3),
        "short_extension_atr": round(short_extension_atr, 3),
    }


def _bars_between(current_open_time: int, previous_open_time: Any) -> int | None:
    if previous_open_time in (None, ""):
        return None
    try:
        previous = int(previous_open_time)
    except (TypeError, ValueError):
        return None
    delta = current_open_time - previous
    if delta < 0:
        return None
    return int(delta // 3_600_000) if current_open_time > 10_000_000_000 else int(delta)


def assess_trial_candidate(
    direction: str,
    alert_type: str,
    zone: tuple[float, float],
    invalid_level: float,
    latest: dict[str, Any],
    prev2_close: float,
    zone_source: str,
    interaction: str,
    trial_context: dict[str, Any],
    observation_state: dict[str, Any] | None = None,
    current_bar: int | None = None,
) -> dict[str, Any]:
    """Score a formal trial and apply only location/risk/context hard blocks."""

    cfg = TREND_ENGINE_CONFIG["trial_decision"]
    observation_state = observation_state or {}
    side = "long" if direction == "long" else "short"
    opposite = "short" if side == "long" else "long"
    close = _f(latest.get("close"))
    open_ = _f(latest.get("open"), close)
    high = _f(latest.get("high"), close)
    low = _f(latest.get("low"), close)
    atr = max(_f(latest.get("atr"), trial_context.get("atr", 1.0)), 1e-9)
    zone_low, zone_high = min(zone), max(zone)
    invalid = _f(invalid_level)

    score = _f(trial_context.get("scores", {}).get(side))
    opposite_score = _f(trial_context.get("scores", {}).get(opposite))
    reasons = list(trial_context.get("evidence", {}).get(side, []))
    hard_blocks: list[str] = []
    reaction_score = 0.0

    formal_reactions = {
        "LOWER_KEY_ZONE_RECLAIM",
        "UPPER_KEY_ZONE_REJECTION",
        "SECONDARY_CONFIRM_LOWER",
        "SECONDARY_CONFIRM_UPPER",
    }
    secondary_confirmation = alert_type in {"SECONDARY_CONFIRM_LOWER", "SECONDARY_CONFIRM_UPPER"}
    if alert_type in formal_reactions:
        reaction_score += 3.5
        reasons.append("confirmed_zone_reaction:+3.50")
    elif interaction in {"reclaimed_above", "rejected_below"}:
        reaction_score += 2.5
        reasons.append("zone_accept_reject:+2.50")

    if (side == "long" and close > open_) or (side == "short" and close < open_):
        reaction_score += 0.75
        reasons.append("candle_support:+0.75")

    candle_range = max(high - low, 1e-9)
    if side == "long" and (min(open_, close) - low) / candle_range >= 0.35:
        reaction_score += 0.75
        reasons.append("lower_wick_reaction:+0.75")
    if side == "short" and (high - max(open_, close)) / candle_range >= 0.35:
        reaction_score += 0.75
        reasons.append("upper_wick_reaction:+0.75")

    if zone_source in {"ifvg_zone", "imbalance_zone"}:
        reaction_score += 1.25
        reasons.append("matching_ifvg:+1.25")
    elif zone_source == "fibonacci_ote":
        reaction_score += 1.0
        reasons.append("matching_ote:+1.00")
    # Old fvg_volume_profile / high_volume_* zone reaction bonuses removed.

    score += reaction_score
    direction_advantage = score - opposite_score

    if side == "long":
        distance_from_zone = max(0.0, close - zone_high)
        risk_distance = close - invalid
    else:
        distance_from_zone = max(0.0, zone_low - close)
        risk_distance = invalid - close

    zone_chase_atr = distance_from_zone / atr
    risk_atr = risk_distance / atr
    risk_pct = risk_distance / max(abs(close), 1e-9)
    price_impulse = (close - float(prev2_close)) / atr

    if risk_distance <= 0:
        hard_blocks.append("invalid_risk_side")
    # risk_atr, risk_pct, zone_chase_atr, and price_impulse remain
    # recorded metrics. They are not used to veto a formal alert.

    accepted_breakout = str(trial_context.get("accepted_breakout", "none"))
    breakout_matches = (side == "long" and accepted_breakout == "up") or (side == "short" and accepted_breakout == "down")
    box_position = str(trial_context.get("box_position", "unknown"))
    reward_risk = None

    # Liquidity sweep is evidence-only: it does not unlock formal by itself
    # and is not a matching_fresh_event exemption.
    matching_fresh_event = False
    reason_text = " ".join(reasons)
    evidence_keys = list(trial_context.get("evidence_bundle_keys") or [])
    # MSS/BOS from deleted ICT stack no longer qualify as fresh structure.
    fresh_structure_matches = False
    rar_aligned = (side == "long" and "rar_turn_up" in reason_text) or (side == "short" and "rar_turn_down" in reason_text)
    # core_levels_* is soft filter score only — excluded from catalyst alignment.
    evidence_aux_aligned = any(
        token in reason_text
        for token in (
            # Sweep tags stay scored at 2.0 but are excluded from catalyst
            # alignment so a liquidity event cannot alone raise formal.
            "imbalance_inverted_support" if side == "long" else "imbalance_inverted_resistance",
            "profile_node_bull" if side == "long" else "profile_node_bear",
            "evidence_confluence",
            # M-top / W-bottom (15m/1H/4H) are verification-layer only (0.2) —
            # excluded from catalyst alignment so they cannot alone raise formal.
            # Dow turn: break HL→short / break LH→long (must still stack POI)
            "dow_break_hl" if side == "short" else "dow_break_lh",
        )
    )
    structure_aligned = any(
        token in reason_text
        for token in (
            "fibonacci_bull_swing" if side == "long" else "fibonacci_bear_swing",
        )
    )
    volume_catalyst = any(
        token in reason_text
        for token in (
            "volume_proxy_downside_stop_run_reclaim" if side == "long" else "volume_proxy_upside_stop_run_reject",
            "volume_accepted_breakout_up" if side == "long" else "volume_accepted_breakout_down",
            "sell_absorption_proxy" if side == "long" else "buy_absorption_proxy",
        )
    )
    auxiliary_reversal = (
        structure_aligned and (rar_aligned or evidence_aux_aligned)
    ) or (
        rar_aligned and evidence_aux_aligned
    )
    momentum_aligned = (
        (side == "long" and "momentum_supports_long" in reason_text)
        or (side == "short" and "momentum_supports_short" in reason_text)
    )
    poi_reaction = alert_type in formal_reactions and zone_source in {
        "ifvg_zone",
        "imbalance_zone",
        "fibonacci_ote",
        "poc_zone",
    }
    poi_catalyst = bool(poi_reaction and (rar_aligned or momentum_aligned or evidence_aux_aligned))
    # RAR / volume / momentum still score at original weights, but cannot open
    # formal unless a main story already holds.
    evidence_rar_catalyst = bool(
        evidence_keys
        and (rar_aligned or momentum_aligned)
        and any(k in evidence_keys for k in ("ifvg", "sweep", "delta_profile"))
    )
    story_holds = main_story_holds(side, zone_source, reasons)
    if story_holds and in_ny_1h_close_window(latest):
        window_weight = float(cfg.get("window_base_score", 2.5))
        score += window_weight
        reasons.append(f"ny_1h_close_window:{window_weight:+.2f}")
        reason_text = " ".join(reasons)
        direction_advantage = score - opposite_score
    # volume_catalyst / evidence_rar_catalyst / auxiliary_reversal / poi_catalyst
    # still describe supporting paths, but they cannot open formal without a
    # main story. The main story itself is a sufficient directional catalyst.
    _ = (volume_catalyst, auxiliary_reversal, poi_catalyst, evidence_rar_catalyst, matching_fresh_event, fresh_structure_matches)
    directional_catalyst = bool(story_holds)
    # The pending-confirmation engine separately requires a real post-trial
    # push out of the parent zone.  That push is new directional information;
    # demanding another hunt or imbalance on the same candle would silently
    # disable otherwise valid secondary confirmations.
    effective_directional_catalyst = bool(directional_catalyst or secondary_confirmation)
    recent_extension_atr = _f(
        trial_context.get("long_extension_atr") if side == "long" else trial_context.get("short_extension_atr")
    )
    # recent_extension_atr remains a recorded metric and is not used to
    # veto a formal alert.
    # Formal alerts require a directional catalyst when the candle-evidence
    # framework is active. Evidence-empty / weak bars cannot pass on OTE soft
    # location alone (formal_without_directional_catalyst).
    if trial_context.get("chart_framework_active") and not effective_directional_catalyst:
        hard_blocks.append("formal_without_directional_catalyst")
    # Empty evidence bundle cannot mass-fire on soft location alone.
    if not evidence_keys and not effective_directional_catalyst:
        hard_blocks.append("formal_without_evidence")
    if not story_holds and not secondary_confirmation:
        hard_blocks.append("formal_without_main_story")

    # M-top / W-bottom (15m/1H/4H) are verification-layer only — no opposite-margin relaxation.
    opposite_margin = float(cfg.get("opposite_conflict_margin", 2.5))
    if opposite_score - score >= opposite_margin:
        hard_blocks.append("opposite_structure_dominates")
    current_formal_side = "lower" if side == "long" else "upper"
    previous_formal_side = str(observation_state.get("last_formal_side", ""))
    current_source = str(zone_source)
    previous_source = str(observation_state.get("last_formal_zone_source") or "")
    current_box_low, current_box_high = zone_low, zone_high
    previous_box_low = observation_state.get("last_formal_box_low")
    previous_box_high = observation_state.get("last_formal_box_high")
    same_box = False
    location_family = MAIN_STORY_LOCATIONS
    if (
        current_source in location_family
        and previous_source in location_family
        and None not in {current_box_low, current_box_high, previous_box_low, previous_box_high}
    ):
        current_low, current_high = _f(current_box_low), _f(current_box_high)
        previous_low, previous_high = _f(previous_box_low), _f(previous_box_high)
        overlap = max(0.0, min(current_high, previous_high) - max(current_low, previous_low))
        minimum_width = max(min(current_high - current_low, previous_high - previous_low), 1e-9)
        same_box = overlap / minimum_width >= 0.60
    bars_since_flip = _bars_between(int(current_bar), observation_state.get("last_formal_open_time")) if current_bar is not None else None
    new_event_now = bool(
        breakout_matches
        or fresh_structure_matches
        or (
            matching_fresh_event
            and trial_context.get("liquidity_bars_since") is not None
            and int(trial_context.get("liquidity_bars_since")) == 0
        )
    )
    if (
        same_box
        and previous_formal_side == current_formal_side
        and bars_since_flip is not None
        and bars_since_flip <= int(cfg.get("same_side_formal_cooldown_bars", 12))
        and not new_event_now
        and not secondary_confirmation
    ):
        hard_blocks.append("same_box_same_side_cooldown_without_new_information")
    if (
        same_box
        and previous_formal_side in {"lower", "upper"}
        and previous_formal_side != current_formal_side
        and bars_since_flip is not None
        and bars_since_flip < int(cfg.get("opposite_flip_cooldown_bars", 6))
        and not matching_fresh_event
    ):
        hard_blocks.append("same_box_opposite_flip_without_new_information")

    minimum = float(cfg.get("formal_min_score", 7.0))

    # Dow mid-low only: strip Dow tags and re-check — Dow alone cannot cross formal.
    _dow_tokens = (
        "dow_break_hl",
        "dow_break_lh",
        "dow_bos_same_way_up",
        "dow_bos_same_way_down",
    )
    _dow_present = any(tok in reason_text for tok in _dow_tokens)
    if _dow_present:
        _score_wo_dow = score
        for r in reasons:
            for tok in _dow_tokens:
                if r.startswith(tok + ":") or r == tok:
                    try:
                        _score_wo_dow -= float(r.split(":", 1)[1])
                    except (IndexError, ValueError):
                        pass
                    break
        _poi_stack = zone_source in {"ifvg_zone", "imbalance_zone", "fibonacci_ote"} or any(
            tok in reason_text
            for tok in (
                "sweep_sell_side_reclaim",
                "sweep_buy_side_reject",
                "imbalance_inverted_support",
                "imbalance_inverted_resistance",
                "profile_node_bull",
                "profile_node_bear",
                "rar_turn_up",
                "rar_turn_down",
            )
        )
        # No POI/Liquidity/RAR stack → Dow cannot formal.
        if not _poi_stack:
            hard_blocks.append("dow_requires_poi_or_liquidity_stack")
        # Dow may add mid-low weight but must never be the tip that crosses
        # formal_min — non-Dow score must already clear the line.
        elif _score_wo_dow < minimum <= score:
            hard_blocks.append("dow_alone_cannot_cross_formal")

    # M-top / W-bottom stay at 0.2 and cannot be the last increment over formal_min.
    if any(tok in reason_text for tok in MW_TOKENS):
        score_wo_mw = score - _score_token_value(reasons, MW_TOKENS)
        if score_wo_mw < minimum <= score:
            hard_blocks.append("mw_cannot_be_last_increment_over_formal")

    # Hard gate (L 2026-11-05 / user nod): 1h Dow bullish OR core_levels
    # lean=bull → forbid formal short. Kills A2/A3 against-structure shorts.
    # A1 same-way short (Dow break HL / active_short_evidence, lean≠bull) passes.
    _dow_ctx = trial_context.get("structure_dow")
    if not isinstance(_dow_ctx, dict):
        _dow_ctx = {}
    if side == "short":
        _lean = str(trial_context.get("core_levels_lean") or "neutral").lower()
        _dow_bull = bool(_dow_ctx.get("active_long_evidence")) or str(_dow_ctx.get("trend") or "") == "up"
        # Break-HL short evidence means Dow is not "偏多" for this gate.
        if _dow_ctx.get("active_short_evidence"):
            _dow_bull = False
        if _dow_bull or _lean == "bull":
            hard_blocks.append("formal_short_blocked_by_bull_structure")
    elif not secondary_confirmation:
        # A local reclaim is not sufficient against corroborated bearish
        # structure. A range label alone is not bearish; require its raw lean.
        h4 = trial_context.get("h4_direction")
        bearish_h4 = h4 == "bear" or (
            h4 == "range" and trial_context.get("h4_raw_direction") == "bear"
        )
        if (
            bearish_h4
            and _dow_ctx.get("trend") == "down"
            and _dow_ctx.get("active_short_evidence")
            and not _dow_ctx.get("active_long_evidence")
        ):
            hard_blocks.append("formal_long_blocked_by_bear_structure")

    allow_formal = (
        not hard_blocks
        and score >= minimum
        and direction_advantage >= float(cfg.get("direction_advantage_min", 1.0))
    )
    early_evidence = reaction_score >= 1.5 and zone_chase_atr <= 0.35
    promote_early = bool(
        allow_formal
        and alert_type not in formal_reactions
        and early_evidence
        and score >= float(cfg.get("early_trial_min_score", 8.0))
    )

    return {
        "allow_formal": allow_formal,
        "promote_early": promote_early,
        "score": round(score, 3),
        "opposite_score": round(opposite_score, 3),
        "direction_advantage": round(direction_advantage, 3),
        "minimum_score": minimum,
        "reaction_score": round(reaction_score, 3),
        "hard_blocks": hard_blocks,
        "reasons": reasons,
        "zone_chase_atr": round(zone_chase_atr, 3),
        "risk_atr": round(risk_atr, 3),
        "risk_pct": round(risk_pct, 5),
        "reward_risk": round(reward_risk, 3) if reward_risk is not None else None,
        "recent_extension_atr": round(recent_extension_atr, 3),
        "market_phase": trial_context.get("market_phase", "undetermined"),
        "box_position": box_position,
        "ict_ob_coexist": bool(trial_context.get("ict_ob_coexist", False)),
        "directional_catalyst": effective_directional_catalyst,
        "main_story": story_holds,
    }
