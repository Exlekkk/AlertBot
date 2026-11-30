"""Isolated 15m / 1H volume evidence — labels, association, no look-ahead."""
from __future__ import annotations

import unittest

from engine.volume_evidence import (
    DEFAULT_MIN_VOLUME_RATIO,
    associate_cross_tf,
    build_isolated_volume_evidence,
    detect_timeframe_volume,
    event_in_parent_1h,
    price_behavior_vs_area,
)
from engine.volume_weak import evaluate_forming_volume_weak
from engine.x_signals import MIN_15M_ABNORMAL_VOLUME, MIN_1H_ABNORMAL_VOLUME


def _bar(*, o, h, l, c, vol, vol_sma=1000.0, open_time=0, close_time=None, forming=None):
    row = {
        "open": float(o),
        "high": float(h),
        "low": float(l),
        "close": float(c),
        "volume": float(vol),
        "vol_sma20": float(vol_sma),
        "open_time": int(open_time),
    }
    if close_time is not None:
        row["close_time"] = int(close_time)
    if forming is not None:
        row["forming"] = forming
        row["is_closed"] = not forming
    return row


HOUR = 3_600_000
T0 = 1768471200000


class IsolatedDetectionTests(unittest.TestCase):
    def test_baseline_thresholds_unchanged(self):
        self.assertEqual(DEFAULT_MIN_VOLUME_RATIO, 1.8)
        self.assertEqual(MIN_15M_ABNORMAL_VOLUME, 6000.0)
        self.assertEqual(MIN_1H_ABNORMAL_VOLUME, 12000.0)

    def test_15m_and_1h_are_detected_separately(self):
        bar_15m = _bar(
            o=100, h=101, l=99, c=100.8,
            vol=MIN_15M_ABNORMAL_VOLUME + 10,
            vol_sma=1000.0,
            open_time=T0 + 15 * 60 * 1000,
            close_time=T0 + 30 * 60 * 1000,
            forming=False,
        )
        # 1H has large absolute volume but ratio below 1.8 — not independently abnormal.
        bar_1h = _bar(
            o=100, h=102, l=99, c=101,
            vol=MIN_1H_ABNORMAL_VOLUME + 10,
            vol_sma=(MIN_1H_ABNORMAL_VOLUME + 10) / 1.2,
            open_time=T0,
            close_time=T0 + HOUR,
            forming=False,
        )
        ev = build_isolated_volume_evidence(
            bar_15m=bar_15m,
            bar_1h=bar_1h,
            close_status_15m="closed",
            close_status_1h="closed",
        )
        self.assertTrue(ev["15m"]["abnormal"])
        self.assertEqual(ev["15m"]["source"], "15m_volume")
        self.assertEqual(ev["15m"]["evidence_timeframe"], "15m")
        self.assertEqual(ev["15m"]["trigger_timeframe"], "15m")
        self.assertEqual(ev["15m"]["close_status"], "closed")
        self.assertFalse(ev["1h"]["abnormal"])
        self.assertEqual(ev["1h"]["source"], "1h_volume")
        self.assertFalse(ev["unlabeled_or"]["claimed"])
        self.assertFalse(ev["unlabeled_or"]["fifteen_m_abs_or_one_h_ratio"])

    def test_1h_ratio_alone_is_not_a_15m_independent_event(self):
        bar_15m = _bar(
            o=100, h=101, l=99, c=100.2,
            vol=100.0,
            vol_sma=1000.0,
            open_time=T0 + 15 * 60 * 1000,
            close_time=T0 + 30 * 60 * 1000,
        )
        bar_1h = _bar(
            o=100, h=102, l=99, c=101,
            vol=MIN_1H_ABNORMAL_VOLUME + 100,
            vol_sma=1000.0,
            open_time=T0,
            close_time=T0 + HOUR,
        )
        ev = build_isolated_volume_evidence(bar_15m=bar_15m, bar_1h=bar_1h)
        self.assertFalse(ev["15m"]["abnormal"])
        self.assertTrue(ev["1h"]["abnormal"])
        self.assertFalse(ev["unlabeled_or"]["claimed"])

    def test_records_carry_required_fields(self):
        ev = detect_timeframe_volume(
            _bar(o=1, h=2, l=0, c=1.5, vol=MIN_15M_ABNORMAL_VOLUME + 1, vol_sma=1000, open_time=T0, close_time=T0 + 1),
            timeframe="15m",
            close_status="forming",
            event_time=T0 + 1,
        )
        for key in ("trigger_timeframe", "evidence_timeframe", "event_time", "close_status", "source"):
            self.assertIn(key, ev)
        self.assertEqual(ev["close_status"], "forming")


