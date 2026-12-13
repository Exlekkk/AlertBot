"""Exercise the formal scanner with exchange bars and isolated delivery/state."""
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from engine.framework import build_htf_bias_context
from engine.indicators import enrich_klines
from engine.key_zones import _independent_after_chase
from engine.trial_decision import assess_trial_candidate
from engine.market_data import BinanceMarketDataClient
from engine.scanner import AMSTScanner
from engine.trend_snapshot import load_observation_state, save_observation_state
from services.telegram import TelegramSendError
from tests.replay_scan_helpers import asof
from tests.test_liquidity_sweep_source import make_lower_sweep_series


FIXTURES = Path(__file__).parent / "fixtures"


def cutoff(when):
    return int(datetime.fromisoformat("2026-" + when + "+08:00").timestamp() * 1000) - 1


class BackgroundTests(unittest.TestCase):
    def test_four_hour_sweeps_need_agreement_with_fibonacci(self):
        lower = make_lower_sweep_series()
        upper = [dict(k, open=20000-k["open"], close=20000-k["close"],
                      low=20000-k["high"], high=20000-k["low"]) for k in lower]
        for rows, side, opposing in ((lower, "bull", "bear"), (upper, "bear", "bull")):
            with self.subTest(side=side):
                for i, k in enumerate(rows):
                    k.update(open_time=i*14400000, close_time=(i+1)*14400000-1)
                bars = enrich_klines(rows)
                aligned = build_htf_bias_context(bars, chart={"fibonacci": {"trend": side}})
                self.assertEqual(aligned["h4_direction"], side)
                self.assertEqual(aligned["bias_scores"][side], 3.0)
                conflict = build_htf_bias_context(bars, chart={"fibonacci": {"trend": opposing}})
                self.assertEqual(conflict["h4_direction"], "range")
                self.assertEqual(conflict["relation"], "neutral")

    def test_lower_timeframe_cannot_supply_four_hour_vote(self):
        lower = dict(timeframe="15m", swept=True, recent_sweep_valid=True,
                     side="sell_side", reclaim_or_reject="reclaim")
        ctx = build_htf_bias_context(make_lower_sweep_series(only_one_level=True),
                                     liquidity={"sweep_hunter": lower},
                                     chart={"fibonacci": {"trend": "bull"}})
        self.assertEqual(ctx["h4_direction"], "range")
        self.assertEqual(ctx["bias_evidence"], ["fibonacci_bull"])

    def test_end_time_is_optional_and_does_not_change_live_requests(self):
        client = BinanceMarketDataClient()
        with patch("engine.market_data.requests") as requests:
            requests.get.return_value.json.return_value = []
            client.get_klines("BTCUSDT", "15m", end_time=12345)
            self.assertEqual(requests.get.call_args.kwargs["params"]["endTime"], 12345)
            client.get_klines("BTCUSDT", "1h")
            self.assertNotIn("endTime", requests.get.call_args.kwargs["params"])


class FormalHourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = json.loads((FIXTURES / "btcusdt_um_2026-12-03_asof_18.json").read_text())

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch("engine.trend_snapshot.STATE_FILE", Path(tmp) / "state.json"))
        stack.enter_context(patch("engine.scanner.get_logger", return_value=Mock()))
        stack.enter_context(patch("services.ops_status.notify_backend_error"))
        self.send = stack.enter_context(patch("engine.scanner.send_telegram_message"))
        self.scanner = AMSTScanner("BTCUSDT")
        self.scanner.market_data = Mock()
        self.scanner.runtime_state = Mock()
        self.scanner.state_store = Mock()
        self.scanner.state_store.should_send.return_value = True

    def scan(self, when, *, wick=False, leak=False):
        t = cutoff(when)
        hour = asof(self.bars["1h"], t, 1)[-1]["close_time"]
        requests = []

        def market(symbol, interval, limit, *, end_time=None):
            requests.append((interval, end_time))
            if interval == "1h":
                rows = asof(self.bars[interval], t, limit - 1)
                c = rows[-1]["close"]
                return rows + [dict(open_time=hour+1, close_time=hour+3600000, volume=0,
                                    open=c, close=c, low=c-5000 if wick else c, high=c)]
            rows = asof(self.bars[interval], hour, limit)
            if leak:
                rows.append(dict(rows[-1], close_time=hour+1, high=999999, close=999999))
            return rows

        self.scanner.market_data.get_klines.side_effect = market
        result = self.scanner.run_once()
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(requests, [("1h", None), ("4h", hour), ("15m", hour), ("1h", None)])
        d = result["summary"]["decision"]
        self.assertEqual(d["formal_close_time"], hour)
        self.assertEqual(d["evidence_close_times"]["15m"], hour)
        self.assertLessEqual(d["evidence_close_times"]["4h"], hour)
        return result["summary"]

    def test_later_closes_cannot_rewrite_the_hour_and_live_wick_still_alerts(self):
        first = self.scan("11-30 06:00")["decision"]
        self.assertEqual(first["trial_score"], 7.45)
        for minute in ("15", "30", "45"):
            result = self.scan("11-30 06:" + minute, wick=True, leak=True)
            d = result["decision"]
            self.assertEqual(d["evidence"], first["evidence"])
            self.assertEqual(d["trial_score"], first["trial_score"])
            self.assertEqual(d["trial_quality_blocks"], first["trial_quality_blocks"])
            self.assertFalse(d["should_alert"])
            self.assertFalse(result["large_move"]["is_formal"])
            self.assertEqual(result["sent"], int(minute == "15"))
        self.send.assert_called_once()
        self.assertEqual(self.scan("11-30 07:00")["decision"]["formal_close_time"], cutoff("11-30 07:00"))

    def seed_pending(self):
        seed = json.loads((FIXTURES / "obs_after_13_00.json").read_text())
        save_observation_state("BTCUSDT", "1h", seed)
        self.assertEqual(self.scan("12-03 14:00")["sent"], 1)
        wait = self.scan("12-03 15:00")
        self.assertEqual(wait["sent"], 0)
        self.assertEqual(wait["decision"]["suppress_reason"], "secondary_no_valid_push")
        self.assertTrue(load_observation_state("BTCUSDT")["pending_confirm"])
        self.send.reset_mock()
        self.scanner.state_store.mark_sent.reset_mock()

    def test_new_zone_can_replace_chased_parent_without_a_repeat(self):
        self.seed_pending()
        result = self.scan("12-03 16:00")
        self.assertEqual(result["sent"], 1)
        self.assertEqual(result["decision"]["trial_score"], 12.0)
        self.assertEqual(result["decision"]["zone"], (56477.8, 57711.2))
        self.assertEqual(load_observation_state("BTCUSDT")["pending_zone_low"], 56477.8)
        for later in ("16:15", "16:45", "17:00"):
            self.assertEqual(self.scan("12-03 " + later)["sent"], 0)
        self.send.assert_called_once()

    def test_failed_replacement_can_retry_without_phantom_pending_or_cooldown(self):
        self.seed_pending()
        self.send.side_effect = TelegramSendError("test failure")
        self.assertEqual(self.scan("12-03 16:00")["sent"], 0)
        released = load_observation_state("BTCUSDT")
        self.assertFalse(released["pending_confirm"])
        self.assertEqual(released["last_formal_box_low"], 58367.0)
        self.scanner.state_store.mark_sent.assert_not_called()
        self.send.side_effect = None
        self.assertEqual(self.scan("12-03 16:15")["sent"], 1)
        self.assertTrue(load_observation_state("BTCUSDT")["pending_confirm"])

    def test_delivery_dedupe_keeps_parent_retired(self):
        self.seed_pending()
        self.scanner.state_store.should_send.return_value = False
        self.assertEqual(self.scan("12-03 16:00")["sent"], 0)
        self.assertFalse(load_observation_state("BTCUSDT")["pending_confirm"])
        self.send.assert_not_called()
        self.scanner.state_store.mark_sent.assert_not_called()

    def test_new_location_still_needs_formal_eligibility(self):
        self.seed_pending()

        def block_initial(*args, **kwargs):
            result = assess_trial_candidate(*args, **kwargs)
            if not args[1].startswith("SECONDARY_"):
                result.update(allow_formal=False, promote_early=False, hard_blocks=["opposite_structure_dominates"])
            return result

        with patch("engine.key_zones.assess_trial_candidate", side_effect=block_initial) as check:
            result = self.scan("12-03 16:00")
        self.assertEqual(check.call_count, 2)
        self.assertEqual(result["sent"], 0)
        self.assertFalse(load_observation_state("BTCUSDT")["pending_confirm"])
        self.assertEqual(load_observation_state("BTCUSDT")["last_formal_box_low"], 58367.0)
        self.send.assert_not_called()

    def test_overlap_boundary_and_other_rejections_cannot_reopen(self):
        state = {"last_pending_reject_reason": "secondary_revalidation_secondary_already_chased",
                 "last_pending_reject_zone": [100, 110]}
        for zone, expected in (((100, 110), False), ((104, 114), False), ((104.1, 114.1), True),
                               ((102, 104), False), ((120, 130), True), ((111, 111), False)):
            self.assertEqual(_independent_after_chase(state, dict(zone=zone, source="ifvg_zone")), expected)
        self.assertFalse(_independent_after_chase(state, dict(zone=(120, 130), source="fvg_zone")))
        state["last_pending_reject_reason"] = "secondary_upper_invalidated"
        self.assertFalse(_independent_after_chase(state, dict(zone=(120, 130), source="poc_zone")))
