import hashlib
import unittest

import release


class ReleaseTest(unittest.TestCase):
    def test_manifest(self):
        firmware = b"\xe9firmware-bytes"
        result = release.manifest("20261220.2100", firmware)
        self.assertEqual(result["name"], "plant-sensor")
        self.assertEqual(result["version"], "20261220.2100")
        [build] = result["builds"]
        self.assertEqual(build["chipFamily"], "ESP32")
        self.assertEqual(build["ota"]["path"], "firmware.ota.bin")
        self.assertEqual(build["ota"]["md5"], hashlib.md5(firmware).hexdigest())

    def test_version(self):
        cases = [
            ("evening", 1797800000, "20261220.2053"),
            ("new year", 1798761600, "20270101.0000"),
        ]
        for name, timestamp, expected in cases:
            with self.subTest(name):
                self.assertEqual(release.version(timestamp), expected)


if __name__ == "__main__":
    unittest.main()
