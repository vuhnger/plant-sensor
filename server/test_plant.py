import base64
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import plant

HOUR = 3600
DAY = 24 * HOUR


class MoodTest(unittest.TestCase):
    def test_mood(self):
        cases = [
            ("no reading", None, 0, "offline"),
            ("stale", 70, plant.STALE_SECONDS + 1, "offline"),
            ("dry", 29.9, 60, "thirsty"),
            ("dry edge", 30, 60, "okay"),
            ("moist", 59.9, 60, "okay"),
            ("wet edge", 60, 60, "happy"),
            ("wet", 90, 60, "happy"),
            ("soaked", 90.1, 60, "soaked"),
        ]
        for name, moisture, age, expected in cases:
            with self.subTest(name):
                self.assertEqual(plant.mood(moisture, age), expected)


class WateredTest(unittest.TestCase):
    def test_watered_at(self):
        cases = [
            ("never", [(0, 50), (HOUR, 48), (2 * HOUR, 46)], None),
            ("small rise", [(0, 40), (HOUR, 55)], None),
            ("one watering", [(0, 30), (HOUR, 28), (2 * HOUR, 85), (3 * HOUR, 84)], 2 * HOUR),
            ("latest wins", [(0, 20), (HOUR, 80), (2 * HOUR, 25), (3 * HOUR, 90)], 3 * HOUR),
            ("gradual", [(0, 30), (60, 38), (120, 46), (180, 54), (240, 60)], 180),
            ("slow drift", [(0, 30), (HOUR, 40), (2 * HOUR, 35), (3 * HOUR, 45)], None),
        ]
        for name, readings, expected in cases:
            with self.subTest(name):
                self.assertEqual(plant.watered_at(readings), expected)


class ThirstyTest(unittest.TestCase):
    def test_thirsty_at(self):
        cases = [
            ("too few", [(0, 80)], None),
            ("too short", [(0, 76), (15 * 60, 75.7)], None),
            ("dry but short", [(0, 35), (60, 25)], 60),
            ("already dry", [(0, 40), (DAY, 20)], DAY),
            ("rising", [(0, 40), (DAY, 50)], None),
            ("falling 10 per day", [(0, 80), (DAY, 70), (2 * DAY, 60)], 5 * DAY),
            ("since watering", [(0, 10), (DAY, 90), (2 * DAY, 80)], 7 * DAY),
        ]
        for name, readings, expected in cases:
            with self.subTest(name):
                result = plant.thirsty_at(readings)
                if expected is None:
                    self.assertIsNone(result)
                else:
                    self.assertAlmostEqual(result, expected, delta=60)


