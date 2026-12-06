# When per-viewer ABR fails to keep viewers in sync

**Question:** dash.js ABR with live catch-up already keeps viewers on a flat network in sync. Where does per-viewer adaptation (ABR, with or without catch-up) fail to synchronize a group, and can a server-coordinated approach do better?

**Short answer:**
- **ABR alone** fails as soon as any viewer stalls. Nothing ever brings its delay back down, so the gap between viewers only grows.
- **ABR + catch-up** keeps one impaired viewer in sync on average, but pays for it. The weak viewer rebuffers 1.2–2.5x more than with ABR alone and churns its playback rate. Each outage or dip still desyncs the group for 5–8 s. With several impaired viewers at once, those episodes overlap and S drops to about 0.6. Below the lowest bitrate it fails outright.
- **The root cause is the target delay, not the adaptation.** Every per-viewer variant aims at a delay it picks alone: either a fixed 3 s that is too small for the weakest link, or its own adaptive delay, which pulls viewers apart. What works is one delay sized for the worst viewer and shared by everyone. Only a component that sees every viewer can pick that delay (or a person who knows the links in advance).
- **A server-coordinated prototype** (every viewer gets the largest delay any viewer needs) gives the best or near-best sync in every scenario. It also cuts the weak viewers' rebuffering compared with catch-up where the impairment is severe (outages, the square wave, the venue mix), though not on the milder links. The cost is +1.4 to +2.6 s of delay for everyone while someone struggles, and good viewers slowing down to wait.

![summary](peruser_vs_group.png)

