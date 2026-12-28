import importlib.util
import os
import pathlib
import tempfile
import time
import unittest


SOURCE = pathlib.Path(__file__).with_name("tracker_gui.py")
TEMP_DIR = tempfile.TemporaryDirectory(prefix="kali-usage-tracker-tests-")
os.environ["KALI_USAGE_TRACKER_DATA_DIR"] = TEMP_DIR.name
SPEC = importlib.util.spec_from_file_location("standalone_usage_tracker", SOURCE)
tracker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tracker)


class TrackerTests(unittest.TestCase):
    def setUp(self):
        tracker.LOG_FILE.unlink(missing_ok=True)
        tracker.SETTINGS_FILE.unlink(missing_ok=True)
        tracker.STATE.settings = dict(tracker.DEFAULT_SETTINGS)

    def test_domain_normalization_discards_paths_and_queries(self):
        self.assertEqual(
            tracker.normalized_host("https://Sub.Example.org/path?q=private"),
            "sub.example.org",
        )
        self.assertEqual(tracker.normalized_host("bad host"), "")

    def test_browser_event_persists_only_hostname_and_duration(self):
        tracker.event_record(
            "website", "example.org", "2026-10-12T10:00:00+00:00", 9, "tab-changed",
        )
        event = tracker.read_events()[0]
        self.assertEqual(event["name"], "example.org")
        self.assertEqual(event["type"], "website")
        self.assertNotIn("url", event)
        self.assertNotIn("title", event)
        self.assertEqual(pathlib.Path(TEMP_DIR.name, "activity.jsonl").stat().st_mode & 0o777, 0o600)

    def test_blocks_expire_and_shell_cannot_be_blocked(self):
        tracker.STATE.set_app_block("TestApp")
        self.assertGreater(tracker.STATE.app_blocks()[0]["blocked_until"], int(time.time()))
        with self.assertRaises(ValueError):
            tracker.STATE.set_app_block("xfce4-panel")
        tracker.STATE.set_site_block("https://example.org/path")
        rule = tracker.STATE.config()["site_blocks"][0]
        self.assertEqual(rule["host"], "example.org")
        self.assertGreater(rule["blocked_until"], int(time.time()))
        tracker.STATE.remove_site_block("example.org")
        self.assertFalse(tracker.STATE.config()["site_blocks"])

    def test_only_browser_extension_origins_receive_cors_access(self):
        self.assertTrue(tracker.browser_origin_allowed("chrome-extension://abc"))
        self.assertTrue(tracker.browser_origin_allowed("moz-extension://abc"))
        self.assertFalse(tracker.browser_origin_allowed("https://example.org"))

    def test_gnome_focus_status_must_be_fresh(self):
        tracker.GNOME_FOCUS_FILE.write_text(
            '{"app_class":"org.gnome.Terminal","updated_at":1000}',
            encoding="utf-8",
        )
        self.assertEqual(tracker.read_gnome_focus(now=1001), "org.gnome.Terminal")
        self.assertIsNone(tracker.read_gnome_focus(now=1006))

    def test_tracker_heartbeat_is_private_and_cleared(self):
        tracker.set_tracker_running(True)
        self.assertTrue(tracker.APP_RUNNING_FILE.exists())
        self.assertEqual(tracker.APP_RUNNING_FILE.stat().st_mode & 0o777, 0o600)
        tracker.set_tracker_running(False)
        self.assertFalse(tracker.APP_RUNNING_FILE.exists())

    def test_system_io_counters_are_aggregate_numeric_totals(self):
        network, disk = tracker.AppMonitor.read_io_counters()
        self.assertEqual(len(network), 2)
        self.assertEqual(len(disk), 2)
        self.assertTrue(all(isinstance(value, int) and value >= 0 for value in (*network, *disk)))


if __name__ == "__main__":
    unittest.main()
