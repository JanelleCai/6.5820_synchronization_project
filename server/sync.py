"""Server-side synchronization: pick the chunk (and start point) each viewer should get next.

Every `GET /next-chunk` request carries the viewer's playback state and the timings of its
previous download (see `parse_report`). From these the server estimates, per viewer:

* clock offset theta (server_clock = client_clock + theta), NTP style, from the previous
  exchange: T1 client send, T2 server arrival, T3 server send (server_ts), T4 client first byte;
* the download model: one-way delay to first byte + bytes / throughput;
* the viewer's playhead *now*, extrapolated from its report.

The group point everyone should be at is `G(t) = live_edge(t) - target_delay(t)`. The server sends
the chunk containing `G(t_play)`, where `t_play` is when the viewer will start playing what we
send: once it arrives, or once the viewer's current buffer runs out, whichever is later. A viewer
that is behind skips ahead (to an exact `play_from` time, possibly inside the chunk); a viewer
that is ahead has its request held until the group catches up. The shared target delay changes
only when a strict majority of active viewers have low buffers.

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
GROUP_LOW_BUFFER_S = 1.0
GROUP_RECOVER_BUFFER_S = 2.0
GROUP_REPORT_TIMEOUT_S = 5.0
GROUP_SLOW_RATE = 0.95
GROUP_RECOVERY_RATE = 1.05
GROUP_MAX_EXTRA_DELAY_S = 5.0
ABR_BANDWIDTH_SAFETY = 0.75


@dataclass(frozen=True)
class StreamClock:
    """What the sync logic needs to know about the live stream."""

    start_ts: float           # server time of POST /start
    seg_duration: float
    start_number: int
    num_segments: int
    target_delay: float       # group point = live edge - target_delay
    sizes: tuple[int, ...]    # bytes of each chunk, index 0 = start_number
    representation_sizes: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    representation_bandwidths: Mapping[str, int] = field(default_factory=dict)
    fixed_representation: str | None = None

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

    def chunk_size(self, number: int, representation: str | None = None) -> int:
        sizes = self.representation_sizes.get(representation, self.sizes)
        return sizes[number - self.start_number]

    def available_at(self, number: int) -> float:
        return self.start_ts + (number - self.start_number + 1) * self.seg_duration

    @property
    def last_number(self) -> int:
        return self.start_number + self.num_segments - 1


@dataclass
class GroupPacer:
    """A shared, bounded playback timeline represented by its delay behind the live edge."""

    delay: float | None = None
    rate: float = 1.0
    updated_at: float | None = None

    def reset(self) -> None:
        self.delay = None
        self.rate = 1.0
        self.updated_at = None

    def _base_delay(self, clock: StreamClock) -> float:
        return clock.target_delay

    def _delay_at(self, t: float, clock: StreamClock) -> float:
        base = self._base_delay(clock)
        if self.delay is None or self.updated_at is None:
            return base
        elapsed = max(t - self.updated_at, 0.0)
        return min(
            max(self.delay + (1.0 - self.rate) * elapsed, base),
            base + GROUP_MAX_EXTRA_DELAY_S,
        )

    def advance(self, now: float, clock: StreamClock) -> None:
        self.delay = self._delay_at(now, clock)
        self.updated_at = now
        base = self._base_delay(clock)
        if self.rate < 1.0 and self.delay >= base + GROUP_MAX_EXTRA_DELAY_S:
            self.rate = 1.0
        elif self.rate > 1.0 and self.delay <= base:
            self.rate = 1.0

    def set_rate(self, rate: float, now: float, clock: StreamClock) -> None:
        self.advance(now, clock)
        self.rate = rate

    def group_point(self, t: float, clock: StreamClock) -> float:
        return min(max(t - clock.start_ts, 0.0) - self._delay_at(t, clock), clock.total_duration)

    def time_of_group_point(self, media_t: float, now: float, clock: StreamClock) -> float:
        current = self.group_point(now, clock)
        if media_t <= current:
            return now
        return now + (media_t - current) / self.rate


@dataclass
class Report:
    """One request's headers, converted to seconds (client clock unless noted)."""

    seq: int
    playhead: float
    playing: bool                         # playback running (started, not paused)
    buffer: float
    client_ts: float
    playback_rate: float = 1.0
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
    playback_rate_value = num("x-playback-rate")
    playback_rate = 1.0 if playback_rate_value is None else playback_rate_value
    if not math.isfinite(playback_rate) or not 0.1 <= playback_rate <= 2.0:
        raise ValueError("x-playback-rate must be between 0.1 and 2.0")
    return Report(
        seq=int(num("x-seq") or 0),
        playhead=num("x-playhead") or 0.0,
        playing=headers.get("x-playing") == "1",
        buffer=num("x-buffer") or 0.0,
        client_ts=num("x-client-ts", ms) or 0.0,
        playback_rate=playback_rate,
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
    representation: str | None = None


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
        return min(
            r.playhead + max(now - self.report_server_ts, 0.0) * r.playback_rate,
            self.buffered_end(),
        )

    def buffered_end(self) -> float:
        r = self.report
        return 0.0 if r is None else r.playhead + r.buffer

    def predict_download(self, n_bytes: int) -> float:
        """Server send -> last byte at the viewer."""
        return (self.first_byte_delay or 0.0) + n_bytes / (self.throughput or DEFAULT_TPUT_BPS)


class SyncController:
    def __init__(self) -> None:
        self.clients: dict[str, ClientState] = {}
        self.pacer = GroupPacer()

    def reset(self) -> None:
        self.clients.clear()
        self.pacer.reset()

    def _active_buffers(self, now: float) -> tuple[list[float], int]:
        buffers = []
        reporting = 0
        for st in self.clients.values():
            r = st.report
            if (
                r is None
                or now - st.report_server_ts > GROUP_REPORT_TIMEOUT_S
            ):
                continue
            reporting += 1
            if not r.playing:
                continue
            p_now = st.playhead_at(now)
            buffers.append(max(st.buffered_end() - p_now, 0.0))
        return buffers, reporting

    def _update_pacing(self, now: float, clock: StreamClock) -> tuple[list[float], int]:
        self.pacer.advance(now, clock)
        buffers, reporting = self._active_buffers(now)
        if not buffers:
            rate = (
                GROUP_RECOVERY_RATE
                if self.pacer.delay is not None and self.pacer.delay > clock.target_delay
                else 1.0
            )
            self.pacer.set_rate(rate, now, clock)
            return buffers, reporting

        # A lone viewer can be paced for its own benefit. Count fresh non-playing clients
        # in the quorum too, so one viewer cannot slow the group while others are joining.
        required = 1 if reporting == 1 else reporting // 2 + 1
        recovery_required = max(1, (reporting + 1) // 2)
        low = sum(buffer <= GROUP_LOW_BUFFER_S for buffer in buffers)
        recovered = sum(buffer >= GROUP_RECOVER_BUFFER_S for buffer in buffers)
        delay = self.pacer.delay if self.pacer.delay is not None else clock.target_delay
        max_delay = clock.target_delay + GROUP_MAX_EXTRA_DELAY_S

        if low >= required and delay < max_delay:
            self.pacer.set_rate(GROUP_SLOW_RATE, now, clock)
        elif delay > clock.target_delay and (
            recovered >= recovery_required or self.pacer.rate > 1.0
        ):
            self.pacer.set_rate(GROUP_RECOVERY_RATE, now, clock)
        else:
            self.pacer.set_rate(1.0, now, clock)
        return buffers, reporting

    def group_point(self, t: float, clock: StreamClock) -> float:
        return self.pacer.group_point(t, clock)

    def time_of_group_point(self, media_t: float, now: float, clock: StreamClock) -> float:
        return self.pacer.time_of_group_point(media_t, now, clock)

    @staticmethod
    def _select_representation(
        st: ClientState, clock: StreamClock, abr_enabled: bool
    ) -> str | None:
        if not clock.representation_bandwidths:
            return None
        if not abr_enabled:
            return clock.fixed_representation
        representations = sorted(
            clock.representation_bandwidths.items(), key=lambda item: item[1]
        )
        if st.throughput is None:
            return representations[0][0]
        budget_bps = st.throughput * 8 * ABR_BANDWIDTH_SAFETY
        eligible = [item for item in representations if item[1] <= budget_bps]
        return (eligible[-1] if eligible else representations[0])[0]

    def pacing_state(
        self, now: float, clock: StreamClock | None, pacing_enabled: bool = True
    ) -> dict:
        if clock is None:
            return {"group_playback_rate": 1.0, "group_target_delay_s": None}
        if not pacing_enabled:
            return {
                "group_playback_rate": 1.0,
                "group_target_delay_s": round(clock.target_delay, 3),
                "group_reporting_viewers": 0,
                "group_playing_viewers": 0,
                "group_low_buffer_viewers": 0,
            }
        buffers, reporting = self._update_pacing(now, clock)
        delay = self.pacer.delay if self.pacer.delay is not None else clock.target_delay
        return {
            "group_playback_rate": round(self.pacer.rate, 3),
            "group_target_delay_s": round(delay, 3),
            "group_reporting_viewers": reporting,
            "group_playing_viewers": len(buffers),
            "group_low_buffer_viewers": sum(buffer <= GROUP_LOW_BUFFER_S for buffer in buffers),
        }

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

    def on_playback_report(self, client: str, report: Report, arrival: float) -> ClientState:
        """Refresh playback state without consuming the in-flight download measurement."""
        st = self.clients.setdefault(client, ClientState())
        if st.theta is None:
            st.theta = arrival - report.client_ts
        st.report = report
        st.report_server_ts = st.to_server(report.client_ts)
        return st

    # --- decision ------------------------------------------------------------

    def choose(
        self,
        client: str,
        now: float,
        clock: StreamClock,
        pacing_enabled: bool = True,
        abr_enabled: bool = True,
    ) -> Decision:
        """Which chunk to send, from where to play it, and how long to hold it."""
        if pacing_enabled:
            self._update_pacing(now, clock)

        def group_point(t: float) -> float:
            return self.group_point(t, clock) if pacing_enabled else clock.group_point(t)

        def time_of_group_point(media_t: float) -> float:
            return (
                self.time_of_group_point(media_t, now, clock)
                if pacing_enabled else clock.time_of_group_point(media_t)
            )

        st = self.clients[client]
        r = st.report
        p_now = st.playhead_at(now)
        lag = group_point(now) - p_now
        nxt = None if st.last_chunk is None else st.last_chunk + 1
        if nxt is not None and nxt > clock.last_number:
            return Decision(chunk=None, lag=lag)

        queue = st.queue_delay or 0.0
        playing = bool(r and r.playing)
        # Server time at which the viewer runs out of what it already has.
        playback_rate = r.playback_rate if r else 1.0
        buffer_ends = (
            now + max(st.buffered_end() - p_now, 0.0) / playback_rate
            if playing
            else None
        )

        sd = st.start_delay

        def play_start(chunk: int, restart: bool) -> tuple[float, float, float]:
            """(t_play, download, arrival) if `chunk` is sent now. `restart`: playback will jump."""
            representation = self._select_representation(st, clock, abr_enabled)
            dl = st.predict_download(clock.chunk_size(chunk, representation))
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
            if group_point(t_play) < clock.chunk_start(nxt) + MIN_SKIP_S:
                chunk, play_from, skip = nxt, clock.chunk_start(nxt), False  # on time or ahead
        if skip:
            # The chunk depends on the download time and the download time on its size: iterate.
            chunk = nxt if nxt is not None else clock.chunk_at(group_point(now))
            for _ in range(3):
                t_play, _, _ = play_start(chunk, restart=True)
                target = min(group_point(t_play), clock.total_duration - 0.05)
                new_chunk = max(clock.chunk_at(target), nxt or clock.start_number)
                play_from = max(target, clock.chunk_start(new_chunk))
                if new_chunk == chunk:
                    break
                chunk = new_chunk
        t_play, dl, arrive = play_start(chunk, restart=skip)
        representation = self._select_representation(st, clock, abr_enabled)

        # Hold the response if the chunk isn't live yet, or if sending now would put the
        # viewer ahead of the group (it would start playing play_from before the group gets there).
        # A held chunk arrives after the buffer has run out, so the viewer restarts: add sd.
        wait_until = clock.available_at(chunk)
        if group_point(t_play) < play_from - AHEAD_EPS_S:
            wait_until = max(
                wait_until,
                time_of_group_point(play_from) - queue - dl - sd,
            )

        skipped = play_from - clock.chunk_start(nxt) if nxt is not None else 0.0
        return Decision(
            chunk=chunk, play_from=play_from, skipped=max(skipped, 0.0),
            wait_until=wait_until, predicted_download=dl, predicted_arrival=arrive, lag=lag,
            representation=representation,
        )

    def commit(self, client: str, seq: int, d: Decision, arrival: float, released: float,
               server_ts: float, n_bytes: int, clock: StreamClock,
               pacing_enabled: bool = True) -> None:
        """Record what was actually sent (call once the response is released)."""
        st = self.clients[client]
        st.last_chunk = d.chunk
        if d.skipped > 0:
            st.skips += 1
            st.skipped_total += d.skipped
        state = self.pacing_state(server_ts, clock, pacing_enabled)
        record = {
            "seq": seq,
            "t": round(server_ts - clock.start_ts, 3),
            "chunk": d.chunk,
            "play_from": round(d.play_from, 3),
            "skipped_s": round(d.skipped, 3),
            "lag_s": round(d.lag, 3),
            "held_s": round(released - arrival, 3),
            "predicted_download_s": round(d.predicted_download, 4),
            "group_playback_rate": state["group_playback_rate"],
            "group_target_delay_s": state["group_target_delay_s"],
        }
        if d.representation is not None:
            record["representation"] = d.representation
            record["bitrate"] = clock.representation_bandwidths[d.representation]
        st.history.append(record)
        st.sent[seq] = Sent(d.chunk, arrival, released, server_ts, n_bytes, d.predicted_download, record)

    # --- reporting -----------------------------------------------------------

    def table(self, now: float, clock: StreamClock | None, history: bool = False) -> dict:
        pacing = self.pacing_state(now, clock)
        out = {}
        for name, st in self.clients.items():
            p_now = st.playhead_at(now)
            row = {
                "position_s": round(p_now, 3),
                "buffer_s": round(st.report.buffer, 3) if st.report else None,
                "playing": st.report.playing if st.report else None,
                "lag_s": round(self.group_point(now, clock) - p_now, 3) if clock else None,
                "live_delay_s": round(clock.live_edge(now) - p_now, 3) if clock else None,
                "group_playback_rate": pacing["group_playback_rate"],
                "group_target_delay_s": pacing["group_target_delay_s"],
                "group_low_buffer_viewers": pacing["group_low_buffer_viewers"],
                "group_reporting_viewers": pacing["group_reporting_viewers"],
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
