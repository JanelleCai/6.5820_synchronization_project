# Testing synchronized delivery

How to check that the server-chosen chunks (`/next-chunk`, see [server_client.md](server_client.md#synchronized-delivery-server-picks-the-next-chunk)) keep viewers in sync, on one machine or on the AP.

## 1. Setup (once)
From the repo root:
```
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
Chunks for the 30 s test video are already in `media/circles_30s/dash/`; see [create_new_video.md](create_new_video.md) to make others.

## 2. Unit tests
```
python -m unittest discover tests
```
All tests should pass. [tests/test_sync.py](../tests/test_sync.py) checks the clock offset and download time with a skewed client clock, playhead extrapolation, chunk choice for viewers that are in sync, behind or ahead, holding an ahead viewer, and the end of the stream.

## 3. Two viewers on one machine
1. Start the server: `python server/server.py`.
   **Restart it after any change to `server/`**: it doesn't reload code on its own.
2. Open two **separate browser windows**, not tabs. Chrome slows timers in background tabs, which makes jumps late.
   - fast viewer: `http://localhost:8000/?mode=sync&client=A&trace=flat_12mbps`
   - slow viewer: `http://localhost:8000/?mode=sync&client=B&trace=flat_0.6mbps`
3. Click **Start stream** in one window, then **Join stream** in both.
4. Watch the stats panel in each window and compare the burned-in frame numbers on the video.
5. **Restart experiment** (any window) restarts the stream and makes every joined window rejoin. The stream ends after 30 s.

### What you should see
| | A (12 Mbps) | B (0.6 Mbps) |
| --- | --- | --- |
| Lag vs group point | steady, a few hundredths of a second | about 0 when each chunk starts, then grows during the stall before the next one |
| Stalls | 1 at startup | one per chunk: the link can't carry the ~0.85 Mbps video |
| Skipped | 0 s | ~1 s per chunk (~20 s over the stream) |
| Live latency | ~3 s | ~3 s at each chunk start |

The video frame numbers of A and B should match each time B starts a new chunk.

The shared pacing controller should remain at 1.00× in this two-viewer test if only B has a low buffer: a strict majority is required, so one slow viewer cannot increase the group delay. A single-viewer run can pace itself. With three viewers, at least two must be low-buffer to slow the group.

Stats panel fields: **Lag vs group point** = live latency − current group target delay (positive = behind); **Group target delay** starts at 3 s and may grow by up to 5 s; **Group playback rate** is shared by all sync clients; **Low-buffer group vote** shows low-buffer playback reports / recent viewer reports. **Clock offset** = server clock − viewer clock, as the server estimates it. **Last segment** shows the chunk the server chose, where playback started inside it, and the predicted vs measured download.

## 4. Server-side numbers
- `http://localhost:8000/clients`: one row per viewer, with position, buffer, `lag_s`, shared group rate and target delay, low-buffer quorum counts, clock offset, RTT, throughput, restart delay (`start_delay_ms`) and skips.
- `http://localhost:8000/clients?history=true`: every decision. Per chunk: `chunk`, `play_from`, `skipped_s`, `lag_s`, `held_s` (how long the request was held), `predicted_download_s` vs `measured_download_s`, and `arrival_error_s`.

What to check in the history:
- `arrival_error_s` should be within a few ms, except each viewer's first chunk (no throughput measured yet).
- After the first two requests, `held_s` should be 0 for a viewer that keeps up, like A. If A's requests keep getting held about 0.9 s, the server thinks A is ahead or not playing. That is a bug.
- `lag_s` is the server's estimate at decision time. For A it should match the stats panel.

## 5. Measure lag precisely (optional)
Paste this into a viewer window's DevTools console **before** clicking Join. It records the real lag each time playback starts a new chunk, plus the lag over the whole run:
```js
window.starts = []; window.samples = []; let last = 0;
setInterval(() => {
  if (!joinedStartedAt || !started || ended) return;
  const t = video.currentTime;
  const lag = ((nowMs() + clockOffsetMs) / 1000 - Date.parse(joinedStartedAt) / 1000 - cfg.group_target_delay_s) - t;
  if (t > last + 0.0005) { if (t - last > 0.2) starts.push([+t.toFixed(2), +lag.toFixed(3)]); samples.push(lag); }
  last = t;
}, 20);
```
After the run, `starts` lists `[media time, lag at start]` for each jump. For B these should be within about ±0.02 s once the restart delay has been learned (the first 3–4 are a bit early). For the mean lag: `samples.reduce((a, b) => a + b) / samples.length`.

The console also logs every restart-delay measurement (`restart delay … ms (jump | stall | startup)`), at the Verbose level.

## 6. Compare with the baseline
Open the same URLs with `mode=dash` (or use the Mode dropdown). That's the stock dash.js client: on `flat_0.6mbps` its live latency drifts from about 5 s to 14 s, while the `mode=sync` viewer stays at the group point.

## 7. On the AP
- Run the server on the machine wired to the AP: `python server/server.py` (binds `0.0.0.0`).
- Each device opens `http://<server-ip>:8000/?mode=sync&client=<name>&trace=none`. With `trace=none` the real WiFi is the bottleneck, not an emulated trace.
- Devices have their own clocks. The **Clock offset** stat and `clock_offset_ms` in `/clients` show the server's estimate, so it no longer reads ~0 as it does on localhost. Sync is measured on the server's clock, so it should still work.
- Use distinct `client=` names per device. Watch `/clients` from a laptop to see every device at once.

## Troubleshooting
| Symptom | Likely cause |
| --- | --- |
| Status "stream not started" | Click **Start stream** (or `POST /start`) first. |
| Changes to `server/` have no effect | Restart `server.py`. |
| Jumps late or B drifts in a tab | Background tab timers are throttled. Use separate windows. |
| A shows stalls at every chunk and `held_s` ≈ 0.9 | The viewer is reporting `X-Playing: 0` while running. See `X-Playing` in [server_client.md](server_client.md). |
| `ERR_CONNECTION_REFUSED` in the console | The server was restarted while the page was open. Reload the page. |
