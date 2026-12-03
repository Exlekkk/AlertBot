"""Main-story gate, NY 1H close window base, and arithmetic lock."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from engine.trial_decision import (
    assess_trial_candidate,
    build_trial_context,
    in_ny_1h_close_window,
    main_story_holds,
)
from engine.volume_weak import DEFAULT_COOLDOWN_BARS_15M, DEFAULT_MIN_VOLUME_RATIO, DEFAULT_OPPOSITE_COOLDOWN_BARS


NY = ZoneInfo("America/New_York")


def _bar(o, h, l, c, atr=20.0, vol=100.0, open_time=0, close_time=None):
    row = {
        "open": float(o),
        "high": float(h),
        "low": float(l),
        "close": float(c),
        "atr": float(atr),
        "volume": float(vol),
        "open_time": int(open_time),
    }
    if close_time is not None:
        row["close_time"] = int(close_time)
    return row


def _ms(dt: datetime) -> int:
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def _bars_ending_at(close_dt: datetime, n=40, base=10000.0):
    close_ms = _ms(close_dt)
    open_ms = close_ms - 3_600_000
    bars = []
    for i in range(n - 1):
        ts = open_ms - (n - 1 - i) * 3_600_000
        bars.append(_bar(base, base + 8, base - 8, base, open_time=ts, close_time=ts + 3_600_000))
    # Neutral candle so assess() adds no wick / body reaction.
    bars.append(_bar(base, base + 8, base - 2, base, open_time=open_ms, close_time=close_ms))
    return bars


def _neutral_ctx(bars, evidence):
    return build_trial_context(
        bars,
        {"text": "4H 震荡", "h4_direction": "neutral"},
        {},
        {"fibonacci": {}},
        {},
        {"price_impulse": 0.0, "rar_slope": 0.0},
        evidence_bundle=evidence,
        range_lock={"active": False},
    )


def _hunt_ifvg_evidence():
    return {
        "sweep": {
            "swept": True,
            "recent_sweep_valid": True,
            "side": "sell_side",
            "reclaim_or_reject": "reclaim",
        },
        "ifvg": {
            "nearest_active": {
                "inverted": True,
                "invalidated": False,
                "direction": -1,
                "top": 10020.0,
                "bottom": 9990.0,
            },
            "approx": True,
        },
    }


def _assess_package(trial, latest, alert_type="WATCH", interaction="inside", zone_source="ifvg_zone"):
    return assess_trial_candidate(
        "long",
        alert_type,
        (9990.0, 10020.0),
        9970.0,
        latest,
        10000.0,
        zone_source,
        interaction,
        trial,
        current_bar=len(trial.get("evidence", {}).get("long", [])) or 20,
    )


class NewYorkWindowTests(unittest.TestCase):
    def test_window_is_start_exclusive_end_inclusive(self):
        self.assertTrue(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 4, 0, tzinfo=NY))}))
        self.assertTrue(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 11, 0, tzinfo=NY))}))
        self.assertTrue(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 15, 0, tzinfo=NY))}))
        self.assertFalse(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 3, 0, tzinfo=NY))}))
        self.assertFalse(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 10, 0, tzinfo=NY))}))
        self.assertFalse(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 14, 0, tzinfo=NY))}))
        self.assertTrue(in_ny_1h_close_window({"close_time": _ms(datetime(2026, 1, 15, 3, 0, 1, tzinfo=NY))}))

    def test_window_follows_america_new_york_dst(self):
        # The same 08:00 UTC clock is 03:00 EST in January (start exclusive)
        # and 04:00 EDT in July (end inclusive).
        january_utc = datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc)
        july_utc = datetime(2026, 7, 15, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(january_utc.astimezone(NY).hour, 3)
        self.assertEqual(july_utc.astimezone(NY).hour, 4)
        self.assertFalse(in_ny_1h_close_window({"close_time": _ms(january_utc)}))
        self.assertTrue(in_ny_1h_close_window({"close_time": _ms(july_utc)}))


class ArithmeticLockTests(unittest.TestCase):
    def test_hunt_inversion_location_plus_window_reaches_formal_min(self):
        close_dt = datetime(2026, 1, 15, 4, 0, tzinfo=NY)
        bars = _bars_ending_at(close_dt)
        trial = _neutral_ctx(bars, _hunt_ifvg_evidence())
        long_reasons = " ".join(trial["evidence"]["long"])
        self.assertIn("sweep_sell_side_reclaim:+2.00", long_reasons)
        self.assertIn("imbalance_inverted_support:+1.25", long_reasons)
        self.assertNotIn("rar_turn_up", long_reasons)
        self.assertNotIn("profile_node_bull", long_reasons)
        result = _assess_package(trial, bars[-1])
        self.assertTrue(result["main_story"])
        self.assertIn("matching_ifvg:+1.25", result["reasons"])
        self.assertIn("ny_1h_close_window:+2.50", result["reasons"])
        locked = 2.0 + 1.25 + 1.25 + 2.5
        self.assertAlmostEqual(locked, 7.0, places=2)
        token_sum = 0.0
        for row in result["reasons"]:
            for tok in (
                "sweep_sell_side_reclaim",
                "imbalance_inverted_support",
                "matching_ifvg",
                "ny_1h_close_window",
            ):
                if row.startswith(tok + ":"):
                    token_sum += float(row.split(":", 1)[1])
        self.assertAlmostEqual(token_sum, 7.0, places=2)
        self.assertGreaterEqual(result["score"], 7.0)
        self.assertEqual(result["minimum_score"], 7.0)
        self.assertTrue(result["allow_formal"], result)

    def test_same_package_outside_window_does_not_formal(self):
        close_dt = datetime(2026, 1, 15, 12, 0, tzinfo=NY)
        bars = _bars_ending_at(close_dt)
        trial = _neutral_ctx(bars, _hunt_ifvg_evidence())
        result = _assess_package(trial, bars[-1])
        self.assertTrue(result["main_story"])
        self.assertNotIn("ny_1h_close_window:+2.50", result["reasons"])
        token_sum = 0.0
        for row in result["reasons"]:
            for tok in (
                "sweep_sell_side_reclaim",
                "imbalance_inverted_support",
                "matching_ifvg",
                "ny_1h_close_window",
            ):
                if row.startswith(tok + ":"):
                    token_sum += float(row.split(":", 1)[1])
        self.assertAlmostEqual(token_sum, 4.5, places=2)
        self.assertLess(result["score"], 7.0)
        self.assertFalse(result["allow_formal"], result)


class MainStoryGateTests(unittest.TestCase):
    def test_volume_catalyst_without_main_story_cannot_open_formal(self):
        bars = _bars_ending_at(datetime(2026, 1, 15, 4, 0, tzinfo=NY))
        trial = _neutral_ctx(bars, {})
        trial["scores"] = {"long": 10.0, "short": 1.0}
        trial["evidence"]["long"] = ["volume_accepted_breakout_up:+1.50"]
        trial["chart_framework_active"] = True
        trial["evidence_bundle_keys"] = []
        result = _assess_package(trial, bars[-1], alert_type="LOWER_KEY_ZONE_RECLAIM", interaction="reclaimed_above", zone_source="key_level")
        self.assertFalse(result["main_story"])
        self.assertFalse(result["directional_catalyst"])
        self.assertIn("formal_without_main_story", result["hard_blocks"])
        self.assertFalse(result["allow_formal"], result)

    def test_rar_plus_profile_without_main_story_cannot_open_formal(self):
        bars = _bars_ending_at(datetime(2026, 1, 15, 4, 0, tzinfo=NY))
        trial = _neutral_ctx(bars, {"delta_profile": {"node_bias": "bull", "value_area_pos": "inside"}})
        trial["scores"] = {"long": 10.0, "short": 1.0}
        trial["evidence"]["long"] = ["rar_turn_up:+1.00", "profile_node_bull:+1.00"]
        trial["chart_framework_active"] = True
        trial["evidence_bundle_keys"] = ["delta_profile"]
        # OTE location still needs a hunt or usable IFVG/FVG to form a main story.
        result = _assess_package(trial, bars[-1], alert_type="LOWER_KEY_ZONE_RECLAIM", interaction="reclaimed_above", zone_source="fibonacci_ote")
        self.assertFalse(main_story_holds("long", "fibonacci_ote", trial["evidence"]["long"]))
        self.assertFalse(result["main_story"])
        self.assertFalse(result["directional_catalyst"])
        self.assertIn("formal_without_main_story", result["hard_blocks"])
        self.assertFalse(result["allow_formal"], result)

    def test_window_points_require_main_story(self):
        bars = _bars_ending_at(datetime(2026, 1, 15, 4, 0, tzinfo=NY))
        trial = _neutral_ctx(bars, {})
        trial["scores"] = {"long": 4.5, "short": 0.0}
        trial["evidence"]["long"] = ["momentum_supports_long:+1.50", "h4_bull_background:+0.75"]
        result = _assess_package(trial, bars[-1], zone_source="key_level")
        self.assertFalse(result["main_story"])
        self.assertNotIn("ny_1h_close_window:+2.50", result["reasons"])
        self.assertIn("formal_without_main_story", result["hard_blocks"])

    def test_mw_cannot_be_last_increment_over_formal_min(self):
        bars = _bars_ending_at(datetime(2026, 1, 15, 12, 0, tzinfo=NY))  # outside window
        trial = _neutral_ctx(bars, _hunt_ifvg_evidence())
        # 5.55 context + 0.20 M/W + 1.25 matching_ifvg = 7.00; without M/W = 6.80.
        trial["scores"] = {"long": 5.75, "short": 0.0}
        trial["evidence"]["long"] = [
            "sweep_sell_side_reclaim:+2.00",
            "imbalance_inverted_support:+1.25",
            "h1_demand_reclaim_w_bottom:+0.20",
        ]
        result = _assess_package(trial, bars[-1])
        self.assertTrue(result["main_story"])
        self.assertAlmostEqual(result["score"], 7.0, places=2)
        self.assertIn("mw_cannot_be_last_increment_over_formal", result["hard_blocks"])
        self.assertFalse(result["allow_formal"], result)

    def test_existing_hard_gates_still_hold(self):
        bars = _bars_ending_at(datetime(2026, 1, 15, 4, 0, tzinfo=NY))
        evidence = _hunt_ifvg_evidence()
        evidence["sweep"] = {
            "swept": True,
            "recent_sweep_valid": True,
            "side": "sell_side",
            "reclaim_or_reject": "reclaim",
        }
        trial = _neutral_ctx(bars, {"sweep": evidence["sweep"]})
        trial["scores"] = {"long": 10.0, "short": 1.0}
        trial["chart_framework_active"] = True
        # Qualified hunt still scores, but cannot open formal alone without a POI location.
        result = _assess_package(trial, bars[-1], alert_type="LOWER_KEY_ZONE_RECLAIM", interaction="reclaimed_above", zone_source="key_level")
        self.assertIn("sweep_sell_side_reclaim:+2.00", " ".join(trial["evidence"]["long"]))
        self.assertFalse(result["main_story"])
        self.assertFalse(result["allow_formal"], result)
        self.assertIn("formal_without_main_story", result["hard_blocks"])

        # Bull-structure short gate remains after a valid short main story is present.
        short_trial = _neutral_ctx(bars, {
            "ifvg": {
                "nearest_active": {
                    "inverted": True,
                    "invalidated": False,
                    "direction": 1,
                    "top": 10020.0,
                    "bottom": 9990.0,
                }
            },
            "structure_dow": {
                "trend": "up",
                "active_long_evidence": True,
                "active_short_evidence": False,
            },
        })
        short_trial["scores"] = {"short": 10.0, "long": 1.0}
        short_trial["core_levels_lean"] = "bull"
        short_result = assess_trial_candidate(
            "short",
            "UPPER_KEY_ZONE_REJECTION",
            (9990.0, 10020.0),
            10040.0,
            bars[-1],
            10000.0,
            "ifvg_zone",
            "rejected_below",
            short_trial,
            current_bar=20,
        )
        self.assertIn("formal_short_blocked_by_bull_structure", short_result["hard_blocks"])
        self.assertFalse(short_result["allow_formal"])

    def test_volume_weak_constants_untouched(self):
        self.assertEqual(DEFAULT_MIN_VOLUME_RATIO, 1.8)
        self.assertEqual(DEFAULT_COOLDOWN_BARS_15M, 4)
        self.assertEqual(DEFAULT_OPPOSITE_COOLDOWN_BARS, 2)


if __name__ == "__main__":
    unittest.main()
