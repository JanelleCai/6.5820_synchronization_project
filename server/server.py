"""Baseline DASH streaming server that simulates a livestream from prerecorded chunks.

All chunks already exist on disk (produced by scripts/make_chunks.py). The server
keeps a simulated live clock: after POST /start, chunk N only becomes downloadable
once a real encoder would have finished producing it. The static ffmpeg manifest is
rewritten into a dynamic (live) MPD so standard DASH clients (dash.js) treat the
stream as live.

Each client can also be assigned a network trace (see netsim.py): content requested
under /c/{client}/ is paced according to that client's trace.

GET /c/{client}/next-chunk is the synchronized path (see sync.py): the viewer reports its
playback state in request headers and the server picks which chunk it gets next.

Each POST /start begins a new run; clients report raw events to POST /log, which are
written to results/<run>/artifacts/events.jsonl (see eventlog.py). When a run ends, the server
runs scripts/analyze.py on it (plots + summary in results/<run>/).

Usage (from repo root, venv active):
    python server/server.py                     # serve media/circles_30s/dash on :8000
    python server/server.py --autostart         # start the live clock immediately
"""

import argparse
import asyncio
import datetime as dt
import json
import math
import re
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from eventlog import EventLog
from groupsync import GroupDelay
from netsim import NetworkEmulator, paced
from sync import StreamClock, SyncController, parse_report

ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = ROOT / "client"
TRACES_DIR = ROOT / "traces"
RESULTS_DIR = ROOT / "results"

MPD_NS = "urn:mpeg:dash:schema:mpd:2011"
ET.register_namespace("", MPD_NS)
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")


def _q(tag: str) -> str:
    return f"{{{MPD_NS}}}{tag}"


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _duration(seconds: float) -> str:
    return f"PT{seconds:.3f}S"


def _fill(template: str, rep_id: str, number: int | None = None) -> str:
    """Expand a SegmentTemplate name: $RepresentationID$, $Number$ / $Number%05d$."""
    def sub(m: re.Match) -> str:
        if m[1] == "RepresentationID":
            return rep_id
        if m[1] == "Number" and number is not None:
            return (m[2] or "%d") % number
        raise ValueError(f"unsupported template field {m[0]} in {template}")
    return re.sub(r"\$(\w+)(%0\d+d)?\$", sub, template)


