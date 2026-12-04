"""Compute experiment metrics (documentation/metrics.md) from a run's raw event log.

Reads results/<run>/events.jsonl and writes:
    results/<run>/plots/metrics.png    L_i(t), S(t), D(t), cumulative rebuffering per client
    results/<run>/summary.json         time-averaged metrics + per-client stall totals

Time axis: seconds since the stream started, which is also the live edge E(t). E(t) keeps
growing after the last chunk (as if the livestream continued), so L_i doesn't fall to 0
while clients play out the end of the prerecorded video. Playback positions p_i(t) are linearly interpolated between the client's
samples, on a uniform grid; a client counts only between its first and last sample (so
not before it joins / starts playing, or after it ends / leaves).

Usage (from repo root, venv active):
    python analysis/analyze.py                      # latest run in results/
    python analysis/analyze.py results/20261203-141502 --epsilon 0.1
"""

import argparse
import json
import warnings
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "results"


def load_events(run_dir: Path) -> list[dict]:
    with open(run_dir / "events.jsonl", encoding="utf-8") as f:
        return sorted((json.loads(line) for line in f if line.strip()), key=lambda e: e["t"])


def pair_stats(positions: np.ndarray, epsilon: float) -> tuple[float, float]:
    """(S, D) over all pairs of `positions`, in O(N log N) via sorting."""
    x = np.sort(positions)
    n = len(x)
    pairs = n * (n - 1) / 2
    # sum_{i<j} (x_j - x_i): x_k is the larger element of k pairs and the smaller of n-1-k.
    d = np.sum(x * (2 * np.arange(n) - (n - 1))) / pairs
    # For each k, the partners j > k with x_j - x_k <= epsilon.
    s = np.sum(np.searchsorted(x, x + epsilon, side="right") - np.arange(n) - 1) / pairs
    return s, d