class ServerTest(unittest.TestCase):
    TOKEN = "s3cret-token-for-tests-only"

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        store = plant.Store(Path(self.folder.name) / "plant.sqlite3")
        firmware = Path(self.folder.name) / "firmware"
        firmware.mkdir()
        (firmware / "manifest.json").write_text('{"version": "1"}')
        (firmware / ".hidden").write_text("secret")
        (Path(self.folder.name) / "outside.txt").write_text("outside")
        self.clock = [1_000_000.0]
        self.ui, self.ingest = plant.servers(
            store, self.TOKEN, ("127.0.0.1", 0), ("127.0.0.1", 0), lambda: self.clock[0], firmware, "Fern & <co>"
        )
        for server in (self.ui, self.ingest):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def tearDown(self):
        for server in (self.ui, self.ingest):
            server.shutdown()
            server.server_close()
        self.folder.cleanup()

    def url(self, server, path):
        host, port = server.server_address
        return f"http://{host}:{port}{path}"

    def send(self, server, path, method="GET", body=None, token=None, auth=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if auth is not None:
            headers["Authorization"] = auth
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        request = urllib.request.Request(self.url(server, path), data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_ingest_auth(self):
        cases = [
            ("no token", None, 401),
            ("wrong token", "nope", 401),
            ("token prefix", self.TOKEN[:-1], 401),
            ("right token", self.TOKEN, 204),
        ]
        for name, token, status in cases:
            with self.subTest(name):
                code, _ = self.send(self.ingest, "/readings", "POST", {"moisture": 50}, token)
                self.assertEqual(code, status)

    def test_ingest_body(self):
        cases = [
            ("not json", b"moisture=50", 400),
            ("missing", {}, 400),
            ("text", {"moisture": "50"}, 400),
            ("below 0", {"moisture": -1}, 400),
            ("above 100", {"moisture": 100.5}, 400),
            ("nan", b'{"moisture": NaN}', 400),
            ("bool", {"moisture": True}, 400),
            ("valid", {"moisture": 42.5}, 204),
            ("with sensor", {"moisture": 42.5, "voltage": 1.6, "spread": 0.02}, 204),
            ("no reading", {"moisture": None, "voltage": 0.4, "spread": 1.2}, 204),
            ("text voltage", {"moisture": 50, "voltage": "1.6"}, 400),
            ("high voltage", {"moisture": 50, "voltage": 9}, 400),
            ("negative spread", {"moisture": 50, "spread": -0.1}, 400),
            ("null voltage", {"moisture": 50, "voltage": None}, 204),
            ("list", [50], 400),
        ]
        for name, body, status in cases:
            with self.subTest(name):
                code, _ = self.send(self.ingest, "/readings", "POST", body, self.TOKEN)
                self.assertEqual(code, status)

    def test_ingest_routes(self):
        cases = [
            ("page", "/", "GET"),
            ("state", "/api/state", "GET"),
            ("other path", "/admin", "POST"),
        ]
        for name, path, method in cases:
            with self.subTest(name):
                body = {"moisture": 50} if method == "POST" else None
                code, _ = self.send(self.ingest, path, method, body, self.TOKEN)
                self.assertEqual(code, 404)

    def test_ui_rejects_ingest(self):
        code, _ = self.send(self.ui, "/readings", "POST", {"moisture": 50}, self.TOKEN)
        self.assertEqual(code, 404)
        _, body = self.send(self.ui, "/api/state")
        self.assertEqual(json.loads(body)["mood"], "offline")

    def test_state(self):
        for offset, moisture in [(-2 * DAY, 25), (-DAY, 85), (-HOUR, 72)]:
            self.clock[0] = 1_000_000.0 + offset
            self.send(self.ingest, "/readings", "POST", {"moisture": moisture}, self.TOKEN)
        self.clock[0] = 1_000_000.0
        code, body = self.send(self.ui, "/api/state")
        state = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(state["mood"], "happy")
        self.assertEqual(state["moisture"], 72)
        self.assertEqual(state["readAt"], 1_000_000.0 - HOUR)
        self.assertEqual(state["wateredAt"], 1_000_000.0 - DAY)
        self.assertEqual([point[1] for point in state["history"]], [25, 85, 72])

    def test_state_sensor(self):
        self.send(self.ingest, "/readings", "POST", {"moisture": 55, "voltage": 1.5, "spread": 0.03}, self.TOKEN)
        self.clock[0] += 60
        self.send(self.ingest, "/readings", "POST", {"moisture": None, "voltage": 0.4, "spread": 1.2}, self.TOKEN)
        _, body = self.send(self.ui, "/api/state")
        state = json.loads(body)
        self.assertEqual(state["moisture"], 55)
        self.assertEqual(len(state["history"]), 1)
        self.assertEqual(state["sensor"], {"at": self.clock[0], "voltage": 0.4, "spread": 1.2})

    def test_state_window(self):
        for offset, moisture in [(-8 * DAY, 10), (-HOUR, 70)]:
            self.clock[0] = 1_000_000.0 + offset
            self.send(self.ingest, "/readings", "POST", {"moisture": moisture}, self.TOKEN)
        self.clock[0] = 1_000_000.0
        _, body = self.send(self.ui, "/api/state")
        self.assertEqual([point[1] for point in json.loads(body)["history"]], [70])

    def test_state_buckets(self):
        start = 992_700.0
        for minute, moisture in [(0, 50), (5, 51), (14, 52), (15, 60), (29, 61), (61, 70)]:
            self.clock[0] = start + minute * 60
            self.send(self.ingest, "/readings", "POST", {"moisture": moisture}, self.TOKEN)
        self.clock[0] = 1_000_000.0
        _, body = self.send(self.ui, "/api/state")
        state = json.loads(body)
        self.assertEqual(state["moisture"], 70)
        self.assertEqual([point[1] for point in state["history"]], [52, 61, 70])

    def test_firmware_auth(self):
        def basic(user, password):
            return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

        cases = [
            ("none", None, 401),
            ("wrong bearer", "Bearer nope", 401),
            ("wrong basic", basic("plant", "nope"), 401),
            ("basic no password", basic("plant", ""), 401),
            ("broken basic", "Basic !!!", 401),
            ("basic", basic("plant", self.TOKEN), 200),
            ("bearer", f"Bearer {self.TOKEN}", 200),
        ]
        for name, auth, status in cases:
            with self.subTest(name):
                code, body = self.send(self.ingest, "/firmware/manifest.json", auth=auth)
                self.assertEqual(code, status)
                if status == 200:
                    self.assertEqual(json.loads(body), {"version": "1"})

    def test_firmware_files(self):
        cases = [
            ("missing", "/firmware/nope.bin"),
            ("hidden", "/firmware/.hidden"),
            ("parent", "/firmware/../outside.txt"),
            ("encoded parent", "/firmware/%2e%2e/outside.txt"),
            ("folder", "/firmware/"),
        ]
        for name, path in cases:
            with self.subTest(name):
                code, _ = self.send(self.ingest, path, token=self.TOKEN)
                self.assertEqual(code, 404)
        code, _ = self.send(self.ui, "/firmware/manifest.json", token=self.TOKEN)
        self.assertEqual(code, 404)

    def test_page(self):
        code, body = self.send(self.ui, "/")
        self.assertEqual(code, 200)
        self.assertIn(b"<canvas", body)
        self.assertIn(b"<title>Fern &amp; &lt;co&gt;</title>", body)
        self.assertIn(b"<h1>Fern &amp; &lt;co&gt;</h1>", body)
        self.assertNotIn(b"{{name}}", body)


if __name__ == "__main__":
    unittest.main()
