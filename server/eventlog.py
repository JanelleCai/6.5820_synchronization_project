"""Raw experiment event log: one JSONL file per run (one run per POST /start).

Every event is a JSON object with at least `t` (server epoch seconds) and `type`.
Clients timestamp their own events and convert them to the server clock (they
estimate the offset via GET /time), so all events in a run share one clock.
Metrics are computed offline from these logs by scripts/analyze.py.

A run ends (a `run_end` event is written and the file closed) once the stream has
ended (its last chunk is available) and either every client that joined has logged
`ended` or `leave`, or `grace_s` more seconds have passed (clients that hang or
vanish without a `leave`). Requiring the stream to have ended first means a late
joiner can't find the run already over. A restart (new POST /start) also ends it.

Layout:
    results/<run>/artifacts/events.jsonl      run = stream start time, e.g. 20261203-141502
(scripts/analyze.py writes the run's summary.json and metrics.png next to artifacts/)
"""

import datetime as dt
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path


class EventLog:
    def __init__(self, results_dir: Path, grace_s: float = 30, on_run_end: Callable[[Path], None] | None = None):
        self.results_dir = results_dir
        self.grace_s = grace_s
        self.on_run_end = on_run_end  # called with the run directory when a run ends (not on restart)
        self.run_dir: Path | None = None
        self.run_id: str | None = None  # stream start time (ISO), identifies the run
        self._file = None
        self._stream_end = 0.0  # epoch time the stream's last chunk becomes available
        self._joined: set[str] = set()
        self._done: set[str] = set()  # joined clients that logged `ended` or `leave`
        self._lock = threading.Lock()
        threading.Thread(target=self._watch, daemon=True).start()

    def new_run(self, started_at: dt.datetime, stream_info: dict) -> None:
        """End the current run (if any) and start logging to a fresh run directory."""
        with self._lock:
            self._end_run("restarted")
            name = started_at.astimezone().strftime("%Y%m%d-%H%M%S")
            self.run_dir = self.results_dir / name
            (self.run_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            self._file = open(self.run_dir / "artifacts" / "events.jsonl", "a", encoding="utf-8")
            self.run_id = stream_info["started_at"]
            self._stream_end = started_at.timestamp() + stream_info["total_duration_s"]
            self._joined, self._done = set(), set()
        self.write([{"t": started_at.timestamp(), "type": "stream_start", **stream_info}])

    def write(self, events: list[dict]) -> None:
        with self._lock:
            if not self._file:
                return  # no run in progress (not started yet, or already ended)
            for e in events:
                e.setdefault("t", time.time())
                self._file.write(json.dumps(e, separators=(",", ":")) + "\n")
                if e["type"] == "join":
                    self._joined.add(e["client"])
                elif e["type"] in ("ended", "leave"):
                    self._done.add(e["client"])
            self._file.flush()
        self._check_end()

    def _watch(self) -> None:
        """Ends runs on the grace timeout, which no incoming event would trigger."""
        while True:
            time.sleep(0.5)
            self._check_end()

    def _check_end(self) -> None:
        with self._lock:
            if not self._file:
                return
            now = time.time()
            if now < self._stream_end:
                return
            if self._joined and self._joined <= self._done:
                reason = "all_ended"
            elif now >= self._stream_end + self.grace_s:
                reason = "timeout"
            else:
                return
            run_dir = self.run_dir
            self._end_run(reason)
        if self.on_run_end:
            self.on_run_end(run_dir)

    def _end_run(self, reason: str) -> None:
        """Write `run_end` and close the file. Caller holds the lock."""
        if not self._file:
            return
        end = {
            "t": time.time(),
            "type": "run_end",
            "reason": reason,  # all_ended | timeout | restarted
            "clients": sorted(self._joined),
            "unfinished": sorted(self._joined - self._done),
        }
        self._file.write(json.dumps(end, separators=(",", ":")) + "\n")
        self._file.close()
        self._file = None
        print(f"run {self.run_dir.name} ended ({reason}): {len(self._joined)} clients", flush=True)
