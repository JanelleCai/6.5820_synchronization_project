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
- system diagram (edit: we'll use a DASH client initially and only use MSE if we find that there isn't enough flexibility with DASH)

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
- `scripts/make_chunks.py` generates a 30 s, 640x360, 30 fps test video (two moving circles + burned-in frame number / timestamp, handy for eyeballing sync between clients) and segments it with the command above
- setup and run (from repo root):
```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # bundles a static ffmpeg build, no system install needed
.venv/Scripts/python scripts/make_chunks.py
```
- outputs (in `media/circles_30s/`): `source/circles.mp4`, `dash/` (chunks + `manifest.mpd`); exact ffmpeg commands are logged to `ffmpeg_commands.log`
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
- the baseline client will request specific chunks, as shown below: 
```
GET /manifest.mpd (get the list of chunks)
GET /init.m4s
GET /seg_00001.m4s
GET /seg_00002.m4s
GET /seg_00003.m4s
```
- synced clients will send a GET request for a chunk without specifying which chunk
- after the client downloads the segment, it adds it to the playback buffer, and decodes/displays frames at the appropriate timestamps
- for livestreams, the client also periodically refreshes the manifest to discover newly available chunks.

----

## Baseline Implementation
- stock DASH, no project logic yet: [server/server.py](../server/server.py) (FastAPI) + [client/](../client/) (dash.js 4.7.4)
- run (venv active, chunks generated, see [create_new_video.md](create_new_video.md)):
```
python server/server.py              # then open http://localhost:8000, click "Start stream", then "Join stream"
python server/server.py --autostart  # start the live clock on launch instead of on POST /start
```
- other devices on the AP connect to `http://<server-ip>:8000` (server binds `0.0.0.0`)

**livestream simulation (server)**
- `POST /start` sets the stream start time (`availabilityStartTime`); restarting resets it
- the static ffmpeg MPD is rewritten into a live one (`type="dynamic"`, `minimumUpdatePeriod=1s`), so dash.js re-fetches it and plays at the live edge
- chunk N (covering `[N-1, N)` s) is only served once `now >= start + N` s, otherwise `404`; this is the hook for future server-side chunk selection
- once the last chunk is available, the MPD gets `mediaPresentationDuration` and drops `minimumUpdatePeriod`, which ends the stream on the clients
- `<UTCTiming>` points clients at `GET /time` so they sync clocks to the server (no internet time server needed on the AP)
- **multiple bitrates**: the MPD can have several representations (e.g. `--media media/circles_30s_ladder/dash`). `--fixed-rep <id>` (default the highest bitrate) is used by clients without ABR and as the initial MSE representation for fixed-quality sync. `sync-abr-group` starts at the lowest rung and adapts each viewer independently; plain `sync` and `sync-group-pacing` use the fixed representation. Dash modes without ABR also use only the fixed representation (`manifest.mpd?fixed=1`). `/config` lists the `representations` and `fixed_rep`; each representation includes its codec metadata. File names come from the MPD's `SegmentTemplate` (`seg_NNNNN.m4s` for one representation, `seg_<rep>_NNNNN.m4s` for the ladder)

