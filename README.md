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

Click **Start stream**, then **Join stream**. Open more tabs for more viewers.
