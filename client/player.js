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
let playState = "idle";     // starting | playing | stalled | ended, as logged

const getConfig = async () => (await fetch("/config")).json();

// --- experiment event log -----------------------------------------------------
// Raw events go to the server (POST /log, unshaped) and are written to results/<run>/events.jsonl;
// analysis/analyze.py computes the metrics from them. Event times are on the server clock (epoch
// seconds), so events from different devices line up.

let clockOffsetMs = 0; // server clock - local clock
let pendingEvents = [];

// NTP-style offset estimate against the unshaped GET /time, keeping the lowest-RTT sample.
async function syncClock(samples = 5) {
  let best = null;
  for (let k = 0; k < samples; k++) {
    const t0 = Date.now();
    const server = Date.parse(await (await fetch("/time", { cache: "no-store" })).text());
    const t1 = Date.now();
    if (!best || t1 - t0 < best.rtt) best = { rtt: t1 - t0, offset: server - (t0 + t1) / 2 };
  }
  clockOffsetMs = best.offset;
}
syncClock();
setInterval(syncClock, 30000);

const serverTime = (localMs = Date.now()) => (localMs + clockOffsetMs) / 1000;

// Only events while joined to a stream are logged; they're tagged with that stream's run.
function logEvent(type, fields = {}) {
  if (joinedStartedAt === null) return;
  pendingEvents.push({ t: serverTime(), type, ...fields });
}

function flushLog(beacon = false) {
  if (!pendingEvents.length || joinedStartedAt === null) return;
  const body = JSON.stringify({ run: joinedStartedAt, client: clientId, events: pendingEvents });
  pendingEvents = [];
  if (beacon) navigator.sendBeacon("/log", body);
  else fetch("/log", { method: "POST", headers: { "Content-Type": "application/json" }, body });
}
setInterval(flushLog, 1000);
addEventListener("pagehide", () => {
  if (!ended) logEvent("leave"); // so the server doesn't wait out the grace period for us
  flushLog(true);
});

// Position / buffer of the current player (p in the metrics: media seconds since stream start).
function playbackFields() {
  return {
    p: video.currentTime,
    buffer: player.getDashMetrics().getCurrentBufferLevel("video"),
    dashjs_latency: player.getCurrentLiveLatency(),
  };
}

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
  flushLog(); // send the previous run's remaining events before switching runs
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
      playState = "starting";
      logEvent("join", { trace: $("trace").value, ua: navigator.userAgent });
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
    const rep = p.getBitrateInfoListFor("video")[r.quality];
    logEvent("chunk", {
      chunk: Number(r.url.match(/seg_(\d+)\.m4s/)[1]),
      bytes: r.bytesTotal,
      bitrate: rep ? rep.bitrate : null, // nominal bitrate of the representation (bps)
      t_request: serverTime(r.requestStartDate.getTime()),
      t_first_byte: serverTime(r.firstByteDate.getTime()),
      t_done: serverTime(r.requestEndDate.getTime()),
    });
    $("segment").textContent =
      `${r.url.split("/").pop()}: ${(r.bytesTotal / 1000).toFixed(0)} kB in ${ms} ms (${mbps.toFixed(2)} Mbps)`;
  });
  let hasPlayed = false; // ignore the startup wait and seeks (e.g. dash.js jumping to the live point)
  on(events.PLAYBACK_WAITING, () => {
    const atEnd = video.currentTime >= video.duration - 0.1; // fires just before "ended"
    if (!hasPlayed || video.seeking || atEnd) return;
    if (playState === "stalled") return;
    stalls++;
    playState = "stalled";
    logEvent("stall_start", playbackFields());
    $("status").textContent = "stalled";
  });
  on(events.PLAYBACK_PLAYING, () => {
    hasPlayed = true;
    if (playState === "starting") logEvent("play_start", playbackFields());
    if (playState === "stalled") logEvent("stall_end", playbackFields());
    playState = "playing";
    $("status").textContent = "playing";
  });
  on(events.PLAYBACK_ENDED, () => {
    ended = true;
    playState = "ended";
    logEvent("ended", playbackFields());
    flushLog();
    $("status").textContent = "ended";
  });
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
  logEvent("ping", { rtt_ms: rtt });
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
  if (playState !== "starting") logEvent("playback", { state: playState, ...playbackFields() });
  $("position").textContent = `${video.currentTime.toFixed(2)} s`;
  $("latency").textContent = `${player.getCurrentLiveLatency().toFixed(2)} s`;
  $("buffer").textContent = `${player.getDashMetrics().getCurrentBufferLevel("video").toFixed(2)} s`;
  $("stalls").textContent = stalls;
}, 250);
