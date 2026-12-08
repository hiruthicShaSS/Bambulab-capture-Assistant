"""Stands in for the phone + MacroDroid macro, for local testing.

  /capture?layer=&job=&sample=  -> "takes" the next photo from SOURCE_DIR, then acks to the server
  /upload?job=&batch=&files=    -> tars the listed photos (or all new ones) and POSTs them to the server
  /status                       -> reports battery, storage, etc. to /api/phone/status

python sim/fake_phone.py <source photo dir> --server http://127.0.0.1:8000 [--port 8099] [--drop 0.15]
"""
import argparse
import io
import random
import shutil
import tarfile
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

ap = argparse.ArgumentParser()
ap.add_argument("source")
ap.add_argument("--server", default="http://127.0.0.1:8000")
ap.add_argument("--port", type=int, default=8099)
ap.add_argument("--drop", type=float, default=0.15, help="chance a shutter press saves nothing")
ap.add_argument("--no-ack", action="store_true", help="behave like the old macro (no acks)")
args = ap.parse_args()

SOURCE = sorted(p for p in Path(args.source).iterdir() if p.suffix.lower() in (".jpg", ".jpeg"))
CAMERA = Path(tempfile.mkdtemp(prefix="fakephone_"))  # like DCIM/OpenCamera
state = {"next": 0, "marker": 0.0}
lock = threading.Lock()


def take_photo():
    with lock:
        if random.random() < args.drop:
            return None
        src = SOURCE[state["next"] % len(SOURCE)]
        state["next"] += 1
        name = time.strftime("IMG_%Y%m%d_%H%M%S") + f"_{state['next']:04d}.jpg"
        shutil.copy(src, CAMERA / name)
        return name


def newest():
    files = sorted(CAMERA.glob("IMG_*.jpg"), key=lambda p: p.stat().st_mtime)
    return files[-1].name if files else ""


def capture(q):
    time.sleep(0.4)  # shutter + save
    take_photo()
    if args.no_ack:
        return
    time.sleep(0.3)
    requests.get(f"{args.server}/api/phone/ack", params={
        "layer": q.get("layer", [""])[0], "job": q.get("job", [""])[0],
        "sample": q.get("sample", [""])[0], "file": newest()}, timeout=5)


def upload(q):
    files = [f for f in q.get("files", [""])[0].split(",") if f]
    if not files:
        files = [p.name for p in CAMERA.glob("IMG_*.jpg") if p.stat().st_mtime > state["marker"]]
    state["marker"] = time.time()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for f in files:
            if (CAMERA / f).exists():
                t.add(CAMERA / f, arcname=f)
    time.sleep(1)
    r = requests.post(f"{args.server}/api/phone/batch",
                      params={"job": q.get("job", [""])[0], "batch": q.get("batch", [""])[0]},
                      data=buf.getvalue(), headers={"Content-Type": "application/x-tar"}, timeout=60)
    print("upload", len(files), "->", r.status_code, r.text[:100])


def delete(q):
    files = [f for f in q.get("files", [""])[0].split(",") if f.startswith("IMG_")]
    d = 0
    for f in files:
        if (CAMERA / f).exists():
            (CAMERA / f).unlink()
            d += 1
    requests.get(f"{args.server}/api/phone/deleted", params={
        "job": q.get("job", [""])[0], "batch": q.get("batch", [""])[0], "result": f"{d} 0"}, timeout=5)


def status(q):
    # like the macro: sysfs-style values from the shell script + MacroDroid magic text
    n = len(list(CAMERA.glob("IMG_*.jpg")))
    requests.get(f"{args.server}/api/phone/status", params={
        "bat": 76, "st": "Charging", "bt": 341, "ct": 47200, "tot": 236000000, "free": 61000000,
        "n": n, "up": 200000.5, "mbat": "[battery]", "mbt": "[battery_temp]", "mpow": "[power]",
        "front": "1"}, timeout=5)


def alert(q):
    print("ALERT:", q.get("msg", [""])[0])


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query, keep_blank_values=True)
        fn = {"/capture": capture, "/upload": upload, "/delete": delete, "/alert": alert,
              "/status": status}.get(u.path)
        if not fn:
            self.send_response(404)
            self.end_headers()
            return
        threading.Thread(target=fn, args=(q,), daemon=True).start()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, *a):
        pass


print(f"fake phone on :{args.port}, camera folder {CAMERA}")
ThreadingHTTPServer(("127.0.0.1", args.port), H).serve_forever()
