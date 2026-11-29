#!/usr/bin/env python3
"""Xray runtime summary: Scan timestamp must not cause repeated log lines."""
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"))
security = importlib.import_module("security")


def payload(scan="2026-11-29T13:25:18Z", ores=586):
    return {"xray_suspicion": {
        "enabled": True, "stats_polling": True, "active_world": "Locotopia",
        "last_stats_scan": scan, "last_stats_files_scanned": 6, "last_stats_tracked_total": ores,
        "tracked_players": 0, "baseline_players": [], "stats_dirs": ["/data/world/stats"],
    }}


class XrayLogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = {"xray_state": Path(tmp.name) / "xray.json"}
        self.lines = []
        p = patch.object(security, "log", self.lines.append)
        p.start()
        self.addCleanup(p.stop)

    def run_at(self, now, data):
        with patch.object(security.time, "time", return_value=now):
            security.log_runtime_summary_if_changed(self.paths, data)

    def test_same_content_other_timestamp_not_logged_within_600s(self):
        self.run_at(1000.0, payload())
        self.run_at(1030.0, payload(scan="2026-11-29T13:25:48Z"))
        self.run_at(1599.0, payload(scan="2026-11-29T13:35:00Z"))
        self.assertEqual(len(self.lines), 1)
        self.assertIn("Scan=2026-11-29T13:25:18Z", self.lines[0])

    def test_logged_again_after_600s(self):
        self.run_at(1000.0, payload())
        self.run_at(1600.0, payload(scan="2026-11-29T13:40:00Z"))
        self.assertEqual(len(self.lines), 2)

    def test_changed_content_logged_immediately(self):
        self.run_at(1000.0, payload())
        self.run_at(1010.0, payload(scan="2026-11-29T13:26:00Z", ores=587))
        self.assertEqual(len(self.lines), 2)

    def test_stable_key_handles_scan_at_end_or_missing(self):
        key = security.runtime_summary_stable_key
        self.assertEqual(key("A (Welt=x, Scan=1, B=2)"), key("A (Welt=x, Scan=9, B=2)"))
        self.assertEqual(key("A (Welt=x, Scan=1)"), key("A (Welt=x, Scan=2)"))
        self.assertEqual(key("A (Welt=x, B=2)"), "A (Welt=x, B=2)")

    def test_old_state_without_stable_key_tolerated(self):
        old = security.xray_runtime_summary(payload(scan="old"))
        security.write_xray_state(self.paths, {"last_runtime_summary": old})
        self.run_at(1000.0, payload())  # kein last_at -> loggt einmal
        self.assertEqual(len(self.lines), 1)


if __name__ == "__main__":
    unittest.main()
