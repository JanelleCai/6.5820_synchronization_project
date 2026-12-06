"""Compare DASH ABR modes with synchronized per-viewer ABR on a physical AP."""

from pathlib import Path
import sys

import run_ap


run_ap.PROFILES["abr_sync"] = {
    "media": Path("media/circles_30s_ladder/dash"),
    "fixed_rep": None,
    "runs": run_ap.make_runs(
        ("dash-abr-catchup", "dash-abr-group", "sync-abr-group"), (1, 2)
    ),
    "measure_capacity": True,
}


if __name__ == "__main__":
    if "--experiment" not in sys.argv:
        sys.argv[1:1] = ["--experiment", "abr_sync"]
    run_ap.main()
