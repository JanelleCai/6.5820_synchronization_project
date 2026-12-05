"""Make a test video (synthetic circles, or a clip of a real one) and segment it into DASH (fMP4) chunks.

Usage (from repo root):
    .venv/Scripts/python scripts/make_chunks.py            # Windows
    .venv/bin/python scripts/make_chunks.py                # macOS / Linux
    python scripts/make_chunks.py --duration 60 --out media/circles_60s   # different length, separate dir
    python scripts/make_chunks.py --ladder --out media/circles_30s_ladder # several bitrates (for ABR)
    python scripts/make_chunks.py --input bbb.mp4 --start 150 --ladder --out media/bbb_30s_ladder

Outputs <out>/source/<name>.mp4 (circles.mp4, or the input's name) and <out>/dash/ (default
<out> = media/circles_30s). Uses the ffmpeg binary bundled with the `imageio-ffmpeg` pip
package, so no system ffmpeg install is needed. Every ffmpeg command run is appended to
<out>/ffmpeg_commands.log.

--input cuts --duration seconds from --start of an existing video instead of drawing circles,
and burns in the same frame number / timestamp overlay (counted from the start of the clip).

--ladder renders the source at 720p and encodes the LADDER renditions into one MPD (one
Representation each, segments seg_<rep>_NNNNN.m4s). Rate control (--rc): `cbr` (default for
circles: the synthetic video is so simple that anything else undershoots every target) or
`vbr` (default for --input): capped VBR, the usual choice for real content, where each
rendition averages its target but peaks up to VBR_PEAK x the target on complex scenes.
"""

import argparse
import datetime
import shlex
import shutil
import subprocess
from pathlib import Path

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "media" / "circles_30s"

DURATION_S = 30
WIDTH, HEIGHT, FPS = 640, 360, 30

# Bitrate ladder for --ladder: (width, height, kbps), the 30 fps H.264 rungs up to 720p from
# Apple's HLS authoring spec. Representation ids are the list indices (0 = lowest).
# For --rc vbr, kbps is the average target.
LADDER = [
    (416, 234, 145),
    (640, 360, 365),
    (768, 432, 730),
    (960, 540, 2000),
    (1280, 720, 3000),
]

# Capped VBR (--rc vbr): -maxrate = VBR_PEAK x target, with a VBV buffer of 1 s of -maxrate so a
# 1 s segment can't run far past the cap.
VBR_PEAK = 1.5

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def run(args: list[str], cwd: Path, log: Path) -> None:
    # Log with plain "ffmpeg" so the command is copy-pasteable with any install.
    printable = shlex.join(["ffmpeg", *args])
    with log.open("a", encoding="utf-8") as f:
        f.write(f"# {datetime.datetime.now().isoformat(timespec='seconds')}  (cwd: {cwd.relative_to(ROOT)})\n")
        f.write(printable + "\n\n")
    print(f"$ {printable}")
    subprocess.run([FFMPEG, "-hide_banner", "-y", *args], cwd=cwd, check=True)


def overlay(scale: float) -> str:
    """drawtext filter: frame number + timestamp, top left; sizes are for 360p times `scale`."""
    return (
        "drawtext=text='frame %{n}  t=%{pts\\:hms}':"
        f"x={10 * scale:g}:y={10 * scale:g}:fontsize={24 * scale:g}:fontcolor=white:box=1:boxcolor=black@0.6"
    )


def make_source(out: Path, duration_s: int, width: int = WIDTH, height: int = HEIGHT) -> str:
    """Two colored circles moving around + a burned-in frame number / timestamp.

    The overlay text makes it easy to eyeball whether two clients are in sync. Geometry is in
    360p pixels, scaled to `height`, so every resolution shows the same picture.
    """
    k = height / HEIGHT

    def px(v: float) -> str:
        return f"{v * k:g}"

    # Red circle: Lissajous path. Blue circle: bounces horizontally.
    x1, y1 = f"(W/2+{px(220)}*cos(2*T))", f"(H/2+{px(120)}*sin(3*T))"
    x2, y2 = f"({px(60)}+(W-{px(120)})*abs(mod(T/4,2)-1))", f"(H/2+{px(60)}*sin(5*T))"
    in1 = f"lte(hypot(X-{x1},Y-{y1}),{px(40)})"
    in2 = f"lte(hypot(X-{x2},Y-{y2}),{px(30)})"
    geq = (
        f"geq="
        f"r='if({in1},255,25)':"
        f"g='if({in1},60,if({in2},120,25))':"
        f"b='if({in2},255,if({in1},60,40))'"
    )
    (out / "source").mkdir(parents=True, exist_ok=True)
    run(
        [
            "-f", "lavfi",
            "-i", f"color=c=black:s={width}x{height}:r={FPS}:d={duration_s}",
            "-vf", f"format=rgb24,{geq},{overlay(k)},format=yuv420p",
            "-c:v", "libx264", "-crf", "18",
            "source/circles.mp4",
        ],
        cwd=out,
        log=out / "ffmpeg_commands.log",
    )
    return "circles.mp4"