def analyze(run_dir: Path, epsilon: float, dt: float, t_from: float | None, t_to: float | None) -> dict:
    events = load_events(run_dir)
    run_end = next((e for e in events if e["type"] == "run_end"), None)
    if run_end is None:
        print(f"warning: {run_dir.name} has no run_end (still running, or the server was stopped); analyzing partial log")
    elif run_end["unfinished"]:
        print(f"warning: {run_dir.name} ended by {run_end['reason']}; clients that never finished: {run_end['unfinished']}")
    start = next(e for e in events if e["type"] == "stream_start")
    t0, total = start["t"], start["total_duration_s"]

    # Per-client playback samples (every event carrying a position) and stall intervals.
    samples = defaultdict(list)
    stalls = defaultdict(list)
    for e in events:
        c = e.get("client")
        if c is None:
            continue
        if "p" in e:
            samples[c].append((e["t"] - t0, e["p"]))
        if e["type"] == "stall_start":
            stalls[c].append([e["t"] - t0, None])
        elif e["type"] == "stall_end" and stalls[c] and stalls[c][-1][1] is None:
            stalls[c][-1][1] = e["t"] - t0
    clients = sorted(samples)
    if not clients:
        raise SystemExit(f"{run_dir}: no playback samples logged")
    for c in clients:  # a stall still open at the client's last sample lasts until then
        for iv in stalls[c]:
            if iv[1] is None:
                iv[1] = samples[c][-1][0]

    t_end = max(s[-1][0] for s in samples.values())
    t = np.arange(0, t_end + dt, dt)
    live_edge = t

    # P[i, k] = p_i(t_k), NaN while client i isn't playing.
    P = np.full((len(clients), len(t)), np.nan)
    for i, c in enumerate(clients):
        ts, ps = np.array(samples[c]).T
        active = (t >= ts[0]) & (t <= ts[-1])
        P[i, active] = np.interp(t[active], ts, ps)
    L = live_edge - P

    S = np.full(len(t), np.nan)
    D = np.full(len(t), np.nan)
    for k in range(len(t)):
        p = P[:, k][~np.isnan(P[:, k])]
        if len(p) >= 2:
            S[k], D[k] = pair_stats(p, epsilon)

    # Cumulative stall time per client.
    rebuf = np.zeros((len(clients), len(t)))
    for i, c in enumerate(clients):
        for a, b in stalls[c]:
            rebuf[i] += np.clip(t - a, 0, b - a)

    # Time averages over [t_from, t_to] (default: whole run), where each quantity is defined.
    window = (t >= (t_from if t_from is not None else -np.inf)) & (t <= (t_to if t_to is not None else np.inf))
    lo, hi = float(t[window][0]), float(t[window][-1])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # no client playing yet at early t
        L_mean_clients = np.nanmean(L, axis=0)  # mean over playing clients at each t
    summary = {
        "run": run_dir.name,
        "run_end": run_end and {k: run_end[k] for k in ("reason", "unfinished")},
        "clients": len(clients),
        "epsilon_s": epsilon,
        "window_s": [lo, hi],
        "L_mean_s": float(np.nanmean(L[:, window])),
        "L_per_client_s": {c: float(np.nanmean(L[i, window])) for i, c in enumerate(clients)},
        "S_mean": float(np.nanmean(S[window])) if np.any(~np.isnan(S[window])) else None,
        "D_mean_s": float(np.nanmean(D[window])) if np.any(~np.isnan(D[window])) else None,
        "stall_count": {c: sum(lo <= a <= hi for a, _ in stalls[c]) for c in clients},
        "stall_time_s": {c: sum(max(0.0, min(b, hi) - max(a, lo)) for a, b in stalls[c]) for c in clients},
    }

    plot(run_dir, t, clients, L, L_mean_clients, S, D, rebuf, epsilon, total)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def plot(run_dir, t, clients, L, L_mean, S, D, rebuf, epsilon, total) -> None:
    many = len(clients) > 10  # skip per-client legends when there are too many lines
    alpha = 0.8 if not many else max(0.1, 3 / len(clients))
    fig, axes = plt.subplots(4, 1, figsize=(10, 11), sharex=True)
    ax_l, ax_s, ax_d, ax_r = axes

    for i, c in enumerate(clients):
        ax_l.plot(t, L[i], lw=1, alpha=alpha, label=None if many else c)
        ax_r.plot(t, rebuf[i], lw=1, alpha=alpha, label=None if many else c)
    ax_l.plot(t, L_mean, color="black", lw=2, label="mean")
    ax_l.set_ylabel("live delay $L_i$ (s)")
    ax_l.legend(fontsize="small", ncol=4)

    ax_s.plot(t, S, color="tab:green")
    ax_s.set_ylim(-0.05, 1.05)
    ax_s.set_ylabel(f"synced pairs $S$\n($\\epsilon$ = {epsilon:g} s)")

    ax_d.plot(t, D, color="tab:red")
    ax_d.set_ylabel("mean pairwise\ndelay diff $D$ (s)")

    ax_r.set_ylabel("cumulative\nrebuffering time (s)")
    ax_r.set_xlabel("time since stream start (s)")
    if not many:
        ax_r.legend(fontsize="small", ncol=4)

    for ax in axes:
        ax.grid(alpha=0.3)
        ax.axvline(total, color="gray", ls=":", lw=1)  # stream's last chunk becomes available
    fig.suptitle(f"{run_dir.name}: {len(clients)} clients")
    fig.tight_layout()
    (run_dir / "plots").mkdir(exist_ok=True)
    fig.savefig(run_dir / "plots" / "metrics.png", dpi=120)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, nargs="?", help="run directory (default: latest in results/)")
    parser.add_argument("--epsilon", type=float, default=0.1, help="sync tolerance for S (s)")
    parser.add_argument("--dt", type=float, default=0.1, help="time grid step (s)")
    parser.add_argument("--from", dest="t_from", type=float, help="averaging window start (s since stream start)")
    parser.add_argument("--to", dest="t_to", type=float, help="averaging window end (s since stream start)")
    args = parser.parse_args()
    run_dir = args.run or max(RESULTS_DIR.glob("*/events.jsonl")).parent
    summary = analyze(run_dir, args.epsilon, args.dt, args.t_from, args.t_to)
    print(json.dumps(summary, indent=2))
    print(f"plot: {run_dir / 'plots' / 'metrics.png'}")


if __name__ == "__main__":
    main()
