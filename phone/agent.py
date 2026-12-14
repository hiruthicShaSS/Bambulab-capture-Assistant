"""Standalone capture agent: runs on the phone (Termux) and keeps shooting when the server is down.

It runs the server's own capture logic (app/tracker.py) against the printer, so a print is
photographed layer by layer whether or not the server is reachable:

  printer MQTT  ->  this agent  ->  MacroDroid on the same phone (127.0.0.1:8080/capture)
                                    <- ack: which photo it saved (to 127.0.0.1:8090)

Every SYNC_EVERY seconds it checks in with the server (POST /api/agent/sync) with its jobs,
layers and the phone's health. While those check-ins arrive, the server takes no photos itself
and only collects. Photos go to the server straight from the camera folder
(POST /api/phone/batch?job=<server job>) in batches; while the server is down they wait on
the phone, and the backlog goes up as soon as it answers again, including prints that started
and ended while it was down.

Run:  python agent.py      (config in .env next to this file; see PHONE_SETUP.md)
"""
import json
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent if (HERE.parent / "app").is_dir() else HERE))

import requests  # noqa: E402

from app.phone import Phone  # noqa: E402
from app.printer import Printer  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.tracker import ENDED, Tracker, safe_name  # noqa: E402

log = logging.getLogger("agent")

VERSION = "1"
PORT = int(os.getenv("AGENT_PORT", "8090"))
SERVER = os.getenv("SERVER_URL", "").rstrip("/")
CAMERA_DIR = Path(os.getenv("CAMERA_DIR", "/sdcard/DCIM/OpenCamera"))
DATA_DIR = Path(os.getenv("AGENT_DATA", str(HERE / "data")))
SYNC_EVERY = 10       # seconds between check-ins
RETRY_OFFLINE = 30    # seconds to wait after the server did not answer
CHUNK = 5             # photos per upload request
KEEP_ENDED = 3 * 86400  # ended jobs are still reported for this long (until fully uploaded)