class LiveStream:
    """Simulated livestream over prerecorded DASH chunks.

    Segment numbering follows the MPD SegmentTemplate: segment `start_number + k`
    covers media time [k*d, (k+1)*d) and becomes available at
    `started_at + (k+1)*d`, i.e. once it would have been fully encoded live.

    The MPD can have several representations (bitrates; see scripts/make_chunks.py --ladder),
    all with the same segment timing. One of them, `fixed_rep` (default: the highest bitrate),
    is the stream for clients that don't adapt: sync / sync-group-pacing and dash clients without
    ABR. `sync-abr-group` selects among all representations.
    """

    def __init__(self, media_dir: Path, fixed_rep: str | None = None):
        self.media_dir = media_dir
        self.static_mpd = ET.parse(media_dir / "manifest.mpd")
        reps = {}  # id -> Representation element
        for aset in self.static_mpd.getroot().iter(_q("AdaptationSet")):
            for rep_el in aset.iter(_q("Representation")):
                reps[rep_el.get("id")] = rep_el
        self.reps = sorted(reps, key=lambda r: int(reps[r].get("bandwidth", 0)))
        self.fixed_rep = fixed_rep if fixed_rep is not None else self.reps[-1]
        if self.fixed_rep not in reps:
            raise SystemExit(f"--fixed-rep {fixed_rep!r}: no such representation (have {self.reps})")
        rep_el = reps[self.fixed_rep]
        template = rep_el.find(_q("SegmentTemplate"))
        if template is None:
            template = self.static_mpd.getroot().find(f".//{_q('SegmentTemplate')}")
        self.seg_duration = int(template.get("duration")) / int(template.get("timescale"))
        self.start_number = int(template.get("startNumber", "1"))
        self.mime_type = rep_el.get("mimeType", "video/mp4")
        self.codecs = rep_el.get("codecs", "")
        self.rep_info = [{"id": r, "bandwidth": int(reps[r].get("bandwidth", 0)),
                          "width": int(reps[r].get("width", 0)), "height": int(reps[r].get("height", 0)),
                          "mime_type": reps[r].get("mimeType", "video/mp4"),
                          "codecs": reps[r].get("codecs", "")}
                         for r in self.reps]

        # Every servable file name -> ("init", rep) or ("seg", rep, number). Assumes all
        # representations share the fixed rep's numbering (true for ffmpeg's DASH output).
        self.files: dict[str, tuple] = {}
        self.num_segments = 0
        while (media_dir / _fill(template.get("media"), self.fixed_rep, self.start_number + self.num_segments)).exists():
            self.num_segments += 1
        for r in self.reps:
            t = reps[r].find(_q("SegmentTemplate"))
            t = template if t is None else t
            self.files[_fill(t.get("initialization"), r)] = ("init", r)
            for k in range(self.num_segments):
                self.files[_fill(t.get("media"), r, self.start_number + k)] = ("seg", r, self.start_number + k)
        self._paths = {v: media_dir / name for name, v in self.files.items()}
        self.representation_sizes = {
            rep: tuple(
                self.chunk_path(self.start_number + k, rep).stat().st_size
                for k in range(self.num_segments)
            )
            for rep in self.reps
        }
        self.sizes = self.representation_sizes[self.fixed_rep]
        self.representation_bandwidths = {
            item["id"]: item["bandwidth"] for item in self.rep_info
        }
        self.total_duration = self.num_segments * self.seg_duration
        # How far behind the live edge clients should play (MPD suggestedPresentationDelay).
        self.target_delay = 3 * self.seg_duration
        self.started_at: dt.datetime | None = None
        self._lock = threading.Lock()

    # --- live clock -------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            self.started_at = dt.datetime.now(dt.timezone.utc)

    @property
    def started(self) -> bool:
        return self.started_at is not None

    def live_edge(self) -> float:
        """Seconds of media a real livestream would have produced so far."""
        if self.started_at is None:
            return 0.0
        elapsed = (dt.datetime.now(dt.timezone.utc) - self.started_at).total_seconds()
        return min(elapsed, self.total_duration)

    @property
    def ended(self) -> bool:
        return self.started and self.live_edge() >= self.total_duration

    def chunk_path(self, number: int, rep: str | None = None) -> Path:
        return self._paths[("seg", rep or self.fixed_rep, number)]

    def init_path(self, rep: str | None = None) -> Path:
        return self._paths[("init", rep or self.fixed_rep)]

    def clock(self) -> StreamClock | None:
        if self.started_at is None:
            return None
        return StreamClock(self.started_at.timestamp(), self.seg_duration, self.start_number,
                           self.num_segments, self.target_delay, self.sizes,
                           self.representation_sizes, self.representation_bandwidths,
                           self.fixed_rep)

    def is_available(self, number: int) -> bool:
        k = number - self.start_number
        if not (0 <= k < self.num_segments) or not self.started:
            return False
        return self.live_edge() >= (k + 1) * self.seg_duration

    # --- manifest ---------------------------------------------------------

    def live_mpd(self, fixed_only: bool = False) -> bytes:
        """Rewrite ffmpeg's static MPD into a dynamic (live) one.

        fixed_only: keep only the fixed representation (for clients that don't adapt).
        """
        tree = ET.ElementTree(ET.fromstring(ET.tostring(self.static_mpd.getroot())))
        mpd = tree.getroot()
        now = dt.datetime.now(dt.timezone.utc)
        if fixed_only:
            for aset in mpd.iter(_q("AdaptationSet")):
                for rep_el in aset.findall(_q("Representation")):
                    if rep_el.get("id") != self.fixed_rep:
                        aset.remove(rep_el)

        mpd.set("type", "dynamic")
        mpd.set("availabilityStartTime", _iso(self.started_at))
        mpd.set("publishTime", _iso(now))
        mpd.set("timeShiftBufferDepth", _duration(self.total_duration))
        mpd.set("suggestedPresentationDelay", _duration(self.target_delay))
        if self.ended:
            # Signals end of the live event: no more MPD updates, known duration.
            mpd.attrib.pop("minimumUpdatePeriod", None)
            mpd.set("mediaPresentationDuration", _duration(self.total_duration))
        else:
            mpd.attrib.pop("mediaPresentationDuration", None)
            mpd.set("minimumUpdatePeriod", _duration(self.seg_duration))

        # Have clients sync their clock to the server (no internet time server needed on the AP).
        utc = ET.SubElement(mpd, _q("UTCTiming"))
        utc.set("schemeIdUri", "urn:mpeg:dash:utc:http-iso:2014")
        utc.set("value", "/time")

        return ET.tostring(mpd, encoding="utf-8", xml_declaration=True)

    def config(self) -> dict:
        return {
            "started": self.started,
            "started_at": _iso(self.started_at) if self.started_at else None,
            "live_edge_s": self.live_edge(),
            "ended": self.ended,
            "segment_duration_s": self.seg_duration,
            "start_number": self.start_number,
            "num_segments": self.num_segments,
            "total_duration_s": self.total_duration,
            "target_delay_s": self.target_delay,
            "mime_type": self.mime_type,  # of the fixed representation
            "codecs": self.codecs,
            "representations": self.rep_info,  # lowest bitrate first
            "fixed_rep": self.fixed_rep,
        }


