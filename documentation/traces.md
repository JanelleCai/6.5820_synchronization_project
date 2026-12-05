# Network Traces

[traces/](../traces/) holds Mahimahi traces: one line per 1500 B delivery opportunity (ms), repeating with period = last timestamp. How the server replays them: [server_client.md](server_client.md#network-emulation-trace-paced-server).

## Synthetic
- `flat_12mbps.mahi` (one packet every 1 ms): plays the ~0.85 Mbps test video smoothly
- `flat_0.6mbps.mahi` (one packet every 20 ms): below the video bitrate, steadily falls behind

### Impairments ([scripts/make_traces.py](../scripts/make_traces.py))
Piecewise-constant traces that each isolate one way a link can misbehave, relative to the 145 kbps–3 Mbps bitrate ladder (`media/circles_*_ladder`). Regenerate with `python scripts/make_traces.py`; edit `TRACES` there to add more.

| Trace | Pattern (repeats) | What it tests |
| --- | --- | --- |
| `outage3s_every15s_3mbps` | 3 Mbps for 8 s, nothing for 3 s, 3 Mbps for 4 s | An outage longer than the ~2 s of buffer a viewer has at a 3 s live delay: no bitrate choice avoids the stall |
| `square_2mbps_0.25mbps_10s` | 2 Mbps for 5 s, 0.25 Mbps for 5 s | Oscillating capacity: ABR has to step down and up every 5 s, and a high-bitrate segment requested just before the drop takes several seconds |
| `step_2mbps_to_0.3mbps_at20s` | 2 Mbps for 20 s, then 0.3 Mbps (200 s period) | A permanent drop: only the lowest rung fits afterwards |
| `flat_0.1mbps` | 0.1 Mbps | Below the lowest rung: no bitrate keeps up |

A trace starts when the viewer joins (dash modes join once the live edge is 3 s, so the first outage is at about 11 s of stream time).

## Oboe (real video sessions)
Source: [USC-NSL/Oboe](https://github.com/USC-NSL/Oboe), 428 real video streaming sessions from Conviva (Akhtar et al., *Oboe: Auto-tuning video ABR algorithms to network conditions*, SIGCOMM 2018). Each session gives the throughput of every chunk download. The access network (WiFi, wired, ...) isn't recorded.

We picked four sessions that average just above the video bitrate (so viewers fall behind only during dips) but differ in how much they swing. CV is the coefficient of variation of per-chunk throughput.

| Trace | Oboe file | Mean | Range | CV |
| --- | --- | --- | --- | --- |
| `oboe265_1.0mbps` | `trace_265.txt` | 1.0 Mbps | 0.95–1.06 | 0.03 (steady) |
| `oboe2_1.3mbps` | `trace_2.txt` | 1.3 Mbps | 0.73–1.70 | 0.14 |
| `oboe329_1.6mbps` | `trace_329.txt` | 1.6 Mbps | 0.75–2.63 | 0.24 |
| `oboe43_1.4mbps` | `trace_43.txt` | 1.4 Mbps | 0.50–4.90 | 0.64 (bursty) |

Each is ~3 min long, so a 30 s video only sees its start. Names use the mean of the per-chunk values; `GET /traces` reports the time-weighted mean, which can differ (e.g. 1.28 Mbps for `oboe43`).

**Conversion** ([scripts/oboe2mahi.py](../scripts/oboe2mahi.py)): Oboe lists each chunk as `t_start_ms kbps` / `t_end_ms kbps`. Between chunks the bandwidth is linearly interpolated (as the Oboe README suggests), the rate is held per 100 ms step, and each step's bytes become 1500 B opportunities (leftover bytes carry over). Times start at 0.
```
git clone https://github.com/USC-NSL/Oboe
python scripts/oboe2mahi.py Oboe/traces/trace_265.txt Oboe/traces/trace_2.txt Oboe/traces/trace_329.txt Oboe/traces/trace_43.txt
```

## Limits
Every trace is an independent per-client link, so viewers don't contend for one AP the way they would on shared venue WiFi.
