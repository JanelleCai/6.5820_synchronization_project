"""Unit tests for server/sync.py.  Run: python -m unittest discover tests"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from sync import (
    DEFAULT_START_DELAY_S as SD,
    GROUP_MAX_EXTRA_DELAY_S,
    GROUP_RECOVERY_RATE,
    GROUP_SLOW_RATE,
    Report,
    Sent,
    StreamClock,
    SyncController,
    clock_sample,
    parse_report,
)  # noqa: E402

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
                          "x-client-ts": "2000", "x-prev-seq": "2", "x-prev-resp-end": "1500",
                          "x-playback-rate": "0.95"})
        self.assertEqual((r.seq, r.playing, r.prev_seq), (3, True, 2))
        self.assertAlmostEqual(r.client_ts, 2.0)
        self.assertAlmostEqual(r.prev_resp_end, 1.5)
        self.assertAlmostEqual(r.playback_rate, 0.95)
        self.assertIsNone(r.prev_resp_start)

    def test_parse_report_rejects_invalid_playback_rate(self):
        with self.assertRaises(ValueError):
            parse_report({"x-playback-rate": "0"})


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

    def test_playhead_extrapolation_uses_reported_playback_rate(self):
        r = report(1, 10.0, 1.0, START + 20)
        r.playback_rate = 0.95
        self.sync.on_request("A", r, START + 20)

        self.assertAlmostEqual(self.sync.clients["A"].playhead_at(START + 20.5), 10.475)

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
        self.assertGreaterEqual(
            self.sync.group_point(d.wait_until + d.predicted_download + SD, self.c) + 1e-9,
            8.0,
        )

    def test_behind_viewer_skips_to_group_point_at_play_time(self):
        now = START + 15.0                      # group point 12
        self.exchange(1, now - 5, 0.0, 0.0, 0.1, playing=False)
        st = self.sync.clients["A"]
        st.last_chunk = 6                       # has up to 6.0, playing 5.5: ~6.5 s behind
        d = self.exchange(2, now, 5.5, 0.5, 0.1)
        buffer_left = 6.0 - st.playhead_at(now)  # report is 10 ms old
        t_play = now + max(d.predicted_download, buffer_left) + SD  # jump at end of buffer
        target = self.sync.group_point(t_play, self.c)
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
        self.assertAlmostEqual(
            plays_at, self.sync.time_of_group_point(10.0, now + 0.01, self.c), places=6
        )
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

    def test_one_low_buffer_viewer_does_not_slow_a_group(self):
        now = START + 10
        self.sync.on_request("A", report(1, 7.0, 0.2, now), now)
        self.sync.on_request("B", report(1, 7.0, 3.0, now), now)

        state = self.sync.pacing_state(now, self.c)

        self.assertEqual(state["group_playback_rate"], 1.0)
        self.assertEqual(state["group_target_delay_s"], self.c.target_delay)

    def test_periodic_reports_refresh_buffer_without_clearing_sent_chunks(self):
        now = START + 10
        for client in ("A", "B"):
            self.sync.on_playback_report(client, report(1, 8.5, 1.5, now), now)
            self.sync.clients[client].sent[1] = Sent(
                1, now, now, now, CHUNK, 0.5, {}
            )

        updated_at = now + 1
        for client in ("A", "B"):
            stale = self.sync.clients[client]
            self.assertAlmostEqual(
                stale.buffered_end() - stale.playhead_at(updated_at), 0.5
            )
            self.sync.on_playback_report(
                client, report(2, 9.5, 1.5, updated_at), updated_at
            )
            self.assertIn(1, self.sync.clients[client].sent)

        state = self.sync.pacing_state(updated_at, self.c)

        self.assertEqual(state["group_playback_rate"], 1.0)
        self.assertEqual(state["group_target_delay_s"], self.c.target_delay)

    def test_abr_selects_representation_from_per_client_throughput(self):
        ladder = StreamClock(
            START, 1.0, 1, 30, 3.0, (300_000,) * 30,
            {
                "low": (40_000,) * 30,
                "mid": (80_000,) * 30,
                "high": (300_000,) * 30,
            },
            {"low": 365_000, "mid": 730_000, "high": 3_000_000},
        )
        self.sync.on_request("A", report(1, 0.0, 0.0, START + 10, playing=False), START + 10)

        startup = self.sync.choose("A", START + 10, ladder)
        self.assertEqual(startup.representation, "low")

        self.sync.clients["A"].throughput = 125_000
        adapted = self.sync.choose("A", START + 10, ladder)
        self.assertEqual(adapted.representation, "mid")
        self.assertAlmostEqual(adapted.predicted_download, 80_000 / 125_000)

        self.sync.clients["A"].throughput = 4_000_000
        fast = self.sync.choose("A", START + 10, ladder)
        self.assertEqual(fast.representation, "high")

        self.sync.on_request("B", report(1, 0.0, 0.0, START + 10, playing=False), START + 10)
        self.sync.clients["B"].throughput = 50_000
        slow = self.sync.choose("B", START + 10, ladder)
        self.assertEqual(slow.representation, "low")
        for client, decision in (("A", fast), ("B", slow)):
            play_at = START + 10 + decision.predicted_download + self.sync.clients[client].start_delay
            self.assertAlmostEqual(
                self.sync.group_point(play_at, ladder), decision.play_from, places=5
            )

    def test_sync_without_group_pacing_uses_fixed_representation(self):
        fixed = StreamClock(
            START, 1.0, 1, 30, 3.0, (300_000,) * 30,
            {"low": (40_000,) * 30, "fixed": (80_000,) * 30},
            {"low": 365_000, "fixed": 730_000},
            "fixed",
        )
        now = START + 10
        self.sync.on_request("A", report(1, 0.0, 0.0, now, playing=False), now)
        self.sync.pacer.set_rate(GROUP_SLOW_RATE, now, fixed)

        decision = self.sync.choose(
            "A", now, fixed, pacing_enabled=False, abr_enabled=False
        )

        self.assertEqual(decision.representation, "fixed")
        self.assertEqual(decision.lag, fixed.group_point(now) - 0.0)
        self.assertEqual(self.sync.pacer.rate, GROUP_SLOW_RATE)
        state = self.sync.pacing_state(now + 1, fixed, pacing_enabled=False)
        self.assertEqual(state["group_playback_rate"], 1.0)
        self.assertEqual(state["group_target_delay_s"], fixed.target_delay)

    def test_starting_viewer_counts_toward_pacing_quorum(self):
        now = START + 10
        self.sync.on_request("A", report(1, 7.0, 0.2, now), now)
        self.sync.on_request("B", report(1, 7.0, 0.0, now, playing=False), now)

        state = self.sync.pacing_state(now, self.c)

        self.assertEqual(state["group_playback_rate"], 1.0)
        self.assertEqual(state["group_reporting_viewers"], 2)

    def test_majority_low_buffers_slow_shared_timeline(self):
        now = START + 10
        for client, buffer in (("A", 0.2), ("B", 0.4), ("C", 3.0)):
            self.sync.on_request(client, report(1, 7.0, buffer, now), now)

        group_point = self.sync.group_point(now, self.c)
        state = self.sync.pacing_state(now, self.c)
        later = self.sync.pacing_state(now + 4, self.c)

        self.assertEqual(state["group_playback_rate"], GROUP_SLOW_RATE)
        self.assertAlmostEqual(later["group_target_delay_s"], self.c.target_delay + 0.2)
        self.assertAlmostEqual(
            self.sync.group_point(now + 4, self.c) - group_point, 3.8
        )

    def test_one_recovered_viewer_can_restore_delay_after_slow_quorum_ends(self):
        now = START + 10
        self.sync.on_request("A", report(1, 7.0, 0.2, now), now)
        self.sync.on_request("B", report(1, 7.0, 0.2, now), now)
        self.sync.pacing_state(now, self.c)

        recovered_at = now + 4
        self.sync.on_request("A", report(2, 7.0, 0.2, recovered_at), recovered_at)
        self.sync.on_request("B", report(2, 7.0, 3.0, recovered_at), recovered_at)
        state = self.sync.pacing_state(recovered_at, self.c)

        self.assertEqual(state["group_playback_rate"], GROUP_RECOVERY_RATE)
        self.assertGreater(state["group_target_delay_s"], self.c.target_delay)

    def test_group_delay_is_bounded_and_recovers_only_with_majority_buffer(self):
        now = START + 10
        for client in ("A", "B"):
            self.sync.on_request(client, report(1, 7.0, 0.2, now), now)
        self.sync.pacing_state(now, self.c)
        state = self.sync.pacing_state(now + 120, self.c)
        self.assertAlmostEqual(
            state["group_target_delay_s"], self.c.target_delay + GROUP_MAX_EXTRA_DELAY_S
        )
        self.assertEqual(state["group_playback_rate"], GROUP_RECOVERY_RATE)

        recovered_at = now + 121
        for client in ("A", "B"):
            self.sync.on_request(
                client, report(2, 8.0, 4.0, recovered_at), recovered_at
            )
        state = self.sync.pacing_state(recovered_at, self.c)
        self.assertEqual(state["group_playback_rate"], GROUP_RECOVERY_RATE)
        later = self.sync.pacing_state(recovered_at + 1, self.c)
        self.assertEqual(later["group_playback_rate"], GROUP_RECOVERY_RATE)
        self.assertLess(later["group_target_delay_s"], state["group_target_delay_s"])


if __name__ == "__main__":
    unittest.main()
