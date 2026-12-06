import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from groupsync import GroupDelay  # noqa: E402


class GroupDelayTest(unittest.TestCase):
    def test_base_delay_when_everyone_is_fine(self):
        g = GroupDelay()
        g.report("a", 3.0, 0)
        self.assertEqual(g.report("b", 3.0, 0), 3.0)

    def test_target_is_the_largest_need(self):
        g = GroupDelay()
        g.report("a", 3.0, 0)
        g.report("b", 6.5, 0)
        self.assertEqual(g.target(0), 6.5)

    def test_hopeless_viewer_is_left_out(self):
        g = GroupDelay(max_delay_s=8)
        g.report("a", 3.5, 0)
        g.report("b", 8.0, 0)
        self.assertEqual(g.target(0), 3.5)
        self.assertEqual(g.excluded(0), ["b"])

    def test_viewer_below_lowest_bitrate_is_left_out_after_a_while(self):
        g = GroupDelay(lowest_kbps=145, hopeless_after_s=5)
        g.report("a", 3.0, 0, tput_kbps=3000)
        g.report("b", 6.0, 0, tput_kbps=100)
        self.assertEqual(g.target(4), 6.0)  # a short dip (e.g. an outage) still counts
        g.report("b", 6.5, 5, tput_kbps=100)
        self.assertEqual(g.target(5), 3.0)
        self.assertEqual(g.excluded(5), ["b"])
        g.report("b", 6.5, 6, tput_kbps=500)  # recovered
        self.assertEqual(g.target(6), 6.5)

    def test_stale_reports_expire(self):
        g = GroupDelay(stale_s=5)
        g.report("a", 7.0, 0)
        g.report("b", 3.0, 10)
        self.assertEqual(g.target(10), 3.0)

    def test_reset(self):
        g = GroupDelay()
        g.report("a", 7.0, 0)
        g.reset()
        self.assertEqual(g.target(0), 3.0)


if __name__ == "__main__":
    unittest.main()
