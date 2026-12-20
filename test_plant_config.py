import json
import subprocess
import unittest
from pathlib import Path

PROJECT = Path(__file__).parent
CONFIG = PROJECT / "plant.yaml"
SECRETS = PROJECT / "secrets.yaml"
ESPHOME = PROJECT / ".venv" / "bin" / "esphome"
PYTHON = PROJECT / ".venv" / "bin" / "python"

LOAD_CONFIG_AS_JSON = """
import json, sys
from pathlib import Path
from esphome import yaml_util
print(json.dumps(yaml_util.load_yaml(Path(sys.argv[1])), default=str))
"""


def validate_config():
    result = subprocess.run(
        [str(ESPHOME), "config", str(CONFIG)], cwd=PROJECT, capture_output=True, text=True
    )
    return result.returncode, result.stdout + result.stderr


def load_config():
    result = subprocess.run(
        [str(PYTHON), "-c", LOAD_CONFIG_AS_JSON, str(CONFIG)],
        cwd=PROJECT,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"Could not load plant.yaml: {result.stderr}")
    return json.loads(result.stdout)


def components_of(config, domain, platform):
    return [entry for entry in config.get(domain, []) if entry.get("platform") == platform]


def collect_http_posts(node):
    if isinstance(node, dict):
        if "http_request.post" in node:
            yield node["http_request.post"]
        for value in node.values():
            yield from collect_http_posts(value)
    elif isinstance(node, list):
        for value in node:
            yield from collect_http_posts(value)


def read_secret(name):
    for line in SECRETS.read_text().splitlines():
        key, _, value = line.partition(":")
        if key.strip() == name:
            return value.strip().strip("\"'")
    raise AssertionError(f"secrets.yaml has no {name}")


