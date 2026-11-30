"""Sidecar observation-time stamps. Does not change formal trigger decisions."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from engine.trial_decision import NY_WINDOW_MINUTES

NY_TZ = ZoneInfo("America/New_York")
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc

UNKNOWN_TIME = "UNKNOWN_TIME"
IN_WINDOW = "IN_WINDOW"
OUT_WINDOW = "OUT_WINDOW"

_TIME_STATUS = "time_status"
_ORIGIN_WINDOW_TAG = "origin_window_tag"
_ORIGIN_OBSERVED_AT_UTC = "origin_observed_at_utc"


def parse_utc(value: Any) -> datetime | None:
    """Parse a unix ms/seconds stamp to aware UTC, or None if unreliable."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    # Bar-index placeholders are not observation times.
    if number < 1_000_000_000:
        return None
    if number > 10_000_000_000:
        seconds = number / 1000.0
    else:
        seconds = float(number)
    return datetime.fromtimestamp(seconds, tz=UTC)


def minutes_from_midnight(dt: datetime) -> float:
    local = dt.astimezone(NY_TZ)
    return (
        local.hour * 60
        + local.minute
        + local.second / 60.0
        + local.microsecond / 60_000_000.0
    )


def in_configured_ny_window(dt: datetime) -> bool:
    """(start, end] membership in America/New_York, same bounds as formal close-window."""
    minutes = minutes_from_midnight(dt)
    return any(start < minutes <= end for start, end in NY_WINDOW_MINUTES)


def _fmt(dt: datetime, tz: ZoneInfo) -> str:
    # Always include the calendar date so a Shanghai day-cross is not truncated.
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")


def _ny_dst(dt: datetime) -> bool:
    local = dt.astimezone(NY_TZ)
    offset = local.dst()
    return bool(offset) and offset.total_seconds() != 0


def window_tag_for(dt: datetime | None, *, reliable: bool) -> str:
    if not reliable or dt is None:
        return UNKNOWN_TIME
    return IN_WINDOW if in_configured_ny_window(dt) else OUT_WINDOW


def stamp_observation(
    *,
    observed_at_utc: Any = None,
    reliable: bool = True,
    origin_observed_at_utc: Any = None,
    origin_window_tag: str | None = None,
    origin_time_status: str | None = None,
) -> dict[str, Any]:
    """Build a sidecar time record.

    Forming callers should pass detected_at_utc as observed_at_utc.
    Closed confirmation should pass confirmed_at_utc and keep origin_* unchanged.
    Historical rows without a trustworthy stamp are UNKNOWN_TIME; no time is invented.
    """
    observed = parse_utc(observed_at_utc) if reliable else None
    if not reliable or observed is None:
        origin_tag = origin_window_tag or UNKNOWN_TIME
        return {
            _TIME_STATUS: UNKNOWN_TIME,
            "observed_at_utc": None,
            "utc": None,
            "ny": None,
            "shanghai": None,
            "ny_dst": None,
            "in_window": None,
            "window_tag": UNKNOWN_TIME,
            _ORIGIN_OBSERVED_AT_UTC: origin_observed_at_utc,
            _ORIGIN_WINDOW_TAG: origin_tag,
            "origin_time_status": origin_time_status or UNKNOWN_TIME,
        }

    utc_text = observed.strftime("%Y-%m-%d %H:%M:%S")
    tag = window_tag_for(observed, reliable=True)
    origin_tag = origin_window_tag if origin_window_tag else tag
    origin_obs = origin_observed_at_utc if origin_observed_at_utc is not None else int(observed.timestamp() * 1000)
    return {
        _TIME_STATUS: "OK",
        "observed_at_utc": int(observed.timestamp() * 1000),
        "utc": utc_text,
        "ny": _fmt(observed, NY_TZ),
        "shanghai": _fmt(observed, SHANGHAI_TZ),
        "ny_dst": _ny_dst(observed),
        "in_window": tag == IN_WINDOW,
        "window_tag": tag,
        _ORIGIN_OBSERVED_AT_UTC: origin_obs,
        _ORIGIN_WINDOW_TAG: origin_tag,
        "origin_time_status": origin_time_status or "OK",
    }


def tag_forming(*, detected_at_utc: Any, reliable: bool = True) -> dict[str, Any]:
    """Window membership for a forming event uses detected_at_utc only."""
    stamp = stamp_observation(observed_at_utc=detected_at_utc, reliable=reliable)
    stamp["phase"] = "forming"
    stamp["detected_at_utc"] = stamp["observed_at_utc"]
    return stamp


def tag_confirmed(
    *,
    confirmed_at_utc: Any,
    origin: dict[str, Any] | None = None,
    reliable: bool = True,
) -> dict[str, Any]:
    """Closed confirmation keeps the origin observation and origin window tag."""
    origin = origin if isinstance(origin, dict) else {}
    stamp = stamp_observation(
        observed_at_utc=confirmed_at_utc,
        reliable=reliable,
        origin_observed_at_utc=origin.get(_ORIGIN_OBSERVED_AT_UTC, origin.get("detected_at_utc")),
        origin_window_tag=origin.get(_ORIGIN_WINDOW_TAG),
        origin_time_status=origin.get("origin_time_status") or origin.get(_TIME_STATUS),
    )
    stamp["phase"] = "confirmed"
    stamp["confirmed_at_utc"] = stamp["observed_at_utc"]
    stamp["detected_at_utc"] = origin.get("detected_at_utc")
    # Never rewrite the earlier event's original tag.
    if origin.get(_ORIGIN_WINDOW_TAG):
        stamp[_ORIGIN_WINDOW_TAG] = origin[_ORIGIN_WINDOW_TAG]
    elif origin.get("window_tag"):
        stamp[_ORIGIN_WINDOW_TAG] = origin["window_tag"]
    if origin.get(_ORIGIN_OBSERVED_AT_UTC) is not None:
        stamp[_ORIGIN_OBSERVED_AT_UTC] = origin[_ORIGIN_OBSERVED_AT_UTC]
    elif origin.get("detected_at_utc") is not None:
        stamp[_ORIGIN_OBSERVED_AT_UTC] = origin["detected_at_utc"]
    return stamp


def parent_1h_period_start_ms(event_ms: int, bar_ms: int = 3_600_000) -> int:
    return (int(event_ms) // bar_ms) * bar_ms


def parent_1h_period_end_ms(event_ms: int, bar_ms: int = 3_600_000) -> int:
    return parent_1h_period_start_ms(event_ms, bar_ms) + bar_ms


__all__ = [
    "IN_WINDOW",
    "NY_TZ",
    "OUT_WINDOW",
    "SHANGHAI_TZ",
    "UNKNOWN_TIME",
    "in_configured_ny_window",
    "parent_1h_period_end_ms",
    "parent_1h_period_start_ms",
    "parse_utc",
    "stamp_observation",
    "tag_confirmed",
    "tag_forming",
    "window_tag_for",
]
