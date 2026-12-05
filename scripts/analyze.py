"""Compute experiment metrics (documentation/metrics.md) from a run's raw event log.

Reads results/<run>/artifacts/events.jsonl and writes:
    results/<run>/metrics.png          L_i(t), S(t), D(t), cumulative rebuffering and skipped content per client
    results/<run>/summary.json         time-averaged metrics + per-client stall and skip totals

Given an experiment directory from experiments/run.py (one with runs/), it analyzes every run
and also writes <experiment>/compare.png: all runs overlaid, one color per run.

Time axis: seconds since the stream started, which is also the live edge E(t). E(t) keeps
growing after the last chunk (as if the livestream continued), so L_i doesn't fall to 0
while clients play out the end of the prerecorded video. Playback positions p_i(t) are linearly interpolated between the client's
samples, on a uniform grid; a client counts only between its first and last sample (so
not before it joins / starts playing, or after it ends / leaves).

Usage (from repo root, venv active):
    python scripts/analyze.py                      # latest run in results/
    python scripts/analyze.py results/20261203-141502 --epsilon 0.1
    python scripts/analyze.py results/dash_variants/20261204-162432   # experiment: every run + compare.png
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


ARTIFACTS = "artifacts"  # a run's raw files (event log, server log, ...); results go next to it


def events_file(run_dir: Path) -> Path:
    """The run's event log (in artifacts/; runs from before artifacts/ have it at the top)."""
    path = run_dir / ARTIFACTS / "events.jsonl"
    return path if path.exists() else run_dir / "events.jsonl"


def load_events(run_dir: Path) -> list[dict]:
    with open(events_file(run_dir), encoding="utf-8") as f:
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


FROZEN_DP_S = 0.001   # p moved less than this between samples: not advancing
END_MARGIN_S = 0.1    # holding the last frame of the video isn't a stall
MIN_STALL_S = 0.04    # shorter than a frame (30 fps): not visible. The sync client logs 0-1 ms
                      # stall_start/stall_end pairs at each jump (a seek); jumps are counted as skips.
MIN_SKIP_S = 0.05     # p ran ahead of playback by more than this between samples: a skip


def frozen_intervals(playback: list[tuple[float, float, str]], total: float) -> list[list[float]]:
    """Stalls seen in the samples: runs of consecutive "playing" samples with the same p.

    Playback advances p at 1 s/s, so the stall began (p - p_prev) after the sample before
    the run and ended (p_next - p) before the sample after it (clipped to those samples).
    """
    out = []
    k, n = 0, len(playback)
    while k < n:
        ta, pa, state = playback[k]
        j = k
        while (j + 1 < n and state == "playing" and playback[j + 1][2] == "playing"
               and abs(playback[j + 1][1] - pa) < FROZEN_DP_S):
            j += 1
        if j > k and pa < total - END_MARGIN_S:
            start, end = ta, playback[j][0]
            if k > 0:
                tp, pp, _ = playback[k - 1]
                start = min(max(tp + (pa - pp), tp), start)
            if j + 1 < n:
                tn, pn, _ = playback[j + 1]
                end = max(min(tn - (pn - pa), tn), end)
            out.append([start, end])
        k = j + 1
    return out


def skips(samples: list[tuple[float, float]], rates: list[float], stalls: list[list[float]]) -> list[tuple[float, float]]:
    """Forward jumps in p: (t, seconds of content skipped).

    Between two samples p should advance by the time spent playing (elapsed minus stalled)
    times the playback rate (dash.js live catch-up plays at 0.5x-1.5x); anything beyond that
    was jumped over. When the rate changed between the samples, the higher rate is assumed, so
    a rate change is never mistaken for a skip.
    """
    out = []
    for (ta, pa), (tb, pb), ra, rb in zip(samples, samples[1:], rates, rates[1:]):
        stalled = sum(max(0.0, min(b, tb) - max(a, ta)) for a, b in stalls)
        skipped = (pb - pa) - (tb - ta - stalled) * max(ra, rb)
        if skipped > MIN_SKIP_S:
            out.append((tb, skipped))
    return out


