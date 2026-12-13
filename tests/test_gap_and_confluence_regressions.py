"""Regression tests for zone identity and the independent verification floors."""
from datetime import datetime
import json
from pathlib import Path
import unittest

from engine.ifvg import build_ifvg_context
from engine.key_zones import decide_key_zone_observation
from engine.trend_messages import should_send_alert_copy
from engine.trial_decision import assess_trial_candidate, build_trial_context
from tests.replay_scan_helpers import asof, decide_closed_1h


def bar(index, o, h, l, c):
    # End the series on a configured New York close.
    end = int(datetime.fromisoformat("2026-12-04T00:00:00+08:00").timestamp() * 1000)
    end -= (29 - index) * 3_600_000
    return dict(open_time=end - 3_600_000, close_time=end - 1,
                open=o, high=h, low=l, close=c, atr=60, volume=200)


def fresh_gap():
    rows = [bar(i, 9999, 10010, 9994, 10000) for i in range(28)]
    return rows + [bar(28, 10000, 10068, 9995, 10058),
                   bar(29, 10058, 10210, 10053, 10200)]


def observe(rows, evidence, msb=None, vp=None):
    return decide_key_zone_observation(
        "BTCUSDT", "1h", rows, {}, {}, msb or {}, {},
        {"momentum_desc": "动能 偏强", "rar_slope": 1.0, "rar_above_trigger": True},
        vp=vp, observation_state={}, evidence_bundle=evidence,
    )


class GapIdentityTests(unittest.TestCase):
    def test_new_gap_cannot_qualify_its_own_formation_bar_in_either_direction(self):
        rows = fresh_gap()
        mirror = [dict(k, open=20000 - k["open"], close=20000 - k["close"],
                       high=20000 - k["low"], low=20000 - k["high"]) for k in rows]
        for bars in (rows, mirror):
            gap = build_ifvg_context(bars, close_status="closed")
            self.assertFalse(gap["nearest_active"]["inverted"])
            d = observe(bars, {"ifvg": gap})
            self.assertEqual(d["zone_source"], "fvg_zone")
            self.assertIn("formal_without_main_story", d["trial_quality_blocks"])
            self.assertFalse(any(r.startswith(("matching_ifvg:", "ny_1h_close_window:"))
                                 for r in d["trial_evidence"]))
            self.assertFalse(should_send_alert_copy(d))
            self.assertFalse(d["observation_update"].get("pending_confirm"))

    def test_legacy_fvg_is_not_an_inversion_even_with_a_sweep(self):
        sweep = dict(swept=True, recent_sweep_valid=True, side="sell_side", reclaim_or_reject="reclaim")
        d = observe(fresh_gap(), {"sweep": sweep},
                    {"active_fvg_zone": (10010, 10053), "active_fvg_direction": "bull"})
        self.assertIn("sweep_sell_side_reclaim:+2.00", d["trial_evidence"])
        self.assertEqual(d["zone_source"], "fvg_zone")
        self.assertFalse(d["trial_directional_catalyst"])
        self.assertFalse(should_send_alert_copy(d))

    def test_valid_inversion_keeps_location_points_and_window(self):
        rows = fresh_gap()
        rows.extend([bar(30, 10200, 10200, 9950, 9990),
                     bar(31, 9990, 10030, 9880, 9900)])
        # Shift the timestamps to keep the reaction in the window.
        for row in rows:
            row["close_time"] -= 7_200_000
            row["open_time"] -= 7_200_000
        gap = build_ifvg_context(rows, close_status="closed")
        self.assertTrue(gap["nearest_active"]["inverted"])
        d = observe(rows, {"ifvg": gap})
        self.assertEqual((d["zone_source"], d["direction"]), ("ifvg_zone", "short"))
        self.assertIn("matching_ifvg:+1.25", d["trial_evidence"])
        self.assertIn("ny_1h_close_window:+2.50", d["trial_evidence"])
        self.assertTrue(d["should_alert"] and should_send_alert_copy(d))

    def test_gap_does_not_displace_independent_locations(self):
        rows = fresh_gap()
        gap = build_ifvg_context(rows, close_status="closed")
        sweep = dict(swept=True, recent_sweep_valid=True, side="sell_side", reclaim_or_reject="reclaim")
        for source, msb, vp in (
            ("fibonacci_ote", {"fibonacci": {"trend": "bull", "ote_zone": (10015, 10050)}}, {}),
            ("poc_zone", {}, {"poc": 10050}),
        ):
            with self.subTest(source=source):
                d = observe(rows, {"ifvg": gap, "sweep": sweep}, msb, vp)
                self.assertEqual(d["zone_source"], source)
                self.assertNotIn("matching_ifvg:+1.25", d["trial_evidence"])
                self.assertTrue(d["should_alert"] and should_send_alert_copy(d))

    def test_opposite_raw_gap_does_not_override_a_touched_ote(self):
        raw = dict(top=10220, bottom=10200, direction=-1, inverted=False)
        sweep = dict(swept=True, recent_sweep_valid=True, side="sell_side", reclaim_or_reject="reclaim")
        d = observe(fresh_gap(), {"ifvg": {"nearest_active": raw}, "sweep": sweep},
                    {"fibonacci": {"trend": "bull", "ote_zone": (10015, 10050)}})
        self.assertEqual((d["zone_source"], d["direction"]), ("fibonacci_ote", "long"))
        self.assertTrue(d["should_alert"] and should_send_alert_copy(d))

    def test_unusable_inversion_cannot_supply_a_story_at_poc(self):
        for override in ({"invalidated": True}, {"mitigated": True}, {"inverted": "false"}):
            with self.subTest(override=override):
                gap = dict(top=10053, bottom=10010, direction=-1, inverted=True)
                gap.update(override)
                d = observe(fresh_gap(), {"ifvg": {"nearest_active": gap}}, vp={"poc": 10050})
                self.assertEqual(d["zone_source"], "poc_zone")
                self.assertFalse(any(r.startswith(("imbalance_inverted_support:", "ny_1h_close_window:"))
                                     for r in d["trial_evidence"]))
                self.assertFalse(d["trial_directional_catalyst"])
                self.assertFalse(should_send_alert_copy(d))