class AgentTracker(Tracker):
    """The server's Tracker, except that 'ask the phone for a batch' becomes 'send the photos
    from the camera folder to the server ourselves'."""

    def __init__(self, data_dir, settings, phone):
        super().__init__(data_dir, settings, phone)
        self.server_ok = None
        self.server_error = None
        self.offline_until = 0.0
        self.printer_ip_hint = None
        self.server_ids = {}  # our job id -> server job id
        self._io = threading.Lock()

    # ---------------------------------------------------------------- server link

    def _job_report(self, job):
        keys = ("id", "key", "name", "file", "started_at", "ended_at", "status", "total_layers",
                "last_layer", "capture_count", "final_upload_done")
        r = {k: job.get(k) for k in keys}
        r["layers"] = {n: {"state": L["state"], "attempts": L["attempts"], "captured_at": L["captured_at"]}
                       for n, L in job["layers"].items()}
        r["files"] = {f: {"layer": m["layer"], "sample": m.get("sample", 0), "acked_at": m.get("acked_at")}
                      for f, m in job["files"].items()}
        return r

    def _reportable(self):
        now = time.time()
        return [j for j in self.jobs.values()
                if j["status"] not in ENDED or not j.get("final_upload_done")
                or now - (j.get("ended_at") or now) < 600]

    def sync(self):
        """Check in with the server. True when it answered."""
        if not SERVER:
            return False
        with self.lock:
            body = {"agent": {"version": VERSION, "printer": {k: self.printer.get(k) for k in
                                                               ("connected", "gcode_state", "layer")},
                              "server_error": self.server_error},
                    "device": self.device,
                    "jobs": [self._job_report(j) for j in self._reportable()]}
        try:
            r = requests.post(f"{SERVER}/api/agent/sync", json=body, timeout=(4, 20))
            r.raise_for_status()
            ans = r.json()
        except Exception as ex:
            self._offline(ex)
            return False
        with self.lock:
            if not self.server_ok:
                self.event("Server reachable")
            self.server_ok, self.server_error = True, None
            self.printer_ip_hint = ans.get("printer_ip") or self.printer_ip_hint
            for aid, info in (ans.get("jobs") or {}).items():
                job = self.jobs.get(aid)
                if not job:
                    continue
                self.server_ids[aid] = info["job"]
                have = set(info.get("have") or [])
                changed = False
                for f, m in job["files"].items():
                    if f in have and not m["uploaded"]:
                        m["uploaded"] = True
                        job["uploaded_count"] += 1
                        changed = True
                if changed:
                    self._mark(job)
        return True

    def _offline(self, ex):
        with self.lock:
            msg = f"{type(ex).__name__}: {str(ex)[:120]}"
            if self.server_ok is not False:
                self.event(f"Server not reachable ({msg}); photos stay on the phone", "warn")
            self.server_ok, self.server_error = False, msg
            self.offline_until = time.time() + RETRY_OFFLINE

    def request_batch(self, job, reason="batch size"):
        """Send this job's photos that the server does not have yet."""
        if time.time() < self.offline_until or not self._io.acquire(blocking=False):
            return None
        try:
            if not self.sync():
                return None
            sid = self.server_ids.get(job["id"])
            if not sid:
                self.offline_until = time.time() + 5
                return None
            with self.lock:
                files = sorted(f for f, m in job["files"].items() if not m["uploaded"])
            sent = 0
            for i in range(0, len(files), CHUNK):
                part = files[i:i + CHUNK]
                handles, lost = [], []
                for f in part:
                    p = CAMERA_DIR / f
                    if p.exists():
                        handles.append(("files", (f, open(p, "rb"), "image/jpeg")))
                    else:
                        lost.append(f)
                try:
                    if handles:
                        r = requests.post(f"{SERVER}/api/phone/batch", params={"job": sid},
                                          files=handles, timeout=(4, 120))
                        r.raise_for_status()
                except Exception as ex:
                    self._offline(ex)
                    return None
                finally:
                    for _, (_, fh, _) in handles:
                        fh.close()
                with self.lock:
                    for f in part:
                        m = job["files"][f]
                        if not m["uploaded"]:
                            m["uploaded"] = True
                            m["lost"] = f in lost  # deleted from the phone before it could go up
                            job["uploaded_count"] += 1
                            if m["layer"] is not None:
                                self._layer(job, m["layer"])["state"] = "uploaded"
                    self._mark(job)
                sent += len(part) - len(lost)
                if lost:
                    log.warning("%d photos no longer on the phone: %s", len(lost), ", ".join(lost))
            if sent:
                self.event(f"Sent {sent} photos to the server ({reason})", job=job)
            self.sync()  # tell the server they are all in (final_upload_done follows from tick)
            return True
        finally:
            self._io.release()

    def tick(self):
        super().tick()
        # Fully uploaded and long over: stop reporting (the server has everything).
        now = time.time()
        with self.lock:
            for jid in [j["id"] for j in self.jobs.values()
                        if j["status"] in ENDED and j.get("final_upload_done")
                        and now - (j.get("ended_at") or now) > KEEP_ENDED]:
                self.jobs.pop(jid, None)


def link_loop(tracker, printer=None, stop=None):
    """Check in with the server every SYNC_EVERY seconds and send any backlog."""
    while not (stop and stop.is_set()):
        time.sleep(SYNC_EVERY)
        if time.time() < tracker.offline_until:
            continue
        if not tracker.sync():
            continue
        hint = tracker.printer_ip_hint
        if hint and hint != saved_printer_ip():
            save_printer_ip(hint)  # remembered for a restart while the server is down
        if printer and hint and hint != printer.ip and not tracker.printer.get("connected"):
            log.info("Printer IP from the server: %s", hint)
            printer.ip = hint
        # a backlog smaller than a batch (e.g. after an outage) goes up too, between layers
        with tracker.lock:
            jobs = [j for j in tracker.jobs.values()
                    if any(not m["uploaded"] for m in j["files"].values())]
        for j in jobs:
            if time.time() - (j.get("last_shot_at") or 0) > 20 or j["status"] in ENDED:
                tracker.request_batch(j, "backlog")


