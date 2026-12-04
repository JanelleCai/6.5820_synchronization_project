"""Convert Oboe bandwidth traces to Mahimahi traces.

Oboe (https://github.com/USC-NSL/Oboe) traces list each chunk download as two lines,
`t_start_ms kbps` and `t_end_ms kbps`. Between chunks the bandwidth is linearly
interpolated, as the Oboe README suggests. The rate is held constant per 100 ms step,
and each step's bytes become 1500 B delivery opportunities (leftover bytes carry over).
Times are shifted so the trace starts at 0.

Usage:
    python scripts/oboe2mahi.py Oboe/traces/trace_43.txt            # -> traces/oboe43_1.4mbps.mahi
    python scripts/oboe2mahi.py Oboe/traces/trace_*.txt -o out_dir/
"""

import argparse
import re
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MTU_BYTES = 1500
STEP_MS = 100


def load_oboe(path: Path) -> list[tuple[float, float]]:
    """(ms since start, kbps) points."""
    pts = [tuple(map(float, line.split())) for line in path.read_text().splitlines() if line.strip()]
    t0 = pts[0][0]
    return [(t - t0, kbps) for t, kbps in pts]


def rate_kbps(pts: list[tuple[float, float]], t: float) -> float:
    for (ta, ba), (tb, bb) in zip(pts, pts[1:]):
        if ta <= t <= tb:
            return ba if tb == ta else ba + (bb - ba) * (t - ta) / (tb - ta)
    return pts[-1][1]


def to_mahimahi(pts: list[tuple[float, float]]) -> list[int]:
    out, carry = [], 0.0
    for t in range(0, int(pts[-1][0]), STEP_MS):
        carry += rate_kbps(pts, t + STEP_MS / 2) * 1000 / 8 * STEP_MS / 1000  # bytes this step
        n, carry = int(carry // MTU_BYTES), carry % MTU_BYTES
        out += [t + 1 + j * STEP_MS // n for j in range(n)]
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("inputs", nargs="+", type=Path, help="Oboe trace files (trace_<id>.txt)")
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "traces", help="output directory (default traces/)")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    for path in args.inputs:
        pts = load_oboe(path)
        mean_mbps = statistics.mean(kbps for _, kbps in pts) / 1000
        trace_id = re.sub(r"\D", "", path.stem)
        out = args.out / f"oboe{trace_id}_{mean_mbps:.1f}mbps.mahi"
        out.write_text("\n".join(map(str, to_mahimahi(pts))) + "\n")
        print(f"{path} -> {out} (mean {mean_mbps:.2f} Mbps, {pts[-1][0] / 1000:.0f} s)")


if __name__ == "__main__":
    main()
