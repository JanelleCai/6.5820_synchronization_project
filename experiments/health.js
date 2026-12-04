// Injected into every experiment page (experiments/run.py) before the page's own scripts.
// Measures whether the machine kept up: how late a 50 ms timer fires (the sync client executes
// jumps from 10 ms timers, so late timers show up as sync error), and dropped video frames.
// run.py reads __health() at the end of the run.
(() => {
  const PERIOD_MS = 50;
  const late = [];
  let last = performance.now();
  setInterval(() => {
    const now = performance.now();
    late.push(Math.max(now - last - PERIOD_MS, 0));
    last = now;
  }, PERIOD_MS);

  window.__health = () => {
    const sorted = [...late].sort((a, b) => a - b);
    const pct = (q) => (sorted.length ? sorted[Math.min(Math.floor(q * sorted.length), sorted.length - 1)] : 0);
    const q = document.getElementById("video")?.getVideoPlaybackQuality();
    return {
      timer_late_p50_ms: pct(0.5),
      timer_late_p99_ms: pct(0.99),
      timer_late_max_ms: sorted.length ? sorted[sorted.length - 1] : 0,
      dropped_frames: q ? q.droppedVideoFrames : null,
      total_frames: q ? q.totalVideoFrames : null,
    };
  };
})();
