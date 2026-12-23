# Sync viewer

A page that replays the simulated runs side by side so you can *see* synchronization: one row per approach (baseline `dash-abr-catchup`, `dash-abr-group`, `sync-abr-group`), one Big Buck Bunny tile per viewer. Each tile shows the frame that viewer was on at that moment, so pausing and comparing the burned-in frame counters across a row shows how far apart they are.

## Run it

From the repo root (needs only Python 3, no venv or dependencies):
```
python3 -m http.server 8765 --directory sync_viewer   # Windows: python instead of python3
```
Then open http://localhost:8765 in Chrome, Firefox or Safari. Stop the server with Ctrl+C.

Opening `index.html` directly (double-clicking it, a `file://` URL) won't work well: the page has to be served over HTTP to load the video.

## Using it

- **Play / Restart / scrubber**: one shared clock for all tiles, in seconds since the stream started. Space plays and pauses; the left and right arrows step 0.5 s.
- **Venue mix / Oboe traces**: switches scenario. Venue mix has 4 viewers on different bad links (steady 12 Mbps, periodic outages, flipping 2 ↔ 0.25 Mbps, a drop to 0.3 Mbps at 20 s); Oboe traces has one fast viewer and four on real Oboe throughput traces.
- **Speed dropdown**: 0.25×, 0.5× or 1× playback.
- **Tile border**: green when within 0.1 s of the group median, yellow when drifted, red while rebuffering. Blur means a lower bitrate rung; the label shows its resolution and its offset from the group median.
- **Spread chart** under each row: the gap between the fastest and slowest viewer over the whole run, with the current value above it. Click the chart to jump to that moment.

## Video

`bbb.mp4` is *Big Buck Bunny* © 2008 Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/): the 30 s excerpt from `media/bbb_30s_ladder` played twice to fill the 60 s stream, at 640×360, with a new frame counter and a keyframe every 6 frames so seeking is instant.
