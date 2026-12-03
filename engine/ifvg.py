"""Imbalance-zone approx — closed candles.

Detects three-candle gaps, optional inversion after opposing close-through,
and nearest active zone for weighting. Not a solo direction or trigger.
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


def htf_zones_usable_for_ltf(
    *,
    source_close_status: str,
    source_close_time: Any = None,
    ltf_event_time: Any = None,
) -> bool:
    """A lower-TF event may cite an HTF zone only when the HTF bar is already closed
    and its close is not after the lower-TF event (no backfill of unclosed or later results).
    """
    if str(source_close_status).lower() != "closed":
        return False
    if ltf_event_time is None or source_close_time is None:
        # Contemporaneous snapshot without stamps is allowed only when already closed.
        return ltf_event_time is None and source_close_time is None
    try:
        src = int(source_close_time)
        dst = int(ltf_event_time)
    except (TypeError, ValueError):
        return False
    return src <= dst


def build_ifvg_context_as_of(
    klines: list[dict[str, Any]],
    as_of_time: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    """Build context from bars whose close_time is at or before as_of_time. No look-ahead."""
    usable: list[dict[str, Any]] = []
    try:
        cutoff = int(as_of_time)
    except (TypeError, ValueError):
        cutoff = None
    for bar in klines:
        close_t = bar.get("close_time")
        if cutoff is None or close_t in (None, ""):
            continue
        try:
            if int(close_t) <= cutoff:
                usable.append(bar)
        except (TypeError, ValueError):
            continue
    kwargs.setdefault("close_status", "closed")
    return build_ifvg_context(usable, **kwargs)


def _close_time_ms(bar: dict[str, Any] | None) -> int | None:
    if not isinstance(bar, dict):
        return None
    value = bar.get("close_time")
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def latest_source_close_time(klines: list[dict[str, Any]], as_of_time: Any = None) -> int | None:
    """Latest HTF close_time at or before as_of_time. Omits later-closed bars."""
    cutoff = None
    if as_of_time is not None:
        try:
            cutoff = int(as_of_time)
        except (TypeError, ValueError):
            return None
    latest: int | None = None
    for bar in klines:
        close_t = _close_time_ms(bar)
        if close_t is None:
            continue
        if cutoff is not None and close_t > cutoff:
            continue
        if latest is None or close_t > latest:
            latest = close_t
    return latest


def supply_demand_zones(ifvg_ctx: dict[str, Any] | None) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Inverted, still-valid bands only — same filter the scanner uses for structure zones."""
    supply: list[tuple[float, float]] = []
    demand: list[tuple[float, float]] = []
    for zone in list((ifvg_ctx or {}).get("zones") or []):
        if not isinstance(zone, dict) or zone.get("invalidated") or not zone.get("inverted"):
            continue
        if zone.get("top") is None or zone.get("bottom") is None:
            continue
        direction = int(zone.get("direction") or 0)
        band = (float(zone["bottom"]), float(zone["top"]))
        if direction == 1:
            supply.append(band)
        elif direction == -1:
            demand.append(band)
    return supply, demand


def cite_htf_ifvg_for_ltf_event(
    htf_klines: list[dict[str, Any]],
    ltf_event_time: Any,
    *,
    timeframe: str = "1h",
    selection: str = "class_priority",
) -> dict[str, Any]:
    """Cite HTF zones for an LTF event from bars already closed by that event. No look-ahead."""
    empty: dict[str, Any] = {
        "timeframe": timeframe,
        "zone_source_tf": timeframe,
        "ltf_event_time": None,
        "source_close_time": None,
        "source_close_status": "closed",
        "usable": False,
        "ifvg": None,
        "supply_zones": [],
        "demand_zones": [],
    }
    try:
        event_ms = int(ltf_event_time)
    except (TypeError, ValueError):
        return empty
    source_close = latest_source_close_time(htf_klines, event_ms)
    usable = htf_zones_usable_for_ltf(
        source_close_status="closed",
        source_close_time=source_close,
        ltf_event_time=event_ms,
    )
    if not usable:
        empty["ltf_event_time"] = event_ms
        empty["source_close_time"] = source_close
        return empty
    ctx = build_ifvg_context_as_of(
        htf_klines,
        event_ms,
        timeframe=timeframe,
        close_status="closed",
        selection=selection,
    )
    supply, demand = supply_demand_zones(ctx)
    return {
        "timeframe": timeframe,
        "zone_source_tf": timeframe,
        "ltf_event_time": event_ms,
        "source_close_time": source_close,
        "source_close_status": "closed",
        "usable": True,
        "ifvg": ctx,
        "supply_zones": supply,
        "demand_zones": demand,
    }


