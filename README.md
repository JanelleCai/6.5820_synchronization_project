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

Click **Start stream**, then **Join stream**. Open more windows for more viewers.

The default client is the synchronized one (`?mode=sync`): the server picks every chunk. The stock dash.js baseline is `?mode=dash`. E.g. `http://localhost:8000/?mode=sync&client=B&trace=flat_0.6mbps`. Per-viewer sync state: `http://localhost:8000/clients` (add `?history=true` for per-chunk decisions). Details in [documentation/server_client.md](documentation/server_client.md).

Step-by-step testing of the synchronized client (two viewers, what to expect, AP setup): [documentation/testing_sync.md](documentation/testing_sync.md).

## Run the tests
```
python -m unittest discover tests
```
