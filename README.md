# Synchronization Project

## Start the server
From the repo root:
```
python -m venv .venv
.venv\Scripts\Activate.ps1        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt   # first time only
python server/server.py
```

## Start a client
Open http://localhost:8000 in the browser (from another device on the network, use `http://<server-ip>:8000`).

Click **Start stream**, then **Join stream** in each viewer. For more viewers, open more windows (not tabs: background tabs get throttled). Pick each viewer's emulated network in the **Network** dropdown.

The default client is the synchronized one (`?mode=sync`): the server picks every chunk. The stock dash.js baseline is `?mode=dash`. E.g. `http://localhost:8000/?mode=sync&client=B&trace=flat_0.6mbps`. Per-viewer sync state: `http://localhost:8000/clients` (add `?history=true` for per-chunk decisions). Details in [documentation/server_client.md](documentation/server_client.md).

Step-by-step testing of the synchronized client (two viewers, what to expect, AP setup): [documentation/testing_sync.md](documentation/testing_sync.md).

## Results
Each **Start stream** / **Restart experiment** begins a new run. Clients (both modes) send their events to the server, which logs them to `results/<run>/artifacts/events.jsonl`. Once every viewer has finished (or 30 s after the stream ends), the server writes:
- `results/<run>/metrics.png`: live delay, synced pairs, mean pairwise delay difference, and rebuffering over time
- `results/<run>/summary.json`: averages over the run

To re-analyze a run (e.g. with a different sync tolerance):
```
python scripts/analyze.py results/<run> --epsilon 0.2
```

Details: [documentation/server_client.md](documentation/server_client.md) (design, logging) and [documentation/metrics.md](documentation/metrics.md) (metric definitions).

## Headless experiments
Run many clients (each group with its own emulated network, either mode) in headless Chrome from a config file, with a fresh server per run:
```
python experiments/run.py experiments/configs/dash_vs_sync.yaml
```
Needs Google Chrome installed. Results go to `results/<name>/<timestamp>/` (`summary.csv` + one directory per run). Config format and outputs: [documentation/experiments.md](documentation/experiments.md).

## Run the tests
```
python -m unittest discover tests
```
