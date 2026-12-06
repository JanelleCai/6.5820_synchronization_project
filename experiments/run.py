"""Run headless browser experiments described by a config file (see experiments/configs/).

Every run starts a fresh server and fresh Chrome processes, opens one page per client
(the real client page: ?mode=dash|sync, ?client=<group>-<n>, ?trace=<group's trace>),
POSTs /start, clicks Join on each page at its join time, and waits for the server to end
the run. The clients' own event logging (POST /log → events.jsonl) records the run;
scripts/analyze.py computes the metrics.

Usage (from repo root, venv active):
    python experiments/run.py experiments/configs/dash_vs_sync.yaml
    python experiments/run.py <config> --dry-run                     # print the resolved runs only
    python experiments/run.py <config> --only mode=sync,repeat=1 --headed
    python experiments/run.py <config> --only mode=sync --append results/<name>/<timestamp>   # add runs to an experiment

Output: results/<name>/<YYYYmmdd-HHMMSS>/
    config.yaml                  the config as given
    summary.csv                  one row per run (metrics, per-group means, health)
    compare.png                  all runs overlaid, one color per run (scripts/analyze.py compare())
    runs/<NNN>_<k>=<v>_.../
        summary.json, metrics.png  from scripts/analyze.py
        artifacts/
            run.json                 resolved clients (id, group, mode, trace, join time, params) + metadata
            events.jsonl             raw event log (server + clients)
            server_history.json      sync decisions (GET /clients?history=true; empty for dash)
            network.json             trace assignments at the end of the run
            health.json              per client: timer lateness, dropped frames (overload check)
            server.log, console.log  server output; browser console errors
"""

import argparse
import asyncio
import csv
import datetime as dt
import itertools
import json
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

import yaml
from playwright.async_api import Browser, Page, async_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import analyze  # noqa: E402

HEALTH_JS = (Path(__file__).parent / "health.js").read_text()
CHROME_ARGS = [
    "--autoplay-policy=no-user-gesture-required",
    # Pages of a headless/automated browser must not be throttled like background tabs.
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
]
# Above this, the machine was too loaded for the sync numbers to be trusted. (Windows timer
# granularity alone makes timers up to ~16 ms late.) Dropped frames are recorded but not checked:
# slow clients drop frames at every stall and jump, loaded or not.
MAX_TIMER_LATE_P99_MS = 30

CLIENT_KEYS = {"group", "count", "trace", "mode", "join_at_s", "params"}
MODES = ("sync", "sync-group-pacing", "sync-abr-group", "dash", "dash-abr", "dash-catchup",
         "dash-abr-catchup",  # client/common.js
         "dash-abr-adaptive", "dash-abr-group")


# --- config -------------------------------------------------------------------


def substitute(node, values: dict):
    """Replace ${key} with sweep values. A string that is exactly "${key}" keeps the value's type."""
    if isinstance(node, dict):
        return {k: substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [substitute(v, values) for v in node]
    if isinstance(node, str):
        whole = re.fullmatch(r"\$\{(\w+)\}", node)
        if whole:
            return values[whole[1]]
        return re.sub(r"\$\{(\w+)\}", lambda m: str(values[m[1]]), node)
    return node


def sweep_points(sweep: dict) -> list[dict]:
    """Cartesian product of the sweep; the first key varies fastest (so runs interleave)."""
    keys = list(sweep)
    points = []
    for combo in itertools.product(*(sweep[k] for k in reversed(keys))):
        points.append(dict(zip(reversed(keys), combo)))
    return [{k: p[k] for k in keys} for p in points]


def resolve_clients(cfg: dict, point: dict) -> list[dict]:
    defaults = {"mode": "sync", "join_at_s": 0, "params": {}, **cfg.get("defaults", {})}
    clients, groups = [], set()
    for g in cfg["clients"]:
        g = {**defaults, **g}
        if unknown := set(g) - CLIENT_KEYS:
            raise SystemExit(f"client group {g.get('group')!r}: unknown keys {sorted(unknown)}")
        g = substitute(g, point)
        name = g["group"]
        if name in groups:
            raise SystemExit(f"duplicate client group {name!r}")
        groups.add(name)
        if not isinstance(g["trace"], str):
            raise SystemExit(f"group {name!r}: a group has exactly one trace (got {g['trace']!r}); "
                             "split it into one group per trace")
        if g["mode"] not in MODES:
            raise SystemExit(f"group {name!r}: mode must be one of {MODES}, got {g['mode']!r}")
        for n in range(1, g["count"] + 1):
            clients.append({
                "id": f"{name}-{n}", "group": name, "mode": g["mode"], "trace": g["trace"],
                "join_at_s": float(g["join_at_s"]), "params": dict(g["params"]),
            })
    return clients


def plan_runs(cfg: dict) -> list[dict]:
    runs = []
    for i, point in enumerate(sweep_points(cfg.get("sweep") or {"repeat": [1]})):
        label = "_".join(f"{k}={v}" for k, v in point.items())
        runs.append({"index": i, "name": f"{i:03d}_{label}", "sweep": point,
                     "clients": resolve_clients(cfg, point)})
    return runs


# --- server ---------------------------------------------------------------------


def http_json(url: str, method: str = "GET"):
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=5) as res:
        return json.loads(res.read())


