"""Opens an ngrok tunnel to the dashboard and prints the public link.

    python3 tunnel.py                    start (or reuse) the tunnel and print its link
    python3 tunnel.py --auth me:longpass  same, but the link asks for a username and password
    python3 tunnel.py status             print the link if the tunnel is open
    python3 tunnel.py stop               close it

From the laptop:
    ssh user@your-server "python3 services/bambulab-capture-assistant/tunnel.py --auth me:longpass"

The dashboard has no login of its own: anyone with the link could change settings or delete
jobs, so use --auth (or the TUNNEL_AUTH environment variable). ngrok wants a password of
8 or more characters. The tunnel keeps running after the script (and the ssh session) exits.
Only the Python standard library is used.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / ".tunnel"
LOG = STATE / "ngrok.log"
PIDFILE = STATE / "ngrok.pid"


def pid():
    try:
        return int(PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return None


def running():
    p = pid()
    if not p:
        return False
    cmdline = Path(f"/proc/{p}/cmdline")
    if cmdline.exists():  # Linux: make sure the pid still belongs to ngrok, not a reused pid
        return b"ngrok" in cmdline.read_bytes()
    try:
        os.kill(p, 0)
        return True
    except OSError:
        return False


def link():
    try:
        lines = LOG.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            url = json.loads(line).get("url", "")
        except ValueError:
            continue
        if url.startswith("https://"):
            return url
    return None


def dashboard_up(port):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).close()
        return True
    except OSError:
        return False


def start(args):
    if running() and link():
        print(f"Tunnel already open: {link()}")
        return 0
    if not dashboard_up(args.port):
        print(f"The dashboard is not answering on port {args.port}; start it first "
              "(docker-compose up -d).", file=sys.stderr)
        return 1
    ngrok = os.environ.get("NGROK_BIN") or shutil.which("ngrok")
    if not ngrok:
        print("ngrok is not installed (https://ngrok.com/download).", file=sys.stderr)
        return 1

    cmd = [ngrok, "http", str(args.port), "--log", "stdout", "--log-format", "json"]
    if args.auth:
        user, sep, password = args.auth.partition(":")
        if not sep or not user or len(password) < 8:
            print("--auth must be user:password, with a password of 8 or more characters "
                  "(ngrok's rule).", file=sys.stderr)
            return 2
        cmd += ["--basic-auth", args.auth]
    else:
        print("Warning: no --auth given, so anyone with the link can use the dashboard.",
              file=sys.stderr)

    STATE.mkdir(exist_ok=True)
    with open(LOG, "wb") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)  # survives the ssh session closing
    PIDFILE.write_text(str(proc.pid))

    deadline = time.time() + args.wait
    while time.time() < deadline:
        url = link()
        if url:
            print(f"Dashboard: {url}")
            return 0
        if proc.poll() is not None:
            break
        time.sleep(0.5)

    print(f"ngrok did not start. End of its log ({LOG}):", file=sys.stderr)
    for line in LOG.read_text(errors="replace").splitlines()[-5:]:
        try:
            line = json.loads(line).get("err") or json.loads(line).get("msg") or line
        except ValueError:
            pass
        print("  " + str(line), file=sys.stderr)
    if proc.poll() is None:
        proc.terminate()
    PIDFILE.unlink(missing_ok=True)
    return 1


def stop(_args):
    if running():
        os.kill(pid(), signal.SIGTERM)
        print("Tunnel closed.")
    else:
        print("No tunnel running.")
    PIDFILE.unlink(missing_ok=True)
    return 0


def status(_args):
    if running() and link():
        print(link())
        return 0
    print("No tunnel running.")
    return 1


def main():
    ap = argparse.ArgumentParser(description="ngrok link to the timelapse dashboard")
    ap.add_argument("action", nargs="?", default="start", choices=["start", "stop", "status"])
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 1060)),
                    help="dashboard port on this machine (default 1060)")
    ap.add_argument("--auth", default=os.environ.get("TUNNEL_AUTH", ""),
                    help="user:password the link asks for (password 8+ characters)")
    ap.add_argument("--wait", type=float, default=15, help="seconds to wait for ngrok")
    args = ap.parse_args()
    return {"start": start, "stop": stop, "status": status}[args.action](args)


if __name__ == "__main__":
    sys.exit(main())
