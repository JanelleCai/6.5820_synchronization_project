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

## Multiple Bitrates (for ABR)
dash.js ABR can only switch between the representations listed in the MPD, and `media/circles_30s` has just one. `media/circles_30s_ladder` is the same circles video encoded at 5 bitrates:
```
python scripts/make_chunks.py --ladder --duration 30 --out media/circles_30s_ladder
```
- the source is rendered at 1280x720 (`source/circles.mp4`), with the circles and text scaled so it is the same picture as the 360p video
- every rendition goes into one MPD (one `AdaptationSet`, one `Representation` each, id 0 = lowest); files are `init_<rep>.m4s` and `seg_<rep>_NNNNN.m4s`
- commands are logged to `media/circles_30s_ladder/ffmpeg_commands.log`

| Rep | Resolution | Bitrate | Measured (mean per 1 s segment) |
| --- | --- | --- | --- |
| 0 | 416x234 | 145 kbps | 148 kbps |
| 1 | 640x360 | 365 kbps | 368 kbps |
| 2 | 768x432 | 730 kbps | 732 kbps |
| 3 | 960x540 | 2 Mbps | 1997 kbps |
| 4 | 1280x720 | 3 Mbps | 2994 kbps |

- the rungs are the 30 fps H.264 ladder up to 720p from Apple's HLS authoring spec (`LADDER` in [scripts/make_chunks.py](../scripts/make_chunks.py) to change them)
- **constant bitrate**: the circles are so easy to compress that a normal encode undershoots its target several times over (the single-bitrate `circles_30s`, targeted at 2 Mbps, averages ~0.85 Mbps). Then the bitrates the MPD advertises, which are what ABR decides with, would be far off the real segment sizes. So each rendition is encoded CBR (`-b:v = -minrate = -maxrate`, 1 s `-bufsize`, `-x264-params nal-hrd=cbr`): x264 pads with filler data, and every segment is within ~10% of the nominal bitrate
- relative to the traces: `flat_0.6mbps` sustains rep 1 (365 kbps) but not rep 2; `flat_12mbps` sustains all of them

The ladder command (from `media/circles_30s_ladder/dash/`), on top of the single-bitrate flags above:
```
ffmpeg -i ../source/circles.mp4 -an \
    -map 0:v -filter:v:0 scale=416:234  -b:v:0 145k  -minrate:v:0 145k  -maxrate:v:0 145k  -bufsize:v:0 145k \
    -map 0:v -filter:v:1 scale=640:360  -b:v:1 365k  -minrate:v:1 365k  -maxrate:v:1 365k  -bufsize:v:1 365k \
    -map 0:v -filter:v:2 scale=768:432  -b:v:2 730k  -minrate:v:2 730k  -maxrate:v:2 730k  -bufsize:v:2 730k \
    -map 0:v -filter:v:3 scale=960:540  -b:v:3 2000k -minrate:v:3 2000k -maxrate:v:3 2000k -bufsize:v:3 2000k \
    -map 0:v -filter:v:4 scale=1280:720 -b:v:4 3000k -minrate:v:4 3000k -maxrate:v:4 3000k -bufsize:v:4 3000k \
    -c:v libx264 -pix_fmt yuv420p -r 30 -x264-params nal-hrd=cbr \
    -g 30 -keyint_min 30 -sc_threshold 0 -flags +cgop \
    -f dash -seg_duration 1 -use_template 1 -use_timeline 0 \
    -init_seg_name 'init_$RepresentationID$.m4s' -media_seg_name 'seg_$RepresentationID$_$Number%05d$.m4s' \
    -adaptation_sets id=0,streams=v manifest.mpd
```

| Arg | What it does |
| --- | --- |
| `-map 0:v` (once per rendition) | One output video stream per rendition, all from the same input. |
| `-filter:v:N scale=WxH` | Resolution of rendition N. |
| `-b:v:N` / `-minrate:v:N` / `-maxrate:v:N` | Target, minimum and maximum bitrate of rendition N, all equal: constant bitrate. |
| `-bufsize:v:N` | Rate-control buffer of 1 s of rendition N's bitrate, so each 1 s segment lands close to the target. |
| `-x264-params nal-hrd=cbr` | Strict CBR in x264: pads with filler data when the content needs fewer bits. |
| `-g 30 -keyint_min 30 -sc_threshold 0 -flags +cgop` | As above; identical for every rendition, so keyframes (and segments) line up and players can switch at any segment. |
| `$RepresentationID$` in the segment names | Rendition id (0-4), so the renditions' files don't collide. |

