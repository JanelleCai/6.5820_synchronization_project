# Running the Experiments on a Real AP

The headless runner in [experiments.md](experiments.md) starts a loopback-only server and automates Chrome on one computer. For physical devices, use the same modes and media, but serve them from one computer and open a client page on each device. The AP coordinator is a Python script, so it can be run on Windows, macOS, or Linux.

## One-time setup

1. Connect the server computer and all viewer devices to the AP. Make sure the devices can reach the server computer, and allow inbound TCP traffic to port 8000 through the computer's firewall on the private network if needed.
2. From the repository root, create a Python environment and install dependencies if needed:

   ```sh
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   # macOS/Linux:
   .venv/bin/python -m pip install -r requirements.txt
   ```

3. Find the server computer's IPv4 address on the AP-facing adapter (`ipconfig` on Windows, `ip addr` on Linux, or Network settings on macOS).
4. Choose a unique ID for every device. The script requires IDs on the command line; they are labels only in a real-AP run and do not impose fast or slow network rates.

## Launch the runs

From the repository root, run the Python helper using the environment where you installed the requirements. Pass one unique client ID per physical device:

```sh
python experiments/run_ap.py --experiment dash_vs_sync --server-ip 172.16.42.42 --clients laptop phone tablet tv
```

Replace the example IP and client IDs with yours. On Windows, use `.venv\Scripts\python.exe` instead of `python` if the environment is not activated; on macOS/Linux, use `.venv/bin/python` if needed.

The helper starts `server.py` bound to `0.0.0.0` and prints the URL for each device for each run.

1. Load all pages and press Enter in the terminal.
2. Click **Join** on every device. The clients register as ready and wait; the stream clock has not started yet.
3. The helper confirms every requested client ID is ready. If one is missing, it tells you which page to check and waits for you to retry.
4. Once all are ready, click **Start stream exactly once** on one client page. The helper detects that start, then confirms each client joined playback.
5. Do not click **Start stream** again for that run; doing so restarts it. The stream clock starts at the one Start click and runs for 30 seconds; playback cannot extend the stream.
6. The helper saves outputs, proceeds to the next mode, and stops the server after all selected runs.

Use one of these profile names:

| Experiment               | Media / server options                                              | Runs, in order                                                      |
| ------------------------ | ------------------------------------------------------------------- | ------------------------------------------------------------------- |
| `dash_vs_sync`           | Single-bitrate circles video                                        | `dash` x2, `sync` x2, interleaved as `dash`, `sync`, `dash`, `sync` |
| `dash_variants`          | Circles bitrate ladder                                              | `dash`, `dash-abr`, `dash-catchup`, `dash-abr-catchup`, `sync`      |
| `dash_variants_bbb`      | Big Buck Bunny bitrate ladder                                       | Same five modes                                                     |
| `dash_variants_fixed730` | Circles ladder; fixed representation 2 (730 kbps) for non-ABR modes | Same five modes                                                     |

To run the entire set represented by the checked-in YAMLs, run the helper four times, once for each profile in the table. That is 19 individual runs total: four for `dash_vs_sync` and five for each variants profile. Each invocation starts a fresh server/results folder. Keep the same set of device IDs and order across all invocations.

For a preview without starting a server:

```sh
python experiments/run_ap.py --experiment dash_variants --clients laptop phone tablet tv --list-only
```

The number of devices is determined by the IDs you pass. For example, to use two devices:

```sh
python experiments/run_ap.py --experiment dash_vs_sync --server-ip 172.16.42.42 --clients viewer1 viewer2
```

## Per-run procedure

For each mode shown by the helper:

1. Open that run's printed URL on every device. It uses `trace=none`, so requests are not paced by a Mahimahi trace.
2. Wait until all devices show the viewer page, then press Enter in the helper's terminal.
3. Click **Join** on every device. Their status should say they are ready and waiting for the stream.
4. Wait for the helper to confirm all client IDs are ready. If it lists missing IDs, check the URL's `client=` value and browser console, then click **Join** on those devices again.
5. Click **Start stream** on exactly one client page. The helper detects the start and confirms all clients joined playback.
6. Do not click **Start stream** again during the run: that creates a new run and restarts the stream.
7. Keep each page in the foreground and prevent the device from sleeping during playback.
8. Let playback end and wait for the helper to report the output directory before proceeding.

The helper writes per-run `ap_run.json` metadata alongside the normal `events.jsonl`, `summary.json`, and `metrics.png` under `results/ap_runs/`; server output is captured in `server.log`. To inspect live synchronized state while a run is playing, open `http://localhost:8000/clients` on the server computer; add `?history=true` to see per-chunk decisions.

## Important difference from the YAML experiments

`flat_12mbps` and `flat_0.6mbps` in the YAMLs are independent, deterministic simulated links. `trace=none` replaces them with the actual shared AP and real device conditions, so the results will not reproduce those rates or the exact fast/slow roles. For a controlled fast-versus-slow comparison, configure per-device rate limits on the AP/router (or another network shaper) and measure the achieved throughput. Keep device placement, AP settings, and other traffic consistent across modes and repeats.

The server still simulates the livestream clock from prerecorded chunks; it does not ingest a live camera stream. For configuration and expected metrics, see [experiments.md](experiments.md) and [metrics.md](metrics.md).

### If a device does not join

- The helper lists the client IDs whose `join` events have not reached the server. Confirm that each missing device is on the printed URL with its own `client=` ID, then click **Join** on that page again.
- If the page stays idle or errors after clicking Join, inspect that device's browser console. The DASH modes (`dash`, `dash-abr`, `dash-catchup`, `dash-abr-catchup`) load dash.js from cdnjs, so the device needs access to `cdnjs.cloudflare.com`. The `sync` mode uses project JavaScript served locally.
- Successful ping requests prove the device can reach the server, but do not by themselves mean it joined playback.
