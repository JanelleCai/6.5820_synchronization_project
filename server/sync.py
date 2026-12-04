"""Server-side synchronization: pick the chunk (and start point) each viewer should get next.

Every `GET /next-chunk` request carries the viewer's playback state and the timings of its
previous download (see `parse_report`). From these the server estimates, per viewer:

* clock offset theta (server_clock = client_clock + theta), NTP style, from the previous
  exchange: T1 client send, T2 server arrival, T3 server send (server_ts), T4 client first byte;
* the download model: one-way delay to first byte + bytes / throughput;
* the viewer's playhead *now*, extrapolated from its report.

The group point everyone should be at is `G(t) = live_edge(t) - target_delay`. The server sends
the chunk containing `G(t_play)`, where `t_play` is when the viewer will start playing what we
send: once it arrives, or once the viewer's current buffer runs out, whichever is later. A viewer
that is behind skips ahead (to an exact `play_from` time, possibly inside the chunk); a viewer
that is ahead has its request held until the group catches up.

All times here are server wall-clock seconds (`time.time()`) unless named `*_ms`.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

# Skip ahead only if it saves at least this much media; smaller lags are left alone.
MIN_SKIP_S = 0.1
# Time from "chunk is there / jump issued" to frames moving again after a start, jump or stall,
# assumed until the viewer reports a measurement (X-Start-Delay).
DEFAULT_START_DELAY_S = 0.1
# Tolerance when deciding whether a viewer would be ahead of the group (avoids holding for jitter).
AHEAD_EPS_S = 0.02
# Throughput assumed before the first measurement (bytes/s, = 4 Mbps).
DEFAULT_TPUT_BPS = 0.5e6
EWMA_ALPHA = 0.3
OFFSET_WINDOW = 10   # clock-offset samples kept; the one with the lowest RTT wins
HISTORY_LEN = 300


@dataclass(frozen=True)
class StreamClock:
    """What the sync logic needs to know about the live stream."""

    start_ts: float           # server time of POST /start
    seg_duration: float
    start_number: int
    num_segments: int
    target_delay: float       # group point = live edge - target_delay
    sizes: tuple[int, ...]    # bytes of each chunk, index 0 = start_number

    @property
    def total_duration(self) -> float:
        return self.num_segments * self.seg_duration

    def live_edge(self, t: float) -> float:
        return min(max(t - self.start_ts, 0.0), self.total_duration)

    def group_point(self, t: float) -> float:
        """Media time every viewer should be playing at server time t.

        Keeps advancing after the live edge stops at the end, until the group reaches the end too."""
        return min(max(t - self.start_ts, 0.0) - self.target_delay, self.total_duration)

    def time_of_group_point(self, media_t: float) -> float:
        """Server time at which the group point reaches media_t."""
        return self.start_ts + self.target_delay + media_t

    def chunk_at(self, media_t: float) -> int:
        k = min(max(math.floor(media_t / self.seg_duration), 0), self.num_segments - 1)
        return self.start_number + k

    def chunk_start(self, number: int) -> float:
        return (number - self.start_number) * self.seg_duration

    def chunk_size(self, number: int) -> int:
        return self.sizes[number - self.start_number]

    def available_at(self, number: int) -> float:
        return self.start_ts + (number - self.start_number + 1) * self.seg_duration

    @property
    def last_number(self) -> int:
        return self.start_number + self.num_segments - 1


@dataclass
class Report:
    """One request's headers, converted to seconds (client clock unless noted)."""

    seq: int
    playhead: float
    playing: bool                         # playback running (started, not paused)
    buffer: float
    client_ts: float
    prev_seq: int | None = None
    prev_client_ts: float | None = None
    prev_server_ts: float | None = None   # server clock (echo)
    prev_resp_start: float | None = None
    prev_resp_end: float | None = None
    prev_bytes: int | None = None
    start_delay: float | None = None      # latest measured restart delay, if a new one


def parse_report(headers: Mapping[str, str]) -> Report:
    """Parse the X-* request headers. Timestamps are ms on the wire."""

    def num(name: str, scale: float = 1.0) -> float | None:
        v = headers.get(name)
        if v in (None, ""):
            return None
        return float(v) * scale

    ms = 1 / 1000
    prev_seq = num("x-prev-seq")
    prev_bytes = num("x-prev-bytes")
    return Report(
        seq=int(num("x-seq") or 0),
        playhead=num("x-playhead") or 0.0,
        playing=headers.get("x-playing") == "1",
        buffer=num("x-buffer") or 0.0,
        client_ts=num("x-client-ts", ms) or 0.0,
        prev_seq=int(prev_seq) if prev_seq is not None else None,
        prev_client_ts=num("x-prev-client-ts", ms),
        prev_server_ts=num("x-prev-server-ts", ms),
        prev_resp_start=num("x-prev-resp-start", ms),
        prev_resp_end=num("x-prev-resp-end", ms),
        prev_bytes=int(prev_bytes) if prev_bytes is not None else None,
        start_delay=num("x-start-delay", ms),
    )


