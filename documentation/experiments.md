# Headless Experiments

Run many viewers without opening browser windows by hand: [experiments/run.py](../experiments/run.py) drives real Google Chrome through Playwright, headless. Each viewer is the real client page (dash.js baseline or the sync MSE client), so decoding, MSE behavior and timing are the browser's own, as in the demo. Metrics come from the clients' normal event logging ([server_client.md](server_client.md#experiment-logging-and-analysis)) and [analysis/analyze.py](../analysis/analyze.py).

```
pip install -r requirements.txt     # adds playwright + pyyaml; uses the installed Chrome, no `playwright install` needed
python experiments/run.py experiments/configs/dash_vs_sync.yaml
python experiments/run.py <config> --dry-run                       # list runs and clients, run nothing
python experiments/run.py <config> --only mode=sync,seed=1 --headed  # one run, with visible windows
```

## Config
Example: [experiments/configs/dash_vs_sync.yaml](../experiments/configs/dash_vs_sync.yaml).

| Key | Meaning |
| --- | --- |
| `name` | results go to `results/<name>/<timestamp>/` |
| `sweep` | `{key: [values]}`; one run per combination. The **first key varies fastest**, so with `mode` first, runs interleave dash / sync. Values are used elsewhere as `${key}` |
| `sweep.seed` | seeds random choices (`join_at_s: {uniform: ...}`); the same seed gives the same join times in both modes, so runs are paired |
| `server` | `media`, `rtt_ms`, `port` (default 8100, so a dev server on 8000 can keep running), `grace_s` (default 30) |
| `browser` | `channel` (`chrome`: Playwright's bundled Chromium has no H.264), `headless`, `clients_per_browser` (clients per Chrome process) |
| `defaults` | defaults for every group: `mode`, `join_at_s`, `params` |
| `clients` | list of groups, see below |
| `analysis` | `epsilon_s`, `dt`, `from_s`, `to_s` (passed to `analyze.py`) |

Client group:

| Key | Meaning |
| --- | --- |
| `group` | name; clients are `<group>-1`, `<group>-2`, ... (unique) |
| `count` | number of clients |
| `trace` | **one** trace for the whole group (`traces/<name>.mahi`, or `none`). A list is rejected: use one group per trace |
| `mode` | `dash` or `sync` (usually `${mode}` from `defaults`) |
| `join_at_s` | seconds after `POST /start` that Join is clicked; or `{uniform: [a, b]}`, drawn per client from the seed |
| `params` | extra URL query parameters, e.g. `{ahead: 1.0}` for the sync client's request threshold |

## What a run does
1. Start a fresh server (`server.py --port <port> --no-analyze`), so no state carries over between runs.
2. Launch Chrome (`clients_per_browser` clients per process, each in its own browser context, with background throttling disabled) and open `/?mode=<m>&client=<id>&trace=<trace>&<params>` per client. Check that every trace exists and that Chrome can play the codec.
3. Wait until the server has every client's trace assigned, then `POST /start`.
4. Click **Join** on each page at its `join_at_s`.
5. Wait for the server's `run_end` (every client ended, or `grace_s` after the stream ended).
6. Save the server's `/clients?history=true` and `/network`, stop Chrome and the server, run `analyze.py`.

## Output
```
results/<name>/<timestamp>/
  config.yaml              the config as given
  summary.csv              one row per run: sweep values, L / S / D means, stalls, per-group L and stall time, unfinished clients, health warnings
  runs/<NNN>_<key>=<value>_.../
    run.json               resolved clients (id, group, mode, trace, join time, params), git commit, Chrome version, run_end
    events.jsonl           raw event log
    summary.json, plots/   analyze.py output
    server_history.json    sync decisions per chunk (empty for dash)
    network.json           trace assignments
    health.json            per client: timer lateness (p50 / p99 / max), dropped / total frames
    server.log             server output
    console.log            browser console errors and failed requests (with URL)
```

## Health check
All clients share one machine. If it is overloaded, the sync client carries out jumps late and looks out of sync for reasons that have nothing to do with the algorithm. [experiments/health.js](../experiments/health.js) is injected into every page and measures how late a 50 ms timer fires. The runner warns when a client's p99 exceeds 30 ms: on Windows, timer granularity alone makes timers up to ~16 ms late. To find how many clients a machine can run, increase `count` until the warnings appear, then stay below that. Dropped frames are recorded but not checked, since slow clients drop frames at every stall and jump.

## Limits
- Every client shares the machine's clock, so the sync client's clock-offset estimate is ~0 and not really exercised. The AP runs test that.
- Each trace is an independent link (no shared WiFi contention); see [server_client.md](server_client.md#network-emulation-trace-paced-server).

**verified** (5 clients: 3 × 12 Mbps, 1 × 0.6 Mbps, 1 late joiner at ~5 s): dash: slow viewer drifts to ~13 s behind, D grows to ~4 s, S stays at 0.6; sync: everyone within ~0.6 s at all times, D drops back to ~0.03 s at each chunk start of the slow viewer. All timers p99 ≤ 19 ms.
