"""Regression coverage for initial long eligibility and no-touch diagnostics."""
from __future__ import annotations

import json
import unittest
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from engine.scanner import AMSTScanner
from engine.trend_messages import should_send_alert_copy
from engine.trial_decision import assess_trial_candidate
from tests.replay_scan_helpers import asof, decide_closed_1h


BEAR_BLOCK = "formal_long_blocked_by_bear_structure"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _base_context():
    return {
        "scores": {"long": 8.0, "short": 1.0},
        "evidence": {"long": ["imbalance_inverted_support:+1.25"], "short": []},
        "chart_framework_active": True,
        "evidence_bundle_keys": ["ifvg", "structure_dow"],
        "structure_dow": {
            "trend": "down",
            "active_short_evidence": True,
            "active_long_evidence": False,
        },
        "h4_direction": "range",
        "h4_raw_direction": "bear",
    }


def _assess(ctx, alert_type="LOWER_KEY_ZONE_RECLAIM"):
    return assess_trial_candidate(
        "long", alert_type, (100.0, 110.0), 98.0,
        {"open": 105.0, "high": 114.0, "low": 99.0, "close": 112.0, "atr": 10.0},
        106.0, "ifvg_zone", "reclaimed_above", ctx,
    )


class FormalLongBearContextTests(unittest.TestCase):
    def test_reclaim_score_preserved_but_initial_formal_denied(self):
        blocked = _assess(_base_context())
        otherwise_same = _assess(dict(_base_context(), h4_raw_direction="neutral"))
        self.assertEqual(blocked["hard_blocks"], [BEAR_BLOCK])
        self.assertFalse(blocked["allow_formal"])
        self.assertTrue(otherwise_same["allow_formal"])
        self.assertEqual(blocked["score"], otherwise_same["score"])
        self.assertEqual(blocked["reasons"], otherwise_same["reasons"])

    def test_explicit_bear_also_blocks_early_promotion_without_changing_threshold(self):
        result = _assess(dict(_base_context(), h4_direction="bear", h4_raw_direction=None), "LOWER_KEY_ZONE_TEST")
        self.assertIn(BEAR_BLOCK, result["hard_blocks"])
        self.assertFalse(result["promote_early"])
        self.assertTrue(_assess(dict(_base_context(), h4_raw_direction="neutral"), "LOWER_KEY_ZONE_TEST")["promote_early"])

    def test_insufficient_conflicting_or_reversal_context_does_not_block(self):
        cases = {
            "only trend": {"structure_dow": {"trend": "down"}},
            "only active short": {"structure_dow": {"trend": "range", "active_short_evidence": True}},
            "active long reversal": {"structure_dow": dict(_base_context()["structure_dow"], active_long_evidence=True)},
            "4H bullish": {"h4_direction": "bull", "h4_raw_direction": "bull"},
            "4H neutral raw": {"h4_raw_direction": "neutral"},
            "4H raw points up": {"h4_raw_direction": "bull"},
            "4H missing": {"h4_direction": None},
            "4H raw missing": {"h4_raw_direction": None},
            "Dow missing": {"structure_dow": None},
            "phase alone": {"h4_raw_direction": "neutral", "market_phase": "rebound_pressure"},
        }
        for name, override in cases.items():
            with self.subTest(name=name):
                assessment = _assess(dict(_base_context(), **override))
                self.assertNotIn(BEAR_BLOCK, assessment["hard_blocks"])
                self.assertTrue(assessment["allow_formal"], assessment)

    def test_existing_parent_confirmation_not_reclassified_by_initial_guard(self):
        result = _assess(_base_context(), "SECONDARY_CONFIRM_LOWER")
        self.assertTrue(result["allow_formal"])
        self.assertNotIn(BEAR_BLOCK, result["hard_blocks"])


class ExchangeCandleRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = json.loads((FIXTURES / "btcusdt_um_2026-12-03_asof_18.json").read_text())
        # Binance USD-M BTCUSDT OHLCV, truncated independently per candle close.
        extension = json.loads((FIXTURES / "btcusdt_um_2026-12-03_18_to_12-04_07.json").read_text())
        # The 18:00 capture ends with a forming 16:00–20:00 4H bar.
        # Replace that snapshot with the final exchange candle from the
        # extension; the as-of filter below still excludes it before 20:00.
        cls.pack = {}
        for iv in ("1h", "4h", "15m"):
            by_open = {bar["open_time"]: bar for bar in base[iv] + extension[iv]}
            cls.pack[iv] = [by_open[t] for t in sorted(by_open)]

    def _windows(self, iso_time):
        cutoff = int(datetime.fromisoformat(iso_time).astimezone(timezone.utc).timestamp() * 1000) - 1
        bars = {iv: asof(self.pack[iv], cutoff, lim) for iv, lim in (("1h", 500), ("4h", 500), ("15m", 600))}
        self.assertEqual(bars["1h"][-1]["close_time"], cutoff)
        self.assertTrue(all(k["close_time"] <= cutoff for rows in bars.values() for k in rows))
        return bars

    def _decide(self, iso_time):
        bars = self._windows(iso_time)
        return decide_closed_1h(
            klines_1h_raw=bars["1h"], klines_4h_raw=bars["4h"],
            klines_15m_raw=bars["15m"], observation_state={},
        )

    def test_4h_capture_is_replaced_and_only_visible_after_its_close(self):
        before = self._windows("2026-12-03T19:00:00+08:00")["4h"]
        after = self._windows("2026-12-03T20:00:00+08:00")["4h"]
        self.assertNotEqual(before[-1]["open_time"], 1796284800000)
        self.assertEqual(after[-1]["open_time"], 1796284800000)
        self.assertEqual(after[-1]["close"], 52491.1)
        self.assertAlmostEqual(after[-1]["volume"], 232811.823)

    def test_midnight_replay_scores_reclaim_but_stays_silent(self):
        d = self._decide("2026-12-04T00:00:00+08:00")
        self.assertEqual(d["direction"], "long")
        self.assertEqual(d["original_alert_type"], "LOWER_KEY_ZONE_RECLAIM")
        self.assertEqual(d["alert_type"], "LOWER_KEY_ZONE_TEST")
        self.assertAlmostEqual(d["trial_score"], 13.15)
        self.assertAlmostEqual(d["trial_zone_chase_atr"], 1.283)
        self.assertIn(BEAR_BLOCK, d["trial_quality_blocks"])
        self.assertFalse(d["should_alert"])
        self.assertFalse(should_send_alert_copy(d))
        self.assertFalse(d["observation_update"].get("pending_confirm"))

    def test_scanner_entry_point_does_not_send_or_record_pending_for_midnight(self):
        bars = self._windows("2026-12-04T00:00:00+08:00")
        # Supply a neutral forming bar so the live scanner still drops the last
        # bar through its normal fetch path; no future prices enter the scan.
        def get_klines(_symbol, interval, limit, *, end_time=None):
            rows = deepcopy(bars[interval])
            if end_time is not None:
                return asof(rows, end_time, limit)
            last = rows[-1]
            start = last["close_time"] + 1
            close = last["close"]
            forming = dict(open_time=start, close_time=start + last["close_time"] - last["open_time"],
                           open=close, high=close, low=close, close=close, volume=0.0)
            return (rows + [forming])[-limit:]

        with ExitStack() as stack:
            def replace(name, **kwargs):
                return stack.enter_context(patch("engine.scanner." + name, **kwargs))
            replace("get_logger", return_value=Mock())
            for state in ("trend", "observation", "large_move"):
                replace("load_" + state + "_state", return_value={})
            write_observation = replace("save_observation_state")
            replace("save_large_move_state")
            send = replace("send_telegram_message")
            scanner = AMSTScanner("BTCUSDT")
            scanner.market_data = Mock()
            scanner.market_data.get_klines.side_effect = get_klines
            scanner.state_store = Mock()
            scanner.state_store.should_send.return_value = True
            scanner.runtime_state = Mock()
            result = scanner.run_once()

        self.assertTrue(result["ok"], result)
        self.assertIn(BEAR_BLOCK, result["summary"]["decision"]["trial_quality_blocks"])
        self.assertEqual(result["sent"], 0)
        send.assert_not_called()
        scanner.state_store.mark_sent.assert_not_called()
        scanner.runtime_state.mark_sent_signal.assert_not_called()
        self.assertTrue(write_observation.called)
        for call in write_observation.call_args_list:
            self.assertFalse(call.args[2].get("pending_confirm"))

    def test_selloff_no_touch_is_diagnosed_not_promoted(self):
        for hour in range(18, 24):
            with self.subTest(hour=hour):
                d = self._decide(f"2026-12-03T{hour:02d}:00:00+08:00")
                self.assertFalse(d["should_alert"])
                self.assertEqual(d["suppress_reason"], "no_key_zone_touch")
                self.assertFalse(should_send_alert_copy(d))
                debug = d["zone_touch_debug"]
                self.assertIsInstance(debug["considered_zones"], list)
                self.assertGreater(debug["touch_padding"], 0)
                self.assertGreater(debug["bar_high"], debug["bar_low"])
                if hour == 18:
                    upper = next(z for z in debug["considered_zones"] if z["source"] == "ifvg_zone")
                    self.assertEqual(upper["side"], "upper")
                    self.assertEqual((upper["low"], upper["high"]), (56477.8, 57711.2))
                    self.assertEqual(debug["bar_high"], 55992.1)
                    self.assertLess(debug["bar_high"] + debug["touch_padding"], upper["low"])

    def test_later_upper_test_is_not_a_formal_short(self):
        d = self._decide("2026-12-04T07:00:00+08:00")
        self.assertEqual(d["alert_type"], "UPPER_KEY_ZONE_TEST")
        self.assertAlmostEqual(d["trial_score"], 7.65)
        self.assertFalse(should_send_alert_copy(d))


if __name__ == "__main__":
    unittest.main()
