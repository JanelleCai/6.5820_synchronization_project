"""Unit tests for server/sync.py.  Run: python -m unittest discover tests"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from sync import DEFAULT_START_DELAY_S as SD, Report, StreamClock, SyncController, clock_sample, parse_report  # noqa: E402

START = 1000.0       # server time of POST /start
SKEW = 5.0           # client clock = server clock - SKEW  (theta = +5 s)
CHUNK = 100_000      # bytes per chunk


def clock(n=30):
    return StreamClock(START, 1.0, 1, n, 3.0, (CHUNK,) * n)


def report(seq, playhead, buffer, server_now, playing=True, **prev):
    return Report(seq=seq, playhead=playhead, playing=playing, buffer=buffer,
                  client_ts=server_now - SKEW, **prev)


class ClockTest(unittest.TestCase):
    def test_symmetric_delay_gives_exact_offset(self):
        # 10 ms each way, 50 ms server hold; client clock 5 s behind.
        t1 = 100.0 - SKEW
        t2 = 100.010
        t3 = 100.060
        t4 = 100.070 - SKEW
        theta, rtt = clock_sample(t1, t2, t3, t4)
        self.assertAlmostEqual(theta, SKEW)
        self.assertAlmostEqual(rtt, 0.020)

    def test_parse_report_ms_to_s(self):
        r = parse_report({"x-seq": "3", "x-playhead": "12.5", "x-playing": "1", "x-buffer": "1.25",
                          "x-client-ts": "2000", "x-prev-seq": "2", "x-prev-resp-end": "1500"})
        self.assertEqual((r.seq, r.playing, r.prev_seq), (3, True, 2))
        self.assertAlmostEqual(r.client_ts, 2.0)
        self.assertAlmostEqual(r.prev_resp_end, 1.5)
        self.assertIsNone(r.prev_resp_start)


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.c = clock()
        self.sync = SyncController()

    def exchange(self, seq, now, playhead, buffer, download_s, playing=True, hold=0.0):
        """One request/response with a known download time; returns the decision."""
        st = self.sync.clients.get("A")
        prev = {}
        if st and st.sent:
            (pseq, sent), = st.sent.items()
            # Client got first byte 10 ms after server_ts, last byte download_s after it.
            prev = dict(prev_seq=pseq, prev_client_ts=sent.arrival - 0.010 - SKEW,
                        prev_resp_start=sent.server_ts + 0.010 - SKEW,
                        prev_resp_end=sent.server_ts + download_s - SKEW, prev_bytes=CHUNK)
        self.sync.on_request("A", report(seq, playhead, buffer, now - 0.010, playing, **prev), now)
        d = self.sync.choose("A", now, self.c)
        self.sync.commit("A", seq, d, now, now + hold, now + hold, CHUNK, self.c)
        return d

    def test_offset_and_download_measured_with_skew(self):
        self.exchange(1, START + 10, 6.0, 1.0, 0.5)
        self.exchange(2, START + 11, 7.0, 1.0, 0.5)
        st = self.sync.clients["A"]
        self.assertAlmostEqual(st.theta, SKEW, places=6)
        self.assertAlmostEqual(st.rtt, 0.020, places=6)
        self.assertAlmostEqual(st.first_byte_delay, 0.010, places=6)
        self.assertAlmostEqual(st.throughput, CHUNK / 0.490, places=3)
        self.assertAlmostEqual(st.history[0]["measured_download_s"], 0.5, places=4)

    def test_playhead_extrapolation(self):
        self.sync.on_request("A", report(1, 10.0, 1.0, START + 20), START + 20)
        st = self.sync.clients["A"]
        self.assertAlmostEqual(st.playhead_at(START + 20.5), 10.5)
        self.assertAlmostEqual(st.playhead_at(START + 25), 11.0)  # capped at the end of the buffer
        self.sync.on_request("A", report(2, 10.0, 1.0, START + 20, playing=False), START + 20)
        self.assertAlmostEqual(st.playhead_at(START + 20.5), 10.0)

    def test_startup_targets_group_point_at_arrival(self):
        now = START + 10.0  # group point = 7.0
        d = self.exchange(1, now, 0.0, 0.0, 0.2, playing=False)
        self.assertEqual(d.chunk, 8)  # media 7.x
        expected = 7.0 + d.predicted_download + SD  # plays once it arrives + restart delay
        self.assertAlmostEqual(d.play_from, expected, places=6)
        self.assertLessEqual(d.wait_until, now)

    def test_in_sync_viewer_gets_next_chunk_no_skip(self):
        now = START + 10.0
        self.exchange(1, now, 0.0, 0.0, 0.1, playing=False)
        st = self.sync.clients["A"]
        st.last_chunk = 8                       # it holds [7, 8), playing exactly at the group point
        d = self.exchange(2, now + 0.5, 7.5, 0.5, 0.1)
        self.assertEqual(d.chunk, 9)
        self.assertAlmostEqual(d.play_from, 8.0)
        self.assertEqual(d.skipped, 0.0)
        self.assertLessEqual(d.wait_until, now + 0.5)

    def test_behind_viewer_skips_to_group_point_at_play_time(self):
        now = START + 15.0                      # group point 12
        self.exchange(1, now - 5, 0.0, 0.0, 0.1, playing=False)
        st = self.sync.clients["A"]
        st.last_chunk = 6                       # has up to 6.0, playing 5.5: ~6.5 s behind
        d = self.exchange(2, now, 5.5, 0.5, 0.1)
        buffer_left = 6.0 - st.playhead_at(now)  # report is 10 ms old
        t_play = now + max(d.predicted_download, buffer_left) + SD  # jump at end of buffer
        target = self.c.group_point(t_play)
        self.assertEqual(d.chunk, self.c.chunk_at(target))
        self.assertAlmostEqual(d.play_from, target, places=6)
        self.assertAlmostEqual(d.skipped, target - 6.0, places=6)
        self.assertGreater(d.lag, 6.0)

    def test_ahead_viewer_is_held(self):
        now = START + 10.0                      # group point 7
        self.exchange(1, now, 0.0, 0.0, 0.1, playing=False)
        st = self.sync.clients["A"]
        st.last_chunk = 10                      # has up to 10.0, playing at 9.0: 2 s ahead
        d = self.exchange(2, now + 0.01, 9.0, 1.0, 0.1)
        self.assertEqual(d.chunk, 11)
        # Released so it arrives no earlier than when the group reaches 10.0 (and it's live).
        plays_at = d.wait_until + d.predicted_download + SD  # buffer ran out: restart after arrival
        self.assertAlmostEqual(plays_at, self.c.time_of_group_point(10.0), places=6)
        self.assertGreaterEqual(d.wait_until, self.c.available_at(11))

    def test_start_delay_measured(self):
        r = report(1, 0.0, 0.0, START + 10, playing=False)
        r.start_delay = 0.2
        self.sync.on_request("A", r, START + 10)
        self.assertAlmostEqual(self.sync.clients["A"].start_delay, 0.7 * SD + 0.3 * 0.2)

    def test_target_clamped_to_end_and_stream_end(self):
        now = START + 100.0                     # long after the end: clamp to the last chunk
        d = self.exchange(1, now, 0.0, 0.0, 0.1, playing=False)
        self.assertEqual(d.chunk, 30)
        self.assertLess(d.play_from, 30.0)
        d = self.exchange(2, now + 1, 29.5, 0.5, 0.1)
        self.assertIsNone(d.chunk)

    def test_group_point_keeps_moving_after_live_edge_ends(self):
        # Live edge stops at 30 s at START+30, but the group is still playing 27..30 after that.
        self.assertAlmostEqual(self.c.group_point(START + 31.5), 28.5)
        self.assertAlmostEqual(self.c.group_point(START + 40), 30.0)


if __name__ == "__main__":
    unittest.main()
