// Synchronized client: a minimal MSE player where the *server* picks every chunk.
//
// Loop (one request in flight): when the buffer ahead drops to REQUEST_AHEAD_S, GET
// /c/{id}/next-chunk with our playback state in X-* headers (see server/sync.py). The response
// is a chunk plus X-Chunk-Start / X-Play-From. Chunks keep their own timestamps (media time =
// stream time), so a skip shows up as a gap in the buffer: when the playhead reaches the end of
// what was playing, we jump to X-Play-From. Shared UI is in common.js.

const REQUEST_AHEAD_S = Number(params.get("ahead") || 1.5);
const EVICT_BEHIND_S = 10;
const GROUP_PACING = MODE !== "sync";
const ABR = MODE === "sync-abr-group";

let mediaSource = null;
let sourceBuffer = null;
let currentRepresentation = null;
let currentCodec = null;
let abort = null;
let cfg = null;
let stalls = 0;
let skippedTotal = 0;
let ended = false;
let started = false;  // first chunk placed and playback started
let jumps = [];       // pending skips [{at, to}], in playback order
let prev = null;      // timings of the previous download, reported with the next request
let seq = 0;
let clockOffsetMs = 0; // server clock - our clock, as estimated by the server
// Restart delay: from "chunk is in / jump issued" until frames move again. Measured on every
// start, jump and stall recovery, and reported to the server so it can aim for it.
let restart = null;      // {ref: ms when the restart could have begun, pos: media time}
let startDelayMs = null; // newest measurement not yet reported
let stalledSince = null;  // ms when the playhead last stopped moving, while it's stopped
let playState = "idle";   // starting | playing | stalled | ended, as logged

const nowMs = () => performance.timeOrigin + performance.now();

/** End of the buffered range containing media time t, or null. */
function rangeEndAt(t) {
  const b = video.buffered;
  for (let i = 0; i < b.length; i++) if (b.start(i) - 0.05 <= t && t <= b.end(i)) return b.end(i);
  return null;
}

const isBuffered = (t) => rangeEndAt(t) !== null && rangeEndAt(t) - t > 0.04;
const bufferAhead = () => Math.max((rangeEndAt(video.currentTime) ?? video.currentTime) - video.currentTime, 0);
const isPlaying = () => started && !ended && !video.paused && !video.seeking && video.readyState >= 3;

// Position / buffer for the event log (p in the metrics: media seconds since stream start).
const playbackFields = () => ({
  p: video.currentTime,
  rate: video.playbackRate,
  group_delay: cfg?.group_target_delay_s,
  buffer: bufferAhead(),
});

async function followGroupPacing(id) {
  while (id === joinId && !ended) {
    const sentAt = nowMs();
    const res = await fetch(`/c/${clientId}/sync-state?mode=${encodeURIComponent(MODE)}`, {
      method: "POST",
      cache: "no-store",
      headers: {
        "X-Playhead": video.currentTime.toFixed(4),
        "X-Playing": started && !ended && !video.paused ? "1" : "0",
        "X-Buffer": bufferAhead().toFixed(4),
        "X-Playback-Rate": video.playbackRate.toFixed(3),
        "X-Client-Ts": sentAt.toFixed(3),
      },
    });
    if (!res.ok) throw new Error(`sync playback report: ${res.status}`);
    const latest = await res.json();
    if (id !== joinId) return;
    if (latest.started_at === joinedStartedAt) {
      const rate = Number(latest.group_playback_rate);
      if (!Number.isFinite(rate) || rate < 0.1 || rate > 2.0) {
        throw new Error(`invalid group playback rate: ${latest.group_playback_rate}`);
      }
      cfg.group_playback_rate = rate;
      cfg.group_target_delay_s = Number(latest.group_target_delay_s);
      cfg.group_low_buffer_viewers = latest.group_low_buffer_viewers;
      cfg.group_reporting_viewers = latest.group_reporting_viewers;
      video.playbackRate = rate;
    }
    await sleep(250);
  }
}

function appendChunk(data) {
  return new Promise((resolve, reject) => {
    sourceBuffer.addEventListener("updateend", resolve, { once: true });
    sourceBuffer.addEventListener("error", reject, { once: true });
    sourceBuffer.appendBuffer(data);
  });
}

