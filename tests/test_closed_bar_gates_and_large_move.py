"""Closed-bar formal silence-gate removal and forming large-move observation."""
from __future__ import annotations

import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.indicators import enrich_klines
from engine.large_move_observe import (
    ALERT_TYPE,
    ATR_PERIOD,
    TRIGGER_ATR_MULT,
    UPGRADE_ALERT_TYPE,
    UPGRADE_ATR_MULT,
    closed_series_atr14,
    evaluate_forming_large_move,
    unidirectional_extreme,
)
from engine.trend_config import TREND_ENGINE_CONFIG
from engine.trend_messages import format_trend_message, should_send_alert_copy
from engine.trial_decision import assess_trial_candidate, build_trial_context
from tests.replay_scan_helpers import asof, decide_closed_1h


SH = timezone(timedelta(hours=8))
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
KLINE_CACHE = FIXTURE_DIR / "btcusdt_um_2026-12-03_asof_18.json"
INCOMING_STATES = FIXTURE_DIR / "afternoon_incoming_states.json"
OBS_SEED = FIXTURE_DIR / "obs_after_13_00.json"
REMOVED_BLOCKS = ("risk_too_wide", "missed_early_window", "late_chase")


def _bar(o, h, l, c, atr=20.0, vol=100.0, open_time=0, close_time=None, **extra):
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
    row.update(extra)
    return row


def _load_pack():
    return json.loads(KLINE_CACHE.read_text())


def _close_dt(hour: int) -> datetime:
    # Bar end for the Asia/Shanghai hour label (14:00 means 13:00-14:00 close).
    return datetime(2026, 12, 3, hour - 1, 59, 59, 999000, tzinfo=SH)


def _windows(pack, hour: int, limit_1h=500, limit_4h=500, limit_15m=600):
    close_ms = int(_close_dt(hour).timestamp() * 1000)
    w1 = asof(pack["1h"], close_ms, limit_1h)
    w4 = asof(pack["4h"], close_ms, limit_4h)
    w15 = asof(pack["15m"], close_ms, limit_15m)
    return w1, w4, w15, close_ms


class FormalMinUnchangedTests(unittest.TestCase):
    def test_formal_min_score_stays_7(self):
        self.assertEqual(TREND_ENGINE_CONFIG["trial_decision"]["formal_min_score"], 7.0)


class SilenceGateRemovalTests(unittest.TestCase):
    def test_wide_risk_and_chase_metrics_do_not_block_formal(self):
        bars = [_bar(10000, 10040, 9960, 10000, atr=50.0, open_time=i * 3_600_000) for i in range(30)]
        # Close well below a distant invalid level so risk is wide and late.
        latest = _bar(10000, 10020, 9600, 9610, atr=50.0, open_time=30 * 3_600_000)
        bars.append(latest)
        evidence = {
            "sweep": {
                "swept": True,
                "recent_sweep_valid": True,
                "side": "sell_side",
                "reclaim_or_reject": "reject",
            },
            "ifvg": {
                "nearest_active": {
                    "inverted": True,
                    "invalidated": False,
                    "direction": 1,
                    "top": 10100.0,
                    "bottom": 10040.0,
                },
                "approx": True,
            },
        }
        context = build_trial_context(
            bars,
            {"text": "4H 偏空", "h4_direction": "bear"},
            {},
            {"fibonacci": {}},
            {},
            {
                "price_impulse": -2.0,
                "rar_slope": -2.0,
                "momentum_desc": "短线动能转弱",
            },
            evidence_bundle=evidence,
            range_lock={"active": False, "accepted_breakout": "down"},
        )
        context["short_extension_atr"] = 5.0
        context["scores"] = {"short": 8.0, "long": 1.0}
        context["evidence"] = {"short": list(context.get("evidence", {}).get("short", [])), "long": []}
        assessment = assess_trial_candidate(
            "short",
            "UPPER_KEY_ZONE_REJECTION",
            (10040.0, 10100.0),
            10120.0,
            latest,
            10080.0,
            "ifvg_zone",
            "rejected_below",
            context,
        )
        for reason in REMOVED_BLOCKS:
            self.assertNotIn(reason, assessment["hard_blocks"], assessment)
        self.assertGreater(assessment["risk_atr"], 2.4)
        self.assertGreater(assessment["risk_pct"], 0.018)
        self.assertGreater(assessment["zone_chase_atr"], 1.0)
        self.assertGreater(assessment["recent_extension_atr"], 2.3)
        self.assertGreaterEqual(assessment["score"], 7.0)
        self.assertTrue(assessment["allow_formal"], assessment)


class AfternoonClosedBarAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pack = _load_pack()
        cls.incoming = {row["hour"]: row for row in json.loads(INCOMING_STATES.read_text())}

    def _decide(self, hour: int, observation_state: dict):
        w1, w4, w15, close_ms = _windows(self.pack, hour)
        self.assertEqual(int(w1[-1]["close_time"]), close_ms)
        decision = decide_closed_1h(
            klines_1h_raw=w1,
            klines_4h_raw=w4,
            klines_15m_raw=w15,
            observation_state=observation_state,
        )
        return decision, w1[-1]

    def test_14_16_17_can_emit_formal_short_with_historical_state(self):
        expected = {
            14: {"zone": (58367.0, 58766.8), "score": 13.3},
            16: {"zone": (56477.8, 57711.2), "score": 12.0},
            17: {"zone": (56477.8, 57711.2), "score": 15.25},
        }
        for hour, exp in expected.items():
            with self.subTest(hour=hour):
                incoming = deepcopy(self.incoming[hour]["incoming_state"])
                decision, bar = self._decide(hour, incoming)
                for reason in REMOVED_BLOCKS:
                    self.assertNotIn(reason, decision.get("trial_quality_blocks") or [])
                self.assertEqual(decision["original_alert_type"], "UPPER_KEY_ZONE_REJECTION")
                self.assertEqual(decision["alert_type"], "UPPER_KEY_ZONE_REJECTION")
                self.assertEqual(decision["direction"], "short")
                self.assertEqual(decision["zone_source"], "ifvg_zone")
                self.assertAlmostEqual(decision["zone_low"], exp["zone"][0], places=1)
                self.assertAlmostEqual(decision["zone_high"], exp["zone"][1], places=1)
                self.assertAlmostEqual(float(decision["trial_score"]), exp["score"], places=2)
                self.assertGreaterEqual(float(decision["trial_score"]), 7.0)
                self.assertTrue(decision["should_alert"], decision.get("suppress_reason"))
                self.assertTrue(should_send_alert_copy(decision))
                self.assertNotEqual(decision["timeframe"], "15m")

    def test_18_00_formal_absent_without_new_key_zone_touch(self):
        incoming = deepcopy(self.incoming[18]["incoming_state"])
        decision, bar = self._decide(18, incoming)
        self.assertFalse(decision["should_alert"])
        self.assertEqual(decision["suppress_reason"], "no_key_zone_touch")
        self.assertNotIn(decision.get("alert_type"), {
            "UPPER_KEY_ZONE_REJECTION",
            "LOWER_KEY_ZONE_RECLAIM",
            "EARLY_SHORT_TRIAL",
            "EARLY_LONG_TRIAL",
        })
        self.assertAlmostEqual(float(bar["close"]), 53007.0, places=1)
        self.assertFalse(should_send_alert_copy(decision))


