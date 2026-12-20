import argparse
import datetime
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import time
from pathlib import Path

PROJECT = Path(__file__).parent
FIRMWARE = PROJECT / ".esphome/build/plant-sensor/.pioenvs/plant-sensor/firmware.ota.bin"
KEYS = ("PLANT_HOST", "PLANT_SSH_KEY", "PLANT_APP_DIR", "PLANT_FIRMWARE_DIR", "PLANT_SERVICE")


def settings(path):
    values = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip()
    missing = [key for key in KEYS if not values.get(key)]
    if missing:
        sys.exit(f"{path} lacks {', '.join(missing)}; copy .env.example and fill it in")
    values["PLANT_SSH_KEY"] = str(Path(values["PLANT_SSH_KEY"]).expanduser())
    return values


def version(timestamp):
    return datetime.datetime.fromtimestamp(timestamp, datetime.UTC).strftime("%Y%m%d.%H%M")


def manifest(release, firmware):
    return {
        "name": "plant-sensor",
        "version": release,
        "builds": [
            {
                "chipFamily": "ESP32",
                "ota": {"path": "firmware.ota.bin", "md5": hashlib.md5(firmware).hexdigest()},
            }
        ],
    }


def ssh(config, command, data=b""):
    target = ["ssh", "-i", config["PLANT_SSH_KEY"], "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes"]
    subprocess.run([*target, config["PLANT_HOST"], command], input=data, check=True)


def upload(config, name, data):
    folder = config["PLANT_FIRMWARE_DIR"]
    ssh(config, f"mkdir -p {folder} && cat > {folder}/.{name}.tmp && mv {folder}/.{name}.tmp {folder}/{name}", data)


def firmware(config):
    release = version(time.time())
    esphome = PROJECT / ".venv/bin/esphome"
    subprocess.run([str(esphome), "-s", "version", release, "compile", "plant.yaml"], cwd=PROJECT, check=True)
    binary = FIRMWARE.read_bytes()
    upload(config, "firmware.ota.bin", binary)
    upload(config, "manifest.json", json.dumps(manifest(release, binary)).encode())
    print(f"released firmware {release}", file=sys.stderr)


def server(config):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.add(PROJECT / "server/plant.py", "plant.py")
        archive.add(PROJECT / "server/static", "static")
    app, service = config["PLANT_APP_DIR"], config["PLANT_SERVICE"]
    ssh(config, f"mkdir -p {app} && tar xzf - -C {app} && sudo systemctl restart {service} && systemctl is-active {service}", buffer.getvalue())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("target", choices=["firmware", "server"])
    target = parser.parse_args().target
    config = settings(PROJECT / ".env")
    {"firmware": firmware, "server": server}[target](config)


if __name__ == "__main__":
    main()