def merge_intervals(intervals: list[list[float]]) -> list[list[float]]:
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def analyze(run_dir: Path, epsilon: float, dt: float, t_from: float | None, t_to: float | None) -> dict:
    """Metrics for one run: writes summary.json and metrics.png, returns the summary."""
    summary, series = compute(run_dir, epsilon, dt, t_from, t_to)
    plot(run_dir, epsilon=epsilon, **series)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def compute(run_dir: Path, epsilon: float, dt: float, t_from: float | None, t_to: float | None) -> tuple[dict, dict]:
    """(summary, time series for plotting) of one run."""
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
    rates = defaultdict(list)  # playback rate at each sample (1 unless the client logs `rate`)
    playback = defaultdict(list)  # periodic `playback` samples: (t, p, state)
    stalls = defaultdict(list)
    planned_skip = defaultdict(float)  # what the server told the sync client to skip (X-Skipped)
    chunk_bitrates = defaultdict(list)  # nominal bitrate (bps) of each downloaded chunk, in order
    at_end = set()  # clients that reached the last frame: later samples don't count
    for e in events:
        c = e.get("client")
        if c is None or c in at_end:
            continue
        if "p" in e and e["p"] >= total - END_MARGIN_S:
            at_end.add(c)  # this sample still counts (playback reached the end here)
        if "p" in e:
            samples[c].append((e["t"] - t0, e["p"]))
            rates[c].append(e.get("rate", 1.0))
        if e["type"] == "chunk" and e.get("skipped"):
            planned_skip[c] += e["skipped"]
        if e["type"] == "chunk" and e.get("bitrate"):
            chunk_bitrates[c].append(e["bitrate"])
        if e["type"] == "playback":
            playback[c].append((e["t"] - t0, e["p"], e["state"]))
        if e["type"] == "stall_start" and e["p"] < total - END_MARGIN_S:
            # At the end of the video there is nothing left to wait for. (dash.js sometimes
            # misses the end of a live stream and sits "stalled" there, requesting a segment
            # past the last one.)
            stalls[c].append([e["t"] - t0, None])
        elif e["type"] == "stall_end" and stalls[c] and stalls[c][-1][1] is None:
            stalls[c][-1][1] = e["t"] - t0
    clients = sorted(samples)
    if not clients:
        raise SystemExit(f"{run_dir}: no playback samples logged")
    unreported = {}
    for c in clients:  # a stall still open at the client's last sample lasts until then
        for iv in stalls[c]:
            if iv[1] is None:
                iv[1] = samples[c][-1][0]
        # The player doesn't always report a stall (e.g. dash.js fires no `waiting` when the
        # buffer runs dry), so also count stretches where p stops advancing while "playing".
        frozen = frozen_intervals(playback[c], total)
        unreported[c] = sum(not any(a < y and x < b for x, y in stalls[c]) for a, b in frozen)
        stalls[c] = [iv for iv in merge_intervals(stalls[c] + frozen) if iv[1] - iv[0] >= MIN_STALL_S]
    jumps = {c: skips(samples[c], rates[c], stalls[c]) for c in clients}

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

    # Cumulative content skipped per client.
    skipped = np.zeros((len(clients), len(t)))
    for i, c in enumerate(clients):
        for tj, s in jumps[c]:
            skipped[i] += np.where(t >= tj, s, 0)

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
        # Stalls (whole run) found only because p stopped advancing; included in the totals above.
        "unreported_stall_count": unreported,
        # Content jumped over (forward jumps in p, beyond normal playback), in the window.
        "skip_count": {c: sum(lo <= tj <= hi for tj, _ in jumps[c]) for c in clients},
        "skipped_s": {c: sum(s for tj, s in jumps[c] if lo <= tj <= hi) for c in clients},
        # Whole run, sync clients only: what the server asked for. skipped_s also includes the
        # few frames the decoder holds back at the end of the range it jumps from.
        "skipped_planned_s": {c: planned_skip[c] for c in clients},
        # Whole run: nominal bitrate of the chunks each client downloaded, and how often it changed.
        "bitrate_mean_kbps": {c: sum(b) / len(b) / 1000 if (b := chunk_bitrates[c]) else None for c in clients},
        "bitrate_switches": {c: sum(x != y for x, y in zip(chunk_bitrates[c], chunk_bitrates[c][1:])) for c in clients},
    }

    series = {"t": t, "clients": clients, "L": L, "L_mean": L_mean_clients, "S": S, "D": D,
              "rebuf": rebuf, "skipped": skipped, "total": total}
    return summary, series


