import datetime as dt
import unittest

from tests import helpers  # noqa: F401
import pitch

DAY = dt.date(2026, 12, 17)  # winter, so no daylight saving surprises


class OverlapTest(unittest.TestCase):
    def test_lisbon_and_new_york(self):
        hours, start, end = pitch.overlap("America/New_York", "Europe/Lisbon", (8, 20), day=DAY)
        self.assertEqual(hours, 6)
        self.assertEqual(f"{start:%H:%M}", "09:00")

    def test_no_overlap(self):
        hours, start, end = pitch.overlap("America/Los_Angeles", "Asia/Kolkata", (10, 19), day=DAY)
        self.assertEqual(hours, 0)
        self.assertIsNone(start)

    def test_hours_past_midnight(self):
        hours, _, _ = pitch.overlap("America/Los_Angeles", "Asia/Kolkata", (14, 26), day=DAY)
        self.assertEqual(hours, 3.5)

    def test_my_hours_split_at_midnight(self):
        parts = pitch.my_hours_on_their_clock(
            "America/Los_Angeles", "Asia/Kolkata", (10, 19), day=DAY
        )
        self.assertEqual(parts, [(20.5, 24), (0, 5.5)])

    def test_summary(self):
        s = pitch.overlap_summary("New York, NY", "Europe/Lisbon", (8, 20))
        self.assertEqual(s["label"], "Eastern time")
        self.assertIsNone(pitch.overlap_summary("Worldwide", "Europe/Lisbon", (8, 20)))


class GuessTzTest(unittest.TestCase):
    def test_city_beats_country(self):
        self.assertEqual(pitch.guess_tz("San Francisco, US")[0], "America/Los_Angeles")

    def test_country(self):
        self.assertEqual(pitch.guess_tz("Berlin, Germany")[0], "Europe/Berlin")
        self.assertEqual(pitch.guess_tz("Remote (US)")[0], "America/New_York")

    def test_unknown(self):
        self.assertEqual(pitch.guess_tz("Anywhere"), (None, None))


class RemoteIndexTest(unittest.TestCase):
    def test_only_remote_roles_count(self):
        jobs = [
            {"company": "Acme", "title": "Designer", "location": "Remote, Europe", "url": "a"},
            {"company": "Acme", "title": "Engineer", "location": "London", "url": "b"},
            {"company": "Acme", "title": "Designer", "location": "Remote", "url": "c"},
        ]
        idx = pitch.remote_index(jobs, str.lower)
        self.assertEqual([r["title"] for r in idx["acme"]], ["Designer"])


if __name__ == "__main__":
    unittest.main()
