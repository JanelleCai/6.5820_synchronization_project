## QoE / metrics

Throughout, $N$ is the number of clients (viewers), indexed by $i, j \in \{1, \dots, N\}$, and $t$ is wall-clock time.

### Headline metric
Weighted score combining all four components, higher is better.

$$
M = \alpha \sum_{i=1}^{N} \mathrm{QoE}_i \;-\; \beta \sum_{i=1}^{N} L_i \;+\; \gamma\, S \;-\; \delta\, D
$$

- $\alpha, \beta, \gamma, \delta \geq 0$ are tunable weights. The terms are in different units (quality units, seconds, a fraction, seconds), so the weights also act as normalizers.
- $L_i$, $S$, and $D$ vary over time; in $M$ they are averaged over the experiment.
- Each term is defined below.

### 1. QoE (individual, per client)
- $K_i$: number of chunks downloaded by client $i$, indexed by $k$.
- $R_{i,k}$: bitrate of chunk $k$ for client $i$; $q(\cdot)$ maps bitrate to perceived quality (e.g. $q(R) = R$ or $\log R$).
- $\tau_{i,k}$: rebuffering (stall) time incurred while client $i$ waits for chunk $k$.
- $\mu$: rebuffering penalty weight; $\lambda$: smoothness (bitrate-switch) penalty weight.
- Quality minus rebuffering penalty minus smoothness penalty:

    $$
    \mathrm{QoE}_i = \sum_{k=1}^{K_i} q(R_{i,k}) \;-\; \mu \sum_{k=1}^{K_i} \tau_{i,k} \;-\; \lambda \sum_{k=1}^{K_i - 1} \big| q(R_{i,k+1}) - q(R_{i,k}) \big|
    $$

### 2. Liveness $L$ (per client)
- $E(t)$: live-edge video timestamp (newest available video) at time $t$.
- $p_i(t)$: video playback timestamp of client $i$ at time $t$.
- Live-edge delay of client $i$ (lower is better):

    $$
    L_i(t) = E(t) - p_i(t)
    $$

### 3. Fraction of synced pairs $S$ (group)
- $p_i(t)$: video playback timestamp of client $i$ at time $t$.
- $\epsilon$: sync tolerance; two clients count as synced if their playback positions differ by at most $\epsilon$.
- Fraction of client pairs within $\epsilon$ of each other (higher is better):

    $$
    S(t) = \frac{2}{N(N-1)}\sum_{i<j}\mathbf{1}\{|p_i(t)-p_j(t)|\leq\epsilon\}
    $$

### 4. Synchronization magnitude $D$ (group)
- $p_i(t)$: video playback timestamp of client $i$ at time $t$.
- Mean pairwise playback difference (lower is better):

    $$
    D(t) = \frac{2}{N(N-1)}\sum_{i<j}|p_i(t)-p_j(t)|
    $$
