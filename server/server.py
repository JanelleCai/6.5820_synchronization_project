"""Baseline DASH streaming server that simulates a livestream from prerecorded chunks.

All chunks already exist on disk (produced by scripts/make_chunks.py). The server
keeps a simulated live clock: after POST /start, chunk N only becomes downloadable
once a real encoder would have finished producing it. The static ffmpeg manifest is
rewritten into a dynamic (live) MPD so standard DASH clients (dash.js) treat the
stream as live.

Usage (from repo root, venv active):
    python server/server.py                     # serve media/circles_30s/dash on :8000
    python server/server.py --autostart         # start the live clock immediately
"""

import argparse
import datetime as dt
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = ROOT / "client"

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


class LiveStream:
    """Simulated livestream over prerecorded DASH chunks.

    Segment numbering follows the MPD SegmentTemplate: segment `start_number + k`
    covers media time [k*d, (k+1)*d) and becomes available at
    `started_at + (k+1)*d`, i.e. once it would have been fully encoded live.
    """

    def __init__(self, media_dir: Path):
        self.media_dir = media_dir
        self.static_mpd = ET.parse(media_dir / "manifest.mpd")
        template = self.static_mpd.getroot().find(f".//{_q('SegmentTemplate')}")
        self.seg_duration = int(template.get("duration")) / int(template.get("timescale"))
        self.start_number = int(template.get("startNumber", "1"))
        self.num_segments = len(list(media_dir.glob("seg_*.m4s")))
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

    def is_available(self, number: int) -> bool:
        k = number - self.start_number
        if not (0 <= k < self.num_segments) or not self.started:
            return False
        return self.live_edge() >= (k + 1) * self.seg_duration

    # --- manifest ---------------------------------------------------------

    def live_mpd(self) -> bytes:
        """Rewrite ffmpeg's static MPD into a dynamic (live) one."""
        tree = ET.ElementTree(ET.fromstring(ET.tostring(self.static_mpd.getroot())))
        mpd = tree.getroot()
        now = dt.datetime.now(dt.timezone.utc)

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
        }


def create_app(media_dir: Path, autostart: bool = False) -> FastAPI:
    stream = LiveStream(media_dir)
    if autostart:
        stream.start()

    app = FastAPI(title="DASH live simulation server")
    no_cache = {"Cache-Control": "no-store"}

    @app.post("/start")
    def start():
        """(Re)start the simulated livestream from the first chunk."""
        stream.start()
        return stream.config()

    @app.get("/config")
    def config():
        return stream.config()

    @app.get("/time")
    def time():
        """Server wall clock for DASH UTCTiming (urn:mpeg:dash:utc:http-iso:2014)."""
        return Response(_iso(dt.datetime.now(dt.timezone.utc)), media_type="text/plain", headers=no_cache)

    @app.get("/manifest.mpd")
    def manifest():
        if not stream.started:
            raise HTTPException(503, "stream not started; POST /start first")
        return Response(stream.live_mpd(), media_type="application/dash+xml", headers=no_cache)

    @app.get("/init.m4s")
    def init_segment():
        return FileResponse(media_dir / "init.m4s", media_type="video/mp4")

    @app.get("/seg_{number:int}.m4s")
    def media_segment(number: int):
        if not stream.is_available(number):
            raise HTTPException(404, f"segment {number} not available yet")
        return FileResponse(media_dir / f"seg_{number:05d}.m4s", media_type="video/mp4")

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
    args = parser.parse_args()
    uvicorn.run(create_app(args.media, args.autostart), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