| Endpoint | Purpose |
| --- | --- |
| `POST /start` | Start / restart the simulated livestream. |
| `GET /config` | Stream metadata + current live edge (JSON); the browser passes `?mode=` so the group-pacing fields match its sync mode. |
| `GET /time` | Server UTC time for client clock sync. |
| `GET /manifest.mpd` | Live MPD (`503` before `/start`); `?fixed=1`: only the fixed representation. |
| `GET /init.m4s` | Init segment of the fixed representation (`init_<rep>.m4s` for the others). |
| `GET /seg_NNNNN.m4s`, `/seg_<rep>_NNNNN.m4s` | Media chunk (`404` until it's "live"). |
| `GET /` | Client page. |

**client**
- `sync-abr-group` selects the highest representation whose nominal bitrate is at most 75% of that viewer's measured throughput; before a throughput sample it starts at the lowest rung. Switching representations appends that rung's initialization segment (and changes the MSE codec type when needed). The same synchronized chunk timestamps and group playback pacing apply at every quality
- dash.js settings: `streaming.abr.autoSwitchBitrate.video = false` (no ABR), `streaming.liveCatchup.enabled = false` (no playback-rate catch-up)
	- modes turn them on: `?mode=dash-abr`, `dash-catchup`, `dash-abr-catchup` (`dash` = both off); `dash-abr-adaptive` / `dash-abr-group` replace dash.js catch-up with our own controller (see [Group Delay](#group-delay-server-coordinated-dashjs-dash-abr-group))
	- ABR picks among the MPD's representations, so it needs a multi-bitrate video (`media/circles_30s_ladder`, see [create_new_video.md](create_new_video.md)). Modes without ABR request `manifest.mpd?fixed=1`, which lists only the server's fixed representation
	- catch-up (dash.js 4.7.4 default mode) plays at 0.5x–1.5x, a sigmoid of latency − target, and holds 1x while stalled with a low buffer. `?max_drift=<s>` also lets it seek to the live point when the latency is more than that above the target (off by default)
	- `?live_delay=<s>` overrides the target live delay (default: the MPD's 3 s). dash.js also caps its buffer at this delay (`MediaPlayerModel.getStableBufferTime` = min(stable buffer time, live delay)), so below the top rung a viewer never buffers more than about the live delay
	- the `join` event logs `abr` / `catchup` / `max_drift`, dash samples log `rate` (`video.playbackRate`), and `chunk` events log the representation's nominal `bitrate`
	- with catch-up on a link that can't sustain the bitrate, the slow viewer plays at 1.5x and drains its buffer faster: more stall time, and dash.js jumps forward over the empty buffer a couple of times (counted as skips)
- target latency is the MPD's `suggestedPresentationDelay` (3 s)
- "Join" waits until the live edge is >= 3 s; otherwise dash.js would start at t=0 with almost no buffer, and with catch-up disabled it would stall every chunk
- shows playback position, live latency, buffer level, stall count, and the last chunk fetched
- "Restart experiment" calls `POST /start`; every joined client polls `/config` each second and automatically rejoins when the stream start time changes, so one click restarts all viewers
- pings `GET /c/{id}/ping` every second (from page load, joined or not) and shows the last RTT plus min/avg/max over the last 10 pings; the ping is paced by the client's trace, so it includes the emulated RTT and queues behind in-flight segment downloads
- stats freeze when the stream ends (dash.js live latency would otherwise keep growing)
- when testing several clients on one machine, use separate windows, not tabs: background tabs get throttled and can stall

## Network Emulation (trace-paced server)
- real browsers play the stream, and the server paces each client's responses by a network trace
- code: [server/netsim.py](../server/netsim.py) (`TraceLink`, `NetworkEmulator`), wired into [server/server.py](../server/server.py); tests in [tests/test_netsim.py](../tests/test_netsim.py) (`python -m unittest discover tests`)

**client identity**
- each client has an id: open `http://localhost:8000/?client=A&trace=flat_12mbps` (both params optional). Without `client=`, a random id is generated per page load and *not* written to the URL, so copied / duplicated tabs don't end up sharing an id (two pages with the same id share one trace and one link on the server). The selected trace is kept in the URL
- the client requests content under `/c/{id}/` (`/c/A/manifest.mpd`, `/c/A/seg_00001.m4s`, ...); segment URLs in the MPD are relative, so dash.js keeps the prefix automatically
- root URLs (`/manifest.mpd`, ...) are never shaped

**traces**
- [traces/](../traces/) holds Mahimahi traces (`.mahi`): one line per 1500 B packet delivery opportunity (ms); the trace repeats with period = last timestamp
- `flat_12mbps.mahi` (`1`: one packet every 1 ms) and `flat_0.6mbps.mahi` (`20`: one packet every 20 ms)
- `oboe*.mahi`: real video sessions from the Oboe dataset; source, conversion and stats in [traces.md](traces.md)
- for reference, the 30 s test video averages ~0.85 Mbps (max ~1.0 Mbps per chunk), so 12 Mbps plays smoothly and 0.6 Mbps steadily falls behind
- add a trace by dropping a `.mahi` file into `traces/` (e.g. a pset3 trace rescaled with `scale_trace.py`) and restarting the server

**selecting a trace**
- the "Network" dropdown in the client UI; changing it (or joining) sends `POST /c/{id}/network {"trace": "<name>"}`, which restarts that client's trace from its beginning
- `none` = unshaped

**how pacing works**
- the trace runs in wall-clock time from when it's assigned; delivery opportunities that pass while the client isn't downloading are lost (unlike pset3's `ttd`, which only advances on use)
- each response: the first packet can't leave before `now + RTT` (`--rtt-ms`, default 20); packets then use the next unused opportunities, so concurrent requests from one client queue behind each other
- the response headers are held until the first packet's time (realistic time-to-first-byte), then the body is streamed in 1500 B pieces at the scheduled times (pieces due within 5 ms are sent together)
- on Windows the server raises the timer resolution to 1 ms (`timeBeginPeriod`) for accurate pacing
- not modeled: loss, TCP dynamics, and a shared bottleneck between clients (each client has an independent link)

| Endpoint | Purpose |
| --- | --- |
| `GET /traces` | Available traces (+ average Mbps). |
| `POST /c/{id}/network` | Assign a trace to client `id` (restarts it). |
| `GET /network` | Current client → trace assignments. |
| `GET /c/{id}/manifest.mpd`, `/c/{id}/init.m4s`, `/c/{id}/seg_NNNNN.m4s` | Same as the root endpoints, paced by the client's trace. |

**verified** (headless Chrome, two clients, 30 s video): 12 Mbps client: 0 stalls, latency constant 3.17 s, ~8–9 Mbps measured per chunk (RTT included); 0.6 Mbps client: ~1.5 s per chunk, 0.59 Mbps measured, stalls every chunk, latency growing 5 s → 14 s

## Synchronized Delivery (server picks the next chunk)
- code: [server/sync.py](../server/sync.py) (`SyncController`, `StreamClock`; no FastAPI imports, so it can be unit tested), the `/next-chunk` route in [server/server.py](../server/server.py), the MSE client [client/sync_player.js](../client/sync_player.js); tests in [tests/test_sync.py](../tests/test_sync.py)
- client page: `?mode=sync` (default) or `?mode=dash` (baseline). Shared UI is in [client/common.js](../client/common.js), including the 1 s ping (both modes show Ping RTT). On a shaped link each ping takes one packet slot, so it can delay a chunk download by one slot
- why the server picks instead of the client seeking: the skip rides on a request the viewer was making anyway, so there is no extra round trip and no aborted download. The download time the server measures is the one it predicts with

**request headers (viewer → server)**, on every `GET /c/{id}/next-chunk?seq=K`; times are ms on the viewer's clock (`performance.timeOrigin + performance.now()`)

| Header | Meaning |
| --- | --- |
| `X-Seq` | request number |
| `X-Playhead` | `video.currentTime` (media s; chunks keep their own timestamps, so this is stream time) |
| `X-Playing` | 1 = playback running (started, not paused). A stall still counts; the server caps extrapolation at the buffer end |
| `X-Buffer` | seconds buffered ahead of the playhead |
| `X-Playback-Rate` | current video playback rate; used to extrapolate media position and buffer exhaustion |
| `X-Client-Ts` | when this request was sent |
| `X-Prev-Seq`, `X-Prev-Client-Ts` | previous request and when it was sent (Resource Timing `requestStart`) |
| `X-Prev-Server-Ts` | echo of the previous response's `X-Server-Ts` |
| `X-Prev-Resp-Start`, `X-Prev-Resp-End` | previous response: first byte / last byte received (Resource Timing `responseStart` / `responseEnd`) |
| `X-Prev-Bytes` | previous chunk size |
| `X-Start-Delay` | newest measured restart delay (ms): from "chunk in / jump issued" to frames moving again |

**periodic playback report**: every sync client also posts `X-Playhead`, `X-Playing`, `X-Buffer`, `X-Playback-Rate`, and `X-Client-Ts` to `POST /c/{id}/sync-state` every 250 ms. This refreshes the controller's buffer estimate between chunk requests without consuming or replacing the outstanding download measurement.

**response headers (server → viewer)**: `X-Chunk-Number`, `X-Chunk-Start`, `X-Play-From` (exact media time to start at, possibly inside the chunk), `X-Skipped`, `X-Representation` / `X-Bitrate` (selected quality), `X-Server-Arrival-Ts` (stamped when the request arrives, before any hold or network queue), `X-Server-Ts` (stamped right before the first byte leaves, after the hold and the netsim wait), `X-Clock-Offset`, `X-Predicted-Download`, `X-Sync-Lag`. `204` + `X-Stream-End` once everything has been sent

**server math** (per viewer, server clock)
- clock offset (NTP style, from the previous exchange): T1 = prev send, T2 = server arrival, T3 = server_ts, T4 = prev first byte; θ = ((T2 − T1) + (T3 − T4)) / 2, RTT = (T4 − T1) − (T3 − T2). The sample with the lowest RTT of the last 10 wins
- download model: first-byte delay (T4 + θ − T3) + bytes / throughput, where throughput = bytes / (resp_end − resp_start). The server knows each chunk's exact size, so it predicts the download of the chunk it's about to send
- playhead now = reported playhead + elapsed since `X-Client-Ts` × `X-Playback-Rate` (if running), capped at playhead + buffer
- `sync` uses the fixed group point G(t) = (t − start) − target_delay and holds all clients at 1×. `sync-group-pacing` and `sync-abr-group` use the shared dynamic group point: D starts at the configured target delay (3 s) and grows only when a strict majority of recently reporting viewers are playing with ≤1 s buffered; then clients play at 0.95×. When at least half have ≥2 s buffered, they play at 1.05× to return D toward its baseline. Recovery continues until the baseline is reached unless a low-buffer majority returns; with no recent playing reports, any extra delay is also recovered at 1.05×. Otherwise the group returns to 1×. D is capped at baseline + 5 s; reports older than 5 s do not count
- a single low-buffer viewer cannot slow a group of two or more; fresh startup/paused reports count in the quorum but not as low-buffer viewers. A single reporting viewer may pace itself. `sync-abr-group` selects each viewer's highest representation at or below 75% of its measured throughput (the lowest rung is used before the first measurement); different viewers can use different qualities while targeting the same media timestamp. `GET /config` exposes `group_playback_rate`, `group_target_delay_s`, and quorum counts; periodic playback reports return the current pacing state to each sync client
- the viewer starts playing what we send at `t_play` = when the chunk arrives or its buffer runs out, whichever is later. Add the restart delay when playback will jump or restart after a stall
- decision: if G(t_play) is within 0.1 s of the next contiguous chunk's start, send that chunk (no skip). Otherwise send the chunk containing G(t_play) with `play_from = G(t_play)`. Iterate twice, since download time depends on which chunk
- a viewer that would be ahead has its request **held** until the group catches up. The hold happens before `X-Server-Ts`, so it doesn't pollute the download measurement
- reset on `POST /start`

**client**
- `MediaSource` + one `SourceBuffer`; `init.m4s` once, then one `next-chunk` request in flight, sent when the buffer ahead is ≤ 1.5 s (`?ahead=` to change) and no skip is still pending (otherwise the server, which can't see the pending jump, would skip the same lag twice). On a quality change, the new representation's init segment is appended before its chunk
- `sync` reports playback state every 250 ms but stays at 1×; `sync-group-pacing` and `sync-abr-group` follow the shared rate. The stats show current target delay and playback rate
- a skip leaves a gap in the buffer. The client jumps to `X-Play-From` when the playhead reaches the end of what it was playing. If the chunk arrives during a stall, it jumps right away: otherwise the new data lets the decoder flush the ~3 frames Chrome holds back before a gap, which made the viewer ~0.09 s late
- measures its restart delay after every start / jump / stall and reports it (`X-Start-Delay`); old ranges > 10 s behind are evicted

| Endpoint | Purpose |
| --- | --- |
| `GET /c/{id}/next-chunk?mode=...` | Server-chosen next chunk and (in `sync-abr-group`) per-viewer representation (held until it should be sent). |
| `POST /c/{id}/sync-state?mode=...` | Frequent playback/buffer report and the pacing state for the selected mode. |
| `GET /clients` | Per-viewer state: position, buffer, lag, offset, RTT, throughput, restart delay, skips (`?history=true` for per-chunk decisions with predicted vs measured download). |

**how to test it yourself**: [testing_sync.md](testing_sync.md)

**verified** (built-in browser, two tabs, 30 s video, 12 Mbps viewer A + 0.6 Mbps viewer B):
- download prediction: 48 of 50 chunks arrived within 17 ms of the predicted time, most within 3 ms. The misses are each viewer's first chunk, sent before any throughput was measured (default 4 Mbps)
- A: in sync the whole stream, lag 0.027 s while playing, 0 skips, 1 stall (at startup)
- B can't sustain the bitrate (0.6 vs ~0.85 Mbps), so it gets ~20 skips (~19.6 s of the video skipped) and stalls between chunks. But each chunk starts within ±0.02 s of the group point once the restart delay has been learned (~20 ms). Baseline dash.js on the same link drifted 5 s → 14 s behind
- with 1 s chunks B plays only the tail of each chunk it downloads. Smaller chunks (the proposal's next experiment) should cut how much it skips
- the last chunk start of B once came in 0.36 s late; B was a background tab (timer throttling), so use separate windows for experiments

## Group Delay (server-coordinated dash.js, `dash-abr-group`)
A second server-based approach, built on stock dash.js ABR: instead of picking chunks, the server picks **one target live delay for the whole group**. Results and motivation: [final_results/peruser_vs_group.md](../final_results/peruser_vs_group.md).
- code: [client/player.js](../client/player.js) ("latency controller"), [server/groupsync.py](../server/groupsync.py) (`GroupDelay`), the `/c/{id}/group` route in [server/server.py](../server/server.py); tests in [tests/test_groupsync.py](../tests/test_groupsync.py)
- modes: `dash-abr-adaptive` (per viewer) and `dash-abr-group` (coordinated) run the **same** controller with dash.js ABR on and dash.js catch-up off; only the target differs, so comparing them isolates what coordination adds

**the controller** (every 250 ms, in each viewer)
- `need`: the live delay this viewer needs to play without stalling. Starts at the stream's target (3 s). While stalled, rises to (current delay + 0.5 s), capped at 8 s; after 30 s without a stall, decays by 0.05 s/s back to 3 s
- target: `dash-abr-adaptive` uses its own `need`; `dash-abr-group` reports `need` (and dash.js's average throughput) to the server every second and uses the group target it gets back
- playback rate: dash.js 4.7.4's catch-up curve toward the target (0.5x–1.5x, sigmoid of delay − target), but 1x while stalled or when behind with < 0.5 s buffered (speeding up on an empty buffer only causes the next stall)
- more than 1.5 s behind the target: seek to the target position (at most every 3 s); logged as a `seek` event
- dash.js caps its buffer at the live delay it computed at start (`MediaPlayerModel.getStableBufferTime`), so these modes start dash.js with `liveDelay` = `stableBufferTime` = 8 s: otherwise a larger target delay wouldn't give a viewer below the top rung any more buffer
- samples log `need` and `target`

**the server** (`GroupDelay`): group target = the largest `need` among viewers that reported in the last 5 s, except viewers no delay can help: throughput below the lowest bitrate for 5 s, or `need` at the 8 s cap. Those are left out (so they don't drag everyone back) and their own controller skips them forward to the group position. Changes are logged as `group_target` events (with the excluded viewers)

| Endpoint | Purpose |
| --- | --- |
| `GET /c/{id}/group?need=<s>&tput_kbps=<kbps>` | Report this viewer's need; returns `{"target_delay_s": ...}`. Paced by the viewer's trace like content (a viewer whose link is down can't report either). |

## Experiment Logging and Analysis
- raw events are logged during runs; metrics ([metrics.md](metrics.md)) are computed offline, so $\epsilon$, weights, etc. can change without rerunning
- each `POST /start` begins a new run, logged to `results/<YYYYmmdd-HHMMSS>/artifacts/events.jsonl` on the **server** machine (`--results` to change; `results/` is gitignored), including browser runs on other devices
- browser clients (both modes; shared code in [client/common.js](../client/common.js), playback events in each mode's script) buffer events and send them every second to `POST /log` (unshaped, so reporting doesn't compete with video downloads; `sendBeacon` on page close). Events tagged with an older run (sent just before a restart) are dropped
- **run end**: once the stream has ended (last chunk available), the run ends when every client that joined has logged `ended` or `leave`, or after a grace period (`--grace-s`, default 30 s) for clients that hang or vanish. Waiting for the stream to end first means late joiners can't find the run already over. The server then writes `run_end`, closes the file, and runs `scripts/analyze.py` on the run (`--no-analyze` to skip). A restart mid-run ends it with reason `restarted` (not analyzed)
- all `t` values are server epoch seconds: the client estimates its clock offset against `GET /time` (lowest RTT of 5, re-synced every 30 s) and converts its timestamps

| Event | Source | Fields (besides `t`, `type`, `client`) |
| --- | --- | --- |
| `stream_start` | server | stream config (`segment_duration_s`, `total_duration_s`, `target_delay_s`, ...), `rtt_ms` |
| `network` | server | `trace` assigned to the client |
| `join` | client | `mode` (`dash` / `sync`), `trace`, `ua` |
| `play_start` | client | `p`, `buffer`, `dashjs_latency` (first frame played) |
| `playback` | client, every 250 ms | `state` (`playing` / `stalled`), `p`, `buffer`, `dashjs_latency` |
| `stall_start` / `stall_end` | client | `p`, `buffer`, `dashjs_latency` |
| `chunk` | client | `chunk` number, `bytes`, `bitrate` (nominal), `t_request`, `t_first_byte`, `t_done` |
| `ping` | client | `rtt_ms` |
| `ended` | client | `p`, ... |
| `leave` | client | page closed before playback ended |
| `run_end` | server | `reason` (`all_ended` / `timeout` / `restarted`), `clients`, `unfinished` (joined but never ended/left) |

- `p` = `video.currentTime` = media seconds since the stream start

**analysis**
```
python scripts/analyze.py                         # latest run in results/ (also runs automatically when a run ends)
python scripts/analyze.py results/<run> --epsilon 0.1 --from 5 --to 30
```
- writes `results/<run>/metrics.png` ($L_i(t)$ per client + mean, $S(t)$, $D(t)$, cumulative rebuffering time per client) and `results/<run>/summary.json` (time averages over `--from`/`--to`, default the whole run)
- warns if the run has no `run_end` (still running / server stopped) or had unfinished clients
- $p_i(t)$ is linearly interpolated between a client's samples on a 0.1 s grid (`--dt`); a client only counts between its first and last sample
- $E(t)$ = time since stream start, *not* capped at the video length: after the last chunk it keeps growing as if the stream continued, so $L_i$ stays meaningful while clients play out the end
- stalls = the client's `stall_start`/`stall_end` events, **plus** any run of `playing` samples where `p` doesn't advance (the player doesn't always report a stall: dash.js can sit on an empty buffer without firing `waiting`). Overlapping intervals are merged, and stalls shorter than 40 ms (about a frame) are dropped: each sync-client jump is a seek, and Chrome fires `waiting` then `playing` right after it, which logs a 0–1 ms stall. Jumps are counted as skips instead (next bullet). `summary.json` → `unreported_stall_count` counts the stalls found only from `p`
- skipped content = forward jumps in `p`: between two samples, `p` should advance by the elapsed time minus the time stalled; more than 50 ms beyond that is a skip. `summary.json` → `skip_count`, `skipped_s` (in the window), plus `skipped_planned_s` for sync clients (sum of the server's `X-Skipped`). `skipped_s` is ~0.1 s per jump higher than planned: Chrome never shows the last ~3 frames before the end of the range it jumps from. The plot's bottom panel is cumulative skipped content per client
- $S$ and $D$ use the clients playing at each $t$ (need ≥ 2), computed by sorting positions (O(N log N), fine for many clients)
