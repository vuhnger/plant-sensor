import datetime
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).parent
FIRMWARE = PROJECT / ".esphome/build/plant-sensor/.pioenvs/plant-sensor/firmware.ota.bin"
HOST = "victor@private-droplet"
KEY = Path.home() / ".ssh/id_ed25519_plant_deploy"
REMOTE_DIR = ".local/share/plant/firmware"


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


def upload(name, data):
    command = f"mkdir -p {REMOTE_DIR} && cat > {REMOTE_DIR}/.{name}.tmp && mv {REMOTE_DIR}/.{name}.tmp {REMOTE_DIR}/{name}"
    ssh = ["ssh", "-i", str(KEY), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", HOST, command]
    subprocess.run(ssh, input=data, check=True)


def main():
    release = version(time.time())
    esphome = PROJECT / ".venv/bin/esphome"
    subprocess.run([str(esphome), "-s", "version", release, "compile", "plant.yaml"], cwd=PROJECT, check=True)
    firmware = FIRMWARE.read_bytes()
    upload("firmware.ota.bin", firmware)
    upload("manifest.json", json.dumps(manifest(release, firmware)).encode())
    print(f"released {release}", file=sys.stderr)


if __name__ == "__main__":
    main()