def plot(run_dir, t, clients, L, L_mean, S, D, rebuf, skipped, epsilon, total) -> None:
    many = len(clients) > 10  # skip per-client legends when there are too many lines
    alpha = 0.8 if not many else max(0.1, 3 / len(clients))
    fig, axes = plt.subplots(5, 1, figsize=(10, 13.5), sharex=True)
    ax_l, ax_s, ax_d, ax_r, ax_k = axes

    for i, c in enumerate(clients):
        ax_l.plot(t, L[i], lw=1, alpha=alpha, label=None if many else c)
        ax_r.plot(t, rebuf[i], lw=1, alpha=alpha, label=None if many else c)
        ax_k.plot(t, skipped[i], lw=1, alpha=alpha, label=None if many else c)
    ax_l.plot(t, L_mean, color="black", lw=2, label="mean")
    ax_l.set_ylabel("live delay $L_i$ (s)")
    ax_l.legend(fontsize="small", ncol=4)

    ax_s.plot(t, S, color="tab:green")
    ax_s.set_ylim(-0.05, 1.05)
    ax_s.set_ylabel(f"synced pairs $S$\n($\\epsilon$ = {epsilon:g} s)")

    ax_d.plot(t, D, color="tab:red")
    ax_d.set_ylabel("mean pairwise\ndelay diff $D$ (s)")

    ax_r.set_ylabel("cumulative\nrebuffering time (s)")
    ax_k.set_ylabel("cumulative\ncontent skipped (s)")
    ax_k.set_xlabel("time since stream start (s)")
    if not many:
        ax_k.legend(fontsize="small", ncol=4)
    if not many:
        ax_r.legend(fontsize="small", ncol=4)

    for ax in axes:
        ax.grid(alpha=0.3)
        ax.axvline(total, color="gray", ls=":", lw=1)  # stream's last chunk becomes available
    fig.suptitle(f"{run_dir.name}: {len(clients)} clients")
    fig.tight_layout()
    fig.savefig(run_dir / "metrics.png", dpi=120)
    plt.close(fig)


def run_label(run_dir: Path) -> str:
    """The run's sweep values (from experiments/run.py's run.json), else its directory name."""
    try:
        sweep = json.loads((run_dir / ARTIFACTS / "run.json").read_text())["sweep"]
        return ", ".join(f"{k}={v}" for k, v in sweep.items()) or run_dir.name
    except (OSError, KeyError, ValueError):
        return run_dir.name


def group_clients(run_dir: Path, clients: list[str], group: str) -> list[int]:
    """Indices of `clients` in client group `group` (from run.json, else ids "<group>-<n>")."""
    try:
        meta = json.loads((run_dir / ARTIFACTS / "run.json").read_text())
        ids = {c["id"] for c in meta["clients"] if c["group"] == group}
    except (OSError, KeyError, ValueError):
        ids = {c for c in clients if c.rsplit("-", 1)[0] == group}
    return [i for i, c in enumerate(clients) if c in ids]


