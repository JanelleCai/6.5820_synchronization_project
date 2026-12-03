// Baseline DASH client: stock dash.js live playback with ABR and live catch-up disabled.
//
// Each client has an id (?client=, random per page load if absent) and requests content under
// /c/{id}/, so the server can pace it by the network trace selected for this client (?trace=).

const params = new URLSearchParams(location.search);
// A generated id is never written to the URL: copying / duplicating the tab would otherwise
// give two tabs the same id, and they'd share one trace on the server.
const clientId = params.get("client") || `c-${Math.random().toString(36).slice(2, 6)}`;
const MANIFEST_URL = `/c/${clientId}/manifest.mpd`;

const PLAYER_SETTINGS = {
  streaming: {
    abr: { autoSwitchBitrate: { video: false } }, // no adaptive bitrate selection
    liveCatchup: { enabled: false },              // no playback-rate catch-up to the live edge
  },
};

const video = document.getElementById("video");
const $ = (id) => document.getElementById(id);
let player = null;
let stalls = 0;
let joinedStartedAt = null; // server start time of the stream we're playing
let joinId = 0;             // bumps on each join, so an older pending join gives up
let ended = false;          // freeze stats once the stream ends (live latency keeps growing otherwise)

const getConfig = async () => (await fetch("/config")).json();

// --- network trace selection ----------------------------------------------

$("client-id").textContent = clientId;

function updateUrl() {
  params.set("trace", $("trace").value);
  history.replaceState(null, "", `?${params}`); // reload keeps the selected trace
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
    const label = t.mbps === null ? "none (unshaped)" : `${t.name} (${t.mbps} Mbps)`;
    $("trace").add(new Option(label, t.name));
  }
  const wanted = params.get("trace");
  if (traces.some((t) => t.name === wanted)) $("trace").value = wanted;
  updateUrl();
  await applyTrace();
})();

$("trace").onchange = async () => { updateUrl(); await applyTrace(); };

// --- stream controls --------------------------------------------------------

$("start").onclick = async () => {
  const res = await fetch("/start", { method: "POST" });
  const cfg = await res.json();
  $("status").textContent = `stream started (${cfg.num_segments} x ${cfg.segment_duration_s}s chunks)`;
};

// Restart the experiment: reset the server's live clock. Every joined client (including this
// one) sees the new start time in the watcher below and rejoins from the beginning; clients
// that never joined stay idle.
$("restart").onclick = async () => {
  await fetch("/start", { method: "POST" });
  if (joinId > 0) join(); // rejoin now rather than waiting for the watcher's next poll
};

$("join").onclick = () => join();

async function join() {
  const id = ++joinId;
  if (player) { player.reset(); player = null; }
  stalls = 0;
  joinedStartedAt = null;
  ended = false;
  $("status").textContent = "joining...";
  for (const stat of ["position", "latency", "buffer", "segment"]) $(stat).textContent = "-";

  // dash.js starts `target_delay_s` behind the live edge, but can't start before t=0. Joining
  // right after /start would leave the player with no buffer cushion (and no catch-up to fix
  // it), so wait until the stream has produced enough content.
  while (true) {
    const cfg = await getConfig();
    if (id !== joinId) return; // superseded by a newer join
    if (cfg.started && cfg.live_edge_s >= cfg.target_delay_s) {
      joinedStartedAt = cfg.started_at;
      break;
    }
    $("status").textContent = cfg.started ? "waiting for live edge..." : "stream not started";
    await new Promise((r) => setTimeout(r, 250));
  }

  await applyTrace(); // start the trace together with playback
  if (id !== joinId) return;

  const p = dashjs.MediaPlayer().create();
  player = p;
  p.updateSettings(PLAYER_SETTINGS);

  // Ignore events from a player that has since been replaced by a rejoin.
  const on = (event, handler) => p.on(event, (e) => { if (player === p) handler(e); });
  const events = dashjs.MediaPlayer.events;
  on(events.FRAGMENT_LOADING_COMPLETED, (e) => {
    const r = e.request;
    if (r.type !== "MediaSegment") return;
    const ms = r.requestEndDate - r.requestStartDate;
    const mbps = (r.bytesTotal * 8) / (ms * 1000);
    $("segment").textContent =
      `${r.url.split("/").pop()}: ${(r.bytesTotal / 1000).toFixed(0)} kB in ${ms} ms (${mbps.toFixed(2)} Mbps)`;
  });
  let hasPlayed = false; // ignore the startup wait and seeks (e.g. dash.js jumping to the live point)
  on(events.PLAYBACK_WAITING, () => {
    const atEnd = video.currentTime >= video.duration - 0.1; // fires just before "ended"
    if (!hasPlayed || video.seeking || atEnd) return;
    stalls++;
    $("status").textContent = "stalled";
  });
  on(events.PLAYBACK_PLAYING, () => { hasPlayed = true; $("status").textContent = "playing"; });
  on(events.PLAYBACK_ENDED, () => { ended = true; $("status").textContent = "ended"; });
  on(events.ERROR, (e) => { $("status").textContent = `error: ${JSON.stringify(e.error)}`; });

  p.initialize(video, MANIFEST_URL, true);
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
  pingRtts.push(rtt);
  if (pingRtts.length > PING_WINDOW) pingRtts.shift();
  const avg = pingRtts.reduce((a, b) => a + b, 0) / pingRtts.length;
  $("ping").textContent =
    `${rtt.toFixed(0)} ms (last ${pingRtts.length}: min ${Math.min(...pingRtts).toFixed(0)}, ` +
    `avg ${avg.toFixed(0)}, max ${Math.max(...pingRtts).toFixed(0)} ms` +
    `${pingsLost ? `; ${pingsLost} failed` : ""})`;
}, 1000);

// Rejoin automatically if the stream is restarted (by any client or a POST /start).
setInterval(async () => {
  if (joinedStartedAt === null) return;
  const cfg = await getConfig();
  if (joinedStartedAt !== null && cfg.started_at !== joinedStartedAt) join();
}, 1000);

setInterval(() => {
  if (!player || !player.isReady() || ended) return;
  $("position").textContent = `${video.currentTime.toFixed(2)} s`;
  $("latency").textContent = `${player.getCurrentLiveLatency().toFixed(2)} s`;
  $("buffer").textContent = `${player.getDashMetrics().getCurrentBufferLevel("video").toFixed(2)} s`;
  $("stalls").textContent = stalls;
}, 250);
