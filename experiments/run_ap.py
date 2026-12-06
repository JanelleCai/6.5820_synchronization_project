"""Run the experiment matrix manually with physical clients on a real AP.

The server and the experiment coordinator run on this computer. Viewer pages are
opened manually on the other devices; every device must be given a unique client ID.
"""

import argparse
import json
import math
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
GRACE_S = 30


def make_runs(modes, repeats=(1,)):
    return [
        {"mode": mode, "repeat": repeat}
        for repeat in repeats
        for mode in modes
    ]


PROFILES = {
    "dash_vs_sync": {
        "media": Path("media/circles_30s/dash"),
        "fixed_rep": None,
        "runs": make_runs(("dash", "sync"), (1, 2)),
    },
    "dash_variants": {
        "media": Path("media/circles_30s_ladder/dash"),
        "fixed_rep": None,
        "runs": make_runs(("dash", "dash-abr", "dash-catchup", "dash-abr-catchup", "sync")),
    },
    "dash_variants_bbb": {
        "media": Path("media/bbb_30s_ladder/dash"),
        "fixed_rep": None,
        "runs": make_runs(("dash", "dash-abr", "dash-catchup", "dash-abr-catchup", "sync")),
    },
    "dash_variants_fixed730": {
        "media": Path("media/circles_30s_ladder/dash"),
        "fixed_rep": "2",
        "runs": make_runs(("dash", "dash-abr", "dash-catchup", "dash-abr-catchup", "sync")),
    },
}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", required=True, choices=PROFILES)
    parser.add_argument(
        "--clients",
        required=True,
        nargs="+",
        metavar="ID",
        help="unique client ID for each physical device",
    )
    parser.add_argument("--server-ip", help="server computer's AP-facing IPv4 address")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--capacity-duration-s",
        type=float,
        default=8,
        help="seconds per active AP capacity probe (capacity-enabled profiles only)",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="print the run matrix and URLs without starting the server",
    )
    args = parser.parse_args()

    if len(args.clients) < 2:
        parser.error("at least two client IDs are required")
    if len(set(args.clients)) != len(args.clients):
        parser.error("--clients values must be unique")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not 2 <= args.capacity_duration_s <= 30:
        parser.error("--capacity-duration-s must be between 2 and 30")
    if not args.list_only and not args.server_ip:
        parser.error("--server-ip is required unless --list-only is used")
    return args


def client_url(server_ip, port, mode, client_id):
    query = urllib.parse.urlencode(
        {"mode": mode, "client": client_id, "trace": "none"}
    )
    return f"http://{server_ip}:{port}/?{query}"


def print_plan(args, profile):
    print(f"Experiment: {args.experiment}")
    print(f"Media:      {profile['media']}")
    if profile.get("measure_capacity"):
        print(
            "Capacity:   isolated and concurrent active probes "
            f"({args.capacity_duration_s:g} s per phase)"
        )
    if profile["fixed_rep"]:
        print(f"Fixed rep:  {profile['fixed_rep']} (ABR modes use the full ladder)")
    print(f"Clients:    {', '.join(args.clients)}")
    for index, run in enumerate(profile["runs"], 1):
        print(
            f"\n{index:2}/{len(profile['runs'])}  "
            f"mode={run['mode']}  repeat={run['repeat']}"
        )
        if args.server_ip:
            for client_id in args.clients:
                print(
                    "  "
                    + client_url(args.server_ip, args.port, run["mode"], client_id)
                )


def request_json(url, method="GET", timeout=5):
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_for_server(process, base_url, server_log):
    deadline = time.monotonic() + 25
    last_error = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"Server exited during startup. Check {server_log}."
            )
        try:
            request_json(f"{base_url}/config", timeout=2)
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            last_error = error
            time.sleep(0.4)
    raise RuntimeError(
        f"Server did not become ready at {base_url}. "
        f"Check {server_log}. Last error: {last_error}"
    )


