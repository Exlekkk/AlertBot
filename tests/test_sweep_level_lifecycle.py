"""Liquidity-level lifecycle: touch retirement, rebuild identity, no cross-TF revive."""
from __future__ import annotations

import unittest

from engine.sweep_hunter import _SideMap, attach_path_context, build_sweep_context
from tests.test_liquidity_sweep_source import make_lower_sweep_series


class LevelTouchAndRebuildTests(unittest.TestCase):
    def test_wick_touch_ends_buy_and_sell_side_levels(self):
        uppers = _SideMap(descending=True)
        lowers = _SideMap(descending=False)
        uppers.add(11000.0, 10, tick=0.01, tolerance=0.02)
        lowers.add(9000.0, 10, tick=0.01, tolerance=0.02)
        self.assertEqual(len(uppers.levels), 1)
        self.assertEqual(len(lowers.levels), 1)
        upper_id = uppers.levels[0].level_id
        lower_id = lowers.levels[0].level_id
        # Wick through, close does not reach the level.
        self.assertEqual(uppers.mitigate(11000.0, 20, "wick"), 1)
        self.assertEqual(lowers.mitigate(9000.0, 20, "wick"), 1)
        self.assertEqual(uppers.levels, [])
        self.assertEqual(lowers.levels, [])
        ended_prices = {item.price for item in uppers.ended + lowers.ended}
        self.assertEqual(ended_prices, {11000.0, 9000.0})
        self.assertTrue(all(item.reason == "wick" for item in uppers.ended + lowers.ended))
        active_ids = {lv.level_id for lv in uppers.levels + lowers.levels}
        self.assertNotIn(upper_id, active_ids)
        self.assertNotIn(lower_id, active_ids)
        payload_ended = {item["price"] for item in uppers.ended_payload() + lowers.ended_payload()}
        self.assertEqual(payload_ended, {11000.0, 9000.0})

    def test_close_touch_required_when_reason_is_close(self):
        uppers = _SideMap(descending=True)
        uppers.add(11000.0, 10, tick=0.01, tolerance=0.02)
        # Wick reaches 11000 but close stays below — close-mode does not retire.
        self.assertEqual(uppers.mitigate(10990.0, 20, "close"), 0)
        self.assertEqual(len(uppers.levels), 1)
        self.assertEqual(uppers.mitigate(11000.0, 21, "close"), 1)
        self.assertEqual(uppers.levels, [])
        self.assertEqual(uppers.ended[0].reason, "close")
        self.assertIn(11000.0, {item["price"] for item in uppers.ended_payload()})

    def test_rebuild_at_same_price_gets_new_identity(self):
        lowers = _SideMap(descending=False)
        lowers.add(9800.0, 5, tick=0.01, tolerance=0.02)
        first = lowers.levels[0]
        first_id = first.level_id
        first_birth = first.birth
        lowers.mitigate(9800.0, 12, "wick")
        self.assertEqual(lowers.levels, [])
        lowers.add(9800.0, 30, tick=0.01, tolerance=0.02)
        rebuilt = lowers.levels[0]
        self.assertEqual(rebuilt.price, 9800.0)
        self.assertEqual(rebuilt.birth, 30)
        self.assertNotEqual(rebuilt.level_id, first_id)
        self.assertNotEqual(rebuilt.birth, first_birth)
        ended_ids = {item.level_id for item in lowers.ended}
        self.assertIn(first_id, ended_ids)
        self.assertNotIn(rebuilt.level_id, ended_ids)
        active = lowers.active_payload()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["level_id"], rebuilt.level_id)
        self.assertEqual(active[0]["birth"], 30)

    def test_strength_is_proxy_not_resting_size(self):
        ctx = build_sweep_context(make_lower_sweep_series(), timeframe="1h")
        for lv in list(ctx.get("active_levels") or []):
            self.assertEqual(lv.get("strength_kind"), "candle_proxy_not_resting_size")
            self.assertNotIn("resting_size", lv)
            self.assertNotIn("order_size", lv)


class CrossTimeframeNoReviveTests(unittest.TestCase):
    def test_path_cannot_revive_ended_map_on_either_side(self):
        map_ctx = {
            "timeframe": "1h",
            "swept": False,
            "recent_sweep_valid": False,
            "active_levels": [
                {"price": 9800.0, "side": "sell_side", "strength": 0.8},
                {"price": 11200.0, "side": "buy_side", "strength": 0.7},
            ],
            "ended_levels": [
                {"price": 9800.0, "side": "sell_side", "reason": "wick", "ended_bar": 20, "level_id": "sell_side:9800.0:5"},
                {"price": 11200.0, "side": "buy_side", "reason": "close", "ended_bar": 21, "level_id": "buy_side:11200.0:6"},
            ],
        }
        path_ctx = {
            "timeframe": "15m",
            "side": "sell_side",
            "level": 9800.0,
            "swept": True,
            "reclaim_or_reject": "reclaim",
            "recent_sweep_valid": True,
            "bars_since": 0,
            "layers_swept": 2,
            "strength": 0.9,
        }
        out = attach_path_context(map_ctx, path_ctx)
        self.assertFalse(out["swept"])
        self.assertFalse(out["recent_sweep_valid"])
        active_prices = {round(float(lv["price"]), 2) for lv in out.get("active_levels") or []}
        self.assertNotIn(9800.0, active_prices)
        self.assertNotIn(11200.0, active_prices)
        self.assertEqual(out["path"]["timeframe"], "15m")


if __name__ == "__main__":
    unittest.main()
