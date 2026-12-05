# dash.js variants vs the sync client

How well each client keeps a slow viewer with the group, on the circles video with a bitrate ladder.

## Setup
- **Video**: 30 s circles test video, encoded at 5 bitrates from 145 kbps (234p) to 3 Mbps (720p), constant bitrate ([create_new_video.md](../documentation/create_new_video.md#multiple-bitrates-for-abr)).
- **Viewers**: 3 fast (flat 12 Mbps trace) and 1 slow (flat 0.6 Mbps). All join when the stream starts. 20 ms emulated RTT. Each viewer is real Chrome, run headless ([experiments.md](../documentation/experiments.md)).
- **Modes**:
  - `dash`: dash.js with no ABR and no live catch-up.
  - `dash-abr`, `dash-catchup`, `dash-abr-catchup`: dash.js with those features turned on.
  - `sync`: the server picks each chunk for each viewer.
- **Fixed rendition**: viewers that don't adapt (`dash`, `dash-catchup`, `sync`) all get the same single rendition. The ABR modes can use the whole ladder.
- **Metrics** ([metrics.md](../documentation/metrics.md)), averaged over the run:
  - L: delay behind live.
  - S: fraction of viewer pairs within ε = 0.1 s of each other.
  - D: mean difference in playback position between viewer pairs.
  - Stall and skipped are the slow viewer's totals.
- One run per mode.

## Fixed rendition just above the slow link (730 kbps)
Config: [dash_variants_fixed730.yaml](../experiments/configs/dash_variants_fixed730.yaml). Plot: [comparison_dash_vs_sync.png](comparison_dash_vs_sync.png). In the plot, the live delay, rebuffering and skipped panels show only the slow viewer.

| Mode | L | S | D | Slow: L | Slow: bitrate | Slow: stall | Slow: skipped |
|---|---|---|---|---|---|---|---|
| dash | 5.00 s | 0.52 | 2.13 s | 8.81 s | 730 kbps | 8.5 s | 0 s |
| dash-abr | 3.50 s | 0.52 | 0.59 s | 4.40 s | ~300 kbps | 0.2 s | 0 s |
| dash-catchup | 4.70 s | 0.52 | 2.22 s | 8.69 s | 730 kbps | 18.0 s | 0 s |
| dash-abr-catchup | **3.03 s** | **0.93** | **0.05 s** | 3.10 s | ~294 kbps | 0.2 s | 0 s |
| sync | 3.09 s | 0.71 | 0.16 s | 3.31 s | 730 kbps | 18.8 s | 19.6 s |

- **dash without ABR drifts.** The slow viewer falls steadily behind and reaches about 13 s behind live. Catch-up doesn't help: playing faster only drains the buffer, and stall time doubles.
- **sync keeps the slow viewer at full quality and near the group.** It averages 3.3 s behind live versus 3.0 s for the fast viewers. D drops back to about 0.03 s at each chunk start. The cost is high, though: 19.6 s of the 30 s video is skipped and 18.8 s is spent stalled, while the link is only about 20% short, so skipping about 6 s should be enough. The waste comes from one request at a time and skips that land inside 1 s chunks: the viewer downloads a whole chunk and plays only its end. Smaller chunks should help.
- **ABR plus catch-up gives the best sync numbers**, but only by dropping the slow viewer to about 300 kbps.

## Fixed rendition far above the slow link (3 Mbps)
Config: [dash_variants.yaml](../experiments/configs/dash_variants.yaml). Plot: [comparison_dash_vs_sync_3mbps.png](comparison_dash_vs_sync_3mbps.png).

| Mode | L | S | D | Slow: L | Slow: stall | Slow: skipped |
|---|---|---|---|---|---|---|
| dash | 12.94 s | 0.55 | 6.27 s | 29.4 s* | 46.1 s* | 0.3 s |
| dash-abr | 3.50 s | 0.52 | 0.54 s | 4.3 s | 0.1 s | 0 s |
| dash-catchup | 10.34 s | 0.56 | 5.53 s | 22.8 s* | 49.6 s* | 13.8 s |
| dash-abr-catchup | **3.04 s** | **0.93** | **0.06 s** | 3.1 s | 0.3 s | 0 s |
| sync | 7.01 s | 0.57 | 6.94 s | 20.0 s | 27.4 s | 29.1 s |

\* The slow viewer never finished. The run ended 30 s after the stream did, so these values are cut short.

- **sync fails when one chunk takes longer to download than the 3 s target delay.** At 3 Mbps, a chunk takes about 5 s on the 0.6 Mbps link. The chunk the group will be watching on arrival doesn't exist yet, so the server held the slow viewer's request for 23 s. It then sent the last chunk, skipping 29 s of video.

## Caveats
- One run per mode, on one machine, with flat (constant-bandwidth) traces. Each viewer has its own link; there's no shared WiFi.
- L, S and D don't account for video quality. Compare the bitrate column too.

## Reproduce
```
python experiments/run.py experiments/configs/dash_variants_fixed730.yaml
python experiments/run.py experiments/configs/dash_variants.yaml
```
The runs above are `results/dash_variants_fixed730/20261204-184235` and `results/dash_variants/20261204-162432`. `results/` is gitignored, so they exist only on the machine that ran them.