def start_server(cfg: dict, art: Path, log_file) -> tuple[subprocess.Popen, str]:
    """Server for one run; its event log goes under <art>/_server/ (moved into <art> at the end)."""
    s = cfg.get("server", {})
    port = s.get("port", 8100)
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} is already in use (another server running?); set server.port")
    cmd = [
        sys.executable, str(ROOT / "server" / "server.py"),
        "--host", "127.0.0.1", "--port", str(port),
        "--media", str(ROOT / s.get("media", "media/circles_30s/dash")),
        "--rtt-ms", str(s.get("rtt_ms", 20)),
        "--grace-s", str(s.get("grace_s", 30)),
        "--results", str(art / "_server"),
        "--no-analyze",  # the runner analyzes, after moving the log into the run directory
    ]
    if "fixed_rep" in s:  # representation for clients that don't adapt (default: highest bitrate)
        cmd += ["--fixed-rep", str(s["fixed_rep"])]
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log_file, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while True:
        try:
            http_json(f"{base}/config")
            return proc, base
        except OSError:
            if proc.poll() is not None or time.time() > deadline:
                proc.kill()
                raise SystemExit(f"server didn't start; see {art / 'server.log'}")
            time.sleep(0.2)


def stop_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def read_run_end(art: Path) -> dict | None:
    for log in (art / "_server").glob(f"*/{analyze.ARTIFACTS}/events.jsonl"):
        for line in log.read_text(encoding="utf-8").splitlines():
            if '"type":"run_end"' in line:
                return json.loads(line)
    return None


# --- one run --------------------------------------------------------------------


async def open_client(browser: Browser, base: str, c: dict, console: list) -> Page:
    context = await browser.new_context()
    await context.add_init_script(HEALTH_JS)
    page = await context.new_page()
    # Failed requests are logged with their URL; Chrome's console error for them has none.
    page.on("console", lambda m: m.type == "error" and not m.text.startswith("Failed to load resource")
            and console.append(f"[{c['id']}] {m.text}"))
    page.on("response", lambda r: r.status >= 400 and console.append(f"[{c['id']}] {r.status} {r.url}"))
    page.on("pageerror", lambda e: console.append(f"[{c['id']}] pageerror: {e}"))
    query = {"mode": c["mode"], "client": c["id"], "trace": c["trace"], **c["params"]}
    await page.goto(f"{base}/?{urlencode(query)}")
    # Ready once the trace list has loaded and our trace is selected (common.js then assigns it).
    await page.wait_for_function(
        "t => typeof join === 'function' && document.getElementById('trace').value === t", arg=c["trace"])
    return page