class PlantConfig(unittest.TestCase):
    def test_soil_sensor(self):
        returncode, output = validate_config()
        self.assertEqual(returncode, 0, f"esphome rejected plant.yaml:\n{output}")
        config = load_config()
        [soil] = components_of(config, "sensor", "adc")
        self.assertEqual(soil["pin"], "GPIO34")
        self.assertEqual(soil["unit_of_measurement"], "%")
        calibrations = [f["calibrate_linear"] for f in soil["filters"] if "calibrate_linear" in f]
        self.assertEqual(len(calibrations), 1, "soil sensor needs one calibrate_linear filter")
        targets = sorted(float(point.split("->")[1]) for point in calibrations[0])
        self.assertEqual(targets, [0.0, 100.0])

    def test_wifi(self):
        config = load_config()
        wifi = config["wifi"]
        self.assertNotIn("ssid", wifi)
        self.assertNotIn("password", wifi)
        self.assertNotIn("networks", wifi)
        self.assertIn("ap", wifi)
        self.assertIn("captive_portal", config, "captive_portal is missing")

    def test_alerts(self):
        config = load_config()
        wet_soil_sensors = components_of(config, "binary_sensor", "analog_threshold")
        self.assertEqual(len(wet_soil_sensors), 1, "expected one analog_threshold binary sensor")
        [wet_soil] = wet_soil_sensors
        self.assertEqual(float(wet_soil["threshold"]["upper"]), 60.0)
        self.assertEqual(float(wet_soil["threshold"]["lower"]), 30.0)
        for trigger in ("on_press", "on_release", "on_state"):
            self.assertEqual(list(collect_http_posts(wet_soil.get(trigger, []))), [], f"{trigger} would also alert on boot")

        automation = wet_soil["on_state_change"]
        self.assertIn(
            "x_previous.has_value()",
            json.dumps(automation),
            "alerts must skip the first state after boot",
        )
        posts = list(collect_http_posts(automation))
        self.assertEqual(len(posts), 2, "expected one dry post and one watered post")
        topic = read_secret("ntfy_topic")
        for post in posts:
            self.assertEqual(post["url"], f"https://ntfy.sh/{topic}")
        bodies = sorted(post["body"] for post in posts)
        self.assertNotEqual(bodies[0], bodies[1], "dry and watered messages must differ")

    def test_secrets(self):
        topic = read_secret("ntfy_topic")
        self.assertGreaterEqual(len(topic), 32, "ntfy topic is too short to be private")
        self.assertRegex(topic, r"^[-_A-Za-z0-9]{1,64}$")
        plant_yaml = CONFIG.read_text()
        self.assertNotIn(topic, plant_yaml, "ntfy topic is written in plant.yaml")
        self.assertIn("!secret ntfy_url", plant_yaml)
        for name in ("plant_ingest_auth", "plant_ingest_url", "setup_hotspot_password"):
            with self.subTest(name):
                self.assertNotIn(read_secret(name), plant_yaml)

    def test_calibration(self):
        config = load_config()
        [soil] = components_of(config, "sensor", "adc")
        [calibration] = [f["calibrate_linear"] for f in soil["filters"] if "calibrate_linear" in f]
        points = {
            float(volts): float(percent)
            for volts, percent in (point.split("->") for point in calibration)
        }
        self.assertEqual(points, {2.24: 0.0, 1.06: 100.0})

    def test_ota(self):
        config = load_config()
        [ota] = [entry for entry in config.get("ota", []) if entry.get("platform") == "esphome"]
        password = read_secret("ota_password")
        self.assertGreaterEqual(len(password), 20, "update password is too short")
        self.assertEqual(ota["password"], password)
        self.assertNotIn(password, CONFIG.read_text(), "update password is written in plant.yaml")

    def test_pull_update(self):
        config = load_config()
        platforms = [entry["platform"] for entry in config["ota"]]
        self.assertEqual(platforms, ["esphome", "http_request"])
        [update] = [entry for entry in config.get("update", []) if entry.get("platform") == "http_request"]
        self.assertEqual(update["source"], read_secret("plant_firmware_source"))
        self.assertNotIn(read_secret("plant_firmware_source"), CONFIG.read_text())
        self.assertEqual(config["esphome"]["project"]["version"], "${version}")
        self.assertEqual(update["update_interval"], "1min")
        self.assertIn("update.perform", json.dumps(update["on_update_available"]))

    def test_led(self):
        config = load_config()
        [led] = [entry for entry in config.get("output", []) if entry.get("id") == "led"]
        self.assertEqual((led["platform"], led["pin"]), ("gpio", "GPIO2"))
        [wet] = components_of(config, "binary_sensor", "analog_threshold")
        self.assertEqual(wet["on_release"], [{"output.turn_on": "led"}])
        self.assertEqual(wet["on_press"], [{"output.turn_off": "led"}])

    def test_debounce(self):
        config = load_config()
        [wet_soil] = components_of(config, "binary_sensor", "analog_threshold")
        delays = [f["delayed_on_off"] for f in wet_soil.get("filters", []) if "delayed_on_off" in f]
        self.assertEqual(delays, ["10min"])

    def test_fault(self):
        config = load_config()
        [soil] = components_of(config, "sensor", "adc")
        steps = [next(iter(f)) for f in soil["filters"]]
        self.assertLess(steps.index("lambda"), steps.index("calibrate_linear"))
        self.assertNotIn("median", steps)
        self.assertEqual(soil["update_interval"], "1s")
        [check] = [f["lambda"] for f in soil["filters"] if "lambda" in f]
        for fragment in ["window.size() < 10", "spread > 0.15", "middle < 0.9", "middle > 2.6", "NAN"]:
            with self.subTest(fragment):
                self.assertIn(fragment, check)

    def test_ingest(self):
        config = load_config()
        intervals = [entry for entry in config.get("interval", []) if entry.get("interval") == "1min"]
        self.assertEqual(len(intervals), 1, "expected one 1min reading upload")
        self.assertIn("upload_reading", json.dumps(intervals[0]["then"]))
        boot = json.dumps(config["esphome"]["on_boot"])
        self.assertIn("upload_reading", boot)
        self.assertIn('"delay": "90s"', boot)
        [script] = [entry for entry in config.get("script", []) if entry.get("id") == "upload_reading"]
        automation = json.dumps(script["then"])
        self.assertIn("isnan", automation, "upload must skip missing readings")
        [post] = list(collect_http_posts(script["then"]))
        self.assertEqual(post["url"], read_secret("plant_ingest_url"))
        self.assertEqual(post["request_headers"]["Authorization"], read_secret("plant_ingest_auth"))
        for fragment in ['root["moisture"] = nullptr;', 'root["voltage"] = id(soil_voltage);', 'root["spread"] = id(soil_spread);']:
            with self.subTest(fragment):
                self.assertIn(fragment, post["json"])


if __name__ == "__main__":
    unittest.main()
