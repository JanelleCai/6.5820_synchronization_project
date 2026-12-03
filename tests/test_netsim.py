"""Unit tests for server/netsim.py.  Run: python -m unittest discover tests"""

import asyncio
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from netsim import MTU_BYTES, TraceLink, load_trace, paced, trace_mbps  # noqa: E402


def rel(times, t0):
    """Send times as ms since t0, rounded."""
    return [round((t - t0) * 1000, 6) for t in times]


class TraceLinkTest(unittest.TestCase):
    def test_flat_trace_rates(self):
        self.assertAlmostEqual(trace_mbps(load_trace(ROOT / "traces" / "flat_12mbps.mahi")), 12.0)
        self.assertAlmostEqual(trace_mbps(load_trace(ROOT / "traces" / "flat_0.6mbps.mahi")), 0.6)

    def test_flat_trace_schedule(self):
        link = TraceLink([20], rtt_ms=0, t0=100.0)
        self.assertEqual(rel(link.schedule(10 * MTU_BYTES, now=100.0), 100.0),
                         [20, 40, 60, 80, 100, 120, 140, 160, 180, 200])

    def test_partial_packet_rounds_up(self):
        link = TraceLink([20], rtt_ms=0, t0=0.0)
        self.assertEqual(len(link.schedule(MTU_BYTES + 1, now=0.0)), 2)
        self.assertEqual(len(link.schedule(1, now=1.0)), 1)

    def test_rtt_delays_first_packet(self):
        link = TraceLink([20], rtt_ms=50, t0=0.0)
        self.assertEqual(rel(link.schedule(2 * MTU_BYTES, now=0.0), 0.0), [60, 80])

    def test_wraparound_multi_line_trace(self):
        # Period 10 ms with opportunities at 2, 3, 10 ms of each period.
        link = TraceLink([2, 3, 10], rtt_ms=0, t0=0.0)
        self.assertEqual(rel(link.schedule(7 * MTU_BYTES, now=0.0), 0.0), [2, 3, 10, 12, 13, 20, 22])

    def test_back_to_back_transfers_dont_share_opportunities(self):
        link = TraceLink([20], rtt_ms=0, t0=0.0)
        first = rel(link.schedule(3 * MTU_BYTES, now=0.0), 0.0)
        second = rel(link.schedule(2 * MTU_BYTES, now=0.0), 0.0)
        self.assertEqual(first, [20, 40, 60])
        self.assertEqual(second, [80, 100])

    def test_idle_opportunities_are_lost(self):
        link = TraceLink([20], rtt_ms=0, t0=0.0)
        link.schedule(MTU_BYTES, now=0.0)  # uses the 20 ms opportunity
        # Request at 1 s: opportunities between 40 ms and 1 s went unused and are gone.
        self.assertEqual(rel(link.schedule(2 * MTU_BYTES, now=1.0), 0.0), [1000, 1020])


class PacedTest(unittest.TestCase):
    def test_paced_delivers_all_bytes_on_schedule(self):
        data = bytes(range(256)) * 50  # 12800 B -> 9 packets
        start = time.monotonic()
        send_times = [start + 0.02 * (i + 1) for i in range(9)]

        async def collect():
            out = []
            async for piece in paced(data, send_times):
                out.append(piece)
            return b"".join(out)

        self.assertEqual(asyncio.run(collect()), data)
        self.assertGreaterEqual(time.monotonic() - start, 0.18 - 0.006)  # last packet at 180 ms (minus batch window)


if __name__ == "__main__":
    unittest.main()
