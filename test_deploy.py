import hashlib
import tempfile
import unittest
from pathlib import Path

import deploy


class DeployTest(unittest.TestCase):
    def test_manifest(self):
        firmware = b"\xe9firmware-bytes"
        result = deploy.manifest("20261220.2100", firmware)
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
                self.assertEqual(deploy.version(timestamp), expected)

    def test_settings(self):
        text = "\n".join([
            "# deploy target",
            "",
            "PLANT_HOST = me@box",
            "PLANT_SSH_KEY=~/.ssh/key",
            "PLANT_APP_DIR=plant",
            "PLANT_FIRMWARE_DIR=data/fw=1",
            "PLANT_SERVICE=plant",
            "junk line",
        ])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text(text)
            result = deploy.settings(path)
        self.assertEqual(result["PLANT_HOST"], "me@box")
        self.assertEqual(result["PLANT_SSH_KEY"], str(Path.home() / ".ssh/key"))
        self.assertEqual(result["PLANT_FIRMWARE_DIR"], "data/fw=1")
        self.assertNotIn("junk line", result)

    def test_settings_missing(self):
        cases = [
            ("no file", None),
            ("missing keys", "PLANT_HOST=me@box\n"),
        ]
        for name, text in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / ".env"
                if text is not None:
                    path.write_text(text)
                with self.assertRaises(SystemExit) as raised:
                    deploy.settings(path)
                self.assertIn("PLANT_SSH_KEY", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
