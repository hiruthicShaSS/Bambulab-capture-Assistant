"""Runs timelapse.py for a job in a subprocess and tracks its progress."""
import logging
import re
import subprocess
import sys
import threading
import time

from .tracker import ENDED
from pathlib import Path

log = logging.getLogger("render")
SCRIPT = Path(__file__).with_name("timelapse.py")


def ordered_images(tracker, job):
    img_dir = tracker.job_dir(job["id"]) / "images"
    rows = []
    for name, meta in job["files"].items():
        p = img_dir / name
        if meta.get("uploaded") and p.exists():
            rows.append((name, meta.get("layer"), p))
    # file names are capture timestamps, so name order is time order
    rows.sort(key=lambda r: r[0])
    return [(layer, p) for _, layer, p in rows]


def render_options(settings):
    return {k: settings[k] for k in ("render_stabilize", "render_roi", "render_fps", "render_width",
                                     "render_hold_last", "samples_per_layer")}


def start_render(tracker, job):
    with tracker.lock:
        if job["render"].get("status") == "running":
            return False
        images = ordered_images(tracker, job)
        if not images:
            job["render"] = {"status": "error", "message": "no photos uploaded yet"}
            tracker._mark(job)
            return False
        opts = render_options(tracker.settings)
        job["render"] = {"status": "running", "progress": 0.0, "message": "starting",
                         "started_at": time.time(), "image_count": len(images), "options": opts}
        tracker._mark(job)
    threading.Thread(target=_run, args=(tracker, job, images, opts), daemon=True).start()
    return True


def render_is_current(tracker, job):
    r = job["render"]
    out = tracker.job_dir(job["id"]) / "final.mp4"
    return (r.get("status") == "done" and out.exists()
            and r.get("image_count") == len(ordered_images(tracker, job))
            and r.get("options") == render_options(tracker.settings))


def _run(tracker, job, images, opts):
    d = tracker.job_dir(job["id"])
    lst = d / "render_list.txt"
    lst.write_text("".join(f"{'-' if l is None else l}\t{p}\n" for l, p in images))
    out = d / "final.mp4"
    tmp_out = d / "final.partial.mp4"
    cmd = [sys.executable, "-u", str(SCRIPT), "--list", str(lst), "-o", str(tmp_out),
           "--stabilize", opts["render_stabilize"], "--roi", opts["render_roi"],
           "--fps", str(opts["render_fps"]), "--width", str(opts["render_width"]),
           "--hold-last", str(opts["render_hold_last"])]
    log.info("Render: %s", " ".join(cmd))
    tail = []
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in proc.stdout:
            line = line.rstrip()
            tail = (tail + [line])[-15:]
            m = re.match(r"PROGRESS ([\d.]+) (.*)", line)
            with tracker.lock:
                if m:
                    job["render"]["progress"] = float(m.group(1))
                    job["render"]["message"] = m.group(2)
                    tracker._mark(job)
        code = proc.wait()
        with tracker.lock:
            if code == 0 and tmp_out.exists():
                tmp_out.replace(out)
                job["render"].update(status="done", progress=1.0, message="done",
                                     finished_at=time.time(), size=out.stat().st_size)
                cleanup = tracker.settings["delete_after_render"] and job["status"] in ENDED
            else:
                cleanup = False
            if code != 0 or not out.exists():
                job["render"].update(status="error", message="\n".join(tail[-6:]) or f"exit {code}")
            tracker._mark(job)
        if cleanup:
            try:
                tracker.cleanup_phone(job)
            except Exception as ex:
                log.exception("phone cleanup after render failed")
                tracker.event(f"Phone cleanup failed: {ex}", "warn", job)
    except Exception as ex:
        log.exception("render failed")
        with tracker.lock:
            job["render"].update(status="error", message=str(ex))
            tracker._mark(job)