class FormingLargeMoveTests(unittest.TestCase):
    def _closed_flat(self, n=30, base=10000.0, atr_span=50.0, start_ts=1_000_000):
        bars = []
        for i in range(n):
            ts = start_ts + i * 3_600_000
            bars.append(
                _bar(
                    base,
                    base + atr_span / 2,
                    base - atr_span / 2,
                    base,
                    atr=atr_span,
                    open_time=ts,
                    close_time=ts + 3_599_999,
                )
            )
        return bars

    def test_trigger_once_then_upgrade_once_no_spam(self):
        closed = self._closed_flat()
        atr14 = closed_series_atr14(closed)
        self.assertGreater(atr14, 0)
        open_ = 10000.0
        first_low = open_ - TRIGGER_ATR_MULT * atr14
        upgrade_low = first_low - UPGRADE_ATR_MULT * atr14
        deeper_low = upgrade_low - atr14
        forming_ts = closed[-1]["open_time"] + 3_600_000

        def forming(low, close):
            return closed + [
                _bar(
                    open_,
                    open_ + 5,
                    low,
                    close,
                    open_time=forming_ts,
                    close_time=forming_ts + 3_599_999,
                    forming=True,
                    is_closed=False,
                )
            ]

        quiet = evaluate_forming_large_move(
            "BTCUSDT",
            forming(open_ - 1.99 * atr14, open_ - 1.5 * atr14),
        )
        self.assertFalse(quiet["should_alert"])
        self.assertEqual(quiet["suppress_reason"], "below_trigger")

        first = evaluate_forming_large_move("BTCUSDT", forming(first_low, first_low + 10), state={})
        self.assertTrue(first["should_alert"])
        self.assertEqual(first["alert_type"], ALERT_TYPE)
        self.assertEqual(first["direction"], "short")
        self.assertGreaterEqual(first["amplitude_atr"], TRIGGER_ATR_MULT)
        self.assertFalse(first["is_formal"])
        self.assertTrue(first["forming"])
        self.assertTrue(should_send_alert_copy(first))
        copy = format_trend_message(first)
        self.assertIn("这不是开仓信号", copy)
        self.assertIn("📍 BTC 1H 大波动观察", copy)
        self.assertNotIn("试空观察", copy)
        self.assertNotIn("试多观察", copy)

        repeat = evaluate_forming_large_move(
            "BTCUSDT",
            forming(first_low, first_low + 10),
            state=first["state_update"],
        )
        self.assertFalse(repeat["should_alert"])
        self.assertEqual(repeat["suppress_reason"], "already_pushed")

        # Expansion short of +1.0 ATR stays silent.
        almost = evaluate_forming_large_move(
            "BTCUSDT",
            forming(first_low - 0.99 * atr14, first_low - 0.5 * atr14),
            state=first["state_update"],
        )
        self.assertFalse(almost["should_alert"])
        self.assertEqual(almost["suppress_reason"], "already_pushed")

        upgrade = evaluate_forming_large_move(
            "BTCUSDT",
            forming(upgrade_low, upgrade_low + 20),
            state=first["state_update"],
        )
        self.assertTrue(upgrade["should_alert"])
        self.assertEqual(upgrade["alert_type"], UPGRADE_ALERT_TYPE)
        upgrade_copy = format_trend_message(upgrade)
        self.assertIn("这不是开仓信号", upgrade_copy)
        self.assertIn("升级", upgrade_copy)

        again = evaluate_forming_large_move(
            "BTCUSDT",
            forming(deeper_low, deeper_low + 20),
            state=upgrade["state_update"],
        )
        self.assertFalse(again["should_alert"])
        self.assertEqual(again["suppress_reason"], "upgrade_already_sent")

    def test_long_side_uses_high_extreme_and_closed_bar_is_silent(self):
        closed = self._closed_flat()
        atr14 = closed_series_atr14(closed)
        open_ = 10000.0
        high = open_ + TRIGGER_ATR_MULT * atr14
        forming_ts = closed[-1]["open_time"] + 3_600_000
        series = closed + [
            _bar(open_, high, open_ - 5, high - 8, open_time=forming_ts, forming=True, is_closed=False)
        ]
        decision = evaluate_forming_large_move("BTCUSDT", series)
        self.assertTrue(decision["should_alert"])
        self.assertEqual(decision["direction"], "long")
        self.assertAlmostEqual(decision["extreme"], high, places=4)

        closed_only = evaluate_forming_large_move(
            "BTCUSDT",
            closed + [_bar(open_, high, open_ - 5, high - 8, open_time=forming_ts, is_closed=True)],
        )
        self.assertFalse(closed_only["should_alert"])
        self.assertEqual(closed_only["suppress_reason"], "bar_already_closed")

    def test_2026_12_03_unclosed_17_00_18_00_emits_before_close(self):
        pack = _load_pack()
        close_16 = int(_close_dt(17).timestamp() * 1000)
        closed_1h = asof(pack["1h"], close_16, 500)
        self.assertAlmostEqual(float(closed_1h[-1]["close"]), 55878.0, places=1)
        atr14 = closed_series_atr14(closed_1h)
        open_ = 55878.0
        trigger_low = open_ - TRIGGER_ATR_MULT * atr14
        self.assertGreater(atr14, 0)

        # Mid-bar snapshot around 17:30-17:45: low 53380.2 is already > 2.0 ATR.
        mid = {
            "open_time": 1796288400000,
            "open": open_,
            "high": 55992.1,
            "low": 53380.2,
            "close": 53879.3,
            "volume": 67444.0,
            "close_time": 1796291099999,
            "forming": True,
            "is_closed": False,
        }
        move = unidirectional_extreme(mid)
        self.assertEqual(move["side"], "short")
        self.assertGreaterEqual(move["amplitude"] / atr14, TRIGGER_ATR_MULT)
        first = evaluate_forming_large_move("BTCUSDT", closed_1h + [mid], state={})
        self.assertTrue(first["should_alert"])
        self.assertEqual(first["alert_type"], ALERT_TYPE)
        self.assertEqual(first["direction"], "short")
        self.assertIn("这不是开仓信号", format_trend_message(first))
        self.assertFalse(first["is_formal"])

        # Later in the same bar, 17:57-style low 52058 should be one upgrade, not a third push.
        late = dict(mid)
        late.update({"low": 52058.1, "close": 53007.0, "high": 55992.1, "close_time": 1796291999999})
        self.assertGreaterEqual(
            unidirectional_extreme(late)["amplitude"],
            first["state_update"]["first_amplitude"] + UPGRADE_ATR_MULT * atr14,
        )
        upgrade = evaluate_forming_large_move("BTCUSDT", closed_1h + [late], state=first["state_update"])
        self.assertTrue(upgrade["should_alert"])
        self.assertEqual(upgrade["alert_type"], UPGRADE_ALERT_TYPE)
        third = evaluate_forming_large_move("BTCUSDT", closed_1h + [late], state=upgrade["state_update"])
        self.assertFalse(third["should_alert"])
        self.assertEqual(third["suppress_reason"], "upgrade_already_sent")

        # Once the hour is closed, this path stays silent even with the same extremes.
        closed_bar = dict(late)
        closed_bar["is_closed"] = True
        closed_bar["forming"] = False
        closed_eval = evaluate_forming_large_move("BTCUSDT", closed_1h + [closed_bar], state={})
        self.assertFalse(closed_eval["should_alert"])
        self.assertEqual(closed_eval["suppress_reason"], "bar_already_closed")
        self.assertEqual(ATR_PERIOD, 14)


if __name__ == "__main__":
    unittest.main()
