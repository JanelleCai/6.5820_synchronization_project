"""Analyze one real-AP run or compare all runs in an AP experiment batch.

Uses the same metrics and per-run plots as scripts/analyze.py. Only difference is in how
simulation and AP batch folders. AP batch folders contain one timestamped run directory
per mode/repeat and get a compare.png overlay.

Another difference from analyze.py is that in the live delay, it only shows the mean of
the client devices.

Usage (from the repository root):
    python scripts/analyze_ap.py results/ap_runs/dash_variants-20261205-004740
    python scripts/analyze_ap.py results/ap_runs/dash_variants-20261205-004740/20261205-004817
"""

import argparse
import json
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import analyze


ROOT = Path(__file__).resolve().parent.parent
AP_RESULTS_DIR = ROOT / "results" / "ap_runs"


def run_dirs(batch_dir: Path) -> list[Path]:
    runs_dir = batch_dir / "runs"
    if runs_dir.is_dir():
        candidates = runs_dir.iterdir()
    else:
        candidates = (
            path
            for path in batch_dir.iterdir()
            if (path / "ap_run.json").is_file()
            or (path / analyze.ARTIFACTS / "run.json").is_file()
        )
    return sorted(
        path
        for path in candidates
        if path.is_dir() and analyze.events_file(path).is_file()
    )


def is_batch(path: Path) -> bool:
    return path.is_dir() and bool(run_dirs(path))


def latest_batch() -> Path:
    if not AP_RESULTS_DIR.is_dir():
        raise SystemExit(f"No AP results directory: {AP_RESULTS_DIR}")
    batches = []
    for path in (AP_RESULTS_DIR, *AP_RESULTS_DIR.rglob("*")):
        if not path.is_dir():
            continue
        runs = run_dirs(path)
        if runs:
            latest_event = max(analyze.events_file(run).stat().st_mtime for run in runs)
            batches.append((latest_event, path))
    if not batches:
        raise SystemExit(f"No AP runs found under {AP_RESULTS_DIR}")
    return max(batches, key=lambda item: item[0])[1]


def run_mode_repeat(run_dir: Path) -> tuple[str | None, object, dict]:
    for metadata_path in (
        run_dir / analyze.ARTIFACTS / "run.json",
        run_dir / "ap_run.json",
    ):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sweep = metadata.get("sweep") or {}
        mode = sweep.get("mode", metadata.get("mode"))
        repeat = sweep.get("repeat", metadata.get("repeat", 1))
        return mode, repeat, sweep
    return None, 1, {}


def run_label(run_dir: Path, repeated_modes: set[str]) -> str:
    mode, repeat, sweep = run_mode_repeat(run_dir)
    if mode is not None:
        return f"{mode} (repeat {repeat})" if mode in repeated_modes else str(mode)
    if sweep:
        return ", ".join(f"{key}={value}" for key, value in sweep.items())
    return run_dir.name


def group_indices(run_dir: Path, clients: list[str], group: str) -> list[int]:
    for metadata_path in (
        run_dir / analyze.ARTIFACTS / "run.json",
        run_dir / "ap_run.json",
    ):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        configured_clients = metadata.get("clients", [])
        if configured_clients and all(isinstance(client, str) for client in configured_clients):
            if group in ("ap", "all", "clients"):
                return list(range(len(clients)))
            return []
        break
    return analyze.group_clients(run_dir, clients, group)


def compare(
    batch_dir: Path,
    epsilon: float,
    dt: float,
    t_from: float | None,
    t_to: float | None,
    group: str | None = None,
) -> Path:
    runs = run_dirs(batch_dir)
    if not runs:
        raise SystemExit(f"{batch_dir}: no AP runs with an events.jsonl")

    fig, axes = plt.subplots(5, 1, figsize=(11, 14), sharex=True)
    ax_l, ax_s, ax_d, ax_r, ax_k = axes
    colors = plt.get_cmap("tab10").colors
    totals = set()
    mode_counts = Counter(run_mode_repeat(run_dir)[0] for run_dir in runs)
    repeated_modes = {mode for mode, count in mode_counts.items() if mode and count > 1}

    for n, run_dir in enumerate(runs):
        summary, series = analyze.compute(run_dir, epsilon, dt, t_from, t_to)
        analyze.plot(run_dir, epsilon=epsilon, **series)
        (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        color = colors[n % len(colors)]
        label = run_label(run_dir, repeated_modes)
        client_indices = (
            range(len(series["clients"]))
            if group is None
            else group_indices(run_dir, series["clients"], group)
        )
        if client_indices:
            live_delay_mean = np.mean([series["L"][i] for i in client_indices], axis=0)
            ax_l.plot(series["t"], live_delay_mean, color=color, lw=2.2, label=label)
        if group is None:
            for i in range(len(series["clients"])):
                ax_r.plot(series["t"], series["rebuf"][i], color=color, lw=1, alpha=0.7)
                ax_k.plot(series["t"], series["skipped"][i], color=color, lw=1, alpha=0.7)
        else:
            for i in client_indices:
                ax_r.plot(series["t"], series["rebuf"][i], color=color, lw=1.8)
                ax_k.plot(series["t"], series["skipped"][i], color=color, lw=1.8)
        ax_s.plot(series["t"], series["S"], color=color, lw=1.4)
        ax_d.plot(series["t"], series["D"], color=color, lw=1.4)
        totals.add(series["total"])

    who = "all clients" if group is None else f"{group} clients"
    ax_l.set_ylabel(
        "live delay $L_i$ (s)\n"
        + ("(mean over clients)" if group is None else f"(mean over {who})")
    )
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
            ax.axvline(total, color="gray", ls=":", lw=1)
    ax_l.set_title(f"{batch_dir.name}: {len(runs)} AP runs")
    fig.tight_layout()
    output = batch_dir / "compare.png"
    fig.savefig(output, dpi=120)
    plt.close(fig)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, nargs="?", help="AP run or batch directory (default: latest batch)")
    parser.add_argument("--epsilon", type=float, default=0.1, help="sync tolerance for S (s)")
    parser.add_argument("--dt", type=float, default=0.1, help="time grid step (s)")
    parser.add_argument("--from", dest="t_from", type=float, help="averaging window start (s since stream start)")
    parser.add_argument("--to", dest="t_to", type=float, help="averaging window end (s since stream start)")
    parser.add_argument("--group", help="show only this client group in per-client panels")
    args = parser.parse_args()

    target = args.run or latest_batch()
    if is_batch(target):
        print(
            f"plot: {compare(target, args.epsilon, args.dt, args.t_from, args.t_to, args.group)}"
        )
        return
    if not analyze.events_file(target).is_file():
        raise SystemExit(f"{target}: not an AP run or batch directory")
    summary = analyze.analyze(target, args.epsilon, args.dt, args.t_from, args.t_to)
    print(json.dumps(summary, indent=2))
    print(f"plot: {target / 'metrics.png'}")


if __name__ == "__main__":
    main()
