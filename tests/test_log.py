import unittest

from tests import helpers  # noqa: F401
import daily


def app(channel, status):
    return {"company": "x", "role": "y", "type": "Frontend", "channel": channel, "status": status}


class ScoreboardTest(unittest.TestCase):
    def test_verdict_names_the_better_channel(self):
        apps = [app("portal", "no response")] * 4 + [app("founder DM", "replied")] * 2
        apps += [app("founder DM", "no response")]
        table, verdict = daily.channel_scoreboard(apps)
        self.assertIn("founder DM", verdict)
        self.assertIn("67%", verdict)

    def test_needs_enough_data(self):
        _, verdict = daily.channel_scoreboard([app("portal", "applied")])
        self.assertIn("at least 3", verdict)


if __name__ == "__main__":
    unittest.main()