def build_ifvg_context(
    klines: list[dict[str, Any]],
    *,
    timeframe: str = "1h",
    close_status: str = "unknown",
    selection: str = "class_priority",
) -> dict[str, Any]:
    cfg = TREND_ENGINE_CONFIG.get("ifvg", {})
    tf = timeframe.lower()
    min_size = float(
        cfg.get("min_size_1h", 0.2)
        if tf in {"1h", "1H", "60", "60m"}
        else cfg.get("min_size_15m", 0.15)
    )
    longevity = int(cfg.get("longevity", 500))
    calc_bars = int(cfg.get("calc_bars", 2000))
    display_mode = str(cfg.get("display_mode", "Both"))

    empty = {
        "zones": [],
        "nearest_active": None,
        "nearest_inverted": None,
        "nearest_unfilled": None,
        "approx": True,
        "candle_proxy": True,
        "reason": "insufficient_history",
        "timeframe": timeframe,
        "close_status": close_status,
        "selection": "class_priority",
        "min_size_pct": min_size,
        "params": {
            "display_mode": display_mode,
            "longevity": longevity,
            "calc_bars": calc_bars,
        },
    }
    if len(klines) < 30:
        return empty

    window = klines[-min(len(klines), calc_bars):]
    highs = [_f(k.get("high")) for k in window]
    lows = [_f(k.get("low")) for k in window]
    closes = [_f(k.get("close")) for k in window]
    n = len(window)
    min_frac = min_size / 100.0

    raw: list[dict[str, Any]] = []
    for i in range(2, n):
        gap_up = lows[i] - highs[i - 2]
        mid_up = (lows[i] + highs[i - 2]) / 2.0 or 1.0
        if gap_up > 0 and (gap_up / abs(mid_up)) >= min_frac:
            raw.append({
                "top": lows[i],
                "bottom": highs[i - 2],
                "direction": 1,
                "inverted": False,
                "mitigated": False,  # classic gap fill only (pre-invert)
                "invalidated": False,
                "start_bar": i,
                "invert_bar": None,
            })
            continue
        gap_dn = lows[i - 2] - highs[i]
        mid_dn = (lows[i - 2] + highs[i]) / 2.0 or 1.0
        if gap_dn > 0 and (gap_dn / abs(mid_dn)) >= min_frac:
            raw.append({
                "top": lows[i - 2],
                "bottom": highs[i],
                "direction": -1,
                "inverted": False,
                "mitigated": False,
                "invalidated": False,
                "start_bar": i,
                "invert_bar": None,
            })

    for i in range(n):
        c = closes[i]
        h, l = highs[i], lows[i]
        for z in raw:
            age = i - z["start_bar"]
            if age <= 0:
                continue
            if age > longevity:
                z["invalidated"] = True
                continue
            top, bot = z["top"], z["bottom"]

            # Invert: opposing close fully through the gap
            if not z["inverted"]:
                if z["direction"] == 1 and c < bot:
                    z["inverted"] = True
                    z["invert_bar"] = i
                    # inversion supersedes classic fill semantics
                    z["mitigated"] = False
                elif z["direction"] == -1 and c > top:
                    z["inverted"] = True
                    z["invert_bar"] = i
                    z["mitigated"] = False

            if z["inverted"]:
                # After invert: zone stays a reaction area. Touch ≠ classic mitigate.
                # Invalidate only if price closes back through the far side (cancel).
                if z["direction"] == 1 and c > top:
                    # original bullish gap inverted to resistance; reclaim above cancels
                    z["invalidated"] = True
                elif z["direction"] == -1 and c < bot:
                    z["invalidated"] = True
            else:
                # Classic gap: wick/close into zone = filled/mitigated
                if not z["mitigated"] and h >= bot and l <= top:
                    z["mitigated"] = True

    if display_mode.lower().startswith("inv"):
        visible = [z for z in raw if z["inverted"]]
    else:
        visible = raw

    zones = []
    for z in visible[-40:]:
        zones.append({
            "top": round(z["top"], 2),
            "bottom": round(z["bottom"], 2),
            "direction": int(z["direction"]),
            "inverted": bool(z["inverted"]),
            "mitigated": bool(z["mitigated"]),
            "invalidated": bool(z["invalidated"]),
            "start_bar": int(z["start_bar"]),
        })

    # nearest_active default: class priority (not global-nearest).
    # 1) any valid inverted zone, nearest within that class
    # 2) else unfilled classic gap, nearest within that class
    # A far inverted zone can therefore outrank a nearer still-valid unfilled gap.
    # selection="global_nearest" is an opt-in audit alternative and stays default-off.
    close = closes[-1]

    def _dist(z: dict[str, Any]) -> float:
        mid = (z["top"] + z["bottom"]) / 2.0
        return abs(close - mid)

    def _pack(z: dict[str, Any]) -> dict[str, Any]:
        return {
            "top": round(z["top"], 2),
            "bottom": round(z["bottom"], 2),
            "direction": int(z["direction"]),
            "inverted": bool(z["inverted"]),
            "mitigated": bool(z["mitigated"]),
            "invalidated": bool(z["invalidated"]),
            "start_bar": int(z["start_bar"]),
            "timeframe": timeframe,
        }

    inverted_live = [z for z in visible if z["inverted"] and not z["invalidated"]]
    unfilled_live = [
        z for z in visible if (not z["inverted"]) and (not z["mitigated"]) and (not z["invalidated"])
    ]
    nearest_inverted = _pack(min(inverted_live, key=_dist)) if inverted_live else None
    nearest_unfilled = _pack(min(unfilled_live, key=_dist)) if unfilled_live else None

    rule = "class_priority"
    if selection == "global_nearest":
        # Isolated, default-off alternative. Formal callers must not pass this.
        pool = inverted_live + unfilled_live
        nearest = _pack(min(pool, key=_dist)) if pool else None
        rule = "global_nearest_pending_confirmation"
    else:
        if inverted_live:
            nearest = nearest_inverted
        elif unfilled_live:
            nearest = nearest_unfilled
        else:
            nearest = None

    return {
        "zones": zones,
        "nearest_active": nearest,
        "nearest_inverted": nearest_inverted,
        "nearest_unfilled": nearest_unfilled,
        "approx": True,
        "candle_proxy": True,
        "reason": "imbalance_approx" if zones else "no_gap",
        "timeframe": timeframe,
        "close_status": close_status,
        "selection": rule,
        "min_size_pct": min_size,
        "params": empty["params"],
    }


__all__ = [
    "build_ifvg_context",
    "build_ifvg_context_as_of",
    "cite_htf_ifvg_for_ltf_event",
    "htf_zones_usable_for_ltf",
    "latest_source_close_time",
    "supply_demand_zones",
]
