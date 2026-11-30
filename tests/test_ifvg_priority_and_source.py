"""Imbalance-zone nearest-active audit and 15m source tagging."""
from __future__ import annotations

import unittest

from engine.ifvg import build_ifvg_context, build_ifvg_context_as_of, htf_zones_usable_for_ltf
from engine.structure import build_structure_15m_context
from engine.m15_w_bottom import build_structure_15m_demand_context


def _bar(o, h, l, c, vol=100.0, ts=0, close_time=None):
    row = {
        "open": float(o),
        "high": float(h),
        "low": float(l),
        "close": float(c),
        "volume": float(vol),
        "open_time": ts,
        "atr": 50.0,
    }
    row["close_time"] = int(close_time if close_time is not None else ts + 3_600_000)
    return row


def _flat(n, base=10000.0, start_ts=0, step=3_600_000):
    return [_bar(base, base + 4, base - 4, base, ts=start_ts + i * step) for i in range(n)]


def _walk(bars, end_price, *, step=4.0, wick=2.0, bar_ms=3_600_000):
    """Move price in small overlapping steps so no three-bar gap is created."""
    price = float(bars[-1]["close"])
    ts = int(bars[-1]["open_time"]) + bar_ms
    direction = 1.0 if end_price > price else -1.0
    while (end_price - price) * direction > 0:
        nxt = price + direction * step
        if (nxt - end_price) * direction > 0:
            nxt = end_price
        o, c = price, nxt
        bars.append(_bar(o, max(o, c) + wick, min(o, c) - wick, c, ts=ts))
        price = nxt
        ts += bar_ms
    return bars


class NearestActivePriorityTests(unittest.TestCase):
    def _far_inverted_and_near_unfilled(self):
        bars = _flat(40, base=10200.0)
        ts = int(bars[-1]["open_time"]) + 3_600_000
        # Far bullish gap, then invert through the underside.
        bars.append(_bar(10200, 10210, 10196, 10200, ts=ts))
        bars.append(_bar(10200, 10216, 10198, 10208, ts=ts + 3_600_000))
        bars.append(_bar(10280, 10300, 10280, 10290, ts=ts + 2 * 3_600_000))
        bars.append(_bar(10250, 10260, 10170, 10180, ts=ts + 3 * 3_600_000))
        _walk(bars, 10000.0)
        _walk(bars, 10090.0)
        ts = int(bars[-1]["open_time"]) + 3_600_000
        # Nearby unfilled downward gap just above the final close. The drop is
        # the gap bar; the last bar stays below the zone so it is not filled
        # and the close stays below the far side so it is not inverted.
        bars.append(_bar(10090, 10096, 10086, 10090, ts=ts))
        bars.append(_bar(10088, 10094, 10084, 10088, ts=ts + 3_600_000))
        bars.append(_bar(10030, 10038, 10020, 10024, ts=ts + 2 * 3_600_000))
        bars.append(_bar(10020, 10028, 9996, 10000, ts=ts + 3 * 3_600_000))
        return bars

    def test_far_inverted_outranks_nearby_unfilled_under_default_rule(self):
        bars = self._far_inverted_and_near_unfilled()
        ctx = build_ifvg_context(bars, timeframe="1h", close_status="closed")
        nearest = ctx["nearest_active"]
        self.assertIsNotNone(nearest)
        self.assertTrue(nearest["inverted"])
        self.assertGreater(nearest["bottom"], 10150.0)
        self.assertIsNotNone(ctx["nearest_unfilled"])
        self.assertFalse(ctx["nearest_unfilled"]["inverted"])
        self.assertLess(ctx["nearest_unfilled"]["bottom"], 10100.0)
        # Nearby unfilled is much closer to last close than the far inverted zone.
        close = 10000.0
        far_mid = (nearest["top"] + nearest["bottom"]) / 2.0
        near_mid = (ctx["nearest_unfilled"]["top"] + ctx["nearest_unfilled"]["bottom"]) / 2.0
        self.assertLess(abs(close - near_mid), abs(close - far_mid))
        self.assertEqual(ctx["selection"], "class_priority")

    def test_global_nearest_alternative_stays_default_off(self):
        bars = self._far_inverted_and_near_unfilled()
        default = build_ifvg_context(bars, timeframe="1h")
        alt = build_ifvg_context(bars, timeframe="1h", selection="global_nearest")
        self.assertEqual(default["selection"], "class_priority")
        self.assertTrue(default["nearest_active"]["inverted"])
        self.assertEqual(alt["selection"], "global_nearest_pending_confirmation")
        self.assertFalse(alt["nearest_active"]["inverted"])
        self.assertLess(alt["nearest_active"]["bottom"], 10100.0)
        # Formal default path is unchanged: default call does not use the alternative.
        self.assertNotEqual(default["nearest_active"]["bottom"], alt["nearest_active"]["bottom"])


class ZoneSourceAndLookAheadTests(unittest.TestCase):
    def test_15m_path_tags_1h_source(self):
        bars = _flat(20, base=10000.0, step=900_000)
        zones = [(10080.0, 10120.0)]
        supply = build_structure_15m_context(
            bars, supply_zones=zones, zone_source_tf="1h", zone_close_status="closed"
        )
        demand = build_structure_15m_demand_context(
            bars, demand_zones=zones, zone_source_tf="1h", zone_close_status="closed"
        )
        self.assertEqual(supply["timeframe"], "15m")
        self.assertEqual(supply["zone_source_tf"], "1h")
        self.assertEqual(supply["zone_close_status"], "closed")
        self.assertEqual(demand["zone_source_tf"], "1h")
        self.assertNotEqual(supply["zone_source_tf"], "15m")

    def test_unclosed_htf_zone_is_not_usable_for_ltf_event(self):
        self.assertFalse(
            htf_zones_usable_for_ltf(
                source_close_status="forming",
                source_close_time=50 * 3_600_000,
                ltf_event_time=40 * 3_600_000,
            )
        )
        self.assertTrue(
            htf_zones_usable_for_ltf(
                source_close_status="closed",
                source_close_time=40 * 3_600_000,
                ltf_event_time=40 * 3_600_000,
            )
        )

    def test_later_inversion_is_not_backfilled_into_earlier_event(self):
        bars = _flat(40, base=10000.0)
        bars.append(_bar(10000, 10020, 9990, 10010, ts=40 * 3_600_000))
        bars.append(_bar(10010, 10030, 10000, 10020, ts=41 * 3_600_000))
        bars.append(_bar(10100, 10140, 10090, 10120, ts=42 * 3_600_000))  # gap forms, not inverted yet
        as_of_before_invert = 42 * 3_600_000 + 3_600_000
        early = build_ifvg_context_as_of(bars, as_of_before_invert, timeframe="1h", close_status="closed")
        # Later close through the far side inverts the gap.
        bars.append(_bar(10050, 10060, 9990, 9980, ts=43 * 3_600_000))
        later = build_ifvg_context(bars, timeframe="1h", close_status="closed")
        early_inv = [z for z in early["zones"] if z.get("inverted")]
        later_inv = [z for z in later["zones"] if z.get("inverted")]
        self.assertFalse(early_inv)
        self.assertTrue(later_inv)
        # The later inverted state must not be usable for the earlier 15m event time.
        later_close = bars[-1]["close_time"]
        earlier_event = as_of_before_invert
        self.assertFalse(
            htf_zones_usable_for_ltf(
                source_close_status="closed",
                source_close_time=later_close,
                ltf_event_time=earlier_event,
            )
        )


if __name__ == "__main__":
    unittest.main()
