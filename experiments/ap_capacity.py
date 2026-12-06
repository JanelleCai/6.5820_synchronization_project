"""Coordinated active AP capacity probes using the viewers' browser connections."""

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path


def request_json(
    base_url: str, path: str, method: str = "GET", body: dict | None = None
) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    request = urllib.request.Request(
        f"{base_url}{path}", data=data, headers=headers, method=method
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_for_ready(base_url: str, phase_id: str, clients: list[str], process) -> None:
    expected = set(clients)
    while True:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Server exited during the AP capacity probe.")
            status = request_json(
                base_url, f"/capacity-probe/status?phase_id={phase_id}"
            )
            if expected.issubset(status["ready"]):
                return
            time.sleep(0.25)
        missing = sorted(expected - set(status["ready"]))
        input(
            f"Capacity probe pages not ready for: {', '.join(missing)}. "
            "Check those pages, then press Enter to keep waiting: "
        )


def run_phase(
    base_url: str, phase: str, clients: list[str], duration_s: float, process
) -> dict:
    created = request_json(
        base_url,
        "/capacity-probe/phase",
        "POST",
        {"phase": phase, "clients": clients, "duration_s": duration_s},
    )
    phase_id = created["phase_id"]
    wait_for_ready(base_url, phase_id, clients, process)
    request_json(
        base_url, "/capacity-probe/start", "POST", {"phase_id": phase_id}
    )

    deadline = time.monotonic() + duration_s + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Server exited while measuring AP capacity.")
        status = request_json(
            base_url, f"/capacity-probe/status?phase_id={phase_id}"
        )
        reports = status["reports"]
        if set(clients).issubset(reports):
            return reports
        time.sleep(0.25)
    missing = sorted(set(clients) - set(reports))
    raise TimeoutError(
        f"Capacity probe timed out waiting for: {', '.join(missing)}"
    )


def run_capacity_probe(
    args, base_url: str, results_dir: Path, process, duration_s: float
) -> Path:
    print("\nActive AP capacity preflight")
    print("Open this probe page on each viewer device and leave it open:")
    for client in args.clients:
        print(
            f"  http://{args.server_ip}:{args.port}/client/"
            f"ap_capacity_probe.html?{urllib.parse.urlencode({'client': client})}"
        )
    input("When every page says it is ready, press Enter to begin the probes: ")

    isolated = {}
    for client in args.clients:
        print(f"Measuring {client} alone for about {duration_s:g} seconds...")
        reports = run_phase(
            base_url, f"isolated-{client}", [client], duration_s, process
        )
        isolated[client] = reports[client]

    print(
        f"Measuring all {len(args.clients)} viewers concurrently "
        f"for about {duration_s:g} seconds..."
    )
    concurrent = run_phase(
        base_url, "all-viewers-concurrent", args.clients, duration_s, process
    )
    result = {
        "measurement": (
            "Browser HTTP download goodput to the wired server. Isolated phases estimate "
            "each viewer's available rate alone; the concurrent phase estimates shared "
            "aggregate and per-viewer goodput. This is not a Wi-Fi PHY rate."
        ),
        "duration_s": duration_s,
        "isolated_per_client": isolated,
        "concurrent_per_client": concurrent,
        "concurrent_aggregate_goodput_mbps": round(
            sum(report["goodput_mbps"] for report in concurrent.values()), 3
        ),
    }
    output = results_dir / "capacity.json"
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("\nActive probe results:")
    for client, report in isolated.items():
        print(f"  {client} alone: {report['goodput_mbps']:.2f} Mbps")
    for client, report in concurrent.items():
        print(f"  {client} concurrent: {report['goodput_mbps']:.2f} Mbps")
    print(
        "  aggregate concurrent: "
        f"{result['concurrent_aggregate_goodput_mbps']:.2f} Mbps"
    )
    print(f"Saved active capacity measurements to {output}")
    return output
