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
- example dummy command
```
mkdir -p chunks

ffmpeg -i input.mp4 \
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
    -f hls \
    -hls_time 1 \
    -hls_segment_type fmp4 \
    -hls_flags independent_segments \
    -hls_playlist_type vod \
    -hls_segment_filename "chunks/seg_%05d.m4s" \
    chunks/playlist.m3u8
```
## Streaming Server
- the server stores chunks of video, split into chunks. e.g. with one second chunks, it'll look something like this:
	- the server should also maintain a **manifest**, which describes the available chunks, their durations, URLs, and available bitrate representations.

| File | Video timestamp |
| --- | --- |
| `segment_000.mp4` | 0–1 s |
| `segment_001.mp4` | 1–2 s |
| `segment_002.mp4` | 2–3 s |
| `segment_003.mp4` | 3–4 s |

- since the entire video is prerecorded, all chunks already exist on disk. the server should only allow clients to download chunks that would have been produced by a real livestream at that point.

**HTTP API**
- in standard streaming, the client directly specifies which chunk they want (we can support this)
- for the project, we'll implement a custom `/next-chunk`, which allows the server to override the decision

| Endpoint          | Purpose                                             |
| ----------------- | --------------------------------------------------- |
| `POST /start`     | Start the simulated livestream.                     |
| `GET /config`     | Return chunk duration, codec, stream metadata, etc. |
| `GET /init.mp4`   | Return video initialization segment.                |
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
GET /manifest.m3u8 (get the list of chunks)
GET /init.mp4
GET /segment_000.m4s
GET /segment_001.m4s
GET /segment_002.m4s
```
- after the client downloads the segment, it adds it to the playback buffer, and decodes/displays frames at the appropriate timestamps
- for livestreams, the client also periodically refreshes the manifest to discover newly available chunks.