def create_app(
    media_dir: Path,
    autostart: bool = False,
    traces_dir: Path = TRACES_DIR,
    rtt_ms: float = 20,
    results_dir: Path = RESULTS_DIR,
    grace_s: float = 30,
    analyze: bool = True,
    fixed_rep: str | None = None,
) -> FastAPI:
    stream = LiveStream(media_dir, fixed_rep)
    network = NetworkEmulator(traces_dir, rtt_ms)
    sync = SyncController()
    group = GroupDelay(base_delay_s=stream.target_delay, lowest_kbps=stream.rep_info[0]["bandwidth"] / 1000)

    def analyze_run(run_dir: Path) -> None:
        # Separate process: keeps matplotlib out of the server and doesn't block it.
        subprocess.Popen([sys.executable, str(ROOT / "scripts" / "analyze.py"), str(run_dir)])

    log = EventLog(results_dir, grace_s, analyze_run if analyze else None)

    def start_stream() -> None:
        stream.start()
        sync.reset()
        group.reset()
        log.new_run(stream.started_at, {**stream.config(), "rtt_ms": rtt_ms})

    if autostart:
        start_stream()

    app = FastAPI(title="DASH live simulation server")
    no_cache = {"Cache-Control": "no-store"}
    capacity_probe = {
        "phase_id": None,
        "phase": None,
        "clients": [],
        "ready": set(),
        "start_at": None,
        "duration_s": 0.0,
        "reports": {},
    }

    def sync_mode_features(mode: str) -> tuple[bool, bool]:
        if mode not in {"sync", "sync-group-pacing", "sync-abr-group"}:
            raise HTTPException(400, f"unknown sync mode {mode!r}")
        return mode != "sync", mode == "sync-abr-group"

    @app.post("/start")
    async def start():
        """(Re)start the simulated livestream from the first chunk. Begins a new log run."""
        start_stream()
        return stream.config()

    @app.get("/config")
    async def config(response: Response, mode: str = "sync"):
        response.headers.update(no_cache)
        config = stream.config()
        clock = stream.clock()
        pacing_enabled = mode in {"sync-group-pacing", "sync-abr-group"}
        if clock is None:
            config.update(
                group_playback_rate=1.0,
                group_target_delay_s=stream.target_delay,
                group_reporting_viewers=0,
                group_playing_viewers=0,
                group_low_buffer_viewers=0,
            )
        else:
            config.update(sync.pacing_state(time.time(), clock, pacing_enabled))
        return config

    @app.get("/time")
    def server_time():
        """Server wall clock for DASH UTCTiming (urn:mpeg:dash:utc:http-iso:2014)."""
        return Response(_iso(dt.datetime.now(dt.timezone.utc)), media_type="text/plain", headers=no_cache)

    @app.post("/log")
    async def client_log(request: Request):
        """Raw events from a client: {"run": <started_at>, "client": id, "events": [...]}.

        Unshaped, so reporting doesn't compete with the client's video downloads. Events for
        an older run (sent just before a restart) are dropped. The body is parsed by hand
        because navigator.sendBeacon sends it as text/plain.
        """
        body = json.loads(await request.body())
        if body.get("run") != log.run_id:
            return {"logged": 0}
        events = [{**e, "client": body["client"]} for e in body["events"]]
        log.write(events)
        return {"logged": len(events)}

    @app.post("/capacity-probe/phase")
    async def create_capacity_probe_phase(body: dict = Body(...)):
        clients = body.get("clients")
        phase = body.get("phase")
        try:
            duration_s = float(body.get("duration_s", 8))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "duration_s must be a number") from exc
        if (
            not isinstance(clients, list)
            or not clients
            or any(not isinstance(client, str) or not client for client in clients)
            or len(set(clients)) != len(clients)
        ):
            raise HTTPException(400, "clients must be a non-empty list of unique IDs")
        if not isinstance(phase, str) or not phase:
            raise HTTPException(400, "phase must be a non-empty string")
        if not 2 <= duration_s <= 30:
            raise HTTPException(400, "duration_s must be between 2 and 30 seconds")
        capacity_probe.update(
            phase_id=uuid.uuid4().hex,
            phase=phase,
            clients=clients,
            ready=set(),
            start_at=None,
            duration_s=duration_s,
            reports={},
        )
        return {
            "phase_id": capacity_probe["phase_id"],
            "clients": clients,
            "duration_s": duration_s,
        }

    @app.get("/capacity-probe/state")
    async def capacity_probe_state(client: str):
        phase_id = capacity_probe["phase_id"]
        return {
            "phase_id": phase_id,
            "phase": capacity_probe["phase"],
            "included": client in capacity_probe["clients"],
            "start_at": capacity_probe["start_at"],
            "start_in_s": (
                max(capacity_probe["start_at"] - time.time(), 0)
                if capacity_probe["start_at"] is not None
                else None
            ),
            "duration_s": capacity_probe["duration_s"],
        }

    @app.post("/capacity-probe/ready")
    async def capacity_probe_ready(body: dict = Body(...)):
        client = body.get("client")
        if body.get("phase_id") != capacity_probe["phase_id"]:
            raise HTTPException(409, "capacity probe phase changed")
        if client not in capacity_probe["clients"]:
            raise HTTPException(400, "client is not part of this capacity probe")
        capacity_probe["ready"].add(client)
        return {"ready": sorted(capacity_probe["ready"])}

    @app.post("/capacity-probe/start")
    async def start_capacity_probe(body: dict = Body(...)):
        if body.get("phase_id") != capacity_probe["phase_id"]:
            raise HTTPException(409, "capacity probe phase changed")
        if capacity_probe["start_at"] is not None:
            raise HTTPException(409, "capacity probe has already started")
        missing = set(capacity_probe["clients"]) - capacity_probe["ready"]
        if missing:
            raise HTTPException(409, f"clients are not ready: {sorted(missing)}")
        capacity_probe["start_at"] = time.time() + 5.0
        return {"start_at": capacity_probe["start_at"]}

    @app.get("/capacity-probe/status")
    async def capacity_probe_status(phase_id: str):
        if phase_id != capacity_probe["phase_id"]:
            raise HTTPException(404, "capacity probe phase not found")
        return {
            "phase_id": phase_id,
            "phase": capacity_probe["phase"],
            "clients": capacity_probe["clients"],
            "ready": sorted(capacity_probe["ready"]),
            "start_at": capacity_probe["start_at"],
            "reports": capacity_probe["reports"],
        }

    @app.post("/capacity-probe/result")
    async def capacity_probe_result(body: dict = Body(...)):
        phase_id = body.get("phase_id")
        client = body.get("client")
        if phase_id != capacity_probe["phase_id"]:
            raise HTTPException(409, "capacity probe phase changed")
        if client not in capacity_probe["clients"]:
            raise HTTPException(400, "client is not part of this capacity probe")
        if capacity_probe["start_at"] is None or time.time() < capacity_probe["start_at"]:
            raise HTTPException(409, "capacity probe has not started")
        if client in capacity_probe["reports"]:
            raise HTTPException(409, "client has already reported this phase")
        try:
            received_bytes = body["received_bytes"]
            duration_s = float(body["duration_s"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "received_bytes and duration_s must be numbers") from exc
        if (
            isinstance(received_bytes, bool)
            or not isinstance(received_bytes, int)
            or received_bytes <= 0
            or not math.isfinite(duration_s)
            or duration_s <= 0
        ):
            raise HTTPException(400, "received_bytes and duration_s must be positive")
        report = {
            "client": client,
            "received_bytes": received_bytes,
            "duration_s": duration_s,
            "goodput_mbps": round(received_bytes * 8 / duration_s / 1e6, 3),
        }
        capacity_probe["reports"][client] = report
        return {"reported": True}

    @app.get("/capacity-probe/data")
    async def capacity_probe_data(phase_id: str, client: str):
        if phase_id != capacity_probe["phase_id"]:
            raise HTTPException(409, "capacity probe phase changed")
        if client not in capacity_probe["clients"]:
            raise HTTPException(403, "client is not part of this capacity probe")
        if capacity_probe["start_at"] is None or time.time() < capacity_probe["start_at"]:
            raise HTTPException(425, "capacity probe has not started")

        async def payload():
            block = bytes(64 * 1024)
            for _ in range(128):
                yield block
                await asyncio.sleep(0)

        return StreamingResponse(
            payload(),
            media_type="application/octet-stream",
            headers={**no_cache, "Content-Length": str(8 * 1024 * 1024)},
        )

    # --- network emulation ------------------------------------------------

    @app.get("/traces")
    def traces():
        """Network traces a client can be assigned ("none" = unshaped)."""
        return network.available()

    @app.get("/network")
    def network_assignments():
        return network.assignments

    @app.post("/c/{client}/network")
    async def set_network(client: str, body: dict = Body(...)):
        """Assign a trace to a client; the trace restarts from its beginning."""
        try:
            network.assign(client, body["trace"])
        except KeyError:
            raise HTTPException(400, f"unknown trace {body.get('trace')!r}")
        log.write([{"type": "network", "client": client, "trace": body["trace"]}])
        return {"client": client, "trace": body["trace"]}

    async def send(client: str | None, data: bytes, media_type: str, headers: dict | None = None,
                   on_release=None) -> Response:
        """Send `data` to the client, paced by its trace if it has one.

        `on_release(server_ts)`, if given, is called right before the first byte leaves (after
        any pacing wait) and returns extra headers; server_ts is server wall-clock seconds.
        """
        send_times = network.schedule(client, len(data))
        headers = dict(headers or {})
        if send_times is not None:
            # Hold the headers until the first packet would arrive, so time-to-first-byte includes the RTT.
            await asyncio.sleep(max(send_times[0] - time.monotonic(), 0))
            headers["Content-Length"] = str(len(data))
        if on_release is not None:
            headers.update(on_release(time.time()))
        if send_times is None:
            return Response(data, media_type=media_type, headers=headers)
        return StreamingResponse(paced(data, send_times), media_type=media_type, headers=headers)

    @app.get("/ping")
    @app.get("/c/{client}/ping")
    async def ping(client: str | None = None):
        """Tiny response for client RTT measurement (paced by the client's trace, like content)."""
        return await send(client, b"pong", "text/plain", no_cache)

    # --- DASH content -------------------------------------------------------
    # Served at the root (unshaped) and under /c/{client}/ (shaped by that client's
    # trace). Segment URLs in the MPD are relative, so dash.js keeps the prefix.

    @app.get("/manifest.mpd")
    @app.get("/c/{client}/manifest.mpd")
    async def manifest(client: str | None = None, fixed: bool = False):
        """Live MPD; ?fixed=1 lists only the fixed representation (clients without ABR)."""
        if not stream.started:
            raise HTTPException(503, "stream not started; POST /start first")
        return await send(client, stream.live_mpd(fixed), "application/dash+xml", no_cache)

    @app.get("/{name}.m4s")
    @app.get("/c/{client}/{name}.m4s")
    async def media_file(name: str, client: str | None = None):
        """Init and media segments, named as in the MPD's SegmentTemplate. init.m4s is always
        the fixed representation's init segment (the sync client asks for it by that name)."""
        kind = ("init", stream.fixed_rep) if name == "init" else stream.files.get(f"{name}.m4s")
        if kind is None:
            raise HTTPException(404, f"no such file {name}.m4s")
        if kind[0] == "init":
            return await send(client, stream.init_path(kind[1]).read_bytes(), "video/mp4")
        _, rep, number = kind
        if not stream.is_available(number):
            raise HTTPException(404, f"segment {number} not available yet")
        return await send(client, stream.chunk_path(number, rep).read_bytes(), "video/mp4")

    # --- synchronized delivery ----------------------------------------------

    @app.get("/next-chunk")
    @app.get("/c/{client}/next-chunk")
    async def next_chunk(
        request: Request, client: str | None = None, mode: str = "sync"
    ):
        """Server-chosen next chunk and representation (see sync.py). Held until it should be sent."""
        pacing_enabled, abr_enabled = sync_mode_features(mode)
        arrival = time.time()  # before any hold or network queue
        clock = stream.clock()
        if clock is None:
            raise HTTPException(503, "stream not started; POST /start first")
        name = client or request.client.host
        try:
            report = parse_report(request.headers)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        sync.on_request(name, report, arrival)
        while True:
            decision = sync.choose(
                name, time.time(), clock, pacing_enabled, abr_enabled
            )
            if decision.chunk is None:
                return Response(status_code=204, headers={**no_cache, "X-Stream-End": "1"})
            wait = decision.wait_until - time.time()
            if wait <= 0.005:
                break
            await asyncio.sleep(wait)
            if stream.clock() != clock:  # restarted while holding
                raise HTTPException(409, "stream restarted")
        released = time.time()
        representation = decision.representation or stream.fixed_rep
        data = stream.chunk_path(decision.chunk, representation).read_bytes()

        def on_release(server_ts: float) -> dict:
            sync.commit(
                name, report.seq, decision, arrival, released, server_ts, len(data),
                clock, pacing_enabled,
            )
            st = sync.clients[name]
            return {
                "X-Chunk-Number": str(decision.chunk),
                "X-Chunk-Start": f"{clock.chunk_start(decision.chunk):.6f}",
                "X-Play-From": f"{decision.play_from:.6f}",
                "X-Skipped": f"{decision.skipped:.6f}",
                "X-Sync-Lag": f"{decision.lag:.6f}",
                "X-Predicted-Download": f"{decision.predicted_download:.6f}",
                "X-Representation": representation,
                "X-Bitrate": str(stream.representation_bandwidths[representation]),
                "X-Server-Arrival-Ts": f"{arrival * 1000:.3f}",
                "X-Server-Ts": f"{server_ts * 1000:.3f}",
                "X-Clock-Offset": f"{(st.theta or 0) * 1000:.3f}",
            }

        return await send(client, data, "video/mp4", no_cache, on_release)

    @app.get("/c/{client}/group")
    async def group_target(client: str, need: float, tput_kbps: float | None = None):
        """dash-abr-group: report the live delay this viewer needs, get the group's target delay.

        Paced like content (a viewer whose link is down can't report either). See groupsync.py.
        """
        now = time.time()
        before = group.target(now)
        target = group.report(client, need, now, tput_kbps)
        if abs(target - before) > 0.05:
            log.write([{"type": "group_target", "target_delay_s": target, "excluded": group.excluded(now)}])
        body = json.dumps({"target_delay_s": target}).encode()
        return await send(client, body, "application/json", no_cache)

    @app.get("/clients")
    async def clients(history: bool = False):
        """Per-viewer sync state: position, buffer, lag vs the group point, offset, throughput."""
        return sync.table(time.time(), stream.clock(), history)

    @app.post("/c/{client}/sync-state")
    async def sync_state(
        client: str, request: Request, response: Response, mode: str = "sync"
    ):
        """Refresh playback position and buffer between chunk requests."""
        pacing_enabled, _ = sync_mode_features(mode)
        clock = stream.clock()
        started_at = stream.started_at
        if clock is None or started_at is None:
            raise HTTPException(503, "stream not started; POST /start first")
        try:
            report = parse_report(request.headers)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        now = time.time()
        sync.on_playback_report(client, report, now)
        response.headers.update(no_cache)
        return {
            "started_at": _iso(started_at),
            **sync.pacing_state(time.time(), clock, pacing_enabled),
        }

    @app.get("/")
    def index():
        return FileResponse(CLIENT_DIR / "index.html")

    app.mount("/client", StaticFiles(directory=CLIENT_DIR), name="client")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--media", type=Path, default=ROOT / "media" / "circles_30s" / "dash", help="directory with manifest.mpd + chunks")
    parser.add_argument("--host", default="0.0.0.0", help="0.0.0.0 so other devices on the AP can connect")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--autostart", action="store_true", help="start the live clock on launch instead of waiting for POST /start")
    parser.add_argument("--traces", type=Path, default=TRACES_DIR, help="directory of Mahimahi (.mahi) traces")
    parser.add_argument("--rtt-ms", type=float, default=20, help="round-trip delay added for clients with a trace")
    parser.add_argument("--results", type=Path, default=RESULTS_DIR, help="where run event logs are written")
    parser.add_argument("--grace-s", type=float, default=30, help="after the stream ends, max wait for clients to finish before ending the run")
    parser.add_argument("--no-analyze", action="store_true", help="don't run scripts/analyze.py when a run ends")
    parser.add_argument("--fixed-rep", help="representation id for clients that don't adapt (sync, dash without ABR); default: highest bitrate")
    args = parser.parse_args()
    if sys.platform == "win32":
        # Default Windows timer resolution (~15.6 ms) is too coarse for packet pacing.
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)
    app = create_app(args.media, args.autostart, args.traces, args.rtt_ms, args.results, args.grace_s,
                     not args.no_analyze, args.fixed_rep)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
