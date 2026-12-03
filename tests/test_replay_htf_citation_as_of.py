"""History/replay must not cite a later-confirmed higher-timeframe zone."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from engine.ifvg import build_ifvg_context, supply_demand_zones
from engine.scanner import AMSTScanner


def _ms(hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 11, 30, hour, minute, tzinfo=timezone.utc).timestamp() * 1000)


# Isomorphic fixture clocks (UTC labels): 1H opens at 10:00 and confirms at 11:00;
# 15m observation is taken at 10:15.
OPEN_1000 = _ms(10, 0)
EVENT_1015 = _ms(10, 15)
CONFIRM_1100 = _ms(11, 0)
HOUR_MS = 3_600_000
M15_MS = 900_000


def _bar(o, h, l, c, *, open_time, close_time, vol=100.0):
    return {
        "open": float(o),
        "high": float(h),
        "low": float(l),
        "close": float(c),
        "volume": float(vol),
        "open_time": int(open_time),
        "close_time": int(close_time),
        "atr": 50.0,
    }


def _flat_1h(n: int, base: float = 10000.0, last_close_time: int = OPEN_1000 - HOUR_MS):
    """n closed 1H bars ending at last_close_time."""
    bars = []
    for i in range(n):
        close_t = last_close_time - (n - 1 - i) * HOUR_MS
        open_t = close_t - HOUR_MS
        bars.append(_bar(base, base + 4, base - 4, base, open_time=open_t, close_time=close_t))
    return bars


def _flat_15m(n: int, base: float = 10000.0, last_close_time: int = EVENT_1015):
    bars = []
    for i in range(n):
        close_t = last_close_time - (n - 1 - i) * M15_MS
        open_t = close_t - M15_MS
        bars.append(_bar(base, base + 2, base - 2, base, open_time=open_t, close_time=close_t))
    return bars


def build_history_with_1100_confirmation():
    """Unfilled gap exists after the 10:00 close; inversion confirms at 11:00."""
    # 40 quiet bars, last one closes at 07:00.
    bars = _flat_1h(40, base=10000.0, last_close_time=_ms(7, 0))
    # Gap legs: 07:00-08:00, 08:00-09:00, 09:00-10:00 (gap confirmed at 10:00).
    bars.append(_bar(10000, 10020, 9990, 10010, open_time=_ms(7, 0), close_time=_ms(8, 0)))
    bars.append(_bar(10010, 10030, 10000, 10020, open_time=_ms(8, 0), close_time=_ms(9, 0)))
    bars.append(_bar(10100, 10140, 10090, 10120, open_time=_ms(9, 0), close_time=OPEN_1000))
    # 10:00-11:00 closes through the far side; inversion is confirmed only now.
    bars.append(_bar(10050, 10060, 9990, 9980, open_time=OPEN_1000, close_time=CONFIRM_1100))
    # Later already-closed bar stays below the zone so inversion remains live.
    bars.append(_bar(9970, 9990, 9960, 9975, open_time=CONFIRM_1100, close_time=_ms(12, 0)))
    return bars


class ReplayAsOfLookAheadTests(unittest.TestCase):
    def setUp(self):
        self.klines_1h = build_history_with_1100_confirmation()
        self.klines_15m = _flat_15m(16, base=10000.0, last_close_time=EVENT_1015)
        # Keep a later 15m bar in the supplied history so replay must ignore it too.
        self.klines_15m.append(
            _bar(9980, 9990, 9970, 9975, open_time=CONFIRM_1100, close_time=_ms(11, 15))
        )
        self.scanner = AMSTScanner.__new__(AMSTScanner)

    def _replay(self, event_times):
        return self.scanner.replay_ltf_zone_citations(
            self.klines_1h,
            self.klines_15m,
            event_times=event_times,
        )

    def test_1015_observation_does_not_cite_zone_confirmed_at_1100(self):
        # Naive full-history context (what a replay leak looks like).
        naive = build_ifvg_context(self.klines_1h, timeframe="1h", close_status="closed")
        naive_supply, _naive_demand = supply_demand_zones(naive)
        self.assertTrue(naive_supply, "fixture must produce an inverted zone on the full history")
        naive_band = naive_supply[0]

        first = self._replay([EVENT_1015])
        self.assertEqual(len(first), 1)
        snap = first[0]

        # Event trigger time is the 10:15 observation; source bar confirms at 11:00.
        self.assertEqual(snap["ltf_event_time"], EVENT_1015)
        confirm_bar = next(b for b in self.klines_1h if b["open_time"] == OPEN_1000)
        self.assertEqual(confirm_bar["close_time"], CONFIRM_1100)
        self.assertGreater(confirm_bar["close_time"], snap["ltf_event_time"])
        # As-of source close is the last 1H already closed by 10:15 (the 10:00 close).
        self.assertEqual(snap["source_close_time"], OPEN_1000)
        self.assertLessEqual(snap["source_close_time"], snap["ltf_event_time"])
        self.assertLess(snap["source_close_time"], CONFIRM_1100)
        self.assertEqual(snap["source_close_status"], "closed")
        self.assertEqual(snap["zone_source_tf"], "1h")
        self.assertNotEqual(snap["zone_source_tf"], "15m")
        self.assertEqual(snap["structure_15m"]["zone_source_tf"], "1h")
        self.assertEqual(snap["structure_15m_demand"]["zone_source_tf"], "1h")

        # Cross-timeframe citation: inverted bands confirmed at 11:00 must be absent.
        self.assertEqual(snap["supply_zones"], [])
        self.assertEqual(snap["demand_zones"], [])
        inverted = [z for z in (snap["ifvg"] or {}).get("zones") or [] if z.get("inverted")]
        self.assertFalse(inverted)
        self.assertNotIn(naive_band, snap["supply_zones"])

        # After the source bar confirms, the same history may cite the zone.
        later = self._replay([CONFIRM_1100])[0]
        self.assertEqual(later["ltf_event_time"], CONFIRM_1100)
        self.assertEqual(later["source_close_time"], CONFIRM_1100)
        self.assertTrue(later["supply_zones"])
        self.assertIn(naive_band, later["supply_zones"])
        later_inverted = [z for z in (later["ifvg"] or {}).get("zones") or [] if z.get("inverted")]
        self.assertTrue(later_inverted)

    def test_same_history_replay_is_repeatable_and_has_no_lookahead(self):
        event_times = [EVENT_1015, CONFIRM_1100, _ms(12, 0)]
        first = self._replay(event_times)
        second = self._replay(event_times)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 3)

        early, confirmed, after = first
        self.assertEqual(early["ltf_event_time"], EVENT_1015)
        self.assertEqual(early["supply_zones"], [])
        self.assertFalse([z for z in (early["ifvg"] or {}).get("zones") or [] if z.get("inverted")])

        self.assertEqual(confirmed["ltf_event_time"], CONFIRM_1100)
        self.assertTrue(confirmed["supply_zones"])
        self.assertEqual(after["supply_zones"], confirmed["supply_zones"])

        # No snapshot taken before the 11:00 confirmation may carry inverted bands
        # or a source close after its own event time.
        for snap in first:
            self.assertLessEqual(snap["source_close_time"], snap["ltf_event_time"])
            if snap["ltf_event_time"] < CONFIRM_1100:
                self.assertEqual(snap["supply_zones"], [])
                self.assertEqual(snap["demand_zones"], [])
                self.assertFalse(
                    [z for z in (snap["ifvg"] or {}).get("zones") or [] if z.get("inverted")]
                )


if __name__ == "__main__":
    unittest.main()
