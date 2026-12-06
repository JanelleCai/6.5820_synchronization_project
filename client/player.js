// DASH client: stock dash.js live playback. Shared UI (client id, trace, start/restart, rejoin
// watcher) and the event log live in common.js.
//
// The mode picks the dash.js features (see common.js): `dash` is the baseline with both off.
//   -abr      adaptive bitrate selection across the MPD's representations. Without it the client
//             gets an MPD with only the server's fixed representation (?fixed=1), like the sync client.
//   -catchup  live catch-up: plays at 0.5x-1.5x to steer the latency toward the target (3 s).
//             ?max_drift=<s> also lets it seek to the live point when the latency is more than
//             that above the target.
//   -adaptive, -group  our own latency controller instead of dash.js catch-up (see "latency
//             controller" below): the target delay adapts to stalls, per viewer (-adaptive) or
//             shared by the whole group via the server (-group, server/groupsync.py).

const ABR = MODE.includes("abr");
const CATCHUP = MODE.includes("catchup");
const CONTROLLED = MODE.includes("adaptive") || MODE.includes("group");
const GROUP = MODE.includes("group");
const MANIFEST_URL = `/c/${clientId}/manifest.mpd${ABR ? "" : "?fixed=1"}`;
const MAX_DRIFT = params.has("max_drift")
  ? Number(params.get("max_drift"))
  : NaN; // NaN = never seek
// ?live_delay=<s>: dash.js's target live delay (default: the MPD's 3 s), e.g. a larger static delay
// for every viewer. dash.js also caps its buffer at this delay.
const LIVE_DELAY = params.has("live_delay")
  ? Number(params.get("live_delay"))
  : NaN;

const PLAYER_SETTINGS = {
  streaming: {
    abr: { autoSwitchBitrate: { video: ABR } },
    liveCatchup: { enabled: CATCHUP, maxDrift: MAX_DRIFT },
  },
};

let player = null;
let stalls = 0;
let ended = false; // freeze stats once the stream ends (live latency keeps growing otherwise)
let playState = "idle"; // starting | playing | stalled | ended, as logged

// Position / buffer of the current player (p in the metrics: media seconds since stream start).
function playbackFields() {
  return {
    p: video.currentTime,
    rate: video.playbackRate, // != 1 while live catch-up adjusts it
    buffer: player.getDashMetrics().getCurrentBufferLevel("video"),
    dashjs_latency: player.getCurrentLiveLatency(),
    ...(CONTROLLED && ctl.need !== null
      ? { need: ctl.need, target: ctl.target }
      : {}),
  };
}

// --- latency controller (dash-abr-adaptive, dash-abr-group) -------------------------------
// `need` is the live delay this viewer needs to play without stalling: it starts at the stream's
// target (3 s), rises to (delay after a stall + margin) whenever the viewer stalls, and after
// `hold_s` without stalls decays back. The viewer steers toward `target` with dash.js's catch-up
// rate curve (0.5x-1.5x), but never speeds up on an almost empty buffer, and skips forward when it
// is more than `skip_s` behind. -adaptive: target = own need. -group: target = the server's
// group target, the largest need of the group (server/groupsync.py).
const CTL = {
  margin_s: 0.5,
  hold_s: 15,
  decay_per_s: 0.05,
  max_s: 8,
  skip_s: 1.5,
  skip_cooldown_s: 3,
  min_buffer_to_speed_up_s: 0.5,
  report_every_s: 1,
};
const ctl = {
  base: null,
  total: null,
  need: null,
  target: null,
  group: null,
  lastStall: -Infinity,
  lastSkip: -Infinity,
  lastTick: null,
  reporting: false,
  lastReport: -Infinity,
};

function resetController(baseDelay, totalDuration) {
  Object.assign(ctl, {
    base: baseDelay,
    total: totalDuration,
    need: baseDelay,
    target: baseDelay,
    group: null,
    lastStall: -Infinity,
    lastSkip: -Infinity,
    lastTick: null,
    reporting: false,
    lastReport: -Infinity,
  });
}

async function reportNeed(now) {
  ctl.reporting = true;
  ctl.lastReport = now;
  try {
    // Throughput (kbps, dash.js's average) tells the server whether any delay could help this viewer.
    const tput = player ? player.getAverageThroughput("video") : NaN;
    const query =
      `need=${ctl.need.toFixed(3)}` +
      (tput > 0 ? `&tput_kbps=${tput.toFixed(0)}` : "");
    const res = await fetch(`/c/${clientId}/group?${query}`, {
      cache: "no-store",
    });
    if (res.ok) ctl.group = (await res.json()).target_delay_s;
  } catch {}
  ctl.reporting = false;
}

