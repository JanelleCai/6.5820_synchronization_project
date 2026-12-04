// Baseline DASH client: stock dash.js live playback with ABR and live catch-up disabled.
// Shared UI (client id, trace, start/restart, rejoin watcher) lives in common.js.

const MANIFEST_URL = `/c/${clientId}/manifest.mpd`;

const PLAYER_SETTINGS = {
  streaming: {
    abr: { autoSwitchBitrate: { video: false } }, // no adaptive bitrate selection
    liveCatchup: { enabled: false },              // no playback-rate catch-up to the live edge
  },
};

let player = null;
let stalls = 0;
let ended = false;          // freeze stats once the stream ends (live latency keeps growing otherwise)

async function join() {
  const id = ++joinId;
  if (player) { player.reset(); player = null; }
  stalls = 0;
  joinedStartedAt = null;
  ended = false;
  $("status").textContent = "joining...";
  resetStats();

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
    await sleep(250);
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

setInterval(() => {
  if (!player || !player.isReady() || ended) return;
  const latency = player.getCurrentLiveLatency();
  $("position").textContent = `${video.currentTime.toFixed(2)} s`;
  $("latency").textContent = `${latency.toFixed(2)} s`;
  $("buffer").textContent = `${player.getDashMetrics().getCurrentBufferLevel("video").toFixed(2)} s`;
  $("stalls").textContent = stalls;
}, 250);
