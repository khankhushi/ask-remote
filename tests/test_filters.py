import unittest
from unittest import mock

from tests import helpers  # noqa: F401
import daily
import radar


class YearsTest(unittest.TestCase):
    def test_reads_years(self):
        self.assertEqual(radar.required_years("3+ years of experience with React"), 3)
        self.assertEqual(radar.required_years("2-4 years of professional experience"), 2)

    def test_ignores_company_age(self):
        self.assertIsNone(radar.required_years("We were founded 10 years ago."))


class TitleTest(unittest.TestCase):
    def test_example_profile(self):
        self.assertTrue(radar.title_excluded("Frontend Intern"))
        self.assertTrue(radar.title_excluded("Head of Design"))
        self.assertFalse(radar.title_excluded("Senior Frontend Engineer"))


class WorkModeTest(unittest.TestCase):
    def mode(self, loc):
        return daily.work_mode(loc, "", radar.location_fit(loc))

    def test_modes(self):
        self.assertEqual(self.mode("Remote (Portugal)"), "remote")
        self.assertEqual(self.mode("Worldwide"), "remote")
        self.assertEqual(self.mode("Lisbon, Portugal"), "preferred-city")
        self.assertEqual(self.mode("Porto, Portugal"), "home-office")
        self.assertEqual(self.mode("San Francisco, US - Remote"), "remote-locked")
        self.assertEqual(self.mode("Berlin, Germany"), "abroad-office")

    def test_work_rights(self):
        self.assertTrue(
            daily.WORK_AUTH_RE.search("Must be authorized to work in the United States")
        )
        self.assertIsNone(daily.WORK_AUTH_RE.search("We hire remotely across Europe"))


class FullTimeTest(unittest.TestCase):
    def test_off_by_default(self):
        self.assertTrue(daily.full_time_ok("Contract Frontend Developer", ""))

    def test_on(self):
        with mock.patch.dict(daily.FILTERS, {"full_time_only": True}):
            self.assertFalse(daily.full_time_ok("Contract Frontend Developer", ""))
            self.assertFalse(
                daily.full_time_ok("Frontend Developer", "We track time with Hubstaff.")
            )
            self.assertTrue(daily.full_time_ok("Frontend Developer", "A permanent role."))


class PitchOddsTest(unittest.TestCase):
    def test_high(self):
        c = {
            "desc": "We're a distributed team across time zones.",
            "team_size": "25",
            "startup": True,
        }
        self.assertEqual(daily.pitch_odds(c)[0], "high")

    def test_low_when_office_days(self):
        c = {"desc": "You'll work 5 days in the office.", "startup": True}
        self.assertEqual(daily.pitch_odds(c)[0], "low")

    def test_low_when_little_overlap(self):
        c = {"desc": "", "startup": True, "overlap": {"hours": 1}}
        self.assertEqual(daily.pitch_odds(c)[0], "low")


if __name__ == "__main__":
    unittest.main()
