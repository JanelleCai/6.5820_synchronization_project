// Shared by both clients: client id, network trace selection, stream controls, auto-rejoin.
// The mode script (player.js = dash.js, sync_player.js = server-synchronized MSE client)
// defines `join()`, which the buttons and the restart watcher below call.
//
// Modes (?mode=): sync (timestamp alignment only), sync-group-pacing, sync-abr-group
// (adds per-viewer ABR); dash.js modes are implemented in player.js.
//
// Each client has an id (?client=, random per page load if absent) and requests content under
// /c/{id}/, so the server can pace it by the network trace selected for this client (?trace=).

const params = new URLSearchParams(location.search);
// A generated id is never written to the URL: copying / duplicating the tab would otherwise
// give two tabs the same id, and they'd share one trace on the server.
const clientId =
  params.get("client") || `c-${Math.random().toString(36).slice(2, 6)}`;
const MODES = [
  "sync",
  "sync-group-pacing",
  "sync-abr-group",
  "dash",
  "dash-abr",
  "dash-catchup",
  "dash-abr-catchup",
  "dash-abr-adaptive",
  "dash-abr-group",
];
const MODE = MODES.includes(params.get("mode")) ? params.get("mode") : "sync";
const IS_DASH = MODE.startsWith("dash");

const video = document.getElementById("video");
const $ = (id) => document.getElementById(id);
let joinedStartedAt = null; // server start time of the stream we're playing
let joinId = 0; // bumps on each join, so an older pending join gives up

const getConfig = async () =>
  (
    await fetch(`/config?mode=${encodeURIComponent(MODE)}`, {
      cache: "no-store",
    })
  ).json();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// --- experiment event log -----------------------------------------------------
// Raw events go to the server (POST /log, unshaped) and are written to results/<run>/events.jsonl;
// scripts/analyze.py computes the metrics from them. Event times are on the server clock (epoch
// seconds), so events from different devices line up. The mode script logs its playback events
// and defines `ended`.

let logClockOffsetMs = 0; // server clock - local clock (separate from sync_player.js's estimate)
let pendingEvents = [];

// NTP-style offset estimate against the unshaped GET /time, keeping the lowest-RTT sample.
async function syncClock(samples = 5) {
  let best = null;
  for (let k = 0; k < samples; k++) {
    const t0 = Date.now();
    const server = Date.parse(
      await (await fetch("/time", { cache: "no-store" })).text(),
    );
    const t1 = Date.now();
    if (!best || t1 - t0 < best.rtt)
      best = { rtt: t1 - t0, offset: server - (t0 + t1) / 2 };
  }
  logClockOffsetMs = best.offset;
}
syncClock();
setInterval(syncClock, 30000);

const serverTime = (localMs = Date.now()) =>
  (localMs + logClockOffsetMs) / 1000;

// Only events while joined to a stream are logged; they're tagged with that stream's run.
function logEvent(type, fields = {}) {
  if (joinedStartedAt === null) return;
  pendingEvents.push({ t: serverTime(), type, ...fields });
}

function flushLog(beacon = false) {
  if (!pendingEvents.length || joinedStartedAt === null) return;
  const body = JSON.stringify({
    run: joinedStartedAt,
    client: clientId,
    events: pendingEvents,
  });
  pendingEvents = [];
  if (beacon) navigator.sendBeacon("/log", body);
  else
    fetch("/log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    });
}
setInterval(flushLog, 1000);
addEventListener("pagehide", () => {
  if (!ended) logEvent("leave"); // so the server doesn't wait out the grace period for us
  flushLog(true);
});

// --- mode -------------------------------------------------------------------

$("mode").value = MODE;
$("title").textContent = IS_DASH
  ? `DASH live client (${MODE})`
  : "Synchronized live client";
$("mode").onchange = () => {
  params.set("mode", $("mode").value);
  location.search = `?${params}`; // reload with the other client
};

// --- network trace selection ----------------------------------------------

$("client-id").textContent = clientId;

function updateUrl() {
  params.set("mode", MODE);
  params.set("trace", $("trace").value);
  history.replaceState(null, "", `?${params}`); // reload keeps the selected trace and mode
}

// Assigning a trace (re)starts it from its beginning on the server.
async function applyTrace() {
  await fetch(`/c/${clientId}/network`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ trace: $("trace").value }),
  });
}