class AssociationConstraintTests(unittest.TestCase):
    def test_time_location_and_direction_constraints(self):
        bar_15m = _bar(
            o=10040, h=10060, l=9990, c=9995,
            vol=MIN_15M_ABNORMAL_VOLUME + 10,
            vol_sma=1000,
            open_time=T0 + 15 * 60 * 1000,
            close_time=T0 + 30 * 60 * 1000,
        )
        bar_1h = _bar(
            o=10000, h=10080, l=9980, c=10010,
            vol=MIN_1H_ABNORMAL_VOLUME + 10,
            vol_sma=1000,
            open_time=T0,
            close_time=T0 + HOUR,
        )
        ev_15m = detect_timeframe_volume(bar_15m, timeframe="15m", close_status="closed")
        ev_1h = detect_timeframe_volume(bar_1h, timeframe="1h", close_status="closed")
        area = (10000.0, 10020.0)
        linked = associate_cross_tf(ev_15m, ev_1h, trigger_bar=bar_15m, evidence_bar=bar_1h, area=area)
        self.assertTrue(event_in_parent_1h(bar_15m["close_time"], bar_1h))
        self.assertTrue(linked["time_associated"])
        self.assertTrue(linked["location_associated"])
        self.assertTrue(linked["direction_associated"])
        self.assertEqual(linked["direction_behavior"], "close_below")
        self.assertTrue(linked["resonance"])
        self.assertEqual(linked["trigger_timeframe"], "15m")
        self.assertEqual(linked["evidence_timeframe"], "1h")
        self.assertEqual(linked["close_status"]["trigger"], "closed")

    def test_outside_parent_hour_is_not_time_associated(self):
        bar_15m = _bar(o=100, h=101, l=99, c=100, vol=100, open_time=T0 + HOUR + 1000, close_time=T0 + HOUR + 900_000)
        bar_1h = _bar(o=100, h=101, l=99, c=100, vol=100, open_time=T0, close_time=T0 + HOUR)
        self.assertFalse(event_in_parent_1h(bar_15m["close_time"], bar_1h))

    def test_candle_color_alone_is_not_direction_association(self):
        # Green candle that never meets the area is not a directional link.
        bar = _bar(o=100, h=110, l=99, c=108, vol=100, open_time=T0, close_time=T0 + 900_000)
        self.assertEqual(price_behavior_vs_area(bar, (200.0, 210.0)), "away_below")
        linked = associate_cross_tf(
            detect_timeframe_volume(bar, timeframe="15m"),
            detect_timeframe_volume(bar, timeframe="1h"),
            trigger_bar=bar,
            evidence_bar=bar,
            area=(200.0, 210.0),
        )
        self.assertFalse(linked["direction_associated"])
        self.assertFalse(linked["location_associated"])
        self.assertFalse(linked["resonance"])

    def test_forming_close_vs_open_is_not_structural_confirmation(self):
        ev = build_isolated_volume_evidence(
            bar_15m=_bar(o=100, h=105, l=99, c=104, vol=MIN_15M_ABNORMAL_VOLUME + 1, vol_sma=1000, forming=True),
            bar_1h=None,
        )
        self.assertFalse(ev["structural_confirmation"])
        self.assertFalse(ev["optional_schemes"]["applied"])
        self.assertEqual(ev["optional_schemes"]["telegram_policy"], "unchanged")


class WeakPathSidecarTests(unittest.TestCase):
    def test_legacy_or_decision_unchanged_but_evidence_is_labeled(self):
        # 15m below abs floor; 1H meets both 1H tests. Legacy mixed-OR may still alert.
        bars_15m = [
            _bar(o=100, h=101, l=99, c=100, vol=100, open_time=1),
            _bar(o=100, h=101, l=99, c=100, vol=100, open_time=2),
            _bar(o=100, h=105, l=99, c=104, vol=100, vol_sma=1000, open_time=3),
        ]
        bars_1h = [
            _bar(
                o=100, h=105, l=99, c=104,
                vol=MIN_1H_ABNORMAL_VOLUME + 50,
                vol_sma=1000.0,
                open_time=3,
            )
        ]
        decision = evaluate_forming_volume_weak("BTCUSDT", bars_15m, bars_1h)
        self.assertTrue(decision["should_alert"])
        ev = decision["volume_evidence"]
        self.assertFalse(ev["15m"]["abnormal"])
        self.assertTrue(ev["1h"]["abnormal"])
        self.assertFalse(ev["unlabeled_or"]["claimed"])
        self.assertFalse(ev["structural_confirmation"])

    def test_no_look_ahead_in_isolated_detection(self):
        early = _bar(o=100, h=101, l=99, c=100, vol=100, vol_sma=1000, open_time=T0, close_time=T0 + 900_000)
        later = _bar(
            o=100, h=110, l=99, c=109,
            vol=MIN_15M_ABNORMAL_VOLUME + 10,
            vol_sma=1000,
            open_time=T0 + 900_000,
            close_time=T0 + 1_800_000,
        )
        ev_early = detect_timeframe_volume(early, timeframe="15m", close_status="closed", event_time=early["close_time"])
        ev_later = detect_timeframe_volume(later, timeframe="15m", close_status="closed", event_time=later["close_time"])
        self.assertFalse(ev_early["abnormal"])
        self.assertTrue(ev_later["abnormal"])
        # Historical early bar must not inherit the later bar's volume.
        self.assertLess(ev_early["volume"], ev_later["volume"])
        self.assertEqual(ev_early["event_time"], early["close_time"])


if __name__ == "__main__":
    unittest.main()
