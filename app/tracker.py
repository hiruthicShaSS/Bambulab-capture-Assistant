"""Print-job state machine.

Printer reports (MQTT) -> layer changes -> capture requests to the phone.
Phone acks (which file it just saved) -> layer marked captured.
Enough captured photos waiting -> ask the phone for a batch upload (tar/zip).
Missing ack for the newest finished layer -> re-send the capture right away.
"""
import json
import logging
import re
import shutil
import threading
import time
from pathlib import Path

from .stages import parse_int, resolve_printer_status

log = logging.getLogger("tracker")

ACTIVE_STATES = {"PREPARE", "RUNNING", "PAUSE", "SLICING"}
END_STATES = {"FINISH": "finished", "FAILED": "failed"}
ENDED = {"finished", "failed", "cancelled", "stopped"}

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


PHOTO_TIME = re.compile(r"(20\d{6})[_-]?(\d{6})")


def photo_time(name: str):
    """Capture time from camera file names like IMG_20261205_181601.jpg (phone local time)."""
    m = PHOTO_TIME.search(name or "")
    if not m:
        return None
    try:
        return time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
    except ValueError:
        return None


def safe_name(name: str) -> str:
    name = Path(name.replace("\\", "/")).name
    return SAFE_NAME.sub("_", name)[:120]


def _norm_name(name: str | None) -> str:
    """Normalize print name so power-loss recovery names (which may add .3mf/.gcode) match."""
    s = Path(str(name or "").replace("\\", "/")).name.strip().lower()
    for ext in (".gcode.3mf", ".3mf", ".gcode"):
        if s.endswith(ext):
            s = s[: -len(ext)]
    return re.sub(r"\s+", " ", s).strip()