def wait_for_stream_start(process, base_url, previous_started_at, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Server exited while waiting for Start stream.")
        config = request_json(f"{base_url}/config")
        if config["started"] and config["started_at"] != previous_started_at:
            return config
        time.sleep(0.5)
    raise TimeoutError(
        "No new stream start was detected. Click Start stream once on a client page."
    )


def find_new_run_dir(results_dir, previous_names, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        new_dirs = [
            path
            for path in results_dir.iterdir()
            if path.is_dir() and path.name not in previous_names
        ]
        if new_dirs:
            return max(new_dirs, key=lambda path: path.stat().st_mtime)
        time.sleep(0.2)
    raise RuntimeError(f"Could not find a new run directory under {results_dir}.")


def read_joined_clients(event_file):
    try:
        lines = event_file.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, PermissionError):
        return set()
    joined = set()
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "join":
            joined.add(event["client"])
        elif event.get("type") == "run_end" and event.get("reason") == "restarted":
            raise RuntimeError(
                "The stream was started again during this run. Start it only once."
            )
    return joined


def summarize_video_goodput(event_file, client_ids):
    transfers = []
    per_client = {
        client: {"chunks": 0, "bytes": 0, "transfer_s": 0.0}
        for client in client_ids
    }
    try:
        lines = event_file.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, PermissionError):
        lines = []

    for line in lines:
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("type") != "chunk":
                continue
            client = event.get("client")
            if not isinstance(client, str) or client not in per_client:
                continue
            start = float(event["t_first_byte"])
            end = float(event["t_done"])
            size = int(event["bytes"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if size <= 0 or not math.isfinite(start) or not math.isfinite(end) or end <= start:
            continue
        duration = end - start
        record = per_client[client]
        record["chunks"] += 1
        record["bytes"] += size
        record["transfer_s"] += duration
        transfers.append((start, end, size * 8 / duration))

    for record in per_client.values():
        record["observed_goodput_mbps"] = (
            round(record["bytes"] * 8 / record["transfer_s"] / 1e6, 3)
            if record["transfer_s"]
            else None
        )
        record["transfer_s"] = round(record["transfer_s"], 3)

    boundaries = sorted({point for start, end, _ in transfers for point in (start, end)})
    active_bits = 0.0
    active_s = 0.0
    for start, end in zip(boundaries, boundaries[1:]):
        duration = end - start
        concurrent_rates = [
            rate for transfer_start, transfer_end, rate in transfers
            if transfer_start < end and transfer_end > start
        ]
        if concurrent_rates:
            active_bits += sum(concurrent_rates) * duration
            active_s += duration

    return {
        "measurement": (
            "Observed video chunk-transfer goodput, not saturated AP capacity. "
            "Aggregate goodput is averaged over intervals with at least one active "
            "chunk transfer."
        ),
        "per_client": per_client,
        "aggregate_active_transfer_goodput_mbps": (
            round(active_bits / active_s / 1e6, 3) if active_s else None
        ),
        "aggregate_active_transfer_s": round(active_s, 3),
    }


def wait_for_clients_to_join(event_file, client_ids, process, timeout=25):
    expected = set(client_ids)
    reported = set()
    while not expected.issubset(reported):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Server exited while waiting for clients to join.")
            reported = read_joined_clients(event_file)
            if not expected.issubset(reported):
                time.sleep(1)
            else:
                break

        if not expected.issubset(reported):
            missing = sorted(expected - reported)
            print(f"Join not recorded yet for: {', '.join(missing)}")
            input(
                "Check those pages and click Join. Press Enter here to keep waiting "
                "(or Ctrl+C to abort); do not click Start stream again: "
            )
    print(f"Join recorded for all clients: {', '.join(sorted(expected))}")


def wait_for_run_end(event_file, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            lines = event_file.read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, PermissionError):
            lines = []
        if lines:
            try:
                last_event = json.loads(lines[-1])
            except json.JSONDecodeError:
                last_event = {}
            if last_event.get("type") == "run_end":
                return last_event
        time.sleep(1)
    return None


def wait_for_summary(run_dir, timeout=30):
    summary = run_dir / "summary.json"
    deadline = time.monotonic() + timeout
    while not summary.exists() and time.monotonic() < deadline:
        time.sleep(0.5)
    return summary.exists()


def terminate_server(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run_experiment(args, profile):
    media_dir = ROOT / profile["media"]
    if not (media_dir / "manifest.mpd").is_file():
        raise FileNotFoundError(f"Media manifest not found: {media_dir / 'manifest.mpd'}")

    session_name = f"{args.experiment}-{datetime.now():%Y%m%d-%H%M%S}"
    results_dir = ROOT / "results" / "ap_runs" / session_name
    results_dir.mkdir(parents=True, exist_ok=False)
    server_log = results_dir / "server.log"
    base_url = f"http://127.0.0.1:{args.port}"
    server_args = [
        sys.executable,
        str(ROOT / "server" / "server.py"),
        "--host",
        "0.0.0.0",
        "--port",
        str(args.port),
        "--media",
        str(media_dir),
        "--results",
        str(results_dir),
        "--rtt-ms",
        "20",
        "--grace-s",
        str(GRACE_S),
    ]
    if profile["fixed_rep"]:
        server_args.extend(("--fixed-rep", profile["fixed_rep"]))

    process = None
    try:
        with server_log.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                server_args,
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            wait_for_server(process, base_url, server_log)

            print(f"\nServer is ready at http://{args.server_ip}:{args.port}")
            print("Keep this terminal open. Server output is saved to", server_log)
            print("Start each stream from exactly one client page; the script detects the start.")

            if profile.get("measure_capacity"):
                if __package__:
                    from .ap_capacity import run_capacity_probe
                else:
                    from ap_capacity import run_capacity_probe

                run_capacity_probe(
                    args,
                    base_url,
                    results_dir,
                    process,
                    args.capacity_duration_s,
                )

            for index, run in enumerate(profile["runs"], 1):
                print(
                    f"\n========== Run {index}/{len(profile['runs'])}: "
                    f"{run['mode']}, repeat {run['repeat']} =========="
                )
                for client_id in args.clients:
                    print(
                        client_url(
                            args.server_ip, args.port, run["mode"], client_id
                        )
                    )
                input("Load/reload these URLs on all devices, then press Enter when ready: ")
                previous_names = {
                    path.name for path in results_dir.iterdir() if path.is_dir()
                }
                previous_started_at = request_json(f"{base_url}/config")["started_at"]
                print("Click Start stream exactly once on one client page.")
                stream = wait_for_stream_start(
                    process, base_url, previous_started_at
                )
                print("Start detected. Click Join on every device now.")

                run_dir = find_new_run_dir(results_dir, previous_names)
                metadata = {
                    "experiment": args.experiment,
                    "mode": run["mode"],
                    "repeat": run["repeat"],
                    "media": profile["media"].as_posix(),
                    "fixed_rep": profile["fixed_rep"],
                    "clients": args.clients,
                    "trace": "none",
                    "started_at": stream["started_at"],
                    "server_ip": args.server_ip,
                }
                (run_dir / "ap_run.json").write_text(
                    json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
                )

                event_file = run_dir / "artifacts" / "events.jsonl"
                wait_for_clients_to_join(event_file, args.clients, process)
                wait_seconds = (
                    float(stream["total_duration_s"]) + GRACE_S + 15
                )
                run_end = wait_for_run_end(event_file, wait_seconds)
                if run_end is None:
                    raise RuntimeError(
                        f"Run did not finalize before timeout. Check {event_file} "
                        "before starting another run."
                    )
                if run_end.get("reason") == "restarted":
                    raise RuntimeError(
                        "The stream was started again before this run finished. "
                        "Start it only once per run."
                    )

                missing = sorted(set(args.clients) - set(run_end.get("clients", [])))
                if missing:
                    print(f"WARNING: clients that did not join: {', '.join(missing)}")
                unfinished = run_end.get("unfinished", [])
                if unfinished:
                    print(
                        "WARNING: clients without an ended/leave event: "
                        + ", ".join(unfinished)
                    )

                metadata["video_goodput"] = summarize_video_goodput(
                    event_file, args.clients
                )
                (run_dir / "ap_run.json").write_text(
                    json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
                )
                print(
                    "Observed video goodput (not AP capacity): "
                    f"{metadata['video_goodput']['aggregate_active_transfer_goodput_mbps']} "
                    "Mbps aggregate during active transfers"
                )

                if wait_for_summary(run_dir):
                    print(f"Run results: {run_dir}")
                    print("Summary and metrics plot are ready.")
                else:
                    print(f"Run results: {run_dir}")
                    print("Analysis is still running; check the folder shortly.")

        print(f"\nAll selected runs finished. Results are under {results_dir}")
    finally:
        if process is not None:
            terminate_server(process)


def main():
    args = parse_args()
    profile = PROFILES[args.experiment]
    print_plan(args, profile)
    if args.list_only:
        return
    run_experiment(args, profile)


if __name__ == "__main__":
    main()
