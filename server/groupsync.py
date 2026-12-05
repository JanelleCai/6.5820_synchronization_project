"""Server-coordinated target delay for dash.js viewers (mode dash-abr-group).

Every viewer runs the same local controller (client/player.js): it tracks the live delay it
needs to play without stalling, `need` (raised after each stall, slowly lowered when calm), and
steers its playback toward a target delay with dash.js's catch-up rate curve. Per-viewer
(dash-abr-adaptive), the target is the viewer's own `need`, so viewers on different links settle
at different delays and drift apart. Coordinated (dash-abr-group), the viewers report `need` to
the server, and everyone gets the same target: the largest need in the group. The weakest
viewer then gets the buffer it needs and everyone else waits for it, so they stay in sync.

A viewer that no delay can help is left out of the max, so it doesn't drag everyone back; its own
controller then skips it forward to the group's position. That is a viewer whose throughput has been
below the lowest bitrate for `hopeless_after_s` (it can't keep up even at the lowest rung, however
much buffer it gets; a short outage doesn't last that long), or whose need hit `max_delay_s`.
"""

from dataclasses import dataclass, field


@dataclass
class GroupDelay:
    base_delay_s: float = 3.0   # the stream's normal target (MPD suggestedPresentationDelay)
    max_delay_s: float = 8.0    # needs at or above this don't count (see module docstring)
    stale_s: float = 5.0        # forget viewers that haven't reported for this long
    lowest_kbps: float = 0.0    # lowest bitrate of the ladder
    hopeless_after_s: float = 5.0
    needs: dict[str, tuple[float, float]] = field(default_factory=dict)  # client -> (need, t)
    low_since: dict[str, float] = field(default_factory=dict)  # client -> since when tput < lowest

    def report(self, client: str, need: float, now: float, tput_kbps: float | None = None) -> float:
        """Record a viewer's need (and throughput, if known); return the group's target delay."""
        self.needs[client] = (need, now)
        if tput_kbps is not None and tput_kbps < self.lowest_kbps:
            self.low_since.setdefault(client, now)
        else:
            self.low_since.pop(client, None)
        return self.target(now)

    def hopeless(self, client: str, now: float) -> bool:
        need, _ = self.needs[client]
        return need >= self.max_delay_s or now - self.low_since.get(client, now) >= self.hopeless_after_s

    def target(self, now: float) -> float:
        active = [n for c, (n, t) in self.needs.items() if now - t <= self.stale_s and not self.hopeless(c, now)]
        return max([self.base_delay_s, *active])

    def excluded(self, now: float) -> list[str]:
        return sorted(c for c, (_, t) in self.needs.items() if now - t <= self.stale_s and self.hopeless(c, now))

    def reset(self) -> None:
        self.needs.clear()
        self.low_since.clear()
