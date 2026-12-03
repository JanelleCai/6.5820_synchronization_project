## reference software 
- FFmpeg 
	- we use this for video encoding, segmentation, and preprocessing
- there are two open source *protocols* for live streaming, both of which provide client implementations that we can test out as a baseline
	- HLS (http live streaming). client is: https://github.com/video-dev/hls.js
	- DASH (dynamic adaptive streaming over http). client is: https://github.com/Dash-Industry-Forum/dash.js
- MSE (media source extensions) is something we can use to implement our custom chunk downloading, buffering, and playback control (for our custom client / protocol): https://developer.mozilla.org/en-US/docs/Web/API/MediaSource

## AP Experiment Setup
- we want to be able to use the same server/client in simulation and in person on the actual AP

<img src="attachments/pasted-image-20261203130020.png" width="436">

## Design
- we will use *prerecorded video* to simulate the livestream
- the components we need to implement
	- streaming server: 
		- maintain a simulated "live timestamp"
		- serve chunks over HTTP
		- (part of project) track client playback states, make synchronization decisions
	- streaming client: 
		- request chunks
		- buffer and decode video
		- play video
		- (part of project) report playback state to the server
	- (part of project) video preprocessing: not strictly required for the server, but we'll likely need this in our frame selection method. 
- system diagram

<img src="attachments/pasted-image-20261203135040.png" width="427">

- with our modifications:

<img src="attachments/pasted-image-20261203135057.png" width="431">

## Creating the Video/Chunks
- we can use FFmpeg to generate the fragmented MP4 chunks
- we want it to be consumable by the browser's MSE (media source extensions) API
- we use **DASH** (not HLS): Chrome has no native HLS support, but dash.js / our own MSE client can consume DASH fMP4 segments directly
- example command (segments `input.mp4` into 1 s fMP4 chunks + an MPD manifest)
```
mkdir -p chunks && cd chunks

ffmpeg -i ../input.mp4 \
    -an \
    -c:v libx264 \
    -pix_fmt yuv420p \
    -r 30 \
    -b:v 2M \
    -maxrate 2M \
    -bufsize 4M \
    -g 30 \
    -keyint_min 30 \
    -sc_threshold 0 \
    -flags +cgop \
    -f dash \
    -seg_duration 1 \
    -use_template 1 \
    -use_timeline 0 \
    -init_seg_name init.m4s \
    -media_seg_name 'seg_$Number%05d$.m4s' \
    -adaptation_sets "id=0,streams=v" \
    manifest.mpd
```
- notes on the flags
	- `-g 30 -keyint_min 30 -sc_threshold 0 -flags +cgop`: exactly one keyframe every 30 frames (= 1 s), so every chunk starts with a keyframe and is independently decodable
	- `-use_template 1 -use_timeline 0`: manifest uses a `SegmentTemplate` with a fixed duration, so chunk `N` covers `[(N-1)*1s, N*1s)` and the server can compute the live edge without parsing a timeline
	- `$Number%05d$` is a DASH template variable (quote it so the shell doesn't expand `$Number`)
	- output: `init.m4s` (init segment: codec config, no frames), `seg_00001.m4s` ... (media segments), `manifest.mpd`
	- to play a chunk via MSE: `appendBuffer(init.m4s)` once, then `appendBuffer(seg_N.m4s)` for each chunk
- for later: add more renditions (e.g. `-map 0:v -map 0:v` with per-stream `-b:v:0` / `-b:v:1` / `-s:v:1`) for bitrate adaptation; `-streaming 1 -ldash 1` for low-latency DASH

### Test video
- `scripts/make_chunks.py` generates a 10 s, 640x360, 30 fps test video (two moving circles + burned-in frame number / timestamp, handy for eyeballing sync between clients) and segments it with the command above
- setup and run (from repo root):
```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # bundles a static ffmpeg build, no system install needed
.venv/Scripts/python scripts/make_chunks.py
```
- outputs: `media/source/circles.mp4`, `media/dash/` (chunks + `manifest.mpd`); exact ffmpeg commands are logged to `media/ffmpeg_commands.log`
## Streaming Server
- the server stores chunks of video, split into chunks. e.g. with one second chunks, it'll look something like this:
	- the server should also maintain a **manifest**, which describes the available chunks, their durations, URLs, and available bitrate representations.

| File | Video timestamp |
| --- | --- |
| `seg_00001.m4s` | 0–1 s |
| `seg_00002.m4s` | 1–2 s |
| `seg_00003.m4s` | 2–3 s |
| `seg_00004.m4s` | 3–4 s |

- since the entire video is prerecorded, all chunks already exist on disk. the server should only allow clients to download chunks that would have been produced by a real livestream at that point.

**HTTP API**
- in standard streaming, the client directly specifies which chunk they want (we can support this)
- for the project, we'll implement a custom `/next-chunk`, which allows the server to override the decision

| Endpoint          | Purpose                                             |
| ----------------- | --------------------------------------------------- |
| `POST /start`     | Start the simulated livestream.                     |
| `GET /config`     | Return chunk duration, codec, stream metadata, etc. |
| `GET /init.m4s`   | Return video initialization segment.                |
| `GET /next-chunk` | Select and return the next chunk for a client.      |
| `POST /state`     | Receive periodic playback state updates.            |
| `GET /metrics`    | Return experiment measurements.                     |

**project specific, not in baseline server**
the server maintains an in-memory table such as:

| Client | Playback position | Buffer remaining | Throughput | Live delay |
| ------ | ----------------- | ---------------- | ---------- | ---------- |
| A      | 20.0 s            | 2.0 s            | 8 Mbps     | 3.0 s      |
| B      | 19.8 s            | 1.5 s            | 5 Mbps     | 3.2 s      |
| C      | 15.2 s            | 0.8 s            | 2.4 Mbps   | 7.8 s      |

Assuming the current live edge is 23 seconds.

The synchronization algorithm uses this table to select an appropriate next chunk or playback action for each client.

## Streaming Client
- the client requests chunks over HTTP (rather than the server continuously pushing video)
- e.g. 
```
GET /manifest.mpd (get the list of chunks)
GET /init.m4s
GET /seg_00001.m4s
GET /seg_00002.m4s
GET /seg_00003.m4s
```
- after the client downloads the segment, it adds it to the playback buffer, and decodes/displays frames at the appropriate timestamps
- for livestreams, the client also periodically refreshes the manifest to discover newly available chunks.