class ConfluenceFloorTests(unittest.TestCase):
    def test_real_candle_without_independent_confluence_falls_below_floor(self):
        pack = json.loads((Path(__file__).parent / "fixtures" / "btcusdt_um_2026-12-03_asof_18.json").read_text())
        t = int(datetime.fromisoformat("2026-11-30T06:00:00+08:00").timestamp() * 1000) - 1
        d = decide_closed_1h(klines_1h_raw=asof(pack["1h"], t, 499),
                             klines_4h_raw=asof(pack["4h"], t, 499),
                             klines_15m_raw=asof(pack["15m"], t, 499),
                             observation_state={})
        self.assertEqual(d["trial_score"], 7.45)
        self.assertIn("evidence_confluence:+0.75", d["trial_evidence"])
        self.assertIn("mw_cannot_be_last_increment_over_formal", d["trial_quality_blocks"])
        self.assertFalse(should_send_alert_copy(d))
        self.assertFalse(d["observation_update"].get("pending_confirm"))

    @staticmethod
    def assess(side, extra, base):
        # Flat body, no reaction wick on the assessed side.
        k = dict(open=100, high=102 if side == "long" else 100.1,
                 low=99.9 if side == "long" else 98, close=100, atr=2)
        ev = {"ifvg": {"nearest_active": dict(inverted=True, direction=-1 if side == "long" else 1)},
              **extra}
        ctx = build_trial_context([k] * 30, {}, {}, {}, {}, {}, evidence_bundle=ev)
        # Base includes the inversion and the location reaction, before verification.
        ctx["scores"][side] += base - 2.5
        return assess_trial_candidate(side, "WATCH", (99, 101), 98 if side == "long" else 102,
                                      k, 100, "ifvg_zone", "inside", ctx)

    def test_verification_dependent_bonus_is_removed_only_in_the_floor_check(self):
        for side, extras, reason in (
            ("short", {"structure_15m": dict(active=True, supply_reject=True, small_m_top={"active": True})},
             "mw_cannot_be_last_increment_over_formal"),
            ("long", {"structure_dow": dict(active_long_evidence=True, break_lh={})},
             "dow_alone_cannot_cross_formal"),
        ):
            with self.subTest(side=side):
                d = self.assess(side, extras, 6.5)
                self.assertIn(reason, d["hard_blocks"])
                self.assertFalse(d["allow_formal"])
                self.assertIn("evidence_confluence:+0.75", d["reasons"])
                self.assertTrue(self.assess(side, extras, 7.0)["allow_formal"])
                # Inversion + profile still qualify without the verification token.
                extra = dict(extras, delta_profile=dict(node_bias="bull" if side == "long" else "bear"))
                self.assertTrue(self.assess(side, extra, 5.25)["allow_formal"])
