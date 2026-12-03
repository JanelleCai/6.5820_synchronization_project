"""Generate a synthetic test video and segment it into DASH (fMP4) chunks.

Usage (from repo root):
    .venv/Scripts/python scripts/make_chunks.py            # Windows
    .venv/bin/python scripts/make_chunks.py                # macOS / Linux
    python scripts/make_chunks.py --duration 60 --out media/circles_60s   # different length, separate dir

Outputs <out>/source/circles.mp4 and <out>/dash/ (default <out> = media/circles_30s). Uses the
ffmpeg binary bundled with the `imageio-ffmpeg` pip package, so no system ffmpeg
install is needed. Every ffmpeg command run is appended to <out>/ffmpeg_commands.log.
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

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def run(args: list[str], cwd: Path, log: Path) -> None:
    # Log with plain "ffmpeg" so the command is copy-pasteable with any install.
    printable = shlex.join(["ffmpeg", *args])
    with log.open("a", encoding="utf-8") as f:
        f.write(f"# {datetime.datetime.now().isoformat(timespec='seconds')}  (cwd: {cwd.relative_to(ROOT)})\n")
        f.write(printable + "\n\n")
    print(f"$ {printable}")
    subprocess.run([FFMPEG, "-hide_banner", "-y", *args], cwd=cwd, check=True)


def make_source(out: Path, duration_s: int) -> None:
    """Two colored circles moving around + a burned-in frame number / timestamp.

    The overlay text makes it easy to eyeball whether two clients are in sync.
    """
    # Red circle: Lissajous path. Blue circle: bounces horizontally.
    x1, y1 = "(W/2+220*cos(2*T))", "(H/2+120*sin(3*T))"
    x2, y2 = "(60+(W-120)*abs(mod(T/4,2)-1))", "(H/2+60*sin(5*T))"
    in1 = f"lte(hypot(X-{x1},Y-{y1}),40)"
    in2 = f"lte(hypot(X-{x2},Y-{y2}),30)"
    geq = (
        f"geq="
        f"r='if({in1},255,25)':"
        f"g='if({in1},60,if({in2},120,25))':"
        f"b='if({in2},255,if({in1},60,40))'"
    )
    drawtext = (
        "drawtext=text='frame %{n}  t=%{pts\\:hms}':"
        "x=10:y=10:fontsize=24:fontcolor=white:box=1:boxcolor=black@0.6"
    )
    (out / "source").mkdir(parents=True, exist_ok=True)
    run(
        [
            "-f", "lavfi",
            "-i", f"color=c=black:s={WIDTH}x{HEIGHT}:r={FPS}:d={duration_s}",
            "-vf", f"format=rgb24,{geq},{drawtext},format=yuv420p",
            "-c:v", "libx264", "-crf", "18",
            "source/circles.mp4",
        ],
        cwd=out,
        log=out / "ffmpeg_commands.log",
    )


def make_dash(out: Path) -> None:
    """Segment into 1 s fMP4 chunks + an MPD manifest (playable by dash.js / MSE)."""
    dash_dir = out / "dash"
    if dash_dir.exists():
        shutil.rmtree(dash_dir)
    dash_dir.mkdir(parents=True)
    run(
        [
            "-i", "../source/circles.mp4",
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=DURATION_S, help="video length in seconds")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: media/circles_30s)")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    make_source(out, args.duration)
    make_dash(out)
    print(f"\nDone. Chunks in {out / 'dash'}, commands logged to {out / 'ffmpeg_commands.log'}")