def make_source_from(out: Path, input_path: Path, start_s: float, duration_s: int,
                     width: int = WIDTH, height: int = HEIGHT) -> str:
    """Cut [start, start + duration) out of `input_path`: scaled to width x height, FPS fps,
    no audio, with the frame number / timestamp overlay (counted from the clip's start).

    Encoded near-losslessly (CRF 12), since the DASH renditions are encoded from it.
    """
    name = f"{input_path.stem}.mp4"
    (out / "source").mkdir(parents=True, exist_ok=True)
    run(
        [
            "-ss", f"{start_s:g}",  # before -i: fast seek, then decodes exactly from start_s
            "-t", str(duration_s),
            "-i", str(input_path.resolve()),
            "-an",
            "-vf", f"fps={FPS},scale={width}:{height}:flags=lanczos,setpts=PTS-STARTPTS,{overlay(height / HEIGHT)}",
            "-c:v", "libx264", "-crf", "12", "-preset", "slow", "-pix_fmt", "yuv420p",
            f"source/{name}",
        ],
        cwd=out,
        log=out / "ffmpeg_commands.log",
    )
    return name


def make_dash(out: Path, source: str) -> None:
    """Segment into 1 s fMP4 chunks + an MPD manifest (playable by dash.js / MSE)."""
    dash_dir = out / "dash"
    if dash_dir.exists():
        shutil.rmtree(dash_dir)
    dash_dir.mkdir(parents=True)
    run(
        [
            "-i", f"../source/{source}",
            "-an",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-r", str(FPS),
            "-b:v", "2M",
            "-maxrate", "2M",
            "-bufsize", "4M",
            "-g", str(FPS),
            "-keyint_min", str(FPS),
            "-sc_threshold", "0",
            "-flags", "+cgop",
            "-f", "dash",
            "-seg_duration", "1",
            "-use_template", "1",
            "-use_timeline", "0",
            "-init_seg_name", "init.m4s",
            "-media_seg_name", "seg_$Number%05d$.m4s",
            "-adaptation_sets", "id=0,streams=v",
            "manifest.mpd",
        ],
        cwd=dash_dir,
        log=out / "ffmpeg_commands.log",
    )


def make_dash_ladder(out: Path, source: str, rc: str) -> None:
    """Encode every LADDER rendition, keyframe-aligned, into one DASH adaptation set.

    rc = "cbr": constant bitrate, padded with filler data. rc = "vbr": capped VBR.
    """
    dash_dir = out / "dash"
    if dash_dir.exists():
        shutil.rmtree(dash_dir)
    dash_dir.mkdir(parents=True)
    per_rep = []
    for i, (w, h, kbps) in enumerate(LADDER):
        rate = f"{kbps}k"
        per_rep += ["-map", "0:v", f"-filter:v:{i}", f"scale={w}:{h}:flags=lanczos", f"-b:v:{i}", rate]
        if rc == "cbr":
            per_rep += [f"-minrate:v:{i}", rate, f"-maxrate:v:{i}", rate, f"-bufsize:v:{i}", rate]
        else:
            peak = f"{round(kbps * VBR_PEAK)}k"
            per_rep += [f"-maxrate:v:{i}", peak, f"-bufsize:v:{i}", peak]
    run(
        [
            "-i", f"../source/{source}",
            "-an",
            *per_rep,
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-r", str(FPS),
            # CBR with filler data: the synthetic video is so simple that the encoder would
            # otherwise undershoot every target several times over.
            *(["-x264-params", "nal-hrd=cbr"] if rc == "cbr" else []),
            "-g", str(FPS),
            "-keyint_min", str(FPS),
            "-sc_threshold", "0",
            "-flags", "+cgop",
            "-f", "dash",
            "-seg_duration", "1",
            "-use_template", "1",
            "-use_timeline", "0",
            "-init_seg_name", "init_$RepresentationID$.m4s",
            "-media_seg_name", "seg_$RepresentationID$_$Number%05d$.m4s",
            "-adaptation_sets", "id=0,streams=v",
            "manifest.mpd",
        ],
        cwd=dash_dir,
        log=out / "ffmpeg_commands.log",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=DURATION_S, help="video length in seconds")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: media/circles_30s)")
    parser.add_argument("--ladder", action="store_true", help="720p source, encoded at every LADDER bitrate")
    parser.add_argument("--input", type=Path, help="cut the clip from this video instead of drawing circles")
    parser.add_argument("--start", type=float, default=0, help="with --input: clip start (s)")
    parser.add_argument("--rc", choices=["cbr", "vbr"], help="--ladder rate control (default: cbr for circles, vbr for --input)")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    size = LADDER[-1][:2] if args.ladder else (WIDTH, HEIGHT)
    if args.input:
        source = make_source_from(out, args.input, args.start, args.duration, *size)
    else:
        source = make_source(out, args.duration, *size)
    if args.ladder:
        make_dash_ladder(out, source, args.rc or ("vbr" if args.input else "cbr"))
    else:
        make_dash(out, source)
    print(f"\nDone. Chunks in {out / 'dash'}, commands logged to {out / 'ffmpeg_commands.log'}")