class Tracker:
    def __init__(self, data_dir: Path, settings, phone):
        self.data_dir = data_dir
        self.jobs_dir = data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.settings = settings
        self.phone = phone
        self.lock = threading.RLock()
        self.jobs: dict[str, dict] = {}
        self.dirty: set[str] = set()
        self.queue: list[dict] = []  # pending shutter presses
        self.next_shot_at = 0.0
        self.printer = {
            "connected": False, "gcode_state": None, "layer": None, "total_layers": None,
            "percent": None, "remaining_min": None, "name": None, "file": None,
            "task_id": None, "last_report": None, "error": None,
            "nozzle_temp": None, "nozzle_target": None, "bed_temp": None, "bed_target": None,
            "chamber_temp": None,
            "wifi_signal": None, "speed_level": None, "fan": None, "print_error": None, "hms": [],
            "stg_cur": None, "stg": [], "prepare_percent": None,
            "mc_print_stage": None, "mc_print_sub_stage": None,
            "ams_status": None, "upgrade_state": None,
            "stage_history": [],
        }
        self.printer["status"] = resolve_printer_status(self.printer)
        self._last_status_key = None
        self.device = {}  # phone health from its last /api/phone/status report
        self._last_status_ask = 0.0
        self.phone_status = {"ok": None, "last_ok": None, "last_error": None, "last_error_at": None}
        self.events: list[dict] = []  # recent activity, newest last
        self.agent = {"seen_at": 0.0, "info": {}}  # the phone's standalone capture agent
        self.started = time.time()
        self.monitor = None  # FailureMonitor, set by main
        self.health = None   # HealthWatch, set by main
        self.printer_control = None  # Printer, set by main (for pause)
        self._load()
        self._stop = threading.Event()

    # ------------------------------------------------------------------ persistence

    def _load(self):
        for f in sorted(self.jobs_dir.glob("*/job.json")):
            try:
                job = json.loads(f.read_text())
                job.setdefault("render", {"status": "idle"})
                if job["render"].get("status") == "running":
                    job["render"].update(status="error", message="server restarted during render")
                self.jobs[job["id"]] = job
            except Exception:
                log.exception("Could not load %s", f)

    def job_dir(self, job_id):
        return self.jobs_dir / job_id

    def _mark(self, job):
        self.dirty.add(job["id"])

    def _flush(self):
        with self.lock:
            ids, self.dirty = self.dirty, set()
            snaps = {i: json.dumps(self.jobs[i], indent=1) for i in ids if i in self.jobs}
        for i, text in snaps.items():
            d = self.job_dir(i)
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / "job.json.tmp"
            tmp.write_text(text)
            tmp.replace(d / "job.json")

    def event(self, msg, level="info", job=None):
        getattr(log, "warning" if level == "warn" else level)(msg)
        self.events.append({"t": time.time(), "msg": msg, "level": level, "job": job and job["id"]})
        del self.events[:-200]

    def set_issue(self, job, kind, active, level="warning", title="", desc="", key=None):
        """Raise (active) or clear a print issue shown on the dashboard (job["issues"]).
        Returns True only when it was newly raised, so callers notify once."""
        iid = f"{kind}:{key}" if key else kind
        with self.lock:
            issues = job.setdefault("issues", {})
            cur = issues.get(iid)
            if active:
                if cur and cur.get("active"):
                    cur.update(title=title, desc=desc)  # keep the numbers fresh
                    return False
                issues[iid] = {"id": iid, "kind": kind, "level": level, "title": title, "desc": desc,
                               "layer": self.printer.get("layer"), "at": time.time(), "active": True,
                               "count": (cur or {}).get("count", 0) + 1}
                self._mark(job)
                self.event(f"{title}: {desc}", "error" if level == "error" else "warn", job)
                return True
            if cur and cur.get("active"):
                cur["active"] = False
                cur["cleared_at"] = time.time()
                self._mark(job)
                self.event(f"Cleared: {cur['title']}", "info", job)
            return False

    # ------------------------------------------------------------------ jobs

    def active_job(self):
        for job in self.jobs.values():
            if job["status"] not in ENDED:
                return job
        return None

    def latest_job(self):
        return max(self.jobs.values(), key=lambda j: j["started_at"], default=None)

    def _new_job(self, key, name, file):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        slug = safe_name(name or file or "print").rsplit(".", 1)[0][:40] or "print"
        base = f"{stamp}_{slug}"
        job_id = base
        n = 2
        while job_id in self.jobs:
            job_id = f"{base}_{n}"
            n += 1
        job = {
            "id": job_id, "key": key, "name": name or file or "print", "file": file,
            "started_at": time.time(), "ended_at": None, "status": "printing",
            "total_layers": None, "last_layer": None,
            "layers": {},  # "12" -> {state, attempts, requested_at, captured_at, files, late}
            "files": {},   # name -> {layer, sample, acked_at, uploaded, batch}
            "capture_count": 0, "uploaded_count": 0,
            "batches": [], "next_batch": 1,
            "acks": False, "final_capture_done": False,
            "render": {"status": "idle"},
        }
        (self.job_dir(job_id) / "images").mkdir(parents=True, exist_ok=True)
        self.jobs[job_id] = job
        self._mark(job)
        self.event(f"New print: {job['name']}", job=job)
        return job

    def _same_print(self, job, name, file, total_layers, layer=None):
        a = _norm_name(job.get("name") or job.get("file"))
        b = _norm_name(name or file)
        if not a or a != b:
            return False
        if job.get("total_layers") and total_layers and job["total_layers"] != total_layers:
            return False
        if layer is None or layer < 2:
            return False
        if job.get("last_layer"):
            # Must be continuing mid-print (allow up to 5 layers overlap for power-loss recovery)
            if layer < max(2, job["last_layer"] - 5):
                return False
        return True

    def _find_resumable_job(self, name, file, total_layers, layer, exclude_id=None):
        """Find a recently stopped/failed job that matches a mid-print power-loss recovery."""
        if layer is None or layer < 2:
            return None
        now = time.time()
        candidates = sorted(self.jobs.values(), key=lambda j: -j["started_at"])
        for j in candidates:
            if j["id"] == exclude_id or j["status"] not in ("stopped", "failed"):
                continue
            ref_time = j.get("ended_at") or j["started_at"]
            if now - ref_time > 48 * 3600:
                continue
            if not j.get("last_layer"):
                continue
            if self._same_print(j, name, file, total_layers, layer):
                return j
        return None

    def _resume_job(self, job, key, status, layer):
        job["key"] = key
        job["status"] = status
        job["ended_at"] = None
        job["final_upload_done"] = False
        job["render"] = {"status": "idle"}
        if job.get("last_layer") and layer is not None and layer < job["last_layer"]:
            job["last_layer"] = layer
        self._mark(job)
        self.event(f"Resumed print after interruption at layer {layer}: {job['name']}", job=job)
        return job

    def end_job(self, job, status, final_capture=False):
        if job["status"] in ENDED:
            return
        job["status"] = status
        job["ended_at"] = time.time()
        self._mark(job)
        self.event(f"Print {status}: {job['name']}", job=job)
        if final_capture and job["last_layer"] and not self.phone_driving():
            last = max(job["last_layer"], job["total_layers"] or 0)
            self._enqueue(job, last, delay=self.settings["final_capture_delay"])
        # anything still requested for older layers will never come
        for L in job["layers"].values():
            if L["state"] == "requested" and not final_capture:
                L["state"] = "missed"

    # ------------------------------------------------------------------ printer side

    def on_printer_connection(self, connected, error=None):
        with self.lock:
            self.printer["connected"] = connected
            self.printer["error"] = error
            self.printer["status"] = resolve_printer_status(self.printer)

    def on_report(self, data: dict):
        """Handle the 'print' section of a printer report (reports are incremental)."""
        with self.lock:
            p = self.printer
            p["last_report"] = time.time()
            fresh_layer = "layer_num" in data
            fresh_total = "total_layer_num" in data
            if "gcode_state" in data:
                p["gcode_state"] = data["gcode_state"]
            if fresh_layer:
                p["layer"] = data["layer_num"]
            if fresh_total:
                p["total_layers"] = data["total_layer_num"]
            if "mc_percent" in data:
                p["percent"] = data["mc_percent"]
            if "mc_remaining_time" in data:
                p["remaining_min"] = data["mc_remaining_time"]
            if data.get("subtask_name"):
                p["name"] = data["subtask_name"]
            if data.get("gcode_file"):
                p["file"] = data["gcode_file"]
            if "task_id" in data:
                p["task_id"] = data["task_id"]
            for src, dst in (("nozzle_temper", "nozzle_temp"), ("nozzle_target_temper", "nozzle_target"),
                             ("bed_temper", "bed_temp"), ("bed_target_temper", "bed_target"),
                             ("chamber_temper", "chamber_temp"),
                             ("wifi_signal", "wifi_signal"), ("spd_lvl", "speed_level"),
                             ("print_error", "print_error"),
                             ("mc_print_stage", "mc_print_stage"),
                             ("mc_print_sub_stage", "mc_print_sub_stage"),
                             ("ams_status", "ams_status")):
                if src in data:
                    p[dst] = data[src]
            if "stg_cur" in data:
                p["stg_cur"] = parse_int(data["stg_cur"])
            if "stg" in data and isinstance(data["stg"], list):
                p["stg"] = [s for s in (parse_int(x) for x in data["stg"]) if s is not None]
            for prep_key in ("gcode_file_prepare_percent", "dl_percent", "prepare_per"):
                if prep_key in data:
                    pv = parse_int(data[prep_key])
                    if pv is not None:
                        p["prepare_percent"] = max(0, min(100, pv))
                        break
            if "upgrade_state" in data and isinstance(data["upgrade_state"], dict):
                p["upgrade_state"] = data["upgrade_state"]
            if "cooling_fan_speed" in data:  # 0..15
                try:
                    p["fan"] = round(int(data["cooling_fan_speed"]) / 15 * 100)
                except (TypeError, ValueError):
                    pass
            if "hms" in data:
                p["hms"] = [f"{h.get('attr', 0):08X}_{h.get('code', 0):08X}" for h in data["hms"]
                            if isinstance(h, dict)]

            state = p["gcode_state"]
            key = f"{p['task_id']}|{p['name']}|{p['file']}"
            job = self.active_job()
            resolved = resolve_printer_status(p)

            if state in ACTIVE_STATES:
                running_layer = p["layer"] if (state == "RUNNING" and fresh_layer) else None
                if job and job["key"] != key and p["name"]:
                    if self._same_print(job, p["name"], p["file"], p["total_layers"], running_layer):
                        # Power-loss recovery often resets task_id to '0' and appends '.3mf' to name
                        job["key"] = key
                        self._mark(job)
                    else:
                        # a different print started without us seeing the old one end
                        self.end_job(job, "stopped")
                        job = None
                elif job and state == "RUNNING":
                    # Even if key matches (e.g. re-printing same file), a layer reset to <=1 or
                    # a different total_layers means a brand-new print started.
                    layer_reset = (fresh_layer and p["layer"] is not None and p["layer"] <= 1
                                   and (job.get("last_layer") or 0) >= 5)
                    total_changed = (fresh_total and p["total_layers"] and job.get("total_layers")
                                     and p["total_layers"] != job["total_layers"] and bool(job["layers"]))
                    if layer_reset or total_changed:
                        self.end_job(job, "stopped")
                        job = None
                if job is None:
                    p["stage_history"] = []
                    self._last_status_key = None
                    resumed = (self._find_resumable_job(p["name"], p["file"], p["total_layers"], running_layer)
                               if running_layer is not None else None)
                    if resumed is not None:
                        job = self._resume_job(resumed, key, "printing", running_layer)
                    else:
                        job = self._new_job(key, p["name"], p["file"])
                elif (not job["layers"] and not job["files"] and job["capture_count"] == 0
                      and running_layer is not None and running_layer >= 2):
                    # PREPARE with layer=0 may have created an empty placeholder before RUNNING reported mid-print layer
                    resumed = self._find_resumable_job(p["name"], p["file"], p["total_layers"], running_layer,
                                                       exclude_id=job["id"])
                    if resumed is not None:
                        old_id = job["id"]
                        self.jobs.pop(old_id, None)
                        self.dirty.discard(old_id)
                        shutil.rmtree(self.job_dir(old_id), ignore_errors=True)
                        job = self._resume_job(resumed, key, "printing", running_layer)

                # Track stage transitions for pre-print stepper & activity log
                cur_skey = resolved["key"]
                if cur_skey != self._last_status_key:
                    if self._last_status_key and self._last_status_key not in p["stage_history"]:
                        p["stage_history"].append(self._last_status_key)
                    self._last_status_key = cur_skey
                    if cur_skey not in ("offline", "idle"):
                        self.event(f"Printer: {resolved['label']}", job=job)
                    resolved = resolve_printer_status(p)

                status = "paused" if state == "PAUSE" else (
                    "preparing" if resolved["is_preprint"] and (job.get("last_layer") or 0) <= 0 else "printing"
                )
                if fresh_total and p["total_layers"]:
                    job["total_layers"] = p["total_layers"]
                elif not job.get("total_layers") and p["total_layers"] and state == "RUNNING":
                    job["total_layers"] = p["total_layers"]
                if job["status"] != status:
                    job["status"] = status
                    self._mark(job)
                if state == "RUNNING" and p["layer"] is not None:
                    self._on_layer(job, p["layer"])
            elif job and state in END_STATES:
                if p["layer"] is not None and state == "FINISH":
                    self._on_layer(job, p["layer"], capture=False)
                self.end_job(job, END_STATES[state], final_capture=(state == "FINISH"))
                p["layer"] = None
                p["total_layers"] = None
                p["prepare_percent"] = None
                p["stage_history"] = []
                self._last_status_key = None
            elif job and state == "IDLE" and job["last_layer"]:
                self.end_job(job, "stopped")
                p["layer"] = None
                p["total_layers"] = None
                p["prepare_percent"] = None
                p["stage_history"] = []
                self._last_status_key = None
            elif state in ("IDLE", "FINISH", "FAILED"):
                p["prepare_percent"] = None
                p["stage_history"] = []
                self._last_status_key = None

            p["status"] = resolve_printer_status(p)

    AGENT_FRESH = 30  # seconds: the phone agent counts as running while it checked in this recently

    def phone_driving(self):
        """True when the phone's agent takes the photos (this server then only collects them)."""
        mode = self.settings["capture_driver"]
        if mode in ("phone", "server"):
            return mode == "phone"
        now = time.time()
        if now - self.agent["seen_at"] < self.AGENT_FRESH:
            # Only while the agent can see the printer: an agent that cannot would take no
            # photos at all, so this server keeps shooting until it can.
            return bool((self.agent["info"].get("printer") or {}).get("connected"))
        # Just restarted and the agent was in use lately: give it time to check in before we
        # shoot, or both would press the shutter for the same layer.
        return (now - self.started < self.AGENT_FRESH
                and now - self.settings.meta.get("agent_seen_at", 0) < 7 * 86400)

    def _own_pending(self, job):
        """Photos this server asked for itself (the agent does not know them) still on the phone."""
        return [f for f, m in job["files"].items() if not m["uploaded"] and not m.get("agent")]

    def _on_layer(self, job, layer, capture=True):
        if self.phone_driving():
            # the phone agent captures and reports the layers itself (merge_agent)
            if job["last_layer"] is None:
                self.event(f"Tracking from layer {layer} (phone agent captures)", job=job)
            if job["last_layer"] != layer:
                job["last_layer"] = layer
                self._mark(job)
            return
        last = job["last_layer"]
        if last is None or layer < last:
            if last is None:
                self.event(f"Tracking from layer {layer}", job=job)
            job["last_layer"] = layer
            self._mark(job)
            return
        if layer == last:
            return
        job["last_layer"] = layer
        self._mark(job)
        done = layer - 1  # the layer that just finished
        for skipped in range(max(1, last), done if capture else done + 1):
            L = self._layer(job, skipped)
            if L["state"] in ("new", "requested"):
                L["state"] = "missed"
        if done >= 1 and capture:
            self._enqueue(job, done, delay=self.settings["capture_delay"])

    def _layer(self, job, n):
        return job["layers"].setdefault(str(n), {
            "state": "new", "attempts": 0, "requested_at": None, "captured_at": None,
            "files": [], "late": False, "samples_ok": 0,
        })

    def _enqueue(self, job, layer, delay=0.0, retry=False):
        now = time.time()
        # Older layers that were never shot: shooting them now would show the newer layer anyway.
        for q in self.queue:
            if q["job"] == job["id"] and q["layer"] < layer:
                Lq = self._layer(job, q["layer"])
                if Lq["state"] in ("new", "requested") and not Lq["files"]:
                    Lq["state"] = "missed"
        self.queue = [q for q in self.queue if not (q["job"] == job["id"] and q["layer"] < layer)]
        n = 1 if retry else self.settings["samples_per_layer"]
        for s in range(n):
            self.queue.append({
                "job": job["id"], "layer": layer, "sample": s, "retry": retry,
                "not_before": now + delay + s * self.settings["sample_interval"],
            })
        L = self._layer(job, layer)
        if L["state"] in ("new", "missed"):
            L["state"] = "requested"
        L["requested_at"] = now
        if retry:
            L["late"] = True
        self._mark(job)

    # ------------------------------------------------------------------ phone side

    def ack_mode(self):
        mode = self.settings["ack_mode"]
        if mode == "auto":
            return time.time() - self.settings.meta.get("acks_seen_at", 0) < 7 * 86400
        return mode == "on"

    def _confirm(self, job, layer, file=None, sample=0):
        L = self._layer(job, layer)
        first = L["state"] not in ("captured", "uploaded")
        L["state"] = "uploaded" if L["state"] == "uploaded" else "captured"
        L["captured_at"] = time.time()
        L["samples_ok"] += 1
        job["miss_streak"] = 0
        if job.get("camera_alert"):
            job["camera_alert"] = None
            self.event(f"Photos are arriving again (layer {layer})", job=job)
        if file:
            L["files"].append(file)
            job["files"][file] = {"layer": layer, "sample": sample, "acked_at": time.time(),
                                  "uploaded": False, "batch": None}
        job["capture_count"] += 1
        self._mark(job)
        return first

    def on_ack(self, layer=None, file=None, job_id=None, sample=None):
        with self.lock:
            job = self.jobs.get(job_id) if job_id else None
            job = job or self.active_job() or self.latest_job()
            if job is None:
                return {"ok": False, "reason": "no job"}
            self.settings.set_meta("acks_seen_at", time.time())
            job["acks"] = True
            file = safe_name(file) if file else None
            if layer is None:
                pending = [int(k) for k, v in job["layers"].items() if v["state"] == "requested"]
                layer = max(pending) if pending else (job["last_layer"] or 1)
            layer = int(layer)
            taken = photo_time(file) if file else None
            stale = taken is not None and taken < job["started_at"] - 300
            if file and (file in job["files"] or stale):
                # the phone reported the same newest photo again: the shutter did not fire.
                L = self._layer(job, layer)
                retry = (L["state"] == "requested" and L["attempts"] < self.settings["max_attempts"]
                         and not any(q["job"] == job["id"] and q["layer"] == layer for q in self.queue)
                         and layer >= max([int(k) for k, v in job["layers"].items()
                                           if v["state"] != "new"], default=0))
                if retry:
                    self._enqueue(job, layer, retry=True)
                self.event(f"Layer {layer}: phone saved no new photo"
                           + ("; capturing again now" if retry else ""), "warn", job)
                return {"ok": False, "reason": "duplicate file", "retrying": retry}
            L = self._layer(job, layer)
            if file and L["state"] in ("captured", "uploaded") and not L["files"] and L["samples_ok"] >= 1:
                # already counted from the HTTP reply (before acks were known to work): attach the file only
                L["files"].append(file)
                job["files"][file] = {"layer": layer, "sample": int(sample or 0), "acked_at": time.time(),
                                      "uploaded": False, "batch": None}
                self._mark(job)
                return {"ok": True, "job": job["id"], "layer": layer}
            self._confirm(job, layer, file, int(sample or 0))
            self.event(f"Layer {layer} captured" + (f" ({file})" if file else ""), job=job)
            return {"ok": True, "job": job["id"], "layer": layer}

    def _send_capture(self, item):
        job = self.jobs.get(item["job"])
        if not job:
            return
        ok, info = self.phone.capture(item["layer"], job["id"], item["sample"])
        with self.lock:
            self.phone_status["ok"] = ok
            if ok:
                self.phone_status["last_ok"] = time.time()
            else:
                self.phone_status.update(last_error=info, last_error_at=time.time())
            L = self._layer(job, item["layer"])
            L["attempts"] += 1
            L["requested_at"] = time.time()
            job["last_shot_at"] = time.time()
            if ok and not self.ack_mode():
                self._confirm(job, item["layer"], sample=item["sample"])
            tag = " (retry)" if item["retry"] else ""
            self.event(f"Layer {item['layer']} -> phone{tag}: {info}", "info" if ok else "warn", job)
            self._mark(job)

    # ------------------------------------------------------------------ batches

    def pending_upload(self, job):
        if job["acks"]:
            # the phone names every photo it took: count exactly those still on the phone
            return sum(1 for v in job["files"].values() if not v["uploaded"])
        return max(0, job["capture_count"] - job["uploaded_count"])

    def inflight_batch(self, job):
        for b in job["batches"]:
            if b["status"] == "requested":
                return b
        return None

    def request_batch(self, job, reason="batch size"):
        with self.lock:
            files = (self._own_pending(job) if self.phone_driving()
                     else [f for f, v in job["files"].items() if not v["uploaded"]])
            batch = {"id": job["next_batch"], "files": files, "requested_at": time.time(),
                     "status": "requested", "received": 0, "reason": reason, "attempt": 1}
            prev_failed = [b for b in job["batches"] if b["status"] == "failed" and not b.get("superseded")]
            for b in prev_failed:
                b["superseded"] = True
                batch["attempt"] = max(batch["attempt"], b.get("attempt", 1) + 1)
            job["next_batch"] += 1
            job["batches"].append(batch)
            self._mark(job)
        ok, info = self.phone.request_upload(job["id"], batch["id"], files)
        with self.lock:
            if not ok:
                batch["status"] = "failed"
                batch["error"] = info
                self.event(f"Batch {batch['id']} request failed: {info}", "warn", job)
            else:
                self.event(f"Asked phone for batch {batch['id']} ({len(files) or 'all new'} photos, {reason})", job=job)
            self._mark(job)
        return batch

    def receive_images(self, job, images: list[tuple[str, Path]], batch_id=None):
        """images: (original name, temp path). Moves them into the job folder."""
        img_dir = self.job_dir(job["id"]) / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        added = 0
        with self.lock:
            for name, tmp in images:
                name = safe_name(name)
                dest = img_dir / name
                existed = dest.exists()
                shutil.move(str(tmp), dest)
                meta = job["files"].get(name)
                if meta is None:
                    meta = job["files"][name] = {"layer": None, "sample": 0, "acked_at": None,
                                                 "uploaded": False, "batch": None}
                if not meta["uploaded"] and not existed:
                    added += 1
                meta["uploaded"] = True
                meta["batch"] = batch_id
                meta["size"] = dest.stat().st_size
                if meta["layer"] is not None:
                    L = self._layer(job, meta["layer"])
                    L["state"] = "uploaded"
            self._assign_unknown(job)
            if self.monitor and job["status"] not in ENDED:
                self.monitor.submit(job["id"], [img_dir / safe_name(n) for n, _ in images])
            job["uploaded_count"] += added
            if job["uploaded_count"] > job["capture_count"]:
                # uploads without acks (ack mode off, or manual upload) count as captures too
                job["capture_count"] = job["uploaded_count"]
            if batch_id is not None:
                for b in job["batches"]:
                    if b["id"] == batch_id:
                        b["status"] = "received"
                        b["received"] = len(images)
                        b["received_at"] = time.time()
            self._mark(job)
            self.event(f"Received {len(images)} photos" + (f" (batch {batch_id})" if batch_id else ""), job=job)
        return added

    def _assign_unknown(self, job):
        """Photos that arrived without an ack: give them layers in time order."""
        unknown = sorted(f for f, v in job["files"].items() if v["layer"] is None and v["uploaded"])
        if not unknown:
            return
        free = sorted(int(k) for k, v in job["layers"].items()
                      if v["state"] in ("captured", "uploaded") and not v["files"])
        for name, layer in zip(unknown, free):
            job["files"][name]["layer"] = layer
            L = self._layer(job, layer)
            L["files"].append(name)
            L["state"] = "uploaded"

    # ------------------------------------------------------------------ phone agent

    LAYER_RANK = {"new": 0, "missed": 1, "requested": 2, "captured": 3, "uploaded": 4}

    def _match_agent_job(self, aj):
        jobs = sorted(self.jobs.values(), key=lambda j: -j["started_at"])
        for j in jobs:
            if j.get("agent_id") == aj["id"]:
                return j
        for j in jobs:
            if (j.get("key") == aj.get("key") or _norm_name(j["name"]) == _norm_name(aj.get("name"))) \
                    and abs(j["started_at"] - aj["started_at"]) < 6 * 3600 and not j.get("agent_id"):
                return j
        return None

    def merge_agent(self, data):
        """A check-in from the phone agent: its jobs (layers, which photo is which layer) and
        the phone's health. Returns, per agent job, our job id and the photos we already have."""
        out = {}
        with self.lock:
            self.agent = {"seen_at": time.time(), "info": data.get("agent") or {}}
            if time.time() - self.settings.meta.get("agent_seen_at", 0) > 600:
                self.settings.set_meta("agent_seen_at", time.time())
            if data.get("device"):
                self.device = data["device"]
            for aj in data.get("jobs") or []:
                job = self._match_agent_job(aj)
                if job is None:
                    job = self._new_job(aj.get("key"), aj.get("name"), aj.get("file"))
                    job["started_at"] = aj["started_at"]
                    self.event(f"Print reported by the phone agent: {job['name']}", job=job)
                job["agent_id"] = aj["id"]
                job["acks"] = True
                if aj.get("total_layers") and not job.get("total_layers"):
                    job["total_layers"] = aj["total_layers"]
                if aj.get("last_layer") and (job.get("last_layer") or 0) < aj["last_layer"]:
                    job["last_layer"] = aj["last_layer"]
                if aj.get("status") in ENDED and job["status"] not in ENDED:
                    job["status"] = aj["status"]
                    job["ended_at"] = aj.get("ended_at") or time.time()
                for n, al in (aj.get("layers") or {}).items():
                    L = self._layer(job, int(n))
                    if self.LAYER_RANK.get(al.get("state"), 0) > self.LAYER_RANK.get(L["state"], 0):
                        if not (al["state"] == "captured" and L["state"] == "uploaded"):
                            L["state"] = al["state"]
                    L["attempts"] = max(L["attempts"], al.get("attempts") or 0)
                    L["captured_at"] = L["captured_at"] or al.get("captured_at")
                for f, am in (aj.get("files") or {}).items():
                    f = safe_name(f)
                    m = job["files"].get(f)
                    if m is None:
                        m = job["files"][f] = {"layer": am.get("layer"), "sample": am.get("sample", 0),
                                               "acked_at": am.get("acked_at"), "uploaded": False, "batch": None}
                    elif m.get("layer") is None:
                        m["layer"] = am.get("layer")
                    m["agent"] = True  # the agent sends this one itself
                    if m.get("layer") is not None:
                        L = self._layer(job, m["layer"])
                        if f not in L["files"]:
                            L["files"].append(f)
                        if m["uploaded"]:
                            L["state"] = "uploaded"
                job["capture_count"] = max(job["capture_count"], aj.get("capture_count") or 0,
                                           len(job["files"]))
                job["agent_final_done"] = bool(aj.get("final_upload_done"))
                self._mark(job)
                out[aj["id"]] = {"job": job["id"],
                                 "have": [f for f, m in job["files"].items() if m["uploaded"]]}
            ip = getattr(self.printer_control, "ip", None)
        return {"ok": True, "jobs": out, "printer_ip": ip,
                "settings": {k: self.settings[k] for k in ("batch_size", "samples_per_layer",
                                                           "capture_delay", "max_attempts")}}

    # ------------------------------------------------------------------ main loop

    def tick(self):
        now = time.time()
        send = None
        batch_job = None
        render_job = None
        with self.lock:
            ack = self.ack_mode()
            driving = self.phone_driving()
            if driving:
                self.queue.clear()  # the phone agent shoots; never both
            for job in self.jobs.values():
                if driving or (job["status"] in ENDED and job.get("final_upload_done")):
                    continue
                self._retry_check(job, now, ack)

            ready = [q for q in self.queue if q["not_before"] <= now]
            if ready and now >= self.next_shot_at and not driving:
                send = min(ready, key=lambda q: q["not_before"])
                self.queue.remove(send)
                self.next_shot_at = now + self.settings["capture_cooldown"]

            for job in self.jobs.values():
                if driving:
                    # The agent uploads its own photos. Ours (taken while it was away) we still
                    # fetch from the phone the usual way. Complete once the agent says so.
                    own = self._own_pending(job)
                    b = self.inflight_batch(job)
                    if b and now - b["requested_at"] > self.settings["upload_timeout"]:
                        b["status"] = "failed"
                        b["error"] = "phone did not upload in time"
                        self._mark(job)
                        b = None
                    ended = job["status"] in ENDED
                    if own and not b and not batch_job and (len(own) >= self.settings["batch_size"] or ended):
                        last = job["batches"][-1]["requested_at"] if job["batches"] else 0
                        if now - last > 10:
                            batch_job = (job, "photos taken by the server")
                    if (ended and job.get("agent_final_done") and not own and not b
                            and not job.get("final_upload_done") and not render_job):
                        job["final_upload_done"] = True
                        self._mark(job)
                        if self.settings["auto_render"]:
                            render_job = job
                    continue
                b = self.inflight_batch(job)
                if b and now - b["requested_at"] > self.settings["upload_timeout"]:
                    b["status"] = "failed"
                    b["error"] = "phone did not upload in time"
                    self.event(f"Batch {b['id']} timed out", "warn", job)
                    self._mark(job)
                    b = None
                if b or batch_job:
                    continue
                pending = self.pending_upload(job)
                ended = job["status"] in ENDED
                queued = any(q["job"] == job["id"] for q in self.queue)
                waiting_ack = any(v["state"] == "requested" for v in job["layers"].values())
                if not ended and pending >= self.settings["batch_size"]:
                    batch_job = (job, "batch size")
                elif ended and not job.get("final_upload_done"):
                    settle = self.settings["ack_timeout"] + 2 if ack else 3
                    if queued or (waiting_ack and ack) or now - job.get("last_shot_at", 0) < settle:
                        continue
                    tries = sum(1 for x in job["batches"] if x.get("reason") == "final")
                    if pending > 0 and tries < 3:
                        last = job["batches"][-1]["requested_at"] if job["batches"] else 0
                        if now - last > 10:
                            batch_job = (job, "final")
                    else:
                        job["final_upload_done"] = True
                        self._mark(job)
                        if self.settings["auto_render"]:
                            render_job = job
                        if pending:
                            self.event(f"{pending} photos never arrived from the phone", "warn", job)
        if send:
            threading.Thread(target=self._send_capture, args=(send,), daemon=True).start()
        if batch_job:
            threading.Thread(target=self.request_batch, args=batch_job, daemon=True).start()
        if render_job:
            from . import render  # render does not import tracker, so no cycle
            self.event("All photos are in; rendering the video", job=render_job)
            render.start_render(self, render_job)

    def _retry_check(self, job, now, ack):
        requested = [int(k) for k, v in job["layers"].items() if v["state"] == "requested"]
        if not requested:
            return
        newest = max(requested)
        for n in requested:
            L = job["layers"][str(n)]
            queued = any(q["job"] == job["id"] and q["layer"] == n for q in self.queue)
            if queued or L["attempts"] == 0:
                continue
            if n < newest:
                L["state"] = "missed"
                self._camera_miss(job, n)
                self._mark(job)
                continue
            # newest finished layer still has no photo: shoot again right now
            timeout = self.settings["ack_timeout"] if ack else 2.0
            if now - (L["requested_at"] or 0) < timeout:
                continue
            if L["attempts"] < self.settings["max_attempts"]:
                self.event(f"No photo for layer {n} after {timeout:.0f}s; capturing again", "warn", job)
                self._enqueue(job, n, retry=True)
            else:
                L["state"] = "missed"
                self.event(f"Layer {n} missed after {L['attempts']} attempts", "warn", job)
                self._camera_miss(job, n)
                self._mark(job)

    CAMERA_MISS_ALERT = 3  # layers in a row the phone accepted but never photographed

    def _camera_miss(self, job, layer):
        """A requested layer got no photo. After a few in a row, warn: Open Camera is
        probably not in front (screen locked, app closed), and the macro skips silently."""
        job["miss_streak"] = job.get("miss_streak", 0) + 1
        if job["miss_streak"] < self.CAMERA_MISS_ALERT or job.get("camera_alert"):
            return
        job["camera_alert"] = {"at": time.time(), "since_layer": layer - job["miss_streak"] + 1}
        msg = (f"No photos for {job['miss_streak']} layers in a row. "
               "Is Open Camera open and in front, with the screen on?")
        self.event(msg, "error", job)
        threading.Thread(target=self.phone.alert, daemon=True,
                         args=(job["id"], f"Timelapse: {msg}")).start()

    # ------------------------------------------------------------------ failure alerts

    def on_failure_suspected(self, job, file, score, source="pixels"):
        """source: "ml" (AI model on a phone photo), "camera" (AI model on the printer camera)
        or "pixels" (the older bed-change detector)."""
        with self.lock:
            f = job.setdefault("failure", {"scores": [], "alert": None})
            if f.get("alert"):
                return
            layer = job["files"].get(file, {}).get("layer") if file else self.printer.get("layer")
            f["alert"] = {"at": time.time(), "file": file, "score": round(score, 4), "layer": layer,
                          "source": source, "action": self.settings["failure_action"]}
            self._mark(job)
            where = f"photo {file}" if file else "printer camera"
            what = f"change {score:.0%}" if source == "pixels" else f"AI score {score:.2f}"
            self.event(f"Print may have failed ({where}, {what})", "error", job)
        threading.Thread(target=self.phone.alert, daemon=True,
                         args=(job["id"], f"Print may have failed: {job['name']}")).start()
        if self.settings["failure_action"] == "pause" and self.printer_control:
            self.printer_control.pause()
            self.event("Printer paused because of the failure alert", "warn", job)

    def dismiss_failure(self, job):
        with self.lock:
            f = job.setdefault("failure", {"scores": [], "alert": None})
            if f.get("alert"):
                f.setdefault("dismissed", []).append(f["alert"])
            f["alert"] = None
            self._mark(job)
        if self.monitor:
            self.monitor.reset_streak(job["id"])

    # ------------------------------------------------------------------ phone cleanup

    def _phone_cleanup(self, job):
        c = job.get("phone_cleanup")
        if not isinstance(c, dict):
            c = job["phone_cleanup"] = {"requested": 0, "deleted": 0, "batches": 0}
        return c

    def cleanup_phone(self, job, reason="video rendered", retry_requested=False):
        """Ask the phone to delete this print's photos that are safely on the server."""
        img_dir = self.job_dir(job["id"]) / "images"
        with self.lock:
            files = [n for n, m in job["files"].items()
                     if m.get("uploaded") and not m.get("phone_deleted")
                     and (img_dir / n).exists() and (img_dir / n).stat().st_size > 0]
            if not files and retry_requested:
                files = [n for n, m in job["files"].items()
                         if m.get("uploaded") and m.get("phone_deleted") == "requested"
                         and (img_dir / n).exists() and (img_dir / n).stat().st_size > 0]
            if not files:
                return 0
            c = self._phone_cleanup(job)
            c.update(status="requested", at=time.time(), reason=reason)
            c.pop("error", None)
            chunks = [files[i:i + 40] for i in range(0, len(files), 40)]
            self._mark(job)
        sent = 0
        for chunk in chunks:
            with self.lock:
                c["batches"] += 1
                bid = c["batches"]
            ok, info = self.phone.request_delete(job["id"], bid, chunk)
            with self.lock:
                if ok:
                    sent += len(chunk)
                    for n in chunk:
                        if not job["files"][n].get("phone_deleted"):
                            c["requested"] += 1
                        job["files"][n]["phone_deleted"] = "requested"
                else:
                    c["status"] = "failed"
                    c["error"] = info
                self._mark(job)
            time.sleep(1)
        self.event(f"Asked the phone to delete {sent} photos ({reason})", job=job)
        return sent

    def on_phone_deleted(self, job_id, deleted, left):
        with self.lock:
            job = self.jobs.get(job_id) or self.latest_job()
            if not job:
                return {"ok": False}
            c = self._phone_cleanup(job)
            c["deleted"] = c.get("deleted", 0) + max(0, deleted)
            c["left"] = left
            if c["deleted"] >= c.get("requested", 0) and not left:
                c["status"] = "done"
                for m in job["files"].values():
                    if m.get("phone_deleted") == "requested":
                        m["phone_deleted"] = "done"
            self._mark(job)
            self.event(f"Phone deleted {deleted} photos" + (f", {left} could not be deleted" if left else ""),
                       "warn" if left else "info", job)
            return {"ok": True}

    def manual_capture(self):
        with self.lock:
            job = self.active_job()
            if not job:
                return False
            layer = max(1, (job["last_layer"] or 1) - 1)
            self._enqueue(job, layer, retry=True)
            return True

    STATUS_EVERY = 60  # seconds between phone health requests

    def on_phone_status(self, q):
        """Phone health report (query params from the macro's /status reply)."""
        def num(*keys):
            for k in keys:
                v = (q.get(k) or "").strip()
                try:
                    return float(v)
                except ValueError:
                    continue  # empty, or magic text MacroDroid did not replace ("[battery]")
            return None

        d = {"at": time.time()}
        d["battery"] = num("bat", "mbat")
        bt = num("bt")
        d["battery_temp"] = bt / 10 if bt is not None and bt > 100 else bt  # sysfs: tenths of a degree
        if d["battery_temp"] is None:
            d["battery_temp"] = num("mbt")
        ct = num("ct")
        d["cpu_temp"] = (ct / 1000 if ct > 1000 else ct) if ct else None  # millidegrees
        st = (q.get("st") or "").replace("_", " ").strip()
        pw = (q.get("mpow") or "").strip().lower()
        if st:
            d["charging"] = st.lower() in ("charging", "full")
            d["power_state"] = st
        elif pw in ("on", "off"):
            d["charging"] = pw == "on"
            d["power_state"] = "plugged in" if pw == "on" else "on battery"
        else:
            d["charging"] = d["power_state"] = None
        tot, free = num("tot"), num("free")
        d["storage_total_gb"] = round(tot / 1024 / 1024, 1) if tot else None
        d["storage_free_gb"] = round(free / 1024 / 1024, 1) if free is not None and tot else None
        d["photos_on_phone"] = int(num("n")) if num("n") is not None else None
        up = num("up")
        d["uptime_h"] = round(up / 3600, 1) if up else None
        front = (q.get("front") or "").strip()
        d["camera_in_front"] = None if front not in ("0", "1") else front == "1"
        with self.lock:
            self.device = d

    def _ask_phone_status(self):
        ok, info = self.phone.request_status()
        if not ok:
            log.debug("Phone status request failed: %s", info)  # every minute: keep the log quiet

    def run(self):
        last_flush = 0
        while not self._stop.is_set():
            try:
                if time.time() - self._last_status_ask > self.STATUS_EVERY:
                    self._last_status_ask = time.time()
                    threading.Thread(target=self._ask_phone_status, daemon=True).start()
                self.tick()
                if self.health:
                    self.health.check()
                if time.time() - last_flush > 1:
                    self._flush()
                    last_flush = time.time()
            except Exception:
                log.exception("tracker tick failed")
            time.sleep(0.25)
        self._flush()

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------------ views

    def summary(self, job):
        counts = {"captured": 0, "uploaded": 0, "missed": 0, "requested": 0}
        for v in job["layers"].values():
            if v["state"] in counts:
                counts[v["state"]] += 1
        last = job["last_layer"] or 0
        completed = last if job["status"] == "finished" else max(0, last - 1)
        return {
            "id": job["id"], "name": job["name"], "status": job["status"],
            "started_at": job["started_at"], "ended_at": job["ended_at"],
            "total_layers": job["total_layers"], "current_layer": job["last_layer"],
            "completed_layers": completed,
            "captured_layers": counts["captured"] + counts["uploaded"],
            "uploaded_layers": counts["uploaded"],
            "missed_layers": counts["missed"], "waiting_layers": counts["requested"],
            "photos_captured": job["capture_count"], "photos_uploaded": job["uploaded_count"],
            "pending_upload": self.pending_upload(job),
            "acks": job["acks"], "final_upload_done": bool(job.get("final_upload_done")),
            "render": job["render"],
            "failure": {k: v for k, v in job.get("failure", {}).items() if k != "scores"},
            "failure_scores": job.get("failure", {}).get("scores", [])[-120:],
            "phone_cleanup": job.get("phone_cleanup"),
            "camera_alert": job.get("camera_alert"), "miss_streak": job.get("miss_streak", 0),
            "lift": job.get("lift"),
            "issues": [i for i in (job.get("issues") or {}).values()
                       if i.get("active") or time.time() - i.get("cleared_at", 0) < 3600],
            "image_count": sum(1 for v in job["files"].values() if v["uploaded"]),
        }

    def detail(self, job):
        s = self.summary(job)
        s["layers"] = {k: {"s": v["state"], "a": v["attempts"], "late": v["late"], "n": len(v["files"])}
                       for k, v in job["layers"].items()}
        s["batches"] = job["batches"][-30:]
        return s