def clock_sample(t1: float, t2: float, t3: float, t4: float) -> tuple[float, float]:
    """NTP offset/RTT from one exchange. Returns (theta, rtt); server = client + theta."""
    theta = ((t2 - t1) + (t3 - t4)) / 2
    rtt = (t4 - t1) - (t3 - t2)
    return theta, rtt


def _ewma(old: float | None, new: float) -> float:
    return new if old is None else (1 - EWMA_ALPHA) * old + EWMA_ALPHA * new


@dataclass
class Decision:
    chunk: int | None          # None = stream over, nothing left to send
    play_from: float = 0.0     # media time to start playing at (>= chunk start)
    skipped: float = 0.0       # media seconds skipped by this decision
    wait_until: float = 0.0    # hold the response until this server time
    predicted_download: float = 0.0
    predicted_arrival: float = 0.0
    lag: float = 0.0           # group point - viewer playhead, now (positive = behind)


@dataclass
class Sent:
    """What was sent for one request, kept until the viewer reports how the download went."""

    chunk: int
    arrival: float
    released: float
    server_ts: float
    bytes: int
    predicted_download: float
    record: dict


@dataclass
class ClientState:
    offset_samples: deque = field(default_factory=lambda: deque(maxlen=OFFSET_WINDOW))
    theta: float | None = None          # server = client + theta
    rtt: float | None = None
    first_byte_delay: float | None = None  # server_ts -> first byte at the viewer (EWMA)
    throughput: float | None = None     # bytes/s while the body streams (EWMA)
    queue_delay: float | None = None    # decision -> server_ts (netsim / server queuing, EWMA)
    start_delay: float = DEFAULT_START_DELAY_S  # restart delay after a start/jump/stall (EWMA)
    report: Report | None = None
    report_server_ts: float = 0.0       # client_ts of the last report, in server time
    last_chunk: int | None = None
    skipped_total: float = 0.0
    skips: int = 0
    sent: dict[int, Sent] = field(default_factory=dict)
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_LEN))

    def to_server(self, client_t: float) -> float:
        return client_t + (self.theta or 0.0)

    def playhead_at(self, now: float) -> float:
        r = self.report
        if r is None:
            return 0.0
        if not r.playing:
            return r.playhead
        # Playback can't run past what the viewer has buffered.
        return min(r.playhead + max(now - self.report_server_ts, 0.0), self.buffered_end())

    def buffered_end(self) -> float:
        r = self.report
        return 0.0 if r is None else r.playhead + r.buffer

    def predict_download(self, n_bytes: int) -> float:
        """Server send -> last byte at the viewer."""
        return (self.first_byte_delay or 0.0) + n_bytes / (self.throughput or DEFAULT_TPUT_BPS)


