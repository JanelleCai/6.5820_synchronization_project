"""Generate a synthetic test video and segment it into DASH (fMP4) chunks.

Usage (from repo root):
    .venv/Scripts/python scripts/make_chunks.py            # Windows
    .venv/bin/python scripts/make_chunks.py                # macOS / Linux

Uses the ffmpeg binary bundled with the `imageio-ffmpeg` pip package, so no
system ffmpeg install is needed. Every ffmpeg command run is appended to
media/ffmpeg_commands.log.
"""

import datetime
import shlex
import shutil
import subprocess
from pathlib import Path

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parent.parent
MEDIA = ROOT / "media"
SOURCE = MEDIA / "source" / "circles.mp4"
DASH_DIR = MEDIA / "dash"
LOG = MEDIA / "ffmpeg_commands.log"

DURATION_S = 10
WIDTH, HEIGHT, FPS = 640, 360, 30

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def run(args: list[str], cwd: Path) -> None:
    # Log with plain "ffmpeg" so the command is copy-pasteable with any install.
    printable = shlex.join(["ffmpeg", *args])
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"# {datetime.datetime.now().isoformat(timespec='seconds')}  (cwd: {cwd.relative_to(ROOT)})\n")
        f.write(printable + "\n\n")
    print(f"$ {printable}")
    subprocess.run([FFMPEG, "-hide_banner", "-y", *args], cwd=cwd, check=True)


def make_source() -> None:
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
    SOURCE.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-f", "lavfi",
            "-i", f"color=c=black:s={WIDTH}x{HEIGHT}:r={FPS}:d={DURATION_S}",
            "-vf", f"format=rgb24,{geq},{drawtext},format=yuv420p",
            "-c:v", "libx264", "-crf", "18",
            SOURCE.relative_to(MEDIA).as_posix(),
        ],
        cwd=MEDIA,
    )


def make_dash() -> None:
    """Segment into 1 s fMP4 chunks + an MPD manifest (playable by dash.js / MSE)."""
    if DASH_DIR.exists():
        shutil.rmtree(DASH_DIR)
    DASH_DIR.mkdir(parents=True)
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
        cwd=DASH_DIR,
    )


if __name__ == "__main__":
    MEDIA.mkdir(exist_ok=True)
    make_source()
    make_dash()
    print(f"\nDone. Chunks in {DASH_DIR}, commands logged to {LOG}")