Timeline of the venue mix (thin lines are individual viewers, bold is each run's mean): [venue_mix_timeline.png](venue_mix_timeline.png)

## Setup
- **Stream:** 60 s circles video, 5-rung ladder: 145 / 365 / 730 / 2000 / 3000 kbps ([create_new_video.md](../documentation/create_new_video.md#multiple-bitrates-for-abr)).
- **Viewers:** headless Chrome ([experiments.md](../documentation/experiments.md)). Single-impairment runs have 3 good viewers (12 Mbps) and 1 impaired viewer. 20 ms RTT. All viewers join at stream start. The stream's target delay is 3 s.
- **Impaired links** ([traces.md](../documentation/traces.md)):
  - 3 s outages every 15 s on a 3 Mbps link
  - a 2 / 0.25 Mbps square wave (5 s each)
  - a step from 2 to 0.3 Mbps at 20 s
  - flat 0.1 Mbps, below the lowest rung
  - flat 0.6 Mbps as a control
- **Venue mix:** 1 good viewer plus one each on the outage, square-wave and step links, all at once.
- **Oboe mix:** 1 good viewer plus one on each of the four Oboe traces.
- **Modes**, all with dash.js ABR:

| Mode | Target delay | How it gets there |
| --- | --- | --- |
| `dash-abr` | 3 s at start | nothing |
| `dash-abr-catchup` | 3 s | dash.js catch-up: 0.5x–1.5x |
| `dash-abr-adaptive` | each viewer's own need: rises after its stalls, slowly decays | the same 0.5x–1.5x curve, never speeding up on a near-empty buffer; skips forward if more than 1.5 s behind |
| `dash-abr-group` | **the largest need in the group** (server); viewers no delay can help are left out and skip instead | same as adaptive |
| static control | 5.5 s for everyone, fixed in advance | dash.js catch-up |

  Adaptive and group run identical client code. Only the source of the target differs, so comparing them isolates what coordination adds. Details: [server_client.md](../documentation/server_client.md#group-delay-server-coordinated-dashjs-dash-abr-group).
- **Metrics** ([metrics.md](../documentation/metrics.md)):
  - D: mean pairwise gap in playback position (lower is better). This is the main sync metric.
  - S: fraction of viewer pairs within 0.1 s. With 3 good viewers always in sync, S is at least 0.5 in the single-impairment runs.
  - L: mean delay behind live.
  - Rebuffering: averaged over the impaired viewers.

## Results
Each cell is L / S / D / rebuffering per impaired viewer. The venue mix and static control show two runs each; everything else is one run.

| Impaired link | ABR | ABR + catch-up | ABR + adaptive (per viewer) | **ABR + group (server)** |
| --- | --- | --- | --- | --- |
| flat 0.6 Mbps (control) | 3.5 / .51 / 0.54 / 0.1 | 3.0 / .97 / **0.03** / 0.3 | 3.4 / .51 / 0.86 / 1.6 | 3.0 / .95 / 0.05 / 1.7 |
| 3 s outages | 3.9 / .50 / 1.36 / 4.4 | 3.1 / .82 / 0.14 / 6.2 | 3.5 / .57 / 1.01 / 2.7 | 5.1 / .87 / **0.08** / **2.1** |
| 2 / 0.25 Mbps square | 4.0 / .50 / 1.32 / 5.1 | 3.2 / .69 / 0.33 / 12.6 | 3.6 / .54 / 1.20 / **2.3** | 5.3 / .87 / **0.04** / 3.4 |
| step to 0.3 Mbps | 3.6 / .50 / 0.70 / **1.9** | 3.0 / .93 / 0.09 / 2.5 | 3.4 / .66 / 0.84 / 2.1 | 4.4 / .90 / **0.06** / 4.0 |
| 0.1 Mbps (below lowest rung) | 14.1 / .58 / 9.40 / 43 | 5.3 / .58 / 4.06 / 42 | 4.1 / .59 / 1.86 / 51 | 3.3 / .59 / **0.62** / 48 |
| venue mix (3 impaired) | 5.2 / .10–.13 / 1.76 / 4.2 | 3.2 / .61–.62 / 0.34 / 5.2 | 4.6–4.9 / .15–.16 / 1.54 / 2.8 | 5.4–5.8 / .80–.82 / **0.12** / **1.8** |
| oboe mix (4 real traces) | 3.8 / .00 / 0.71 / 0.1 | 3.0 / .92 / **0.06** / 0.3 | 3.5 / .57 / 0.96 / 0.6 | 5.2 / .87 / 0.12 / 0.7 |

**Static control** (venue mix, catch-up with 5.5 s fixed for everyone): L 5.4 / S .96–.97 / D 0.01–0.02 / rebuffering 0.0–0.2 s per impaired viewer.

## Findings
### 1. ABR alone fails whenever a viewer stalls
dash.js ABR picks bitrates, but nothing returns a viewer to the target delay after a stall. Every stall permanently adds to that viewer's delay, and D only grows: 0.5–1.4 s with one impaired viewer, 1.8 s in the venue mix, and 9.4 s below the lowest rung. Lowering the bitrate can't prevent the stall either:
- An outage stalls a viewer whatever bitrate it is on.
- Below 145 kbps no rung fits.

Outages also make ABR churn: the outage viewer switched bitrate 21 times in 60 s on a 3 Mbps link, and averaged only 620–680 kbps.

### 2. ABR + catch-up syncs by spending the weak viewer's buffer
Catch-up steers every viewer toward 3 s behind live. With one impaired viewer, D stays low on average (0.03–0.33 s), but:
- **Rebuffering:** the weak viewer rebuffers more than with ABR alone (outage 6.2 vs 4.4 s; square wave 12.6 vs 5.1 s; step 2.5 vs 1.9 s). After every stall it plays at up to 1.5x to win the time back. That drains its roughly 2 s of buffer, so the next dip stalls it again.
- **Rate churn:** that viewer plays at a non-1x rate 19–80% of the time, with 10–45 rate changes per minute.
- **Desync episodes:** each impairment event still desyncs the group for 5–8 s while the viewer recovers (D spikes to about 1.3 s in the timeline). With several impaired viewers these episodes overlap, so the group is rarely in sync: venue mix S = 0.61–0.62, against 0.82–0.93 with one impaired viewer.
- **Below the lowest rung:** catch-up can't win time back, and dash.js periodically jumps about 10 s forward. The result is D = 4.1 s and 42 s of rebuffering.
- **A structural limit:** dash.js caps its buffer at the live delay it computed at startup (`MediaPlayerModel.getStableBufferTime` = min(stable buffer, live delay)). So a 3 s target also means at most about 3 s of buffer below the top rung.

On the real Oboe traces, catch-up did fine (S 0.92, D 0.06): their dips stay within what the ladder can absorb. Its failures need impairments deeper or faster than ABR can react to: outages, deep oscillation, or links below the lowest rung.

### 3. Why per-viewer adaptation can't fix this
A viewer on its own has two knobs, its bitrate and its own target delay:
- **Bitrate can't help** with outages or links below the lowest rung (finding 1).
- **Raising its own delay works for that viewer but breaks sync.** `dash-abr-adaptive` stalls less than catch-up (outage 2.7 vs 6.2 s; square 2.3 vs 12.6 s), but each viewer settles at its own delay. D is 0.8–1.9 s, worse than catch-up everywhere, and the venue mix's S is only 0.15.

What works is a delay sized for the worst viewer and applied to everyone. The static control shows it: with all viewers at 5.5 s, stock catch-up gets S 0.96–0.97, D 0.01–0.02 s and almost no rebuffering. But the right value depends on the current state of every link:
- 3 s is enough on the flat 0.6 Mbps link.
- About 5.5 s is needed for the venue mix.
- No delay at all helps a viewer below the lowest rung.

A fixed value either wastes delay when the network is fine or is too small when it isn't. Choosing it means knowing every viewer's state, which is a group decision that no single per-viewer algorithm can make.

### 4. A server-coordinated group delay gets most of the way there
`dash-abr-group`:
- **Each viewer reports the delay it needs.** The server sends everyone the maximum, and viewers slow down or speed up to it.
- **Viewers no delay can help are left out.** That's a throughput below the lowest rung for 5 s, or a need at the 8 s cap. They skip forward to the group position instead of dragging everyone back.

Results:
- **Sync:** the best D in 5 of 7 scenarios, 0.04–0.12 s. In the venue mix it reached S 0.80–0.82, versus 0.61–0.62 for catch-up.
- **Rebuffering:** the weak viewers rebuffer less than with catch-up on outages (2.1 vs 6.2 s), the square wave (3.4 vs 12.6 s) and the venue mix (1.8 vs 5.2 s). It was worse on the step (4.0 vs 2.5 s) and the flat 0.6 Mbps control (1.7 vs 0.3 s), where a startup skip-and-stall from the controller's seek rule cost about 1.5 s.
- **Below the lowest rung:** the hopeless viewer is excluded after 5 s and skips, so the group stays together (D 0.62 vs 4.1 s). That viewer loses most of the video, but it couldn't watch it smoothly in any mode.
- **Bitrate:** with a deeper buffer, ABR picks higher bitrates for the weak viewer and churns less. On the outage link that was about 1.2–1.3 Mbps with 15–16 switches, versus about 0.6 Mbps with 21 switches under catch-up.

The costs:
- **Liveness:** everyone pays +1.4 to +2.6 s of delay while anyone struggles.
- **Good viewers absorb the churn:** they spend 19–29% of their time slowed down to wait.
- **Learning:** the target only rises after a viewer stalls, so each new impairment costs one stall, plus a desync while everyone slows down (the bump at 12–20 s in the timeline). The static control, which knew the answer in advance, did better (D 0.02 vs 0.12).
- **One stall raises everyone:** in the Oboe mix, a single 2.4 s stall moved the whole group to 5.2 s for the rest of the stream, with no sync gain over catch-up.

## Suggested server-based approach
Synchronization needs a decision only the server can make: **one shared target delay, set by the worst viewer the group can still afford to wait for.** Paired with it, a way to resync the viewers it can't afford to wait for. The prototype shows the shape; next steps:
1. **Raise the target before the stall, not after.** Use the signals ABR already has: throughput variance, how far each viewer is from the next-lower rung, buffer trends. Lower the target slowly. This removes most of the learning cost that separates the prototype from the static control.
2. **Make waiting a budget.** Cap how much delay the group pays for one viewer, and how much slow-down good viewers absorb. Weigh it with the headline metric M (α QoE − β L + γ S − δ D).
3. **Use chunk or frame selection for viewers outside the budget.** That's the original proposal (the `sync` client): skip them forward at a fine granularity instead of whole-segment seeks. Smaller chunks or mid-chunk keyframes make the skip cheaper. Below-lowest-rung and very long outages are where this matters.
4. **Keep per-viewer ABR for quality.** Coordination only sets the shared delay and decides who to skip. The deeper shared buffer even let ABR choose higher bitrates for the weak viewers.

## Caveats
- **Mostly one run per cell.** Repeats of the per-viewer baselines matched within a few hundredths on D, except catch-up's rebuffering on the square wave (7.8 vs 12.6 s). Venue mix and static control are two runs each. Small differences, e.g. group vs catch-up on the step, are within noise.
- **Small and simplified setup:** a 60 s stream, 4–5 viewers on one machine, and independent emulated links (no shared WiFi contention). Each trace starts when the viewer joins, and all viewers join together.
- **The group controller is untuned:** margin 0.5 s, hold 30 s, decay 0.05 s/s, cap 8 s, skip at 1.5 s behind. It also replaces dash.js catch-up, and starts dash.js with an 8 s live delay so the buffer can grow.

## Reproduce
| Config | Results (on the machine that ran them; `results/` is gitignored) |
| --- | --- |
| [group_vs_peruser.yaml](../experiments/configs/group_vs_peruser.yaml) | `results/group_vs_peruser/20261205-015118` |
| [venue_mix.yaml](../experiments/configs/venue_mix.yaml) | `results/venue_mix/20261205-022023`, `results/venue_mix/20261205-023430` |
| [oboe_mix.yaml](../experiments/configs/oboe_mix.yaml) | `results/oboe_mix/20261205-022512` |
| [static_delay.yaml](../experiments/configs/static_delay.yaml) | `results/static_delay/20261205-023127` |
| [peruser_failures.yaml](../experiments/configs/peruser_failures.yaml) (first baseline sweep, a repeat of the per-viewer modes) | `results/peruser_failures/20261205-010744` |

Needs the 60 s ladder (`python scripts/make_chunks.py --ladder --duration 60 --out media/circles_60s_ladder`) and the synthetic traces (`python scripts/make_traces.py`). Figure: `python scripts/plot_summary.py final_results/peruser_vs_group.png <the results dirs above, minus peruser_failures>`.
