"""Builds the phone agent bundle (phone/dist/bambu-agent) and, with --push, copies it to the
phone over adb (to /sdcard/Download/bambu-agent). Then, in Termux on the phone:

    bash /sdcard/Download/bambu-agent/setup.sh

python phone/make_agent.py --server http://192.168.31.222:1060 [--push] [--adb PATH]

The bundle's .env holds the printer's access code and serial (from this repo's .env), so
phone/dist/ is gitignored.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "phone" / "dist" / "bambu-agent"
# The server modules the agent reuses unchanged (pure Python + paho-mqtt + requests).
APP_FILES = ["tracker.py", "stages.py", "settings.py", "phone.py", "printer.py"]

SETUP = r"""#!/data/data/com.termux/files/usr/bin/bash
# Installs / updates the Bambu capture agent in Termux. Run: bash /sdcard/Download/bambu-agent/setup.sh
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/bambu-agent"
if [ ! -r /sdcard/DCIM ]; then
  echo "Termux cannot read the phone's storage yet: allow it in the prompt, then run this again."
  termux-setup-storage
  exit 1
fi
command -v python >/dev/null || pkg install -y python
python -c "import paho.mqtt, requests" 2>/dev/null || pip install --disable-pip-version-check -q paho-mqtt requests
mkdir -p "$DEST/app"
cp "$SRC/agent.py" "$SRC/start.sh" "$SRC/.env" "$DEST/"
cp "$SRC"/app/*.py "$DEST/app/"
chmod +x "$DEST/start.sh"
# Start with the phone (needs the Termux:Boot app, opened once).
mkdir -p "$HOME/.termux/boot"
printf '#!/data/data/com.termux/files/usr/bin/sh\nexec "%s/start.sh"\n' "$DEST" > "$HOME/.termux/boot/bambu-agent"
chmod +x "$HOME/.termux/boot/bambu-agent"
pkill -f "bambu-agent/agent.py" 2>/dev/null || true
nohup "$DEST/start.sh" >/dev/null 2>&1 &
sleep 4
echo "Agent started. Status: curl -s 127.0.0.1:8090/  Log: tail -f $DEST/agent.log"
curl -s 127.0.0.1:8090/ | head -c 400; echo
"""

START = r"""#!/data/data/com.termux/files/usr/bin/sh
# Keeps the agent running (restarts it if it stops) and keeps the CPU awake for it.
cd "$(dirname "$0")"
command -v termux-wake-lock >/dev/null && termux-wake-lock
while true; do
  python agent.py >> agent.log 2>&1
  tail -c 2000000 agent.log > agent.log.tmp && mv agent.log.tmp agent.log
  sleep 5
done
"""


def read_env(path):
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip("'\"")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True, help="how the phone reaches the server, e.g. http://192.168.31.222:1060")
    ap.add_argument("--push", action="store_true", help="copy the bundle to the phone with adb")
    ap.add_argument("--adb", default=os.getenv("ADB", "adb"))
    a = ap.parse_args()

    env = read_env(ROOT / ".env")
    missing = [k for k in ("PRINTER_SERIAL", "ACCESS_CODE") if not env.get(k)]
    if missing:
        sys.exit(f"{', '.join(missing)} missing from .env")
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "app").mkdir(parents=True)
    shutil.copy(ROOT / "phone" / "agent.py", OUT / "agent.py")
    for f in APP_FILES:
        shutil.copy(ROOT / "app" / f, OUT / "app" / f)
    lines = [f"SERVER_URL={a.server.rstrip('/')}",
             f"PRINTER_SERIAL={env['PRINTER_SERIAL']}",
             f"ACCESS_CODE={env['ACCESS_CODE']}",
             # optional: the server tells the agent the printer's current IP when it can
             f"PRINTER_IP={env.get('PRINTER_IP', '')}",
             "PHONE_URL=http://127.0.0.1:8080",
             "CAMERA_DIR=/sdcard/DCIM/OpenCamera",
             f"BATCH_SIZE={env.get('BATCH_SIZE', '20')}"]
    (OUT / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    (OUT / "setup.sh").write_text(SETUP, encoding="utf-8", newline="\n")
    (OUT / "start.sh").write_text(START, encoding="utf-8", newline="\n")
    print(f"Bundle: {OUT}")
    if a.push:
        subprocess.run([a.adb, "shell", "rm -rf /sdcard/Download/bambu-agent"], check=True)
        subprocess.run([a.adb, "push", str(OUT), "/sdcard/Download/"], check=True)
        print("On the phone, in Termux:  bash /sdcard/Download/bambu-agent/setup.sh")


if __name__ == "__main__":
    main()
