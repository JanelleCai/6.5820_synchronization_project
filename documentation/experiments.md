# Headless Experiments

Run many viewers without opening browser windows by hand: [experiments/run.py](../experiments/run.py) drives real Google Chrome through Playwright, headless. Each viewer is the real client page (dash.js baseline or the sync MSE client), so decoding, MSE behavior and timing are the browser's own, as in the demo. Metrics come from the clients' normal event logging ([server_client.md](server_client.md#experiment-logging-and-analysis)) and [scripts/analyze.py](../scripts/analyze.py).

```
pip install -r requirements.txt     # adds playwright + pyyaml; uses the installed Chrome, no `playwright install` needed
python experiments/run.py experiments/configs/dash_vs_sync.yaml
python experiments/run.py <config> --dry-run                       # list runs and clients, run nothing
python experiments/run.py <config> --only mode=sync,repeat=1 --headed  # one run, with visible windows
```

## Config
Examples:
- [experiments/configs/dash_vs_sync.yaml](../experiments/configs/dash_vs_sync.yaml): baseline dash.js vs the sync client
- [experiments/configs/dash_variants.yaml](../experiments/configs/dash_variants.yaml): compares `dash-abr-catchup`, `sync`, `sync-group-pacing`, and `sync-abr-group` on the bitrate ladder (`server.media: media/circles_30s_ladder/dash`)
- [experiments/configs/group_vs_peruser.yaml](../experiments/configs/group_vs_peruser.yaml): per-viewer ABR (± catch-up, adaptive delay) vs the server's group delay, with the impaired viewer's link swept (`impaired: [...]` used as `trace: ${impaired}`); [venue_mix.yaml](../experiments/configs/venue_mix.yaml), [oboe_mix.yaml](../experiments/configs/oboe_mix.yaml) and [static_delay.yaml](../experiments/configs/static_delay.yaml) go with it ([final_results/peruser_vs_group.md](../final_results/peruser_vs_group.md))

| Key | Meaning |
| --- | --- |
| `name` | results go to `results/<name>/<timestamp>/` |
| `sweep` | `{key: [values]}`; one run per combination. The **first key varies fastest**, so with `mode` first, runs interleave dash / sync. Values are used elsewhere as `${key}` |
| `sweep.repeat` | a key used nowhere else just labels runs: `repeat: [1, 2, 3]` runs every combination 3 times |
| `server` | `media` (e.g. `media/circles_30s_ladder/dash` for ABR), `fixed_rep` (representation for clients that don't adapt; default the highest bitrate), `rtt_ms`, `port` (default 8100, so a dev server on 8000 can keep running), `grace_s` (default 30) |
| `browser` | `channel` (`chrome`: Playwright's bundled Chromium has no H.264), `headless`, `clients_per_browser` (clients per Chrome process) |
| `defaults` | defaults for every group: `mode`, `join_at_s`, `params` |
| `clients` | list of groups, see below |
| `analysis` | `epsilon_s`, `dt`, `from_s`, `to_s` (passed to `analyze.py`); `compare_group` (e.g. `slow`): in `compare.png`, the live delay, rebuffering and skipped panels show only that group's clients (`--group` when redrawing) |

Client group:

| Key | Meaning |
| --- | --- |
| `group` | name; clients are `<group>-1`, `<group>-2`, ... (unique) |
| `count` | number of clients |
| `trace` | **one** trace for the whole group (`traces/<name>.mahi`, or `none`). A list is rejected: use one group per trace |
| `mode` | `sync`, `sync-group-pacing`, `sync-abr-group`, `dash-abr-catchup`, or the other supported DASH variants (usually `${mode}` from `defaults`) |
| `join_at_s` | seconds after `POST /start` that Join is clicked (default 0: everyone joins at the start) |
| `params` | extra URL query parameters: sync client `ahead` (request threshold, s); dash-catchup modes `max_drift` (s); see [server_client.md](server_client.md) |

`sync` aligns viewers to the shared timestamp at a fixed representation. `sync-group-pacing` adds the shared dynamic pacing controller, still at a fixed representation. `sync-abr-group` adds throughput-based ABR independently per viewer while retaining shared timestamp alignment and group pacing. ABR needs multiple representations (for example, `dash_variants.yaml`); on single-representation media (for example, `dash_vs_sync.yaml`), there is only one possible quality.

## What a run does
1. Start a fresh server (`server.py --port <port> --no-analyze`), so no state carries over between runs.
2. Launch Chrome (`clients_per_browser` clients per process, each in its own browser context, with background throttling disabled) and open `/?mode=<m>&client=<id>&trace=<trace>&<params>` per client. Check that every trace exists and that Chrome can play the codec.
3. Wait until the server has every client's trace assigned, then `POST /start`.
4. Click **Join** on each page at its `join_at_s`.
5. Wait for the server's `run_end` (every client ended, or `grace_s` after the stream ended).
6. Save the server's `/clients?history=true` and `/network`, stop Chrome and the server, run `analyze.py`.

After the last run, the runner writes `compare.png`. To redraw it (and every run's outputs), e.g. with another sync tolerance: `python scripts/analyze.py results/<name>/<timestamp> --epsilon 0.2`.

## Output
```
results/<name>/<timestamp>/
  config.yaml              the config as given
  summary.csv              one row per run: sweep values, L / S / D means, stalls, skips, per-group L / stall time / skipped content / mean bitrate / bitrate switches, unfinished clients, health warnings
  compare.png              all runs overlaid, one color per run: live delay (every client thin + the run's mean bold; or only `compare_group`'s clients), S, D (all clients), rebuffering and skipped content (every client, or only `compare_group`)
  runs/<NNN>_<key>=<value>_.../
    summary.json, metrics.png  analyze.py output
    artifacts/             everything else: the run's raw files
      run.json             resolved clients (id, group, mode, trace, join time, params), git commit, Chrome version, run_end
      events.jsonl         raw event log
      server_history.json  sync decisions per chunk (empty for dash)
      network.json         trace assignments
      health.json          per client: timer lateness (p50 / p99 / max), dropped / total frames
      server.log           server output
      console.log          browser console errors and failed requests (with URL)
```

## Health check
All clients share one machine. If it is overloaded, the sync client carries out jumps late and looks out of sync for reasons that have nothing to do with the algorithm. [experiments/health.js](../experiments/health.js) is injected into every page and measures how late a 50 ms timer fires. The runner warns when a client's p99 exceeds 30 ms: on Windows, timer granularity alone makes timers up to ~16 ms late. To find how many clients a machine can run, increase `count` until the warnings appear, then stay below that. Dropped frames are recorded but not checked, since slow clients drop frames at every stall and jump.

## Limits
- Every client shares the machine's clock, so the sync client's clock-offset estimate is ~0 and not really exercised. The AP runs test that.
- Each trace is an independent link (no shared WiFi contention); see [server_client.md](server_client.md#network-emulation-trace-paced-server).

For the same mode matrix using physical devices on a real AP, use [experiments_ap.md](experiments_ap.md) and `experiments/run_ap.py`. The YAML runner itself remains a single-machine headless experiment.

**verified** (5 clients: 3 × 12 Mbps, 1 × 0.6 Mbps, 1 more 12 Mbps viewer joining at ~5 s): dash: slow viewer drifts to ~13 s behind, D grows to ~4 s, S stays at 0.6; sync: everyone within ~0.6 s at all times, D drops back to ~0.03 s at each chunk start of the slow viewer. All timers p99 ≤ 19 ms.