(async () => {
  const traces = await (await fetch("/traces")).json();
  for (const t of traces) {
    const label =
      t.mbps === null ? "none (unshaped)" : `${t.name} (${t.mbps} Mbps)`;
    $("trace").add(new Option(label, t.name));
  }
  const wanted = params.get("trace");
  if (traces.some((t) => t.name === wanted)) $("trace").value = wanted;
  updateUrl();
  await applyTrace();
})();

$("trace").onchange = async () => {
  updateUrl();
  await applyTrace();
};

// --- stream controls --------------------------------------------------------

$("start").onclick = async () => {
  const res = await fetch("/start", { method: "POST" });
  const cfg = await res.json();
  $("status").textContent =
    `stream started (${cfg.num_segments} x ${cfg.segment_duration_s}s chunks)`;
};

// Restart the experiment: reset the server's live clock. Every joined client (including this
// one) sees the new start time in the watcher below and rejoins from the beginning; clients
// that never joined stay idle.
$("restart").onclick = async () => {
  await fetch("/start", { method: "POST" });
  if (joinId > 0) join(); // rejoin now rather than waiting for the watcher's next poll
};

$("join").onclick = () => join();

function resetStats() {
  for (const stat of [
    "position",
    "latency",
    "lag",
    "group-delay",
    "group-rate",
    "group-vote",
    "buffer",
    "skipped",
    "offset",
    "segment",
  ]) {
    $(stat).textContent = "-";
  }
  $("stalls").textContent = "0";
}

// --- ping -------------------------------------------------------------------

// Ping the server every second. The ping goes under /c/{id}/, so it's paced by this client's
// trace: it includes the emulated RTT and queues behind any segment download in progress.
const PING_WINDOW = 10; // RTT stats over the last N successful pings
const pingRtts = [];
let pingsLost = 0;

setInterval(async () => {
  const t0 = performance.now();
  try {
    const res = await fetch(`/c/${clientId}/ping`, { cache: "no-store" });
    await res.arrayBuffer();
    if (!res.ok) throw new Error(res.status);
  } catch {
    pingsLost++;
    return;
  }
  const rtt = performance.now() - t0;
  logEvent("ping", { rtt_ms: rtt });
  pingRtts.push(rtt);
  if (pingRtts.length > PING_WINDOW) pingRtts.shift();
  const avg = pingRtts.reduce((a, b) => a + b, 0) / pingRtts.length;
  $("ping").textContent =
    `${rtt.toFixed(0)} ms (last ${pingRtts.length}: min ${Math.min(...pingRtts).toFixed(0)}, ` +
    `avg ${avg.toFixed(0)}, max ${Math.max(...pingRtts).toFixed(0)} ms` +
    `${pingsLost ? `; ${pingsLost} failed` : ""})`;
}, 1000);

// Keep idle pages informed when another page starts the stream, and rejoin automatically
// if the stream is restarted.
setInterval(async () => {
  const cfg = await getConfig();
  if (joinedStartedAt === null) {
    if (joinId === 0) {
      $("status").textContent = !cfg.started
        ? "idle"
        : cfg.ended
          ? "stream ended; click Start for a new run"
          : "stream started; click Join";
    }
    return;
  }
  if (cfg.started_at !== joinedStartedAt) join();
}, 1000);

// Load the mode's player script.
for (const src of IS_DASH
  ? ["/client/vendor/dash.all.min.js", "/client/player.js"]
  : ["/client/sync_player.js"]) {
  const s = document.createElement("script");
  s.src = src;
  s.async = false; // keep order: dash.js before player.js
  document.body.appendChild(s);
}
