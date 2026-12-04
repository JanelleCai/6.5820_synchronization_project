"""Raw experiment event log: one JSONL file per run (one run per POST /start).

Every event is a JSON object with at least `t` (server epoch seconds) and `type`.
Clients timestamp their own events and convert them to the server clock (they
estimate the offset via GET /time), so all events in a run share one clock.
Metrics are computed offline from these logs by analysis/analyze.py.

Layout:
    results/<run>/events.jsonl      run = stream start time, e.g. 20261203-141502
"""

import datetime as dt
import json
import threading
import time
from pathlib import Path


class EventLog:
    def __init__(self, results_dir: Path):
        self.results_dir = results_dir
        self.run_dir: Path | None = None
        self.run_id: str | None = None  # stream start time (ISO), identifies the run
        self._file = None
        self._lock = threading.Lock()

    def new_run(self, started_at: dt.datetime, stream_info: dict) -> None:
        """Close the current run and start logging to a fresh run directory."""
        with self._lock:
            if self._file:
                self._file.close()
            name = started_at.astimezone().strftime("%Y%m%d-%H%M%S")
            self.run_dir = self.results_dir / name
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self._file = open(self.run_dir / "events.jsonl", "a", encoding="utf-8")
            self.run_id = stream_info["started_at"]
        self.write([{"t": started_at.timestamp(), "type": "stream_start", **stream_info}])

    def write(self, events: list[dict]) -> None:
        with self._lock:
            if not self._file:
                return  # no run yet (stream not started)
            for e in events:
                e.setdefault("t", time.time())
                self._file.write(json.dumps(e, separators=(",", ":")) + "\n")
            self._file.flush()