async function prepareRepresentation(representation, signal) {
  if (representation === currentRepresentation) return;
  const info = cfg.representations.find((item) => item.id === representation);
  if (!info) throw new Error(`unknown representation: ${representation}`);
  const mimeType = info.mime_type || cfg.mime_type;
  const codec = info.codecs || cfg.codecs;
  if (codec !== currentCodec) {
    if (typeof sourceBuffer.changeType !== "function") {
      throw new Error(`browser cannot switch codec from ${currentCodec} to ${codec}`);
    }
    sourceBuffer.changeType(`${mimeType}; codecs="${codec}"`);
  }
  const response = await fetch(`/c/${clientId}/init_${encodeURIComponent(representation)}.m4s`, {
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw new Error(`representation init ${representation}: ${response.status}`);
  await appendChunk(await response.arrayBuffer());
  currentRepresentation = representation;
  currentCodec = codec;
}

function startupRepresentation() {
  const fixed = cfg.representations.find((item) => item.id === cfg.fixed_rep);
  if (!fixed) throw new Error(`fixed representation not found: ${cfg.fixed_rep}`);
  return ABR
    ? cfg.representations.reduce((lowest, item) =>
      item.bandwidth < lowest.bandwidth ? item : lowest)
    : fixed;
}

function teardown() {
  if (abort) abort.abort();
  abort = null;
  if (video.src) {
    URL.revokeObjectURL(video.src);
    video.removeAttribute("src");
    video.load();
  }
  mediaSource = sourceBuffer = null;
}

async function join() {
  const id = ++joinId;
  flushLog(); // send the previous run's remaining events before switching runs
  teardown();
  stalls = 0; skippedTotal = 0; ended = false; started = false; jumps = []; prev = null; seq = 0;
  currentRepresentation = null; currentCodec = null;
  restart = null; startDelayMs = null;
  joinedStartedAt = null;
  $("status").textContent = "joining...";
  resetStats();

  while (true) {
    cfg = await getConfig();
    if (id !== joinId) return;
    if (cfg.started) {
      joinedStartedAt = cfg.started_at;
      const initialRep = startupRepresentation();
      currentRepresentation = initialRep.id;
      currentCodec = initialRep.codecs || cfg.codecs;
      video.playbackRate = Number(cfg.group_playback_rate) || 1;
      playState = "starting";
      logEvent("join", {
        mode: MODE, trace: $("trace").value, ua: navigator.userAgent,
        abr: ABR, group_pacing: GROUP_PACING,
      });
      break;
    }
    $("status").textContent = "stream not started";
    await sleep(250);
  }
  followGroupPacing(id).catch((e) => {
    if (id === joinId && e.name !== "AbortError") $("status").textContent = `sync pacing error: ${e}`;
  });
  await applyTrace(); // start the trace together with playback
  if (id !== joinId) return;

  abort = new AbortController();
  const signal = abort.signal;
  mediaSource = new MediaSource();
  video.src = URL.createObjectURL(mediaSource);
  await new Promise((r) => mediaSource.addEventListener("sourceopen", r, { once: true }));
  if (id !== joinId) return;
  const initialRep = cfg.representations.find((item) => item.id === currentRepresentation);
  if (!initialRep) throw new Error(`unknown initial representation: ${currentRepresentation}`);
  sourceBuffer = mediaSource.addSourceBuffer(
    `${initialRep.mime_type || cfg.mime_type}; codecs="${currentCodec}"`,
  );
  const initUrl = currentRepresentation === cfg.fixed_rep
    ? `/c/${clientId}/init.m4s`
    : `/c/${clientId}/init_${encodeURIComponent(currentRepresentation)}.m4s`;
  const initResponse = await fetch(initUrl, { signal, cache: "no-store" });
  if (!initResponse.ok) throw new Error(`initial representation init: ${initResponse.status}`);
  await appendChunk(await initResponse.arrayBuffer());
  $("status").textContent = "waiting for server...";

  try {
    await fetchLoop(id, signal);
  } catch (e) {
    if (id === joinId && e.name !== "AbortError") $("status").textContent = `error: ${e}`;
  }
}

async function fetchLoop(id, signal) {
  while (id === joinId) {
    // bufferAhead() ends at a skip's gap, and the server doesn't know about the pending jump:
    // asking before the jump would make it see the same lag and skip a second time.
    while (started && (bufferAhead() > REQUEST_AHEAD_S || jumps.length) && id === joinId) await sleep(20);
    if (id !== joinId) return;

    const s = ++seq;
    const url = `${location.origin}/c/${clientId}/next-chunk?seq=${s}&mode=${encodeURIComponent(MODE)}`;
    const sentAt = nowMs();
    const headers = {
      "X-Seq": String(s),
      "X-Playhead": video.currentTime.toFixed(4),
      // Running = started and not paused. A momentary stall still counts as running: the server
      // caps its extrapolation at the end of our buffer, and we resume as soon as data is in.
      "X-Playing": started && !ended && !video.paused ? "1" : "0",
      "X-Buffer": bufferAhead().toFixed(4),
      "X-Playback-Rate": video.playbackRate.toFixed(3),
      "X-Client-Ts": sentAt.toFixed(3),
    };
    if (prev) {
      Object.assign(headers, {
        "X-Prev-Seq": String(prev.seq),
        "X-Prev-Client-Ts": prev.clientTs.toFixed(3),
        "X-Prev-Server-Ts": prev.serverTs,
        "X-Prev-Resp-Start": prev.respStart.toFixed(3),
        "X-Prev-Resp-End": prev.respEnd.toFixed(3),
        "X-Prev-Bytes": String(prev.bytes),
      });
    }
    if (startDelayMs !== null) { headers["X-Start-Delay"] = startDelayMs.toFixed(1); startDelayMs = null; }

    const res = await fetch(url, { headers, cache: "no-store", signal });
    const headersAt = nowMs();
    if (res.status === 204) { // server has nothing left to send
      if (sourceBuffer && !sourceBuffer.updating && mediaSource.readyState === "open") mediaSource.endOfStream();
      return;
    }
    if (!res.ok) { $("status").textContent = `server: ${res.status}`; await sleep(500); continue; }
    const representation = res.headers.get("X-Representation") || cfg.fixed_rep;
    const [data] = await Promise.all([
      res.arrayBuffer(),
      prepareRepresentation(representation, signal),
    ]);
    const bodyAt = nowMs();

    // Resource Timing gives the network timestamps, not when our JS got around to running.
    const entry = performance.getEntriesByName(url).pop();
    const at = (v, fallback) => (entry && v > 0 ? performance.timeOrigin + v : fallback);
    prev = {
      seq: s,
      clientTs: at(entry?.requestStart, sentAt),
      serverTs: res.headers.get("X-Server-Ts"),
      respStart: at(entry?.responseStart, headersAt),
      respEnd: at(entry?.responseEnd, bodyAt),
      bytes: data.byteLength,
    };
    performance.clearResourceTimings();
    if (id !== joinId) return;

    const chunk = Number(res.headers.get("X-Chunk-Number"));
    const chunkStart = Number(res.headers.get("X-Chunk-Start"));
    const playFrom = Number(res.headers.get("X-Play-From"));
    const skipped = Number(res.headers.get("X-Skipped"));
    clockOffsetMs = Number(res.headers.get("X-Clock-Offset"));

    const wasStalled = started && !isPlaying();
    await appendChunk(data);
    const jumpsBefore = jumps.length;
    place(chunkStart, playFrom, prev.respEnd, wasStalled);
    // Contiguous chunk arriving during a stall: playback restarts from its arrival.
    if (wasStalled && jumps.length === jumpsBefore && !restart) {
      restart = { ref: prev.respEnd, pos: video.currentTime, rate: video.playbackRate, kind: "stall" };
    }
    skippedTotal += skipped;
    logEvent("chunk", {
      chunk,
      bytes: data.byteLength,
      representation,
      bitrate: Number(res.headers.get("X-Bitrate")) ||
        cfg.representations.find((r) => r.id === representation)?.bandwidth || null,
      t_request: serverTime(prev.clientTs),
      t_first_byte: serverTime(prev.respStart),
      t_done: serverTime(prev.respEnd),
      play_from: playFrom,
      skipped,
      predicted_download: Number(res.headers.get("X-Predicted-Download")),
    });

    const ms = prev.respEnd - prev.clientTs;
    const predicted = Number(res.headers.get("X-Predicted-Download")) * 1000;
    $("segment").textContent =
      `#${chunk} (from ${playFrom.toFixed(2)} s): ${(data.byteLength / 1000).toFixed(0)} kB, ` +
      `download ${(prev.respEnd - prev.respStart).toFixed(0)} ms (predicted ${predicted.toFixed(0)}), ` +
      `request→done ${ms.toFixed(0)} ms`;

    const t = video.currentTime;
    if (t > EVICT_BEHIND_S * 2 && !sourceBuffer.updating) {
      sourceBuffer.remove(0, t - EVICT_BEHIND_S);
      await new Promise((r) => sourceBuffer.addEventListener("updateend", r, { once: true }));
    }
  }
}

/** Decide when to start playing a newly appended chunk. */
function place(chunkStart, playFrom, readyAt, wasStalled) {
  if (!started) {
    started = true;
    video.currentTime = playFrom;
    restart = { ref: nowMs(), pos: playFrom, rate: video.playbackRate, kind: "startup" };
    video.play().catch(() => {});
    return;
  }
  // Where playback will be once earlier pending jumps are done.
  const ref = jumps.length ? jumps[jumps.length - 1].to : video.currentTime;
  const end = rangeEndAt(ref) ?? ref;
  const at = Math.min(chunkStart, end);
  // Arriving during a stall at the jump point: jump right away. Otherwise the new data would let
  // the decoder flush the frozen tail of the previous chunk (~3 frames) before we jump, and
  // the server assumes playback restarts from play_from as soon as the chunk is in.
  const now = wasStalled && !jumps.length && at - video.currentTime < 0.25;
  if (playFrom - at > 0.03) jumps.push({ at, to: playFrom, readyAt, now });
}

// Execute skips as soon as the playhead reaches them (or right away if we're stuck there).
setInterval(() => {
  if (!jumps.length || !started) return;
  const j = jumps[0];
  // The decoder stalls a frame or so before the end of a buffered range, so treat a stall
  // near the jump point as having reached it.
  const stuck = !isPlaying() && j.at - video.currentTime < 0.25;
  if (video.currentTime >= j.at - 0.02 || stuck || j.now) {
    jumps.shift();
    video.currentTime = j.to;
    // The jump could have happened once the chunk was in and the playhead was at the jump point.
    restart = {
      ref: j.now ? j.readyAt : stuck && stalledSince ? Math.max(j.readyAt, stalledSince) : nowMs(), pos: j.to,
      rate: video.playbackRate,
      kind: j.now ? "jump, chunk arrived in stall" : stuck ? "jump, stuck at end" : "jump",
    };
  }
}, 10);

// Restart delay = time until the playhead moves, minus what it has played since.
let lastPos = -1;
setInterval(() => {
  const t = video.currentTime;
  if (t !== lastPos) stalledSince = null;
  else if (stalledSince === null) stalledSince = nowMs();
  lastPos = t;
  if (!restart || video.seeking) return;
  const played = video.currentTime - restart.pos;
  if (played > 0.001 && played < 1) {
    startDelayMs = Math.max(nowMs() - restart.ref - (played / restart.rate) * 1000, 0);
    console.debug(`restart delay ${startDelayMs.toFixed(1)} ms (${restart.kind})`);
  }
  if (played > 0.001) restart = null;
}, 10);

video.addEventListener("waiting", () => {
  if (!started || ended || video.seeking) return;
  if (jumps.length && isBuffered(jumps[0].to) && jumps[0].at - video.currentTime < 0.25) return; // planned skip
  if (playState === "stalled") return;
  stalls++;
  playState = "stalled";
  logEvent("stall_start", playbackFields());
  $("status").textContent = "stalled";
});
video.addEventListener("playing", () => {
  if (!started) return;
  if (playState === "starting") logEvent("play_start", playbackFields());
  if (playState === "stalled") logEvent("stall_end", playbackFields());
  playState = "playing";
  $("status").textContent = "playing";
});
video.addEventListener("ended", () => {
  ended = true;
  playState = "ended";
  logEvent("ended", playbackFields());
  flushLog();
  $("status").textContent = "ended";
});

setInterval(() => {
  if (!started || ended || !cfg) return;
  if (playState !== "starting") logEvent("playback", { state: playState, ...playbackFields() });
  const serverNow = (nowMs() + clockOffsetMs) / 1000;
  const liveEdge = Math.min(serverNow - Date.parse(joinedStartedAt) / 1000, cfg.total_duration_s);
  const latency = liveEdge - video.currentTime;
  $("position").textContent = `${video.currentTime.toFixed(2)} s`;
  $("latency").textContent = `${latency.toFixed(2)} s`;
  $("lag").textContent = `${(latency - cfg.group_target_delay_s).toFixed(2)} s`;
  $("group-delay").textContent = `${cfg.group_target_delay_s.toFixed(2)} s`;
  $("group-rate").textContent = `${cfg.group_playback_rate.toFixed(2)}x`;
  $("group-vote").textContent =
    `${cfg.group_low_buffer_viewers}/${cfg.group_reporting_viewers} low-buffer votes`;
  $("buffer").textContent = `${bufferAhead().toFixed(2)} s`;
  $("stalls").textContent = stalls;
  $("skipped").textContent = `${skippedTotal.toFixed(2)} s`;
  $("offset").textContent = `${clockOffsetMs.toFixed(1)} ms`;
}, 250);