Serve it with `python server/server.py --media media/circles_30s_ladder/dash` (or `server.media` in an experiment config). `sync` and `sync-group-pacing`, plus dash modes without ABR, use one fixed rendition, by default the highest; `--fixed-rep <id>` picks another. `sync-abr-group` adapts each viewer across the ladder. See [server_client.md](server_client.md).

## Real Content: Big Buck Bunny (capped VBR)
The circles video is trivially easy to compress, so its segment sizes are whatever the rate control forces. `media/bbb_30s_ladder` is 30 s of [Big Buck Bunny](https://peach.blender.org/), the open-source Blender film, encoded the way real streaming services encode: the same 5-rung ladder, but **capped VBR**, so segment sizes follow the content.

- clip: 2:30–3:00 of the film (the rodent scene; complexity varies a lot within it), rendered at 1280x720, 30 fps, no audio, with the same burned-in `frame N  t=HH:MM:SS` overlay as circles, counted from the start of the clip (`source/bbb_sunflower_1080p_30fps_normal.mp4`, CRF 12)
- license: Big Buck Bunny is (c) 2008 Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/), www.bigbuckbunny.org. Credit it if you use the clip in a report or demo

To regenerate it:
1. Download and unzip the 2013 re-render, 1080p 30 fps (276 MB): `https://download.blender.org/demo/movies/BBB/bbb_sunflower_1080p_30fps_normal.mp4.zip`. It's 30 fps, so no frame-rate conversion is needed. The original 2008 files at `download.blender.org/peach/bigbuckbunny_movies/` are 24 fps
2. Run, with the path to the unzipped file:
```
python scripts/make_chunks.py --input <path>/bbb_sunflower_1080p_30fps_normal.mp4 --start 150 --duration 30 --ladder --out media/bbb_30s_ladder
```
`--input` works with any video: it cuts `--duration` s from `--start`, scales to 720p, converts to 30 fps and burns in the overlay. With `--input`, `--ladder` defaults to capped VBR (`--rc vbr`); `--rc cbr` forces constant bitrate.

**Capped VBR**: each rendition gets `-b:v <target> -maxrate <1.5 x target> -bufsize <1.5 x target>` (no `-minrate`, no filler). The encoder spends bits where the picture needs them, but never more than 1.5x the target over any ~1 s window (`VBR_PEAK` in [scripts/make_chunks.py](../scripts/make_chunks.py)). This is the usual setup for adaptive streaming; services typically cap at 1.1x–2x the average.

Measured per 1 s segment:

| Rep | Resolution | Target | Mean | Min | Max |
| --- | --- | --- | --- | --- | --- |
| 0 | 416x234 | 145 kbps | 139 kbps | 76 | 201 (1.38x) |
| 1 | 640x360 | 365 kbps | 334 kbps | 178 | 461 (1.26x) |
| 2 | 768x432 | 730 kbps | 661 kbps | 362 | 915 (1.25x) |
| 3 | 960x540 | 2 Mbps | 1800 kbps | 1077 | 2499 (1.25x) |
| 4 | 1280x720 | 3 Mbps | 2675 kbps | 1634 | 3635 (1.21x) |

- segments vary about 2x within a rendition, from 0.55x to 1.38x of the target, and none exceeds the 1.5x cap. Single-pass rate control lands ~10% under target on average
- the MPD's `bandwidth` is the **target** (what ffmpeg writes). Some segments are bigger than that, so a player picking a rung from `bandwidth` will sometimes underestimate the download, as with real VBR content
- the per-rung ffmpeg command is the ladder command above, with `-maxrate:v:N`/`-bufsize:v:N` at 1.5x the target and without `-minrate:v:N` and `-x264-params nal-hrd=cbr`. The exact commands are in `media/bbb_30s_ladder/ffmpeg_commands.log`

Serve it with `python server/server.py --media media/bbb_30s_ladder/dash`. Example experiment: [experiments/configs/dash_variants_bbb.yaml](../experiments/configs/dash_variants_bbb.yaml).
