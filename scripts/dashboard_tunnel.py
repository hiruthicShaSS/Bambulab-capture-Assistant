#!/usr/bin/env python3
"""Open an ngrok tunnel on a remote host to the timelapse dashboard and print the link.

    python scripts/dashboard_tunnel.py --remote user@your-server

Runs ngrok on the remote host over SSH, prints the public https link, and keeps the tunnel open
until you press Ctrl+C (or close the window); then ngrok on the remote host is stopped too.

Security note: The dashboard has no built-in authentication. Anyone with the ngrok URL can view
the camera feed, change settings, or delete jobs. Close the tunnel when finished or protect it
with ngrok authentication/access controls.

Options: --remote (or DASHBOARD_TUNNEL_REMOTE env var), --port (default: found from Docker, else 1060),
--open (open the link in your browser).
"""
import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path


def _load_dotenv():
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            os.environ.setdefault(k, v)


_load_dotenv()

DEFAULT_REMOTE = os.getenv("DASHBOARD_TUNNEL_REMOTE", "")
DEFAULT_PORT = int(os.getenv("DASHBOARD_TUNNEL_PORT", "1060"))
CONTAINER_PORT = 8000  # the dashboard's port inside its container


def ssh_bin():
    ssh = shutil.which("ssh")
    if not ssh:
        raise RuntimeError("`ssh` not found on PATH.")
    return ssh


def detect_port(remote):
    """Host port Docker publishes for the dashboard container on the remote host."""
    try:
        r = subprocess.run(
            [ssh_bin(), "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", remote,
             "docker ps --filter name=bambu --format '{{.Ports}}'"],
            capture_output=True, text=True, timeout=20)
        m = re.search(rf":(\d+)->{CONTAINER_PORT}/tcp", r.stdout)
        if m:
            return int(m.group(1))
        if r.returncode != 0 and r.stderr.strip():
            print(f"warning: could not ask Docker for the port: {r.stderr.strip()}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"warning: could not ask Docker for the port: {exc}", file=sys.stderr)
    return DEFAULT_PORT


def remote_command(remote, port, ngrok):
    """SSH command running ngrok on `remote`; ngrok is killed when our stdin closes
    (script exit, Ctrl+C or a dropped connection), so no tunnel is left behind."""
    ngrok_cmd = " ".join(shlex.quote(a) for a in
                         [ngrok, "http", f"127.0.0.1:{port}", "--log=stdout", "--log-format=json"])
    script = (
        'export PATH="$PATH:/usr/local/bin:/snap/bin:$HOME/.local/bin"; '
        f'command -v {shlex.quote(ngrok)} >/dev/null 2>&1 || '
        '{ echo "ngrok is not installed on $(hostname)" >&2; exit 127; }; '
        'exec 3<&0; '  # keep SSH stdin: background jobs get /dev/null as stdin
        f'{ngrok_cmd} </dev/null & NGROK_PID=$!; '
        'trap \'kill "$NGROK_PID" 2>/dev/null\' EXIT INT TERM HUP; '
        '(cat <&3 >/dev/null 2>&1; kill "$NGROK_PID" 2>/dev/null) & WATCHER=$!; '
        'wait "$NGROK_PID"; RC=$?; kill "$WATCHER" 2>/dev/null; exit "$RC"'
    )
    return [ssh_bin(), "-T", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            remote, script]


def start_tunnel(cmd, timeout=25.0):
    kw = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
          "text": True, "bufsize": 1}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # Ctrl+C goes to us only
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, **kw)

    url, errors, ready = [], [], threading.Event()

    def drain():
        for raw in p.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                errors.append(line)
                continue
            err = e.get("err")
            if err and err != "<nil>":
                errors.append(f"{e.get('msg', '')} {err}".strip())
            u = e.get("url")
            if isinstance(u, str) and u.startswith("https://") and not url:
                url.append(u)
                ready.set()

    threading.Thread(target=drain, daemon=True).start()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready.wait(0.3):
            return p, url[0]
        if p.poll() is not None:
            break
    stop_tunnel(p)
    raise RuntimeError("ngrok did not open a tunnel:\n  " + "\n  ".join(errors[-6:] or ["(no output)"]))


def stop_tunnel(p):
    if p.poll() is not None:
        return
    try:
        p.stdin.close()  # tells the remote watcher to stop ngrok
    except OSError:
        pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()


def main():
    ap = argparse.ArgumentParser(description="Open an ngrok tunnel to the timelapse dashboard over SSH")
    ap.add_argument("--remote", default=DEFAULT_REMOTE,
                    help="SSH target (e.g. user@your-server), or set DASHBOARD_TUNNEL_REMOTE")
    ap.add_argument("--port", type=int, help="dashboard port on the host (default: from Docker)")
    ap.add_argument("--open", action="store_true", help="open the link in your browser")
    ap.add_argument("--ngrok", default="ngrok", help=argparse.SUPPRESS)  # for testing
    args = ap.parse_args()
    if not args.remote:
        ap.error("--remote is required (or set DASHBOARD_TUNNEL_REMOTE)")

    port = args.port or detect_port(args.remote)
    print(f"Starting ngrok on {args.remote} for port {port}...", flush=True)
    p, url = start_tunnel(remote_command(args.remote, port, args.ngrok))

    stop = threading.Event()
    for sig in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), lambda *_: stop.set())
    try:
        print(f"\nDashboard: {url}\n\nPress Ctrl+C to close the tunnel.", flush=True)
        if args.open:
            webbrowser.open(url)
        while not stop.is_set():
            if p.poll() is not None:
                print(f"The tunnel closed by itself (exit code {p.returncode}).", file=sys.stderr)
                return 1
            stop.wait(0.5)
    finally:
        stop_tunnel(p)
        print("Tunnel closed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
