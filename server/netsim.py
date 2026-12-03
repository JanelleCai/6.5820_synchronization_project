"""Trace-driven network emulation for simulated clients.

Each client can be assigned a Mahimahi trace: one line per packet delivery
opportunity, giving the time in ms at which one MTU-sized packet can be sent.
The trace repeats with a period equal to its last timestamp (Mahimahi semantics).

Unlike pset3's sim/network.py, the trace runs in wall-clock time: opportunities
that pass while the client isn't downloading are lost, as on a real link.
"""

import asyncio
import bisect
import math
import time
from collections.abc import AsyncIterator
from pathlib import Path

MTU_BYTES = 1500
BATCH_S = 0.005  # send packets due within this window together, to limit wakeups


def load_trace(path: Path) -> list[int]:
    trace = [int(line) for line in path.read_text().split()]
    if not trace or trace != sorted(trace) or trace[-1] <= 0:
        raise ValueError(f"{path}: expected non-decreasing ms timestamps ending > 0")
    return trace


def trace_mbps(trace: list[int]) -> float:
    """Average throughput of one period of the trace."""
    return len(trace) * MTU_BYTES * 8 / (trace[-1] / 1000) / 1e6


class TraceLink:
    """One client's downlink, replaying a Mahimahi trace from time `t0` (time.monotonic)."""

    def __init__(self, trace: list[int], rtt_ms: float, t0: float):
        self.trace = trace
        self.period_ms = trace[-1]
        self.rtt_s = rtt_ms / 1000
        self.t0 = t0
        self.next_k = 0  # first opportunity not yet used by an earlier transfer

    def _opportunity_time(self, k: int) -> float:
        """Wall-clock time of the k-th delivery opportunity (k counts across trace repeats)."""
        cycle, i = divmod(k, len(self.trace))
        return self.t0 + (cycle * self.period_ms + self.trace[i]) / 1000

    def _next_opportunity(self, t: float) -> int:
        """Index of the first opportunity at or after wall-clock time `t`."""
        ms = max(t - self.t0, 0) * 1000
        # Trace timestamps lie in (0, period], so a time exactly on a period boundary
        # belongs to the previous cycle (its last opportunity is at the boundary).
        cycle = max(math.ceil(ms / self.period_ms) - 1, 0)
        i = bisect.bisect_left(self.trace, ms - cycle * self.period_ms)
        return cycle * len(self.trace) + i

    def schedule(self, n_bytes: int, now: float) -> list[float]:
        """Send time of each packet of a response requested at `now`.

        The first packet can't leave before one RTT has passed (request + response
        propagation). Transfers are served in order: a response never uses
        opportunities claimed by an earlier one.
        """
        n_packets = max(1, math.ceil(n_bytes / MTU_BYTES))
        k = max(self._next_opportunity(now + self.rtt_s), self.next_k)
        self.next_k = k + n_packets
        return [self._opportunity_time(k + j) for j in range(n_packets)]


async def paced(data: bytes, send_times: list[float]) -> AsyncIterator[bytes]:
    """Yield `data` packet by packet at the scheduled wall-clock times."""
    i, n = 0, len(send_times)
    while i < n:
        delay = send_times[i] - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        horizon = time.monotonic() + BATCH_S
        j = i
        while j < n and send_times[j] <= horizon:
            j += 1
        yield data[i * MTU_BYTES : j * MTU_BYTES]
        i = j


class NetworkEmulator:
    """Per-client trace assignments. Clients without a trace are not shaped."""

    NONE = "none"

    def __init__(self, traces_dir: Path, rtt_ms: float):
        self.rtt_ms = rtt_ms
        self.traces = {p.stem: load_trace(p) for p in sorted(traces_dir.glob("*.mahi"))}
        self.assignments: dict[str, str] = {}
        self.links: dict[str, TraceLink] = {}

    def available(self) -> list[dict]:
        return [{"name": self.NONE, "mbps": None}] + [
            {"name": name, "mbps": round(trace_mbps(t), 3)} for name, t in self.traces.items()
        ]

    def assign(self, client: str, trace_name: str) -> None:
        """(Re)assign a trace; the trace restarts from its beginning now."""
        if trace_name == self.NONE:
            self.assignments.pop(client, None)
            self.links.pop(client, None)
            return
        if trace_name not in self.traces:
            raise KeyError(trace_name)
        self.assignments[client] = trace_name
        self.links[client] = TraceLink(self.traces[trace_name], self.rtt_ms, time.monotonic())

    def schedule(self, client: str | None, n_bytes: int) -> list[float] | None:
        """Packet send times for a response to `client`, or None if unshaped."""
        link = self.links.get(client) if client else None
        return link.schedule(n_bytes, time.monotonic()) if link else None
