# Network Traces

[traces/](../traces/) holds Mahimahi traces: one line per 1500 B delivery opportunity (ms), repeating with period = last timestamp. How the server replays them: [server_client.md](server_client.md#network-emulation-trace-paced-server).

## Synthetic
- `flat_12mbps.mahi` (one packet every 1 ms): plays the ~0.85 Mbps test video smoothly
- `flat_0.6mbps.mahi` (one packet every 20 ms): below the video bitrate, steadily falls behind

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