def compare(exp_dir: Path, epsilon: float, dt: float, t_from: float | None, t_to: float | None,
            group: str | None = None) -> Path:
    """Analyze every run of an experiment and overlay them in <exp_dir>/compare.png.

    One color per run. Per-client panels (live delay, rebuffering, skipped content) draw every
    client of a run in the run's color; the live delay panel adds the run's mean in bold. With
    `group` (e.g. "slow"), those panels show only that group's clients; S and D still cover all.
    """
    run_dirs = sorted(d for d in (exp_dir / "runs").iterdir() if events_file(d).exists())
    if not run_dirs:
        raise SystemExit(f"{exp_dir}: no runs with an events.jsonl")
    fig, axes = plt.subplots(5, 1, figsize=(11, 14), sharex=True)
    ax_l, ax_s, ax_d, ax_r, ax_k = axes
    colors = plt.get_cmap("tab10").colors
    totals = set()
    for n, run_dir in enumerate(run_dirs):
        summary, s = compute(run_dir, epsilon, dt, t_from, t_to)
        plot(run_dir, epsilon=epsilon, **s)  # refresh the run's own outputs too
        (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
        color, t, label = colors[n % len(colors)], s["t"], run_label(run_dir)
        if group is None:
            alpha = max(0.15, min(0.6, 3 / len(s["clients"])))
            for i in range(len(s["clients"])):
                ax_l.plot(t, s["L"][i], color=color, lw=0.8, alpha=alpha)
                ax_r.plot(t, s["rebuf"][i], color=color, lw=1, alpha=0.7)
                ax_k.plot(t, s["skipped"][i], color=color, lw=1, alpha=0.7)
            ax_l.plot(t, s["L_mean"], color=color, lw=2.2, label=label)
        else:
            for k, i in enumerate(group_clients(run_dir, s["clients"], group)):
                ax_l.plot(t, s["L"][i], color=color, lw=1.8, label=label if k == 0 else None)
                ax_r.plot(t, s["rebuf"][i], color=color, lw=1.8)
                ax_k.plot(t, s["skipped"][i], color=color, lw=1.8)
        ax_s.plot(t, s["S"], color=color, lw=1.4)
        ax_d.plot(t, s["D"], color=color, lw=1.4)
        totals.add(s["total"])

    who = "all clients" if group is None else f"{group} clients"
    ax_l.set_ylabel("live delay $L_i$ (s)\n" + ("(bold: mean over clients)" if group is None else f"({who})"))
    ax_l.legend(fontsize="small", ncol=2)
    ax_s.set_ylim(-0.05, 1.05)
    ax_s.set_ylabel(f"synced pairs $S$\n($\\epsilon$ = {epsilon:g} s, all clients)")
    ax_d.set_ylabel("mean pairwise\ndelay diff $D$ (s)\n(all clients)")
    ax_r.set_ylabel(f"cumulative\nrebuffering time (s)\n({who})")
    ax_k.set_ylabel(f"cumulative\ncontent skipped (s)\n({who})")
    ax_k.set_xlabel("time since stream start (s)")
    for ax in axes:
        ax.grid(alpha=0.3)
        for total in totals:
            ax.axvline(total, color="gray", ls=":", lw=1)  # stream's last chunk becomes available
    fig.suptitle(f"{exp_dir.parent.name}/{exp_dir.name}: {len(run_dirs)} runs (one color per run)")
    fig.tight_layout()
    out = exp_dir / "compare.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, nargs="?", help="run or experiment directory (default: latest run in results/)")
    parser.add_argument("--epsilon", type=float, default=0.1, help="sync tolerance for S (s)")
    parser.add_argument("--dt", type=float, default=0.1, help="time grid step (s)")
    parser.add_argument("--from", dest="t_from", type=float, help="averaging window start (s since stream start)")
    parser.add_argument("--to", dest="t_to", type=float, help="averaging window end (s since stream start)")
    parser.add_argument("--group", help="experiment comparison: per-client panels show only this client group "
                                        "(default: the config's analysis.compare_group, else all clients)")
    args = parser.parse_args()
    run_dir = args.run or max(RESULTS_DIR.glob(f"*/{ARTIFACTS}/events.jsonl")).parent.parent
    if (run_dir / "runs").is_dir():  # an experiment from experiments/run.py
        group = args.group
        if group is None and (run_dir / "config.yaml").exists():
            import yaml
            group = (yaml.safe_load((run_dir / "config.yaml").read_text()).get("analysis") or {}).get("compare_group")
        print(f"plot: {compare(run_dir, args.epsilon, args.dt, args.t_from, args.t_to, group)}")
        return
    summary = analyze(run_dir, args.epsilon, args.dt, args.t_from, args.t_to)
    print(json.dumps(summary, indent=2))
    print(f"plot: {run_dir / 'metrics.png'}")


if __name__ == "__main__":
    main()
