"""Generate synthetic Mahimahi traces (traces/*.mahi) from piecewise-constant bandwidth.

Each trace is a list of (duration_s, mbps) segments; 0 Mbps is an outage. The server repeats a
trace with period = its last timestamp (Mahimahi semantics), so a periodic pattern only needs
one period. See documentation/traces.md for what each trace is for.

Usage (from repo root, venv active):
    python scripts/make_traces.py              # (re)write every trace in TRACES
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MTU_BITS = 1500 * 8

# name -> [(duration_s, mbps), ...]
TRACES = {
    # A good link that drops out completely for 3 s every 15 s (e.g. walking behind a wall).
    # The outage is longer than the ~2 s of buffer a viewer has at a 3 s live delay.
    "outage3s_every15s_3mbps": [(8, 3.0), (3, 0.0), (4, 3.0)],
    # Oscillates every 5 s between enough for the 2 Mbps rung and barely the lowest (145 kbps).
    "square_2mbps_0.25mbps_10s": [(5, 2.0), (5, 0.25)],
    # Good for 20 s, then permanently drops to 0.3 Mbps (only the lowest rung fits).
    "step_2mbps_to_0.3mbps_at20s": [(20, 2.0), (180, 0.3)],
    # Below the lowest rung (145 kbps): no bitrate choice keeps up.
    "flat_0.1mbps": [(10, 0.1)],
}


def opportunities(segments: list[tuple[float, float]]) -> list[int]:
    """Delivery times (ms) of 1500 B packets for piecewise-constant bandwidth."""
    out, carry, t_ms = [], 0.0, 0
    for duration_s, mbps in segments:
        per_ms = mbps * 1e6 / MTU_BITS / 1000  # packets per ms
        for _ in range(round(duration_s * 1000)):
            t_ms += 1
            carry += per_ms
            while carry >= 1:
                out.append(t_ms)
                carry -= 1
    if not out or out[-1] != t_ms:
        out.append(t_ms)  # the last timestamp sets the period, so end exactly at its length
    return out


def main() -> None:
    for name, segments in TRACES.items():
        path = ROOT / "traces" / f"{name}.mahi"
        path.write_text("\n".join(map(str, opportunities(segments))) + "\n")
        print(f"{path.relative_to(ROOT)}: {sum(d for d, _ in segments):g} s period")


if __name__ == "__main__":
    main()
