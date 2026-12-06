"""Summary figure for final_results/peruser_vs_group.md: per scenario and mode, the desync D, the
impaired viewers' rebuffering, and the group's live delay L (one panel each, averaged over the
given experiments' runs).

Usage (from repo root, venv active):
    python scripts/plot_summary.py OUT.png EXPERIMENT_DIR [EXPERIMENT_DIR ...]

A run's scenario is its `impaired` sweep value, or "venue mix" for an experiment without one. The
"impaired" viewers are every client outside the `fast` group. Runs with a `live_delay` URL param
count as their own mode ("<mode>@<delay>", e.g. the static-delay control).
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

MODES = ["dash-abr", "dash-abr-catchup", "dash-abr-adaptive", "dash-abr-group", "dash-abr-catchup@5.5"]
LABELS = {"dash-abr": "ABR", "dash-abr-catchup": "ABR + catch-up (3 s)",
          "dash-abr-adaptive": "ABR + adaptive delay (per viewer)", "dash-abr-group": "ABR + group delay (server)",
          "dash-abr-catchup@5.5": "ABR + catch-up, static 5.5 s for all (control)"}
# Validated categorical slots 1-5 (dataviz palette); slot 5 is also hatched (low tritan separation from 4).
COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"]
HATCH = {"dash-abr-catchup@5.5": "///"}
SCENARIOS = {"flat_0.6mbps": "flat 0.6 Mbps", "outage3s_every15s_3mbps": "3 s outages",
             "square_2mbps_0.25mbps_10s": "2 / 0.25 Mbps\nsquare wave", "step_2mbps_to_0.3mbps_at20s": "step to\n0.3 Mbps",
             "flat_0.1mbps": "0.1 Mbps\n(below lowest rung)", "venue mix": "venue mix\n(3 impaired)"}
INK, MUTED, GRID = "#1f1f1e", "#6b6a66", "#e6e5e1"


def collect(dirs):
    vals = defaultdict(lambda: defaultdict(list))  # (scenario, mode) -> metric -> [values]
    for d in dirs:
        for r in sorted((Path(d) / "runs").iterdir()):
            s = json.loads((r / "summary.json").read_text())
            meta = json.loads((r / "artifacts" / "run.json").read_text())
            mode = meta["sweep"].get("mode") or meta["clients"][0]["mode"]
            if "live_delay" in meta["clients"][0]["params"]:
                mode = f"{mode}@{meta['clients'][0]['params']['live_delay']:g}"
            scen = meta["sweep"].get("impaired", "venue mix")
            imp = [c["id"] for c in meta["clients"] if c["group"] != "fast" and c["id"] in s["stall_time_s"]]
            v = vals[(scen, mode)]
            v["D"].append(s["D_mean_s"])
            v["L"].append(s["L_mean_s"])
            v["stall"].append(sum(s["stall_time_s"][i] for i in imp) / len(imp))
    return vals


def main():
    out, dirs = Path(sys.argv[1]), sys.argv[2:]
    vals = collect(dirs)
    scens = [k for k in SCENARIOS if any((k, m) in vals for m in MODES)]
    panels = [("D", "mean pairwise\nposition gap D (s)", 2.5),
              ("stall", "rebuffering per\nimpaired viewer (s)", 16),
              ("L", "live delay L (s)\n(group mean)", 7)]
    fig, axes = plt.subplots(len(panels), 1, figsize=(11, 9.5), sharex=True)
    x = np.arange(len(scens))
    modes = [m for m in MODES if any((s, m) in vals for s in scens)]
    w = 0.8 / len(modes)
    for ax, (key, ylabel, cap) in zip(axes, panels):
        for k, mode in enumerate(modes):
            color = COLORS[MODES.index(mode)]
            ys = [np.mean(vals[(s, mode)][key]) if (s, mode) in vals else np.nan for s in scens]
            xs = x - 0.4 + w * (k + 0.5)
            ax.bar(xs, np.minimum(ys, cap), w - 0.02, color=color, label=LABELS[mode], zorder=2,
                   hatch=HATCH.get(mode), edgecolor="white" if mode in HATCH else None, linewidth=0)
            for xi, y in zip(xs, ys):
                if y > cap:  # off the scale: clip the bar and print its value
                    ax.text(xi, cap * 0.98, f"{y:.0f}" if y >= 10 else f"{y:.1f}", ha="center", va="top",
                            fontsize=7.5, color=INK, rotation=90, zorder=3)
        ax.set_ylim(0, cap)
        ax.set_ylabel(ylabel, color=INK)
        ax.grid(axis="y", color=GRID, zorder=0)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        ax.spines["left"].set_color(MUTED)
        ax.spines["bottom"].set_color(MUTED)
        ax.tick_params(colors=MUTED)
    axes[0].legend(ncol=2, fontsize=9, frameon=False, loc="upper left", labelcolor=INK)
    axes[-1].set_xticks(x, [SCENARIOS[s] for s in scens], color=INK)
    axes[-1].axhline(3, color=MUTED, ls=":", lw=1)  # the stream's target delay
    fig.suptitle("Per-viewer ABR vs server-coordinated group delay (3 good viewers + impaired, 60 s stream)",
                 color=INK)
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    print(out)


if __name__ == "__main__":
    main()
