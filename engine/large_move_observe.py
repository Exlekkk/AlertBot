"""Forming 1H large-move observation. Separate from closed-bar formal alerts.

ATR / amplitude are trigger metrics only and never veto formal alerts.
"""
from __future__ import annotations

from typing import Any

from engine.indicators import atr as atr_series

TRIGGER_ATR_MULT = 2.0
UPGRADE_ATR_MULT = 1.0
ATR_PERIOD = 14

ALERT_TYPE = "LARGE_MOVE_OBSERVE"
UPGRADE_ALERT_TYPE = "LARGE_MOVE_OBSERVE_UPGRADE"


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def closed_series_atr14(closed_klines: list[dict[str, Any]]) -> float:
    if not closed_klines:
        return 0.0
    values = atr_series(closed_klines, ATR_PERIOD)
    if not values:
        return 0.0
    return max(_f(values[-1]), 0.0)


def unidirectional_extreme(bar: dict[str, Any]) -> dict[str, Any]:
    open_ = _f(bar.get("open"))
    high = _f(bar.get("high"), open_)
    low = _f(bar.get("low"), open_)
    close = _f(bar.get("close"), open_)
    long_amp = max(high, close) - open_
    short_amp = open_ - min(low, close)
    if short_amp >= long_amp:
        side = "short"
        amplitude = max(short_amp, 0.0)
        extreme = min(low, close)
    else:
        side = "long"
        amplitude = max(long_amp, 0.0)
        extreme = max(high, close)
    return {
        "side": side,
        "amplitude": amplitude,
        "extreme": extreme,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "long_amplitude": max(long_amp, 0.0),
        "short_amplitude": max(short_amp, 0.0),
    }


def _silent(
    symbol: str,
    *,
    reason: str,
    price: float = 0.0,
    state_update: dict[str, Any] | None = None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    decision = {
        "symbol": symbol,
        "timeframe": "1h",
        "alert_type": "LARGE_MOVE_NONE",
        "direction": "neutral",
        "price": price,
        "score": 0.0,
        "zone": (price, price),
        "zone_low": price,
        "zone_high": price,
        "invalid_level": price,
        "should_alert": False,
        "suppress_reason": reason,
        "state_version": "LARGE_MOVE_NONE",
        "forming": True,
        "is_formal": False,
        "state_update": state_update or {},
    }
    if extras:
        decision.update(extras)
    return decision


def evaluate_forming_large_move(
    symbol: str,
    klines_1h_including_forming: list[dict[str, Any]],
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate an unclosed 1H bar for a one-shot (plus one upgrade) observation."""

    prior = dict(state or {})
    if len(klines_1h_including_forming) < ATR_PERIOD + 1:
        return _silent(symbol, reason="insufficient_history", state_update=prior)

    forming = klines_1h_including_forming[-1]
    closed = klines_1h_including_forming[:-1]
    if forming.get("is_closed") is True or forming.get("forming") is False:
        price = _f(forming.get("close"))
        return _silent(symbol, reason="bar_already_closed", price=price, state_update=prior)

    atr14 = closed_series_atr14(closed)
    move = unidirectional_extreme(forming)
    price = move["close"]
    extras = {
        "atr14": round(atr14, 6),
        "amplitude": round(move["amplitude"], 6),
        "amplitude_atr": round(move["amplitude"] / atr14, 6) if atr14 > 0 else 0.0,
        "extreme": move["extreme"],
        "bar_open": move["open"],
        "bar_high": move["high"],
        "bar_low": move["low"],
        "bar_open_time": forming.get("open_time"),
        "trigger_atr_mult": TRIGGER_ATR_MULT,
        "upgrade_atr_mult": UPGRADE_ATR_MULT,
    }
    if atr14 <= 0:
        return _silent(symbol, reason="atr_unavailable", price=price, state_update=prior, extras=extras)

    bar_open_time = forming.get("open_time")
    same_bar = prior.get("bar_open_time") == bar_open_time
    current = (
        dict(prior)
        if same_bar
        else {
            "bar_open_time": bar_open_time,
            "pushed": False,
            "upgraded": False,
            "first_amplitude": 0.0,
            "first_atr": atr14,
        }
    )
    current["bar_open_time"] = bar_open_time
    ratio = move["amplitude"] / atr14
    extras["amplitude_atr"] = round(ratio, 6)

    def _payload(alert_type: str, state_version: str, state_update: dict[str, Any]) -> dict[str, Any]:
        extreme = move["extreme"]
        open_ = move["open"]
        zone = (min(open_, extreme), max(open_, extreme))
        return {
            "symbol": symbol,
            "timeframe": "1h",
            "alert_type": alert_type,
            "direction": move["side"],
            "price": price,
            "score": 0.0,
            "zone": zone,
            "zone_low": zone[0],
            "zone_high": zone[1],
            "invalid_level": extreme,
            "should_alert": True,
            "suppress_reason": "",
            "state_version": state_version,
            "forming": True,
            "is_formal": False,
            "state_update": state_update,
            **extras,
        }

    if ratio < TRIGGER_ATR_MULT:
        return _silent(
            symbol,
            reason="below_trigger",
            price=price,
            state_update=current,
            extras=extras,
        )

    if not current.get("pushed"):
        updated = dict(current)
        updated.update(
            {
                "pushed": True,
                "upgraded": False,
                "first_amplitude": move["amplitude"],
                "first_atr": atr14,
                "first_extreme": move["extreme"],
                "first_direction": move["side"],
            }
        )
        return _payload(ALERT_TYPE, "LARGE_MOVE", updated)

    first_amp = _f(current.get("first_amplitude"), TRIGGER_ATR_MULT * atr14)
    if not current.get("upgraded") and move["amplitude"] >= first_amp + (UPGRADE_ATR_MULT * atr14):
        updated = dict(current)
        updated.update(
            {
                "upgraded": True,
                "upgrade_amplitude": move["amplitude"],
                "upgrade_atr": atr14,
                "upgrade_extreme": move["extreme"],
            }
        )
        return _payload(UPGRADE_ALERT_TYPE, "LARGE_MOVE_UPGRADE", updated)

    reason = "upgrade_already_sent" if current.get("upgraded") else "already_pushed"
    return _silent(symbol, reason=reason, price=price, state_update=current, extras=extras)
