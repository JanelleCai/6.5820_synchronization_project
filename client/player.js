// Baseline DASH client: stock dash.js live playback with ABR and live catch-up disabled.

const MANIFEST_URL = "/manifest.mpd";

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

  const p = dashjs.MediaPlayer().create();
  player = p;
  p.updateSettings(PLAYER_SETTINGS);

  // Ignore events from a player that has since been replaced by a rejoin.
  const on = (event, handler) => p.on(event, (e) => { if (player === p) handler(e); });
  const events = dashjs.MediaPlayer.events;
  on(events.FRAGMENT_LOADING_COMPLETED, (e) => {
    if (e.request.type === "MediaSegment") $("segment").textContent = e.request.url.split("/").pop();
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