def saved_printer_ip():
    try:
        return (DATA_DIR / "printer_ip").read_text().strip() or None
    except OSError:
        return None


def save_printer_ip(ip):
    try:
        (DATA_DIR / "printer_ip").write_text(ip)
    except OSError as ex:
        log.warning("Could not save the printer IP: %s", ex)


def make_handler(tracker):
    class Handler(BaseHTTPRequestHandler):
        def _q(self):
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
            return u.path.rstrip("/"), q

        def _send(self, obj, code=200):
            body = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            self.do_GET()

        def do_GET(self):
            path, q = self._q()

            def clean(v):
                # MacroDroid leaves unknown magic text like "[lv=layer]" or empty strings in place
                return None if v is None or v.strip() == "" or "[" in v or "{" in v else v.strip()

            if path == "/api/phone/ack":
                layer, file, job, sample = (clean(q.get(k)) for k in ("layer", "file", "job", "sample"))
                try:
                    layer = int(float(layer)) if layer else None
                except ValueError:
                    layer = None
                return self._send(tracker.on_ack(layer=layer, file=file and safe_name(file),
                                                 job_id=job, sample=sample))
            if path == "/api/phone/status":
                tracker.on_phone_status(q)
                return self._send({"ok": True})
            if path in ("", "/api/state"):
                with tracker.lock:
                    job = tracker.active_job() or tracker.latest_job()
                    return self._send({
                        "agent": VERSION, "server": SERVER, "server_ok": tracker.server_ok,
                        "server_error": tracker.server_error, "printer": tracker.printer,
                        "device": tracker.device, "job": tracker.summary(job) if job else None,
                        "events": tracker.events[-15:]})
            self._send({"ok": False, "error": "not found"}, 404)

        def log_message(self, *a):
            pass

    return Handler


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    settings = Settings(DATA_DIR / "settings.json")
    # The agent talks to MacroDroid on the same phone, and MacroDroid answers to the agent.
    settings.values.update(
        phone_url=os.getenv("PHONE_URL", "http://127.0.0.1:8080").rstrip("/"),
        public_url=f"http://127.0.0.1:{PORT}",
        auto_render=0, failure_detection=0, delete_after_render=0, capture_driver="server")
    settings.meta["acks_seen_at"] = time.time()  # the macro always acks
    tracker = AgentTracker(DATA_DIR, settings, Phone(settings))

    serial, code = os.getenv("PRINTER_SERIAL"), os.getenv("ACCESS_CODE")
    if not (serial and code):
        sys.exit("PRINTER_SERIAL and ACCESS_CODE must be set in .env")
    # The printer's address can change (DHCP): ask the server first, then the last address the
    # server gave, then .env.
    if SERVER:
        tracker.sync()
    ip = tracker.printer_ip_hint or saved_printer_ip() or os.getenv("PRINTER_IP")
    if not ip:
        sys.exit("PRINTER_IP is not set and the server could not tell it")
    printer = Printer(ip, serial, code, tracker, port=int(os.getenv("MQTT_PORT", "8883")))
    tracker.printer_control = printer
    printer.start()
    threading.Thread(target=tracker.run, daemon=True, name="tracker").start()

    threading.Thread(target=link_loop, args=(tracker, printer), daemon=True, name="link").start()

    log.info("Agent %s: printer %s, server %s, camera folder %s, listening on 127.0.0.1:%d",
             VERSION, ip, SERVER or "(none)", CAMERA_DIR, PORT)
    ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(tracker)).serve_forever()


if __name__ == "__main__":
    main()