async def execute_run(cfg: dict, run: dict, run_dir: Path, headed: bool) -> dict:
    art = run_dir / analyze.ARTIFACTS  # everything but the analysis results
    art.mkdir(parents=True)
    clients = run["clients"]
    b = cfg.get("browser", {})
    console: list[str] = []
    server_log = open(art / "server.log", "w", encoding="utf-8")
    proc, base = start_server(cfg, art, server_log)
    try:
        traces = {t["name"] for t in http_json(f"{base}/traces")}
        if missing := {c["trace"] for c in clients} - traces:
            raise SystemExit(f"unknown traces {sorted(missing)}; available: {sorted(traces)}")

        async with async_playwright() as pw:
            per_browser = b.get("clients_per_browser", 10)
            browsers = [
                await pw.chromium.launch(channel=b.get("channel", "chrome"),
                                         headless=b.get("headless", True) and not headed, args=CHROME_ARGS)
                for _ in range(0, len(clients), per_browser)
            ]
            pages = await asyncio.gather(*(
                open_client(browsers[k // per_browser], base, c, console) for k, c in enumerate(clients)))

            codecs = http_json(f"{base}/config")
            mime = f'{codecs["mime_type"]}; codecs="{codecs["codecs"]}"'
            if not await pages[0].evaluate("m => MediaSource.isTypeSupported(m)", mime):
                raise SystemExit(f"browser can't play {mime}; use channel: chrome (bundled Chromium has no H.264)")
            user_agent = await pages[0].evaluate("navigator.userAgent")

            # Wait until the server has every client's trace assigned, so joins don't race it.
            for _ in range(50):
                if all(http_json(f"{base}/network").get(c["id"]) for c in clients):
                    break
                await asyncio.sleep(0.1)

            stream = http_json(f"{base}/start", "POST")
            t_start = time.monotonic()

            async def join_later(page: Page, c: dict) -> None:
                await asyncio.sleep(max(c["join_at_s"] - (time.monotonic() - t_start), 0))
                await page.click("#join")

            await asyncio.gather(*(join_later(p, c) for p, c in zip(pages, clients)))

            # The server ends the run once every client has ended (or after its grace period).
            timeout = (max(c["join_at_s"] for c in clients) + stream["total_duration_s"]
                       + stream["target_delay_s"] + cfg.get("server", {}).get("grace_s", 30) + 30)
            while (run_end := read_run_end(art)) is None:
                if time.monotonic() - t_start > timeout:
                    raise SystemExit(f"{run['name']}: no run_end after {timeout:.0f} s; see {run_dir}")
                await asyncio.sleep(0.5)

            health = {c["id"]: await p.evaluate("__health()") for p, c in zip(pages, clients)}
            (art / "server_history.json").write_text(json.dumps(http_json(f"{base}/clients?history=true"), indent=1))
            (art / "network.json").write_text(json.dumps(http_json(f"{base}/network"), indent=1))
            for br in browsers:
                await br.close()
    finally:
        stop_server(proc)
        server_log.close()

    # Move the server's log into the run's artifacts.
    (log,) = (art / "_server").glob(f"*/{analyze.ARTIFACTS}/events.jsonl")
    shutil.move(log, art / "events.jsonl")
    shutil.rmtree(art / "_server")
    (art / "console.log").write_text("\n".join(console), encoding="utf-8")
    (art / "health.json").write_text(json.dumps(health, indent=1))
    meta = {
        "name": run["name"], "sweep": run["sweep"], "clients": clients, "run_end": run_end,
        "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
        "user_agent": user_agent, "platform": platform.platform(), "server": cfg.get("server", {}),
    }
    (art / "run.json").write_text(json.dumps(meta, indent=1))
    return health


# --- summary ----------------------------------------------------------------------


def health_warnings(health: dict) -> list[str]:
    warn = []
    for cid, h in health.items():
        if h["timer_late_p99_ms"] > MAX_TIMER_LATE_P99_MS:
            warn.append(f"{cid}: timers late (p99 {h['timer_late_p99_ms']:.0f} ms)")
    return warn


def summary_row(run: dict, summary: dict, health: dict) -> dict:
    row = {"run": run["name"], **run["sweep"]}
    for k in ("clients", "L_mean_s", "S_mean", "D_mean_s"):
        row[k] = summary[k]
    row["stall_count"] = sum(summary["stall_count"].values())
    row["stall_time_s"] = sum(summary["stall_time_s"].values())
    row["skip_count"] = sum(summary["skip_count"].values())
    row["skipped_s"] = sum(summary["skipped_s"].values())
    by_group: dict[str, list[str]] = {}
    for c in run["clients"]:
        by_group.setdefault(c["group"], []).append(c["id"])
    for g, ids in by_group.items():
        ids = [i for i in ids if i in summary["L_per_client_s"]]  # clients that never played are missing
        row[f"{g}_L_mean_s"] = sum(summary["L_per_client_s"][i] for i in ids) / len(ids) if ids else None
        row[f"{g}_stall_time_s"] = sum(summary["stall_time_s"][i] for i in ids) / len(ids) if ids else None
        row[f"{g}_skipped_s"] = sum(summary["skipped_s"][i] for i in ids) / len(ids) if ids else None
        rates = [summary["bitrate_mean_kbps"][i] for i in ids if summary["bitrate_mean_kbps"][i] is not None]
        row[f"{g}_bitrate_kbps"] = sum(rates) / len(rates) if rates else None
        row[f"{g}_bitrate_switches"] = sum(summary["bitrate_switches"][i] for i in ids) / len(ids) if ids else None
    row["unfinished"] = " ".join((summary.get("run_end") or {}).get("unfinished", []))
    row["health_warnings"] = len(health_warnings(health))
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("config", type=Path)
    parser.add_argument("--only", default="", help="run only sweep points matching k=v[,k=v...]")
    parser.add_argument("--headed", action="store_true", help="show the browser windows")
    parser.add_argument("--dry-run", action="store_true", help="print the resolved runs and exit")
    parser.add_argument("--append", type=Path, metavar="EXPERIMENT_DIR",
                        help="add the runs to this existing experiment (e.g. after adding a mode to the sweep)")
    args = parser.parse_args()

    cfg = yaml.safe_load(args.config.read_text())
    runs = plan_runs(cfg)
    if args.only:
        want = dict(kv.split("=", 1) for kv in args.only.split(","))
        runs = [r for r in runs if all(str(r["sweep"].get(k)) == v for k, v in want.items())]
    if not runs:
        raise SystemExit("no runs selected")

    if args.dry_run:
        for r in runs:
            print(r["name"])
            for c in r["clients"]:
                print(f"  {c['id']:<16} {c['mode']:<5} {c['trace']:<20} join {c['join_at_s']:5.2f} s  {c['params'] or ''}")
        return

    rows = []
    if args.append:
        # Add runs to an existing experiment: its summary.csv and compare.png then cover all of them.
        out = args.append
        if clash := [r["name"] for r in runs if (out / "runs" / r["name"]).exists()]:
            raise SystemExit(f"{out} already has runs {clash}")
        with open(out / "summary.csv", newline="") as f:
            rows = list(csv.DictReader(f))
    else:
        out = ROOT / "results" / cfg["name"] / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True)
    shutil.copy(args.config, out / "config.yaml")
    a = cfg.get("analysis", {})
    for r in runs:
        print(f"[{r['index'] + 1}/{len(runs)}] {r['name']} ({len(r['clients'])} clients)", flush=True)
        run_dir = out / "runs" / r["name"]
        health = asyncio.run(execute_run(cfg, r, run_dir, args.headed))
        summary = analyze.analyze(run_dir, a.get("epsilon_s", 0.1), a.get("dt", 0.1), a.get("from_s"), a.get("to_s"))
        for w in health_warnings(health):
            print(f"  health: {w}")
        rows.append(summary_row(r, summary, health))
        print(f"  L {summary['L_mean_s']:.2f} s, S {summary['S_mean']}, D {summary['D_mean_s']}, "
              f"stalls {rows[-1]['stall_count']} ({rows[-1]['stall_time_s']:.1f} s)", flush=True)

        # Rewrite after every run, so an interrupted experiment keeps its finished runs.
        fields = list(dict.fromkeys(k for row in rows for k in row))
        with open(out / "summary.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fields)
            w.writeheader()
            w.writerows(rows)
    compare = analyze.compare(out, a.get("epsilon_s", 0.1), a.get("dt", 0.1), a.get("from_s"), a.get("to_s"),
                              a.get("compare_group"))
    print(f"results: {out}\ncomparison plot: {compare}")


if __name__ == "__main__":
    main()
