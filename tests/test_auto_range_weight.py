"""Oscillation-box scores, locations, and hard gates must stay gone."""
from __future__ import annotations

import unittest

from engine.trial_decision import assess_trial_candidate, build_trial_context


def _bar(o, h, l, c, atr=20.0, vol=100.0, ts=0):
    return {
        "open": float(o),
        "high": float(h),
        "low": float(l),
        "close": float(c),
        "atr": float(atr),
        "volume": float(vol),
        "open_time": ts,
    }


def _flat_bars(n=50, base=10000.0):
    return [_bar(base, base + 10, base - 10, base, ts=i * 3600000) for i in range(n)]


class OscillationBoxGateRemovalTests(unittest.TestCase):
    def test_chart_framework_active_ignores_auto_range_payload(self):
        trial = build_trial_context(
            _flat_bars(),
            {"text": "neutral", "h4_direction": "neutral"},
            {},
            {"fibonacci": {}},
            {},
            {"price_impulse": 0.0},
            evidence_bundle={"auto_range": {"last_event": "breakout_up", "pending_break": None}},
            range_lock={"active": True, "accepted_breakout": "up", "box_low": 9900.0, "box_high": 10100.0},
        )
        self.assertFalse(trial["chart_framework_active"])

    def test_removed_hard_gates_do_not_fire(self):
        trial = build_trial_context(
            _flat_bars(),
            {"text": "neutral", "h4_direction": "neutral"},
            {},
            {"fibonacci": {}},
            {},
            {"price_impulse": 0.0},
            range_lock={"active": True, "box_low": 9900.0, "box_high": 10100.0, "accepted_breakout": "none"},
        )
        trial["scores"] = {"long": 10.0, "short": 1.0}
        trial["box_position"] = "upper_edge"
        trial["range_active"] = True
        trial["chart_framework_active"] = False
        result = assess_trial_candidate(
            "long",
            "WATCH",
            (9990.0, 10010.0),
            9980.0,
            {"open": 10000.0, "high": 10020.0, "low": 9995.0, "close": 10000.0, "atr": 20.0},
            10000.0,
            "range_box",
            "inside",
            trial,
            current_bar=20,
        )
        self.assertNotIn("wrong_range_edge", result["hard_blocks"])
        self.assertNotIn("poor_range_reward_risk", result["hard_blocks"])
        self.assertEqual(result["minimum_score"], 7.0)


if __name__ == "__main__":
    unittest.main()