function controlTick() {
  if (
    !CONTROLLED ||
    !player ||
    ended ||
    ctl.need === null ||
    !["playing", "stalled"].includes(playState)
  )
    return;
  // At the last frame there is nothing left to control. (dash.js sometimes misses the end of a live
  // stream and reports a stall there, which would otherwise raise the need.)
  if (video.currentTime >= ctl.total - 0.1) return;
  const now = serverTime();
  const dt = ctl.lastTick === null ? 0 : now - ctl.lastTick;
  ctl.lastTick = now;
  const latency = now - Date.parse(joinedStartedAt) / 1000 - video.currentTime;
  if (playState === "stalled") {
    ctl.lastStall = now;
    ctl.need = Math.min(CTL.max_s, Math.max(ctl.need, latency + CTL.margin_s));
  } else if (now - ctl.lastStall > CTL.hold_s) {
    ctl.need = Math.max(ctl.base, ctl.need - CTL.decay_per_s * dt);
  }
  if (GROUP && !ctl.reporting && now - ctl.lastReport >= CTL.report_every_s)
    reportNeed(now);
  ctl.target = GROUP && ctl.group !== null ? ctl.group : ctl.need;

  const error = latency - ctl.target; // > 0: behind the target
  if (error > CTL.skip_s && now - ctl.lastSkip > CTL.skip_cooldown_s) {
    ctl.lastSkip = now;
    const to = Math.min(
      now - Date.parse(joinedStartedAt) / 1000 - ctl.target,
      ctl.total,
    );
    logEvent("seek", { from: video.currentTime, to, target: ctl.target });
    video.currentTime = to;
    return;
  }
  // dash.js 4.7.4's default catch-up curve, cpr = 0.5 (CatchupController._calculateNewPlaybackRateDefault).
  let rate = 0.5 + 1 / (1 + Math.exp(-5 * error));
  const buffer = player.getDashMetrics().getCurrentBufferLevel("video");
  if (
    playState === "stalled" ||
    (error > 0 && buffer < CTL.min_buffer_to_speed_up_s)
  )
    rate = 1;
  if (
    Math.abs(rate - video.playbackRate) >= 0.02 ||
    (rate === 1 && video.playbackRate !== 1)
  )
    video.playbackRate = rate;
}
setInterval(controlTick, 250);

async function join() {
  const id = ++joinId;
  flushLog(); // send the previous run's remaining events before switching runs
  if (player) {
    player.reset();
    player = null;
  }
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
      playState = "starting";
      resetController(cfg.target_delay_s, cfg.total_duration_s);
      logEvent("join", {
        mode: MODE,
        trace: $("trace").value,
        ua: navigator.userAgent,
        abr: ABR,
        catchup: CATCHUP,
        max_drift: isNaN(MAX_DRIFT) ? null : MAX_DRIFT,
        live_delay: isNaN(LIVE_DELAY) ? null : LIVE_DELAY,
        ...(CONTROLLED ? { controller: CTL } : {}),
      });
      break;
    }
    $("status").textContent = cfg.started
      ? "waiting for live edge..."
      : "stream not started";
    await sleep(250);
  }

  await applyTrace(); // start the trace together with playback
  if (id !== joinId) return;

  const p = dashjs.MediaPlayer().create();
  player = p;
  p.updateSettings(PLAYER_SETTINGS);
  if (!isNaN(LIVE_DELAY))
    p.updateSettings({ streaming: { delay: { liveDelay: LIVE_DELAY } } });
  if (CONTROLLED) {
    // dash.js caps its buffer target at the live delay it computed at start (3 s from the MPD;
    // MediaPlayerModel.getStableBufferTime), so it would never buffer more than ~3 s however far
    // behind live the controller puts it. Start with the controller's maximum delay instead. Joining
    // at a ~3 s live edge, the start position still clamps to the stream start.
    p.updateSettings({
      streaming: {
        delay: { liveDelay: CTL.max_s },
        buffer: { stableBufferTime: CTL.max_s },
      },
    });
  }

  // Ignore events from a player that has since been replaced by a rejoin.
  const on = (event, handler) =>
    p.on(event, (e) => {
      if (player === p) handler(e);
    });
  const events = dashjs.MediaPlayer.events;
  on(events.FRAGMENT_LOADING_COMPLETED, (e) => {
    const r = e.request;
    if (r.type !== "MediaSegment") return;
    const ms = r.requestEndDate - r.requestStartDate;
    const mbps = (r.bytesTotal * 8) / (ms * 1000);
    const rep = p.getBitrateInfoListFor("video")[r.quality];
    logEvent("chunk", {
      chunk: Number(r.url.match(/(\d+)\.m4s$/)[1]), // seg_NNNNN.m4s or seg_<rep>_NNNNN.m4s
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
  on(events.ERROR, (e) => {
    $("status").textContent = `error: ${JSON.stringify(e.error)}`;
  });

  p.initialize(video, MANIFEST_URL, true);
}

setInterval(() => {
  if (!player || !player.isReady() || ended) return;
  if (playState !== "starting")
    logEvent("playback", { state: playState, ...playbackFields() });
  const latency = player.getCurrentLiveLatency();
  $("position").textContent = `${video.currentTime.toFixed(2)} s`;
  $("latency").textContent = `${latency.toFixed(2)} s`;
  $("buffer").textContent =
    `${player.getDashMetrics().getCurrentBufferLevel("video").toFixed(2)} s`;
  $("stalls").textContent = stalls;
}, 250);