class SyncController:
    def __init__(self) -> None:
        self.clients: dict[str, ClientState] = {}

    def reset(self) -> None:
        self.clients.clear()

    # --- measurements --------------------------------------------------------

    def on_request(self, client: str, report: Report, arrival: float) -> ClientState:
        """Fold in a viewer's report: clock offset and download timing of its previous chunk."""
        st = self.clients.setdefault(client, ClientState())
        prev = st.sent.pop(report.prev_seq, None) if report.prev_seq is not None else None
        st.sent.clear()  # one request in flight per viewer; anything older is stale

        if prev and report.prev_client_ts is not None and report.prev_resp_start is not None:
            t3 = prev.server_ts
            theta, rtt = clock_sample(report.prev_client_ts, prev.arrival, t3, report.prev_resp_start)
            st.offset_samples.append((rtt, theta))
            st.rtt, st.theta = min(st.offset_samples)  # least-queued sample is the most accurate
            start_srv = st.to_server(report.prev_resp_start)
            st.first_byte_delay = _ewma(st.first_byte_delay, max(start_srv - t3, 0.0))
            st.queue_delay = _ewma(st.queue_delay, max(t3 - prev.released, 0.0))
            if report.prev_resp_end is not None:
                end_srv = st.to_server(report.prev_resp_end)
                n = report.prev_bytes or prev.bytes
                body_s = report.prev_resp_end - report.prev_resp_start
                if n > 3000 and body_s > 0.002:  # too small/fast to measure throughput reliably
                    st.throughput = _ewma(st.throughput, n / body_s)
                prev.record["measured_download_s"] = round(end_srv - t3, 4)
                prev.record["arrival_error_s"] = round(end_srv - (t3 + prev.predicted_download), 4)
        elif st.theta is None:
            # First contact: assume a negligible uplink until a full exchange is measured.
            st.theta = arrival - report.client_ts

        if report.start_delay is not None and 0 <= report.start_delay < 2:
            st.start_delay = _ewma(st.start_delay, report.start_delay)
        st.report = report
        st.report_server_ts = st.to_server(report.client_ts)
        return st

    # --- decision ------------------------------------------------------------

    def choose(self, client: str, now: float, clock: StreamClock) -> Decision:
        """Which chunk to send, from where to play it, and how long to hold it. Pure."""
        st = self.clients[client]
        r = st.report
        p_now = st.playhead_at(now)
        lag = clock.group_point(now) - p_now
        nxt = None if st.last_chunk is None else st.last_chunk + 1
        if nxt is not None and nxt > clock.last_number:
            return Decision(chunk=None, lag=lag)

        queue = st.queue_delay or 0.0
        playing = bool(r and r.playing)
        # Server time at which the viewer runs out of what it already has.
        buffer_ends = now + max(st.buffered_end() - p_now, 0.0) if playing else None

        sd = st.start_delay

        def play_start(chunk: int, restart: bool) -> tuple[float, float, float]:
            """(t_play, download, arrival) if `chunk` is sent now. `restart`: playback will jump."""
            dl = st.predict_download(clock.chunk_size(chunk))
            arrive = now + queue + dl
            if buffer_ends is None:            # not playing: starts once the chunk is in
                return arrive + sd, dl, arrive
            if restart:                        # jump issued at the end of the buffer (or on arrival)
                return max(arrive, buffer_ends) + sd, dl, arrive
            # Continuing: seamless if it arrives in time, otherwise a stall then a restart.
            return (buffer_ends if arrive <= buffer_ends else arrive + sd), dl, arrive

        skip = True
        if nxt is not None:
            t_play, _, _ = play_start(nxt, restart=False)
            if clock.group_point(t_play) < clock.chunk_start(nxt) + MIN_SKIP_S:
                chunk, play_from, skip = nxt, clock.chunk_start(nxt), False  # on time or ahead
        if skip:
            # The chunk depends on the download time and the download time on its size: iterate.
            chunk = nxt if nxt is not None else clock.chunk_at(clock.group_point(now))
            for _ in range(3):
                t_play, _, _ = play_start(chunk, restart=True)
                target = min(clock.group_point(t_play), clock.total_duration - 0.05)
                new_chunk = max(clock.chunk_at(target), nxt or clock.start_number)
                play_from = max(target, clock.chunk_start(new_chunk))
                if new_chunk == chunk:
                    break
                chunk = new_chunk
        t_play, dl, arrive = play_start(chunk, restart=skip)

        # Hold the response if the chunk isn't live yet, or if sending now would put the
        # viewer ahead of the group (it would start playing play_from before the group gets there).
        # A held chunk arrives after the buffer has run out, so the viewer restarts: add sd.
        wait_until = clock.available_at(chunk)
        if clock.group_point(t_play) < play_from - AHEAD_EPS_S:
            wait_until = max(wait_until, clock.time_of_group_point(play_from) - queue - dl - sd)

        skipped = play_from - clock.chunk_start(nxt) if nxt is not None else 0.0
        return Decision(
            chunk=chunk, play_from=play_from, skipped=max(skipped, 0.0),
            wait_until=wait_until, predicted_download=dl, predicted_arrival=arrive, lag=lag,
        )

    def commit(self, client: str, seq: int, d: Decision, arrival: float, released: float,
               server_ts: float, n_bytes: int, clock: StreamClock) -> None:
        """Record what was actually sent (call once the response is released)."""
        st = self.clients[client]
        st.last_chunk = d.chunk
        if d.skipped > 0:
            st.skips += 1
            st.skipped_total += d.skipped
        record = {
            "seq": seq,
            "t": round(server_ts - clock.start_ts, 3),
            "chunk": d.chunk,
            "play_from": round(d.play_from, 3),
            "skipped_s": round(d.skipped, 3),
            "lag_s": round(d.lag, 3),
            "held_s": round(released - arrival, 3),
            "predicted_download_s": round(d.predicted_download, 4),
        }
        st.history.append(record)
        st.sent[seq] = Sent(d.chunk, arrival, released, server_ts, n_bytes, d.predicted_download, record)

    # --- reporting -----------------------------------------------------------

    def table(self, now: float, clock: StreamClock | None, history: bool = False) -> dict:
        out = {}
        for name, st in self.clients.items():
            p_now = st.playhead_at(now)
            row = {
                "position_s": round(p_now, 3),
                "buffer_s": round(st.report.buffer, 3) if st.report else None,
                "playing": st.report.playing if st.report else None,
                "lag_s": round(clock.group_point(now) - p_now, 3) if clock else None,
                "live_delay_s": round(clock.live_edge(now) - p_now, 3) if clock else None,
                "clock_offset_ms": round((st.theta or 0) * 1000, 2),
                "rtt_ms": round(st.rtt * 1000, 2) if st.rtt is not None else None,
                "throughput_mbps": round(st.throughput * 8 / 1e6, 3) if st.throughput else None,
                "first_byte_delay_ms": round(st.first_byte_delay * 1000, 2) if st.first_byte_delay is not None else None,
                "start_delay_ms": round(st.start_delay * 1000, 1),
                "last_chunk": st.last_chunk,
                "skips": st.skips,
                "skipped_s": round(st.skipped_total, 3),
            }
            if history:
                row["history"] = list(st.history)
            out[name] = row
        return out
