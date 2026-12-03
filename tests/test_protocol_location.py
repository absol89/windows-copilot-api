"""Windows locale must not alter the Copilot chat location wire contract."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from copilot import protocol


class ProtocolLocationTests(unittest.TestCase):
    def location_for(self, local_name, windows_id, offset_hours=1):
        local = datetime(2026, 11, 7, 18, 0, tzinfo=timezone(timedelta(hours=offset_hours), local_name))
        with patch.object(protocol, "datetime") as clock, \
             patch.object(protocol.sys, "platform", "win32"), \
             patch.object(protocol, "_windows_time_zone_id", return_value=windows_id):
            clock.now.return_value.astimezone.return_value = local
            return protocol.chat_frame("test", "request", "session", True)["arguments"][0]["message"]["locationInfo"]

    def test_swedish_and_english_windows_emit_the_same_invariant_id(self):
        expected = {"timeZoneOffset": 1.0, "timeZone": "W. Europe Standard Time"}
        self.assertEqual(self.location_for("Västeuropa, normaltid", "W. Europe Standard Time"), expected)
        self.assertEqual(self.location_for("W. Europe Standard Time", "W. Europe Standard Time"), expected)

    def test_missing_windows_id_does_not_leak_a_localized_name(self):
        self.assertEqual(self.location_for("Västeuropa, normaltid", None), {
            "timeZoneOffset": 0, "timeZone": "UTC",
        })

    def test_other_regions_and_offsets_follow_the_system_not_a_hardcoded_zone(self):
        for name, identifier, offset in [
            ("Västeuropa, normaltid", "W. Europe Standard Time", 1),
            ("Eastern European Standard Time", "E. Europe Standard Time", 2),
            ("Greenwich Mean Time", "GMT Standard Time", 0),
            ("Tokyo Standard Time", "Tokyo Standard Time", 9),
        ]:
            with self.subTest(identifier=identifier):
                self.assertEqual(self.location_for(name, identifier, offset), {
                    "timeZoneOffset": float(offset), "timeZone": identifier,
                })

    def test_daylight_saving_changes_offset_but_not_windows_zone_id(self):
        winter = self.location_for("Västeuropa, normaltid", "W. Europe Standard Time", 1)
        summer = self.location_for("Västeuropa, sommartid", "W. Europe Standard Time", 2)
        self.assertEqual(winter["timeZone"], summer["timeZone"])
        self.assertEqual((winter["timeZoneOffset"], summer["timeZoneOffset"]), (1.0, 2.0))

    def test_non_windows_keeps_existing_local_zone_behavior(self):
        local = datetime(2026, 11, 7, 18, 0, tzinfo=timezone(timedelta(hours=1), "CET"))
        with patch.object(protocol, "datetime") as clock, \
             patch.object(protocol.sys, "platform", "linux"):
            clock.now.return_value.astimezone.return_value = local
            self.assertEqual(protocol._location_info(), {"timeZoneOffset": 1.0, "timeZone": "CET"})


if __name__ == "__main__":
    unittest.main()
