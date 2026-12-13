"""Closed-bar scan input builder for replay-style unit tests."""
from __future__ import annotations

from typing import Any

from engine.aux_filters import build_aux_filters_proxy
from engine.chart_indicators import build_chart_context
from engine.delta_profile import build_delta_profile_context, merge_delta_into_vp
from engine.ifvg import build_ifvg_context, cite_htf_ifvg_for_ltf_event, supply_demand_zones
from engine.indicators import enrich_klines
from engine.late_filter import apply_late_filter
from engine.liquidity import build_liquidity_context
from engine.market_data import closed_as_of
from config import KLINE_LIMIT
from engine.m15_w_bottom import (
    build_structure_15m_demand_context,
    build_structure_1h_demand_context,
    build_structure_4h_demand_context,
)
from engine.range_lock import build_range_lock_context
from engine.scanner import AMSTScanner
from engine.structure import (
    build_dow_structure_context,
    build_structure_15m_context,
    build_structure_1h_context,
    build_structure_4h_context,
)
from engine.sweep_hunter import attach_path_context, build_sweep_context, merge_sweep_into_liquidity
from engine.trend_matrix import build_trend_matrix_proxy
from engine.volume_profile import build_volume_profile_context
from engine.key_zones import decide_key_zone_observation


def asof(rows: list[dict[str, Any]], close_time: int, limit: int) -> list[dict[str, Any]]:
    kept = [r for r in rows if int(r["close_time"]) <= close_time]
    return kept[-limit:]


