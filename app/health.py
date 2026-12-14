"""Print health checks from the printer's own telemetry (MQTT), no camera needed.

They catch what a photo cannot show well, or shows too late:
  bed_cold      bed well below its target for a while: the main cause of warping/lifting
  nozzle_temp   nozzle far from its target while printing: heater or thermistor fault,
                or a fan/draft cooling it; leads to under-extrusion and weak layers
  stall         a layer takes far longer than the others: clog, stuck filament, jam
  printer_stop  the printer paused itself (runout, fan, heater, cover, ...)
  hms           the printer's Health Management System reports a problem
  print_error   the printer reports an error code

Each issue is stored on the job (job["issues"]), logged as an event and sent to the phone
once. Issues clear themselves when the condition goes away. None of them pauses the print:
the printer already pauses itself for its own errors, and pausing does not help the others.
"""
import logging
import statistics
import threading
import time

from .stages import stage_meta

log = logging.getLogger("health")

CHECK_EVERY = 5          # s
BED_DROP = 8             # °C below target ...
BED_FOR = 120            # ... for this long
NOZZLE_DEV = 15          # °C off target ...
NOZZLE_FOR = 90          # ... for this long
STALL_MIN = 15 * 60      # a layer is "stuck" after max(STALL_MIN, STALL_X * typical layer time)
STALL_X = 6
HMS_LEVELS = {1: "fatal", 2: "serious", 3: "common", 4: "info"}


def _hex16(code: str):
    h = "".join(c for c in code if c.isalnum()).upper()
    return h if len(h) == 16 else None


def hms_level(code: str):
    """'AAAABBBB_CCCCDDDD' -> 'fatal'|'serious'|'common'|'info' (from the CCCC part)."""
    h = _hex16(code)
    try:
        return HMS_LEVELS.get(int(h[8:12], 16), "common") if h else "common"
    except ValueError:
        return "common"


def hms_wiki(code: str):
    h = _hex16(code) or code
    return ("HMS code " + "_".join(h[i:i + 4] for i in range(0, 16, 4))
            + " : look it up at wiki.bambulab.com/en/hms/error-code")


class HealthWatch:
    def __init__(self, tracker):
        self.t = tracker
        self.last = 0.0
        self.since = {}          # (job id, kind) -> when the condition started
        self.layer = {}          # job id -> (layer, since)
        self.durations = {}      # job id -> recent layer durations (s)

    # ------------------------------------------------------------------ helpers

    def _set(self, job, kind, active, level="warning", title="", desc="", key=None):
        return self.t.set_issue(job, kind, active, level, title, desc, key)

    def _held(self, job, kind, cond, now):
        """True once cond has held continuously for a while (the caller compares the age)."""
        k = (job["id"], kind)
        if not cond:
            self.since.pop(k, None)
            return 0.0
        return now - self.since.setdefault(k, now)

    # ------------------------------------------------------------------ checks

    def check(self, now=None):
        now = now or time.time()
        if now - self.last < CHECK_EVERY:
            return
        self.last = now
        alerts = []
        with self.t.lock:
            job = self.t.active_job()
            if not job or job["status"] not in ("printing", "paused", "preparing"):
                return
            p = self.t.printer
            if not p.get("connected"):
                return
            state = p.get("gcode_state")
            stage = p.get("stg_cur")
            layer = p.get("layer") or 0
            printing = state == "RUNNING" and stage in (0, None, -1, 255) and layer >= 1

            # --- bed temperature (warping)
            bt, btg = p.get("bed_temp"), p.get("bed_target")
            cold = printing and btg and bt is not None and btg >= 35 and bt < btg - BED_DROP
            age = self._held(job, "bed_cold", cold, now)
            if self._set(job, "bed_cold", age >= BED_FOR, "warning", "Bed is cooling down",
                         f"bed {bt:.0f} °C, target {btg:.0f} °C for {age / 60:.0f} min; "
                         "parts can warp and lift off the plate" if cold else ""):
                alerts.append(f"Bed cooling ({bt:.0f}/{btg:.0f} °C), warping risk: {job['name']}")

            # --- nozzle temperature
            nt, ntg = p.get("nozzle_temp"), p.get("nozzle_target")
            off = printing and ntg and nt is not None and ntg >= 150 and abs(nt - ntg) > NOZZLE_DEV
            age = self._held(job, "nozzle_temp", off, now)
            if self._set(job, "nozzle_temp", age >= NOZZLE_FOR, "error", "Nozzle temperature off target",
                         f"nozzle {nt:.0f} °C, target {ntg:.0f} °C for {age / 60:.0f} min; "
                         "expect weak layers or under-extrusion" if off else ""):
                alerts.append(f"Nozzle at {nt:.0f} °C instead of {ntg:.0f} °C: {job['name']}")

            # --- stalled layer (clog, jam, stuck filament)
            last_layer, since = self.layer.get(job["id"], (None, now))
            if layer != last_layer:
                if last_layer is not None and layer == last_layer + 1 and printing:
                    d = self.durations.setdefault(job["id"], [])
                    d.append(now - since)
                    del d[:-30]
                self.layer[job["id"]] = (layer, now)
                since = now
            d = self.durations.get(job["id"]) or []
            typical = statistics.median(d) if len(d) >= 3 else None
            limit = max(STALL_MIN, STALL_X * typical) if typical else None
            stuck = bool(printing and limit and now - since > limit)
            if self._set(job, "stall", stuck, "error", f"Stuck on layer {layer}",
                         f"no new layer for {(now - since) / 60:.0f} min (layers usually take "
                         f"{(typical or 0) / 60:.1f} min); the nozzle may be clogged or the "
                         "filament stuck" if stuck else ""):
                alerts.append(f"No progress for {(now - since) / 60:.0f} min on layer {layer}: {job['name']}")

            # --- the printer stopped itself
            meta = stage_meta(stage) if isinstance(stage, int) else None
            stopped = bool(meta and (meta[3] == "error" or (meta[0].startswith("paused_")
                                                           and meta[0] != "paused_by_user")))
            if self._set(job, "printer_stop", stopped, "error", meta[1] if stopped else "Printer stopped",
                         "the printer paused the print by itself; check it" if stopped else ""):
                alerts.append(f"Printer stopped: {meta[1]} ({job['name']})")

            # --- HMS and print_error
            seen = set()
            for code in p.get("hms") or []:
                lvl = hms_level(code)
                if lvl == "info":
                    continue
                seen.add(code)
                if self._set(job, "hms", True, "error" if lvl in ("fatal", "serious") else "warning",
                             f"Printer warning {code} ({lvl})", hms_wiki(code), key=code):
                    alerts.append(f"Printer HMS {lvl}: {code} ({job['name']})")
            for iid, it in list(job.get("issues", {}).items()):
                if it["kind"] == "hms" and it.get("active") and iid.split(":", 1)[1] not in seen:
                    self._set(job, "hms", False, key=iid.split(":", 1)[1])
            err = p.get("print_error") or 0
            if self._set(job, "print_error", bool(err), "error", "Printer error",
                         f"error code {err} ({err:08X})" if err else ""):
                alerts.append(f"Printer error {err:08X}: {job['name']}")
            jid = job["id"]
        for msg in alerts:
            log.warning(msg)
            # never block the tracker loop on the network
            threading.Thread(target=self.t.phone.alert, args=(jid, msg), daemon=True).start()
