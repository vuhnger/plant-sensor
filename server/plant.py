import base64
import binascii
import hmac
import html
import json
import re
import os
import sqlite3
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DRY = 30
WET = 60
SOAKED = 90
STALE_SECONDS = 3600
WATERING_JUMP = 20
BUCKET_SECONDS = 900
MIN_FIT_SECONDS = 6 * 3600
HISTORY_SECONDS = 7 * 24 * 3600
MAX_BODY_BYTES = 1024
PAGE = Path(__file__).with_name("static") / "index.html"
FIRMWARE_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


def mood(moisture, age):
    if moisture is None or age > STALE_SECONDS:
        return "offline"
    if moisture < DRY:
        return "thirsty"
    if moisture < WET:
        return "okay"
    if moisture <= SOAKED:
        return "happy"
    return "soaked"


def watered_at(readings):
    watered, low = None, None
    for at, moisture in readings:
        if low is not None and moisture - low >= WATERING_JUMP:
            watered, low = at, moisture
        low = moisture if low is None else min(low, moisture)
    return watered


def buckets(readings):
    latest = {}
    for at, moisture in readings:
        latest[at // BUCKET_SECONDS] = [at, moisture]
    return list(latest.values())


def thirsty_at(readings):
    watered = watered_at(readings)
    recent = [r for r in readings if watered is None or r[0] >= watered]
    if len(recent) < 2:
        return None
    last_at, moisture = recent[-1]
    if moisture < DRY:
        return last_at
    if last_at - recent[0][0] < MIN_FIT_SECONDS:
        return None
    mean_t = sum(t for t, _ in recent) / len(recent)
    mean_m = sum(m for _, m in recent) / len(recent)
    spread = sum((t - mean_t) ** 2 for t, _ in recent)
    slope = sum((t - mean_t) * (m - mean_m) for t, m in recent) / spread
    if slope >= 0:
        return None
    return last_at + (moisture - DRY) / -slope


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS readings (at REAL NOT NULL, moisture REAL NOT NULL)")
        self.db.execute("CREATE INDEX IF NOT EXISTS readings_at ON readings (at)")

    def add(self, at, moisture):
        with self.lock, self.db:
            self.db.execute("INSERT INTO readings VALUES (?, ?)", (at, moisture))

    def since(self, at):
        with self.lock:
            return self.db.execute("SELECT at, moisture FROM readings WHERE at >= ? ORDER BY at", (at,)).fetchall()


def state(store, now, sensor=None):
    readings = store.since(now - HISTORY_SECONDS)
    read_at, moisture = readings[-1] if readings else (None, None)
    age = now - read_at if read_at is not None else None
    return {
        "mood": mood(moisture, age or 0),
        "moisture": moisture,
        "readAt": read_at,
        "wateredAt": watered_at(readings),
        "thirstyAt": thirsty_at(readings),
        "now": now,
        "history": buckets(readings),
        "sensor": dict(sensor) if sensor else None,
    }


def number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def parse_reading(body):
    def reject(constant):
        raise ValueError(constant)

    try:
        data = json.loads(body, parse_constant=reject)
        moisture = data["moisture"]
        sensor = {key: data[key] for key in ("voltage", "spread") if data.get(key) is not None}
    except (ValueError, KeyError, TypeError):
        return None
    if moisture is not None and not number(moisture, 0, 100):
        return None
    if not all(number(value, 0, 5) for value in sensor.values()):
        return None
    return moisture, sensor


class Handler(BaseHTTPRequestHandler):
    server_version = "plant"
    sys_version = ""

    def reply(self, status, body=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        self.reply(HTTPStatus.NOT_FOUND)


class PageHandler(Handler):
    def do_GET(self):
        if self.path == "/":
            page = PAGE.read_text().replace("{{name}}", html.escape(self.server.name))
            self.reply(HTTPStatus.OK, page.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            body = json.dumps(state(self.server.store, self.server.clock(), self.server.sensor)).encode()
            self.reply(HTTPStatus.OK, body)
        else:
            self.reply(HTTPStatus.NOT_FOUND)


def authorized(header, token):
    scheme, _, credentials = header.partition(" ")
    if scheme == "Bearer":
        secret = credentials
    elif scheme == "Basic":
        try:
            secret = base64.b64decode(credentials, validate=True).decode().partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            return False
    else:
        return False
    return hmac.compare_digest(secret.encode(), token.encode())


class IngestHandler(Handler):
    def do_GET(self):
        name = self.path.removeprefix("/firmware/")
        if name == self.path or not FIRMWARE_NAME.fullmatch(name):
            return self.reply(HTTPStatus.NOT_FOUND)
        if not authorized(self.headers.get("Authorization", ""), self.server.token):
            return self.reply(HTTPStatus.UNAUTHORIZED)
        path = self.server.firmware / name
        if not path.is_file():
            return self.reply(HTTPStatus.NOT_FOUND)
        self.reply(HTTPStatus.OK, path.read_bytes(), "application/octet-stream")

    def do_POST(self):
        if self.path != "/readings":
            return self.reply(HTTPStatus.NOT_FOUND)
        if not authorized(self.headers.get("Authorization", ""), self.server.token):
            return self.reply(HTTPStatus.UNAUTHORIZED)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            return self.reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        reading = parse_reading(self.rfile.read(length))
        if reading is None:
            return self.reply(HTTPStatus.BAD_REQUEST)
        moisture, sensor = reading
        now = self.server.clock()
        if moisture is not None:
            self.server.store.add(now, float(moisture))
        self.server.sensor.clear()
        self.server.sensor.update(at=now, **sensor)
        self.reply(HTTPStatus.NO_CONTENT)


def servers(store, token, ui_address, ingest_address, clock=time.time, firmware=Path("firmware"), name="Plant"):
    pair = ThreadingHTTPServer(ui_address, PageHandler), ThreadingHTTPServer(ingest_address, IngestHandler)
    sensor = {}
    for server in pair:
        server.store, server.token, server.clock, server.firmware, server.name = store, token, clock, firmware, name
        server.sensor = sensor
    return pair


def main():
    token = Path(os.environ["PLANT_TOKEN_FILE"]).read_text().strip()
    store = Store(os.environ.get("PLANT_DB", "plant.sqlite3"))
    ui, ingest = servers(
        store,
        token,
        ("127.0.0.1", int(os.environ.get("PLANT_UI_PORT", "8380"))),
        ("127.0.0.1", int(os.environ.get("PLANT_INGEST_PORT", "8381"))),
        firmware=Path(os.environ.get("PLANT_FIRMWARE_DIR", "firmware")),
        name=os.environ.get("PLANT_NAME", "Plant"),
    )
    threading.Thread(target=ingest.serve_forever, daemon=True).start()
    ui.serve_forever()


if __name__ == "__main__":
    main()