def build_scan_inputs(
    klines_1h_raw: list[dict[str, Any]],
    klines_4h_raw: list[dict[str, Any]],
    klines_15m_raw: list[dict[str, Any]],
) -> dict[str, Any]:
    klines_1h = enrich_klines(klines_1h_raw)
    cutoff = int(klines_1h[-1]["close_time"])
    klines_4h = enrich_klines(closed_as_of(klines_4h_raw, cutoff, KLINE_LIMIT - 1))
    raw_15m = closed_as_of(klines_15m_raw, cutoff, KLINE_LIMIT - 1)
    klines_15m = enrich_klines(raw_15m) if raw_15m else []
    liq = build_liquidity_context(klines_1h)
    chart_1h = build_chart_context(klines_1h)
    msb = {"direction": "neutral", "fibonacci": chart_1h.get("fibonacci", {})}
    ict: dict = {}
    matrix = build_trend_matrix_proxy(klines_1h)
    vp = build_volume_profile_context(klines_1h)
    aux = build_aux_filters_proxy(klines_1h, klines_4h)
    aux["volume_orderflow"] = chart_1h.get("volume_orderflow", {})
    aux["killzone"] = chart_1h.get("killzone", {})
    aux["fibonacci"] = chart_1h.get("fibonacci", {})
    liq_4h = build_liquidity_context(klines_4h)
    chart_4h = build_chart_context(klines_4h)
    msb_4h = {"direction": "neutral", "fibonacci": chart_4h.get("fibonacci", {})}
    fib_trend = str((chart_1h.get("fibonacci") or {}).get("trend", "neutral"))
    direction_1h_source = fib_trend if fib_trend in {"bull", "bear"} else "neutral"
    scanner = AMSTScanner.__new__(AMSTScanner)
    htf = scanner._htf_context(
        klines_4h,
        "long" if direction_1h_source == "bull" else "short" if direction_1h_source == "bear" else "neutral",
        liquidity=liq_4h,
        msb=msb_4h,
        ict={},
        chart=chart_4h,
    )
    delta_profile = build_delta_profile_context(klines_1h)
    vp = merge_delta_into_vp(vp, delta_profile)
    ifvg = build_ifvg_context(klines_1h, timeframe="1h", close_status="closed")
    sweep = build_sweep_context(klines_1h, timeframe="1h")
    if klines_15m:
        sweep_15m = build_sweep_context(klines_15m, timeframe="15m")
        sweep = attach_path_context(sweep, sweep_15m)
    liq = merge_sweep_into_liquidity(liq, sweep)
    supply_zones_1h, demand_zones_1h = supply_demand_zones(ifvg)
    ltf_event_time = int(klines_15m[-1]["close_time"]) if klines_15m else None
    if ltf_event_time is None:
        supply_zones_15m, demand_zones_15m = [], []
    else:
        citation_15m = cite_htf_ifvg_for_ltf_event(klines_1h, ltf_event_time, timeframe="1h")
        supply_zones_15m = list(citation_15m.get("supply_zones") or [])
        demand_zones_15m = list(citation_15m.get("demand_zones") or [])
    ifvg_4h = build_ifvg_context(klines_4h, timeframe="4h", close_status="closed")
    supply_zones_4h, demand_zones_4h = supply_demand_zones(ifvg_4h)

    def _safe(builder, klines, **kwargs):
        if not klines:
            return {"approx": True, "active": False, "reason": "no_klines"}
        return builder(klines, **kwargs)

    structure_15m = _safe(
        build_structure_15m_context,
        klines_15m,
        supply_zones=supply_zones_15m,
        zone_source_tf="1h",
        zone_close_status="closed",
    )
    structure_15m_demand = _safe(
        build_structure_15m_demand_context,
        klines_15m,
        demand_zones=demand_zones_15m,
        zone_source_tf="1h",
        zone_close_status="closed",
    )
    structure_1h = _safe(build_structure_1h_context, klines_1h, supply_zones=supply_zones_1h)
    structure_1h_demand = _safe(build_structure_1h_demand_context, klines_1h, demand_zones=demand_zones_1h)
    structure_4h = _safe(build_structure_4h_context, klines_4h, supply_zones=supply_zones_4h)
    structure_4h_demand = _safe(build_structure_4h_demand_context, klines_4h, demand_zones=demand_zones_4h)
    range_lock = build_range_lock_context(klines_1h, htf, liq, msb, matrix, aux, vp, ict=ict)
    range_lock["imbalance"] = ifvg
    structure_dow = build_dow_structure_context(klines_1h, timeframe="1h")
    if klines_15m:
        structure_dow["aux_15m"] = build_dow_structure_context(klines_15m, timeframe="15m", left=2, right=2)
    evidence_bundle = {
        "sweep": sweep,
        "delta_profile": delta_profile,
        "ifvg": ifvg,
        "structure_15m": structure_15m,
        "structure_15m_demand": structure_15m_demand,
        "structure_1h": structure_1h,
        "structure_1h_demand": structure_1h_demand,
        "structure_4h": structure_4h,
        "structure_4h_demand": structure_4h_demand,
        "structure_dow": structure_dow,
        "core_levels_filter": aux.get("core_levels_filter"),
    }
    return {
        "klines_1h": klines_1h,
        "htf": htf,
        "liq": liq,
        "msb": msb,
        "matrix": matrix,
        "aux": aux,
        "vp": vp,
        "range_lock": range_lock,
        "ict": ict,
        "evidence_bundle": evidence_bundle,
    }


def decide_closed_1h(
    *,
    klines_1h_raw: list[dict[str, Any]],
    klines_4h_raw: list[dict[str, Any]],
    klines_15m_raw: list[dict[str, Any]],
    observation_state: dict[str, Any],
) -> dict[str, Any]:
    inputs = build_scan_inputs(klines_1h_raw, klines_4h_raw, klines_15m_raw)
    decision = decide_key_zone_observation(
        "BTCUSDT",
        "1h",
        inputs["klines_1h"],
        inputs["htf"],
        inputs["liq"],
        inputs["msb"],
        inputs["matrix"],
        inputs["aux"],
        observation_state=observation_state,
        vp=inputs["vp"],
        range_lock=inputs["range_lock"],
        ict=inputs["ict"],
        evidence_bundle=inputs["evidence_bundle"],
    )
    return apply_late_filter(decision, inputs["klines_1h"])
