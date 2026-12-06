"""Tests for passive goodput summaries in AP experiments."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "experiments"))

from run_ap import summarize_video_goodput  # noqa: E402


class VideoGoodputTest(unittest.TestCase):
    def test_summarizes_viewers_and_overlapping_transfers(self):
        events = [
            {"type": "chunk", "client": "A", "bytes": 1_000_000, "t_first_byte": 0, "t_done": 1},
            {"type": "chunk", "client": "B", "bytes": 1_000_000, "t_first_byte": 0.5, "t_done": 1.5},
            {"type": "stall_start", "client": "A"},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            event_file = Path(temporary) / "events.jsonl"
            event_file.write_text(
                "\n".join(json.dumps(event) for event in events), encoding="utf-8"
            )
            result = summarize_video_goodput(event_file, ["A", "B"])

        self.assertEqual(result["per_client"]["A"]["chunks"], 1)
        self.assertAlmostEqual(result["per_client"]["A"]["observed_goodput_mbps"], 8)
        self.assertAlmostEqual(result["per_client"]["B"]["observed_goodput_mbps"], 8)
        self.assertAlmostEqual(
            result["aggregate_active_transfer_goodput_mbps"], 10.667, places=3
        )
        self.assertAlmostEqual(result["aggregate_active_transfer_s"], 1.5)

    def test_missing_or_invalid_transfers_have_no_rate(self):
        with tempfile.TemporaryDirectory() as temporary:
            event_file = Path(temporary) / "events.jsonl"
            event_file.write_text(
                json.dumps(
                    {
                        "type": "chunk",
                        "client": "A",
                        "bytes": 100,
                        "t_first_byte": 1,
                        "t_done": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = summarize_video_goodput(event_file, ["A", "B"])

        self.assertIsNone(result["per_client"]["A"]["observed_goodput_mbps"])
        self.assertIsNone(result["per_client"]["B"]["observed_goodput_mbps"])
        self.assertIsNone(result["aggregate_active_transfer_goodput_mbps"])


if __name__ == "__main__":
    unittest.main()
