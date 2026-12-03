"""Oscillation-box detector is no longer imported, scored, or mapped into range_lock."""
from __future__ import annotations

import importlib
import unittest

from engine.range_lock import attach_range_lock_fields, build_range_lock_context
from engine.trial_decision import build_trial_context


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


class OscillationBoxRemovedTests(unittest.TestCase):
    def test_auto_range_module_is_gone(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("engine.auto_range")

    def test_range_lock_has_no_auto_range_payload(self):
        ctx = build_range_lock_context(_flat_bars(), {}, {}, {}, {}, {})
        self.assertNotIn("auto_range", ctx)
        self.assertFalse(ctx.get("active"))
        self.assertEqual(ctx.get("accepted_breakout"), "none")
        self.assertEqual(ctx.get("cluster"), "")
        attached = attach_range_lock_fields({"should_alert": False}, ctx)
        self.assertFalse(attached.get("range_lock_active"))
        self.assertNotIn("auto_range_state", attached)
        self.assertNotIn("auto_range_last_event", attached)

    def test_stale_auto_range_payload_is_not_scored(self):
        ctx = build_trial_context(
            _flat_bars(),
            {"text": "4H 震荡", "h4_direction": "neutral"},
            {},
            {},
            {},
            {"price_impulse": 0.0},
            evidence_bundle={
                "auto_range": {
                    "last_event": "deviation_down",
                    "pending_break": None,
                    "state": "live",
                    "low": 9900.0,
                    "high": 10100.0,
                }
            },
            range_lock={
                "active": True,
                "box_low": 9900.0,
                "box_high": 10100.0,
                "auto_range": {"last_event": "breakout_up", "pending_break": None},
            },
        )
        blob = " ".join(ctx["evidence"]["long"] + ctx["evidence"]["short"])
        self.assertNotIn("range_reclaim", blob)
        self.assertNotIn("range_breakout", blob)
        self.assertNotIn("range_lower_location", blob)
        self.assertNotIn("range_upper_location", blob)
        self.assertNotIn("range_middle", blob)
        self.assertNotIn("auto_range", ctx.get("evidence_bundle_keys", []))
        self.assertFalse(ctx.get("chart_framework_active"))


if __name__ == "__main__":
    unittest.main()
