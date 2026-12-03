"""Sidecar observation-time tags and independent event log/replay."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.event_sidecar import replay_events, write_event
from engine.event_time import (
    IN_WINDOW,
    NY_TZ,
    OUT_WINDOW,
    SHANGHAI_TZ,
    UNKNOWN_TIME,
    in_configured_ny_window,
    stamp_observation,
    tag_confirmed,
    tag_forming,
)
from engine.trial_decision import in_ny_1h_close_window


def _ms(dt: datetime) -> int:
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def _bar(close_dt: datetime) -> dict:
    return {"close_time": _ms(close_dt)}


class WindowBoundaryTests(unittest.TestCase):
    def test_boundary_is_start_exclusive_end_inclusive(self):
        # Civil times are in America/New_York; formal close-window and sidecar share bounds.
        cases = [
            (datetime(2026, 1, 15, 4, 0, tzinfo=NY_TZ), True),
            (datetime(2026, 1, 15, 11, 0, tzinfo=NY_TZ), True),
            (datetime(2026, 1, 15, 15, 0, tzinfo=NY_TZ), True),
            (datetime(2026, 1, 15, 3, 0, tzinfo=NY_TZ), False),
            (datetime(2026, 1, 15, 10, 0, tzinfo=NY_TZ), False),
            (datetime(2026, 1, 15, 14, 0, tzinfo=NY_TZ), False),
            (datetime(2026, 1, 15, 3, 0, 1, tzinfo=NY_TZ), True),
        ]
        for dt, expected in cases:
            self.assertEqual(in_configured_ny_window(dt), expected, dt)
            self.assertEqual(in_ny_1h_close_window(_bar(dt)), expected, dt)

    def test_edt_and_est_use_iana_zone(self):
        # Same UTC clock, different New York civil time across the DST shift.
        january_utc = datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc)  # 11:00 EST
        july_utc = datetime(2026, 7, 15, 16, 0, tzinfo=timezone.utc)  # 12:00 EDT
        self.assertFalse(january_utc.astimezone(NY_TZ).dst())
        self.assertTrue(july_utc.astimezone(NY_TZ).dst())
        self.assertTrue(in_configured_ny_window(january_utc))
        self.assertFalse(in_configured_ny_window(july_utc))
        self.assertTrue(in_ny_1h_close_window(_bar(january_utc)))
        self.assertFalse(in_ny_1h_close_window(_bar(july_utc)))

        jan_tag = stamp_observation(observed_at_utc=january_utc)
        jul_tag = stamp_observation(observed_at_utc=july_utc)
        self.assertFalse(jan_tag["ny_dst"])
        self.assertTrue(jul_tag["ny_dst"])
        self.assertEqual(jan_tag["window_tag"], IN_WINDOW)
        self.assertEqual(jul_tag["window_tag"], OUT_WINDOW)

    def test_shanghai_keeps_calendar_date_on_day_cross(self):
        # New York late afternoon is already the next calendar date in Shanghai.
        ny = datetime(2026, 1, 15, 15, 0, tzinfo=NY_TZ)
        stamp = stamp_observation(observed_at_utc=ny)
        shanghai = ny.astimezone(SHANGHAI_TZ)
        self.assertEqual(shanghai.date().isoformat(), "2026-01-16")
        self.assertTrue(stamp["shanghai"].startswith("2026-01-16 "))
        self.assertIn("2026-01-16", stamp["shanghai"])
        self.assertNotEqual(stamp["shanghai"][:10], stamp["ny"][:10])


class ObservationTagTests(unittest.TestCase):
    def test_forming_uses_detected_at_not_bar_open(self):
        open_dt = datetime(2026, 1, 15, 10, 0, tzinfo=NY_TZ)  # start bound, not in window
        detected = datetime(2026, 1, 15, 10, 30, tzinfo=NY_TZ)
        tag = tag_forming(detected_at_utc=detected)
        self.assertEqual(tag["phase"], "forming")
        self.assertEqual(tag["window_tag"], IN_WINDOW)
        self.assertNotEqual(tag["window_tag"], window_tag_for_open := (
            IN_WINDOW if in_configured_ny_window(open_dt) else OUT_WINDOW
        ))
        self.assertEqual(window_tag_for_open, OUT_WINDOW)
        self.assertTrue(tag["shanghai"].startswith("2026-01-16 ") or tag["shanghai"].startswith("2026-01-15 "))

    def test_confirmed_keeps_origin_tag(self):
        origin = tag_forming(detected_at_utc=datetime(2026, 1, 15, 10, 30, tzinfo=NY_TZ))
        confirmed_at = datetime(2026, 1, 15, 11, 5, tzinfo=NY_TZ)  # outside the end bound
        confirmed = tag_confirmed(confirmed_at_utc=confirmed_at, origin=origin)
        self.assertEqual(confirmed["phase"], "confirmed")
        self.assertEqual(confirmed["window_tag"], OUT_WINDOW)
        self.assertEqual(confirmed["origin_window_tag"], origin["window_tag"])
        self.assertEqual(confirmed["origin_window_tag"], IN_WINDOW)
        self.assertEqual(confirmed["origin_observed_at_utc"], origin["origin_observed_at_utc"])
        # Origin fields stay intact when called again with a later stamp.
        later = tag_confirmed(confirmed_at_utc=datetime(2026, 1, 15, 16, 0, tzinfo=NY_TZ), origin=confirmed)
        self.assertEqual(later["origin_window_tag"], IN_WINDOW)
        self.assertEqual(later["origin_observed_at_utc"], origin["origin_observed_at_utc"])

    def test_missing_observation_is_unknown_and_not_invented(self):
        stamp = stamp_observation(observed_at_utc=None)
        self.assertEqual(stamp["time_status"], UNKNOWN_TIME)
        self.assertIsNone(stamp["utc"])
        self.assertIsNone(stamp["ny"])
        self.assertIsNone(stamp["shanghai"])
        self.assertEqual(stamp["window_tag"], UNKNOWN_TIME)
        bar_index = stamp_observation(observed_at_utc=42)
        self.assertEqual(bar_index["time_status"], UNKNOWN_TIME)

    def test_sidecar_log_default_off_and_replay(self):
        record = {"kind": "volume_evidence", "external_send": False, "time": tag_forming(detected_at_utc=datetime(2026, 1, 15, 11, 0, tzinfo=NY_TZ))}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            self.assertFalse(write_event(record, path=path, enabled=False))
            self.assertFalse(path.exists())
            self.assertTrue(write_event(record, path=path, enabled=True))
            rows = replay_events(path)
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["external_send"])
            self.assertEqual(rows[0]["channel"], "sidecar")


if __name__ == "__main__":
    unittest.main()
