"""Export per-client playback timelines for the side-by-side sync viewer (sync_viewer/).

Usage (from repo root):
    python scripts/export_sync_viewer.py [experiment_dir ...]

Each experiment_dir is either a headless experiment (results/<name>/<timestamp>, with runs/<run>/)
or an AP session (final_results/ap_run_bbb/abr_sync-..., with <run>/ap_run.json). Only the three
modes the viewer compares are exported. Defaults to the venue_mix and oboe_mix simulations.
Writes sync_viewer/data.js (a JS file, so the page also works when opened from disk).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = [ROOT / "results/venue_mix/20261207-233321", ROOT / "results/oboe_mix/20261207-233645"]
OUT = ROOT / "sync_viewer/data.js"
MODES = ("dash-abr-catchup", "dash-abr-group", "sync-abr-group")
STATE_OF = {"play_start": "playing", "stall_start": "stalled", "stall_end": "playing", "ended": "ended"}


def run_meta(run_dir: Path):
    """(mode, repeat) for an AP run or a headless-experiment run."""
    if (run_dir / "ap_run.json").exists():
        m = json.loads((run_dir / "ap_run.json").read_text())
        return m["mode"], m["repeat"]
    m = json.loads((run_dir / "artifacts/run.json").read_text())
    return m["sweep"]["mode"], m["sweep"].get("repeat", 1)


def export_run(run_dir: Path, experiment: str):
    mode, repeat = run_meta(run_dir)
    summary = json.loads((run_dir / "summary.json").read_text())
    events = [json.loads(l) for l in (run_dir / "artifacts/events.jsonl").read_text().splitlines() if l.strip()]
    events.sort(key=lambda e: e["t"])
    start = next(e for e in events if e["type"] == "stream_start")
    t0 = start["t"]
    reps = {r["id"]: {"height": r["height"], "kbps": r["bandwidth"] // 1000} for r in start["representations"]}

    clients = {}
    for e in events:
        c = e.get("client")
        if c is None:
            continue
        cl = clients.setdefault(c, {"name": c, "trace": None, "joined": None, "keys": [], "chunks": {}})
        t = round(e["t"] - t0, 3)
        typ = e["type"]
        if typ == "join":
            cl["joined"] = t
        elif typ == "network":
            cl["trace"] = e.get("trace")
        elif typ == "chunk":
            rep = e.get("representation")
            if rep is None:  # dash.js modes log only the bitrate
                rep = next((i for i, r in reps.items() if r["kbps"] * 1000 == e.get("bitrate")), None)
            cl["chunks"][e["chunk"]] = rep
        elif "p" in e and typ in ("playback", *STATE_OF):
            state = e["state"] if typ == "playback" else STATE_OF[typ]
            if state not in ("playing", "stalled", "ended"):
                state = "stalled"
            cl["keys"].append([t, round(e["p"], 4), e.get("rate", 1), state[0]])

    out_clients = []
    for c in sorted(clients):
        cl = clients[c]
        out_clients.append({
            "name": c,
            "trace": cl["trace"],
            "joined": cl["joined"],
            # [t, p, rate, state] with state p(laying) / s(talled) / e(nded)
            "keys": cl["keys"],
            # chunk number (1-based; chunk k covers [k-1, k) s) -> representation id
            "chunks": {str(k): v for k, v in sorted(cl["chunks"].items())},
            "stall_time_s": summary["stall_time_s"].get(c, 0),
            "bitrate_mean_kbps": summary["bitrate_mean_kbps"].get(c),
        })
    return {
        "experiment": experiment,
        "id": run_dir.name,
        "mode": mode,
        "repeat": repeat,
        "duration_s": start["total_duration_s"],
        "target_delay_s": start["target_delay_s"],
        "end_t": max(k[0] for cl in out_clients for k in cl["keys"]),
        "representations": reps,
        "summary": {k: summary[k] for k in ("S_mean", "D_mean_s", "L_mean_s", "epsilon_s")},
        "clients": out_clients,
    }


def main():
    dirs = [Path(a).resolve() for a in sys.argv[1:]] or DEFAULT
    runs = []
    for d in dirs:
        base = d / "runs" if (d / "runs").is_dir() else d
        experiment = d.parent.name if (d / "runs").is_dir() else d.name
        for run_dir in sorted(p for p in base.iterdir() if (p / "summary.json").exists()):
            if run_meta(run_dir)[0] in MODES:
                runs.append(export_run(run_dir, experiment))
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("window.SYNC_RUNS = " + json.dumps(runs, separators=(",", ":")) + ";\n")
    print(f"wrote {len(runs)} runs to {OUT.relative_to(ROOT)}")
    for r in runs:
        s = r["summary"]
        print(f"  {r['experiment']:<12} {r['mode']:<17} rep {r['repeat']}  S={s['S_mean']:.2f} D={s['D_mean_s']:.3f}s  end={r['end_t']:.0f}s")


if __name__ == "__main__":
    main()
