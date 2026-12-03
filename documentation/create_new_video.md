## Creating a New Video
(run from repo root)

**If first time:**

Create a venv:
```
python -m venv .venv
```

Activate the venv (Windows PowerShell; on macOS/Linux use `source .venv/bin/activate`):
```
.venv\Scripts\Activate.ps1
```

Install dependencies (includes a bundled ffmpeg binary):
```
pip install -r requirements.txt
```

**If not first time:**

Activate the venv (Windows PowerShell; on macOS/Linux use `source .venv/bin/activate`):
```
.venv\Scripts\Activate.ps1
```

**Then:**

Generate the 30 s test video (`media/circles_30s/source/circles.mp4`), split it into DASH chunks (`media/circles_30s/dash/`), and log the ffmpeg commands to `media/circles_30s/ffmpeg_commands.log`:
```
python scripts/make_chunks.py --duration 30 --out media/circles_30s
```

To chunk your own video instead, run this from an empty output directory, with `input.mp4` as your video:
```
ffmpeg -i input.mp4 -an -c:v libx264 -pix_fmt yuv420p -r 30 -b:v 2M -maxrate 2M -bufsize 4M -g 30 -keyint_min 30 -sc_threshold 0 -flags +cgop -f dash -seg_duration 1 -use_template 1 -use_timeline 0 -init_seg_name init.m4s -media_seg_name 'seg_$Number%05d$.m4s' -adaptation_sets id=0,streams=v manifest.mpd
```

| Arg | What it does |
| --- | --- |
| `-i input.mp4` | Input video file. |
| `-an` | Drop audio (video-only stream). |
| `-c:v libx264` | Encode video as H.264 (supported by Chrome / MSE). |
| `-pix_fmt yuv420p` | Use 4:2:0 chroma subsampling, the pixel format browsers can decode. |
| `-r 30` | Output frame rate: 30 fps. |
| `-b:v 2M` | Target video bitrate: 2 Mbps. |
| `-maxrate 2M` | Cap the bitrate at 2 Mbps. |
| `-bufsize 4M` | Rate-control buffer size: how far the bitrate can spike above `-maxrate` over short spans. |
| `-g 30` | Max GOP size: a keyframe at least every 30 frames (1 s). |
| `-keyint_min 30` | Min keyframe interval: no keyframes closer than 30 frames, so keyframes land exactly every 30 frames. |
| `-sc_threshold 0` | Disable scene-cut detection, so the encoder doesn't add extra keyframes on scene changes. |
| `-flags +cgop` | Closed GOP: frames never reference across a keyframe, so each chunk decodes on its own. |
| `-f dash` | Output format: DASH (fMP4 segments + MPD manifest). |
| `-seg_duration 1` | Target segment (chunk) length: 1 s. |
| `-use_template 1` | Describe segments in the manifest with a `SegmentTemplate` (naming pattern) instead of listing each file. |
| `-use_timeline 0` | Use a fixed segment duration rather than a `SegmentTimeline`, so chunk N covers `[(N-1)s, Ns)`. |
| `-init_seg_name init.m4s` | Filename of the init segment (codec config, no frames). |
| `-media_seg_name 'seg_$Number%05d$.m4s'` | Filename pattern for media segments (`seg_00001.m4s`, ...). Single quotes stop the shell from expanding `$Number`. |
| `-adaptation_sets id=0,streams=v` | Put all video streams in one adaptation set (id 0) in the manifest. |
| `manifest.mpd` | Output manifest filename (segments are written alongside it). |
