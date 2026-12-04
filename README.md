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

## Results
Each **Start stream** / **Restart experiment** begins a new run. Clients send their events to the server, which logs them to `results/<run>/events.jsonl`. Once every viewer has finished (or 30 s after the stream ends), the server writes:
- `results/<run>/plots/metrics.png`: live delay, synced pairs, mean pairwise delay difference, and rebuffering over time
- `results/<run>/summary.json`: averages over the run

To re-analyze a run (e.g. with a different sync tolerance):
```
python analysis/analyze.py results/<run> --epsilon 0.2
```

Details: [documentation/server_client.md](documentation/server_client.md) (design, logging) and [documentation/metrics.md](documentation/metrics.md) (metric definitions).
