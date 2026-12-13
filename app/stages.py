"""Bambu Lab MQTT stage & pre-print status decoder.

Translates raw MQTT telemetry (gcode_state, stg_cur, stg, gcode_file_prepare_percent,
mc_print_stage, mc_print_sub_stage, ams_status, upgrade_state, temperatures, layers)
into a printer-screen-equivalent status object for remote dashboards.
"""

# Complete mapping of Bambu Lab `stg_cur` / `stg` numeric stage IDs (A1, A1 Mini, P1, X1, H2D).
# Each entry: (code, label, short_label, category, icon)
STAGE_MAP: dict[int, tuple[str, str, str, str, str]] = {
    0: ("printing", "Printing", "Print", "printing", "print"),
    1: ("auto_bed_leveling", "Auto bed leveling", "Bed Level", "calibrating", "grid_on"),
    2: ("heatbed_preheating", "Preheating heatbed", "Heat Bed", "heating", "local_fire_department"),
    3: ("sweeping_xy_mech_mode", "Vibration compensation", "Vibration", "calibrating", "vibration"),
    4: ("changing_filament", "Changing filament", "Filament", "filament", "swap_horiz"),
    5: ("m400_pause", "Paused (M400)", "Paused", "paused", "pause_circle"),
    6: ("paused_filament_runout", "Paused · Filament runout", "Runout", "paused", "warning"),
    7: ("heating_hotend", "Heating nozzle", "Heat Nozzle", "heating", "thermostat"),
    8: ("calibrating_extrusion", "Calibrating extrusion", "Extrusion", "calibrating", "tune"),
    9: ("scanning_bed_surface", "Scanning bed surface", "Scan Bed", "calibrating", "scanner"),
    10: ("inspecting_first_layer", "Inspecting first layer", "1st Layer", "calibrating", "visibility"),
    11: ("identifying_build_plate_type", "Identifying build plate", "Plate ID", "preparing", "qr_code_scanner"),
    12: ("calibrating_micro_lidar", "Calibrating Micro Lidar", "Lidar Cal", "calibrating", "radar"),
    13: ("homing_toolhead", "Homing toolhead", "Homing", "preparing", "home"),
    14: ("cleaning_nozzle_tip", "Cleaning nozzle tip", "Nozzle Clean", "preparing", "cleaning_services"),
    15: ("checking_extruder_temperature", "Checking nozzle temperature", "Check Temp", "heating", "device_thermostat"),
    16: ("paused_by_user", "Paused by user", "Paused", "paused", "pause_circle"),
    17: ("front_cover_falling", "Paused · Front cover fell off", "Cover Open", "error", "error"),
    18: ("calibrating_micro_lidar", "Calibrating Micro Lidar", "Lidar Cal", "calibrating", "radar"),
    19: ("calibrating_extrusion_flow", "Calibrating extrusion flow", "Flow Cal", "calibrating", "tune"),
    20: ("nozzle_temperature_malfunction", "Nozzle temperature error", "Nozzle Err", "error", "error"),
    21: ("heatbed_temperature_malfunction", "Heatbed temperature error", "Bed Err", "error", "error"),
    22: ("filament_unloading", "Unloading filament", "Unload", "filament", "eject"),
    23: ("paused_skipped_step", "Paused · Skipped step", "Step Skip", "error", "error"),
    24: ("filament_loading", "Loading filament", "Load", "filament", "input"),
    25: ("calibrating_motor_noise", "Motor noise calibration", "Motor Cal", "calibrating", "graphic_eq"),
    26: ("paused_ams_lost", "Paused · AMS disconnected", "AMS Lost", "error", "error"),
    27: ("paused_low_fan_speed_error", "Paused · Low fan speed", "Fan Error", "error", "error"),
    28: ("chamber_temperature_control_error", "Chamber temperature error", "Chamber Err", "error", "error"),
    29: ("cooling_chamber", "Cooling chamber", "Cooling", "preparing", "ac_unit"),
    30: ("paused_by_gcode", "Paused by G-code", "G-code Pause", "paused", "pause_circle"),
    31: ("motor_noise_calibration", "Motor noise calibration", "Motor Cal", "calibrating", "graphic_eq"),
    32: ("paused_nozzle_filament_covered", "Paused · Nozzle clumping", "Nozzle Clump", "error", "error"),
    33: ("paused_cutter_error", "Paused · Filament cutter error", "Cutter Err", "error", "error"),
    34: ("paused_first_layer_error", "Paused · First layer defect", "1st Layer Err", "error", "error"),
    35: ("paused_nozzle_clog", "Paused · Nozzle clog detected", "Nozzle Clog", "error", "error"),
    36: ("check_absolute_accuracy_before_calibration", "Checking motion accuracy", "Accuracy", "calibrating", "straighten"),
    37: ("absolute_accuracy_calibration", "Calibrating motion accuracy", "Accuracy Cal", "calibrating", "straighten"),
    38: ("check_absolute_accuracy_after_calibration", "Verifying motion accuracy", "Verify Acc", "calibrating", "straighten"),
    39: ("calibrate_nozzle_offset", "Calibrating nozzle offset", "Nozzle Offset", "calibrating", "tune"),
    40: ("bed_level_high_temperature", "High-temp bed leveling", "Bed Level", "calibrating", "grid_on"),
    41: ("check_quick_release", "Checking quick-release lever", "Check Lever", "preparing", "build"),
    42: ("check_door_and_cover", "Checking door & cover", "Check Cover", "preparing", "door_front"),
    43: ("laser_calibration", "Laser calibration", "Laser Cal", "calibrating", "flare"),
    44: ("check_plaform", "Checking build plate", "Check Plate", "preparing", "layers"),
    45: ("check_birdeye_camera_position", "Checking camera position", "Check Cam", "preparing", "videocam"),
    46: ("calibrate_birdeye_camera", "Calibrating camera", "Cam Cal", "calibrating", "videocam"),
    47: ("bed_level_phase_1", "Bed leveling (phase 1)", "Bed Level 1", "calibrating", "grid_on"),
    48: ("bed_level_phase_2", "Bed leveling (phase 2)", "Bed Level 2", "calibrating", "grid_on"),
    49: ("heating_chamber", "Heating chamber", "Heat Chamber", "heating", "local_fire_department"),
    50: ("heated_bedcooling", "Cooling heatbed", "Cool Bed", "preparing", "ac_unit"),
    51: ("print_calibration_lines", "Printing calibration lines", "Cal Lines", "calibrating", "tune"),
    52: ("check_material", "Checking filament", "Check Fil", "filament", "inventory_2"),
    53: ("live_view_freeze", "Checking camera feed", "Check Cam", "preparing", "videocam"),
    54: ("waiting_for_heatbed_temperature", "Waiting for heatbed temp", "Wait Bed", "heating", "local_fire_department"),
    55: ("paused_air_printing", "Paused · Air printing detected", "Air Print", "error", "error"),
    56: ("cutting_filament", "Cutting filament", "Cut Fil", "filament", "content_cut"),
    57: ("purging_filament", "Purging filament", "Purge", "filament", "water_drop"),
}

# AMS sub-status codes: low byte of `ams_status` when main status (high byte) is active.
AMS_SUB_STATUS: dict[int, str] = {
    0: "",
    1: "Heating nozzle for filament change",
    2: "Cutting filament",
    3: "Retracting filament",
    4: "Feeding new filament",
    5: "Waiting for filament",
    6: "Purging old filament",
    7: "Checking filament position",
    8: "Filament change complete",
}

AMS_MAIN_STATUS: dict[int, str] = {
    0x00: "",
    0x01: "Filament change",
    0x02: "Reading RFID tag",
    0x03: "AMS assist",
    0x04: "AMS calibration",
    0x10: "AMS self-check",
    0x20: "AMS debug",
}


def stage_meta(stage_id: int | None) -> tuple[str, str, str, str, str] | None:
    """Return (code, label, short_label, category, icon) for a valid stage_id, else None."""
    if stage_id is None or stage_id in (-1, 255):
        return None
    if stage_id in STAGE_MAP:
        return STAGE_MAP[stage_id]
    return (f"stage_{stage_id}", f"Preparing (stage {stage_id})", f"Stage {stage_id}", "preparing", "pending")


def decode_ams_status(ams_status) -> str | None:
    """Decode Bambu 16-bit ams_status into a short human-readable detail string."""
    if ams_status is None:
        return None
    try:
        val = int(ams_status)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    main = (val >> 8) & 0xFF
    sub = val & 0xFF
    if sub in AMS_SUB_STATUS and AMS_SUB_STATUS[sub]:
        return AMS_SUB_STATUS[sub]
    if main in AMS_MAIN_STATUS and AMS_MAIN_STATUS[main]:
        return AMS_MAIN_STATUS[main]
    return None


def parse_int(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _temp_progress(cur, tgt) -> int | None:
    if cur is None or tgt is None or tgt <= 25:
        return None
    ambient = 22.0
    if cur >= tgt:
        return 100
    return max(0, min(99, round((cur - ambient) / max(1.0, tgt - ambient) * 100)))


def _fmt_temp_detail(cur, tgt, fallback: str) -> str:
    if cur is not None and tgt:
        return f"{round(cur)}°C → {round(tgt)}°C"
    if cur is not None:
        return f"{round(cur)}°C"
    return fallback


def _build_steps(printer: dict, current_key: str, is_preprint: bool) -> list[dict]:
    """Build the ordered pre-print stage checklist (completed / active / pending) for the UI."""
    if not is_preprint:
        return []

    history: list[str] = list(printer.get("stage_history") or [])
    planned_ids: list[int] = [s for s in (printer.get("stg") or []) if isinstance(s, int) and s not in (-1, 0, 255)]

    steps: list[dict] = []
    seen: set[str] = set()

    def add_step(key: str, label: str, icon: str):
        if key in seen:
            return
        seen.add(key)
        if key == current_key:
            st = "active"
        elif key in history:
            st = "done"
        else:
            st = "pending"
        steps.append({"key": key, "label": label, "icon": icon, "state": st})

    # Always include file transfer stages if we observed or are currently in them
    if current_key == "slicing" or "slicing" in history:
        add_step("slicing", "Slice", "content_cut")
    if current_key in ("downloading", "unzipping") or "downloading" in history or printer.get("prepare_percent") is not None:
        add_step("downloading", "Download", "cloud_download")
    if current_key == "unzipping" or "unzipping" in history or (printer.get("prepare_percent") == 100):
        add_step("unzipping", "Unzip", "folder_zip")

    # Add any completed history stages first (in order seen) that aren't already added
    for hk in history:
        if hk.startswith("stg_"):
            sid = parse_int(hk[4:])
            meta = stage_meta(sid)
            if meta:
                add_step(hk, meta[2], meta[4])

    # Add current stage if it's a numeric stage
    if current_key.startswith("stg_"):
        sid = parse_int(current_key[4:])
        meta = stage_meta(sid)
        if meta:
            add_step(current_key, meta[2], meta[4])

    # Add remaining planned stages from Bambu `stg` array
    for sid in planned_ids:
        meta = stage_meta(sid)
        if meta:
            add_step(f"stg_{sid}", meta[2], meta[4])

    # Add final "Print" step at the end so the user sees the destination
    if steps:
        add_step("printing", "Print", "print")

    # Ensure everything strictly before the active step is marked done (handles skipped reports)
    active_idx = next((i for i, s in enumerate(steps) if s["state"] == "active"), -1)
    if active_idx > 0:
        for i in range(active_idx):
            steps[i]["state"] = "done"

    return steps


def resolve_printer_status(printer: dict) -> dict:
    """Compute a complete, printer-screen-equivalent status summary from tracker.printer."""
    if not printer.get("connected"):
        return {
            "phase": "offline",
            "key": "offline",
            "label": "Printer offline",
            "short_label": "Offline",
            "detail": printer.get("error") or "Waiting for MQTT connection",
            "progress": None,
            "progress_kind": "indeterminate",
            "icon": "cloud_off",
            "tone": "err",
            "stage_id": None,
            "is_preprint": False,
            "steps": [],
        }

    # Check firmware upgrade in progress
    upg = printer.get("upgrade_state")
    if isinstance(upg, dict):
        upg_status = str(upg.get("status") or "").upper()
        if upg_status and upg_status not in ("IDLE", "SUCCESS", "FINISH", "FAILED", ""):
            upg_pct = parse_int(upg.get("progress"))
            return {
                "phase": "updating",
                "key": "updating",
                "label": "Updating firmware",
                "short_label": "Updating",
                "detail": upg.get("message") or (f"{upg_pct}% complete" if upg_pct is not None else upg_status.lower()),
                "progress": upg_pct,
                "progress_kind": "download" if upg_pct is not None else "indeterminate",
                "icon": "system_update",
                "tone": "warn",
                "stage_id": None,
                "is_preprint": True,
                "steps": [],
            }

    gstate = (printer.get("gcode_state") or "IDLE").upper()
    stg_cur = parse_int(printer.get("stg_cur"))
    prep_pct = parse_int(printer.get("prepare_percent"))
    mc_stage = str(printer.get("mc_print_stage") or "")
    mc_sub = parse_int(printer.get("mc_print_sub_stage"))
    layer = printer.get("layer")
    total_layers = printer.get("total_layers")
    percent = printer.get("percent")
    rem_min = printer.get("remaining_min")
    ams_detail = decode_ams_status(printer.get("ams_status"))

    # 1. SLICING
    if gstate == "SLICING":
        return {
            "phase": "slicing",
            "key": "slicing",
            "label": "Slicing model",
            "short_label": "Slicing",
            "detail": f"{prep_pct}% sliced" if prep_pct is not None else "Preparing print file…",
            "progress": prep_pct,
            "progress_kind": "prepare" if prep_pct is not None else "indeterminate",
            "icon": "content_cut",
            "tone": "warn",
            "stage_id": stg_cur,
            "is_preprint": True,
            "steps": _build_steps(printer, "slicing", True),
        }

    # 2. PREPARE (downloading model, unzipping / parsing .3mf, or early pre-print stage)
    if gstate == "PREPARE":
        meta = stage_meta(stg_cur)
        # If printer already entered a physical pre-print stage (stg_cur > 0) during PREPARE, show it!
        if meta and stg_cur != 0:
            return _stage_status(printer, stg_cur, meta, is_preprint=True, ams_detail=ams_detail)

        # Downloading model (prepare_percent 0..99, or mc_percent 1..99 during stage 1)
        if prep_pct is not None and prep_pct < 100:
            dl_pct = prep_pct
            if dl_pct == 0 and percent is not None and 0 < percent < 100 and mc_stage in ("", "1"):
                dl_pct = percent
            detail = f"{dl_pct}% downloaded" if dl_pct > 0 else "Starting file download…"
            return {
                "phase": "downloading",
                "key": "downloading",
                "label": "Downloading model",
                "short_label": f"Downloading {dl_pct}%" if dl_pct > 0 else "Downloading",
                "detail": detail,
                "progress": dl_pct,
                "progress_kind": "download",
                "icon": "cloud_download",
                "tone": "warn",
                "stage_id": stg_cur,
                "is_preprint": True,
                "steps": _build_steps(printer, "downloading", True),
            }

        # Unzipping & parsing .3mf / G-code (prepare_percent == 100, before physical stages start)
        if prep_pct == 100:
            detail = "Extracting & parsing G-code from .3mf archive"
            if mc_sub:
                detail = f"Parsing print job (sub-stage {mc_sub})"
            return {
                "phase": "unzipping",
                "key": "unzipping",
                "label": "Unzipping & parsing",
                "short_label": "Unzipping",
                "detail": detail,
                "progress": None,
                "progress_kind": "indeterminate",
                "icon": "folder_zip",
                "tone": "warn",
                "stage_id": stg_cur,
                "is_preprint": True,
                "steps": _build_steps(printer, "unzipping", True),
            }

        # Generic PREPARE when printer hasn't sent prepare_percent yet
        return {
            "phase": "downloading",
            "key": "downloading",
            "label": "Downloading & preparing",
            "short_label": "Preparing",
            "detail": "Receiving print job on printer…",
            "progress": percent if (percent is not None and 0 < percent < 100) else None,
            "progress_kind": "download" if (percent is not None and 0 < percent < 100) else "indeterminate",
            "icon": "cloud_download",
            "tone": "warn",
            "stage_id": stg_cur,
            "is_preprint": True,
            "steps": _build_steps(printer, "downloading", True),
        }

    # 3. PAUSE
    if gstate == "PAUSE":
        meta = stage_meta(stg_cur)
        if meta and stg_cur != 0:
            code, label, short_label, cat, icon = meta
            tone = "err" if cat == "error" else "warn"
            detail = ams_detail or (f"Layer {layer} / {total_layers}" if layer and total_layers else "Waiting for user action")
            return {
                "phase": "paused",
                "key": f"stg_{stg_cur}",
                "label": label if label.lower().startswith("paused") else f"Paused · {label}",
                "short_label": short_label,
                "detail": detail,
                "progress": percent,
                "progress_kind": "print" if percent is not None else "indeterminate",
                "icon": icon,
                "tone": tone,
                "stage_id": stg_cur,
                "is_preprint": False,
                "steps": [],
            }
        return {
            "phase": "paused",
            "key": "paused",
            "label": "Paused",
            "short_label": "Paused",
            "detail": ams_detail or (f"Layer {layer} / {total_layers}" if layer and total_layers else "Print paused"),
            "progress": percent,
            "progress_kind": "print" if percent is not None else "indeterminate",
            "icon": "pause_circle",
            "tone": "warn",
            "stage_id": stg_cur,
            "is_preprint": False,
            "steps": [],
        }

    # 4. RUNNING (either pre-print calibration/heating/homing/leveling, mid-print filament change, or actual printing!)
    if gstate == "RUNNING":
        meta = stage_meta(stg_cur)
        if meta and stg_cur != 0:
            # Physical stage active! Pre-print if we haven't started layer 1 yet.
            preprint = (layer is None or layer <= 0)
            return _stage_status(printer, stg_cur, meta, is_preprint=preprint, ams_detail=ams_detail)

        # Actively printing (stg_cur == 0 or unset while RUNNING)
        if layer is None or layer <= 0:
            # Right before layer 1 starts (purge line / priming)
            detail = "Priming nozzle & starting first layer"
            if rem_min is not None:
                detail = f"Starting first layer · {_fmt_eta(rem_min)} left"
            return {
                "phase": "printing",
                "key": "printing",
                "label": "Starting first layer",
                "short_label": "Starting",
                "detail": detail,
                "progress": percent if percent is not None else 0,
                "progress_kind": "print",
                "icon": "print",
                "tone": "ok",
                "stage_id": stg_cur,
                "is_preprint": False,
                "steps": [],
            }

        parts = []
        if total_layers:
            parts.append(f"Layer {layer} / {total_layers}")
        elif layer:
            parts.append(f"Layer {layer}")
        if rem_min is not None:
            parts.append(f"{_fmt_eta(rem_min)} left")
        if ams_detail:
            parts.append(ams_detail)
        return {
            "phase": "printing",
            "key": "printing",
            "label": "Printing",
            "short_label": f"Printing {percent}%" if percent is not None else "Printing",
            "detail": " · ".join(parts) or "Printing in progress",
            "progress": percent,
            "progress_kind": "print",
            "icon": "print",
            "tone": "ok",
            "stage_id": stg_cur,
            "is_preprint": False,
            "steps": [],
        }

    # 5. FINISH
    if gstate == "FINISH":
        return {
            "phase": "finished",
            "key": "finished",
            "label": "Print complete",
            "short_label": "Finished",
            "detail": f"{total_layers} layers completed" if total_layers else "Ready to remove from build plate",
            "progress": 100,
            "progress_kind": "print",
            "icon": "check_circle",
            "tone": "ok",
            "stage_id": stg_cur,
            "is_preprint": False,
            "steps": [],
        }

    # 6. FAILED
    if gstate == "FAILED":
        err = printer.get("print_error")
        return {
            "phase": "failed",
            "key": "failed",
            "label": "Print failed / cancelled",
            "short_label": "Failed",
            "detail": f"Error code {err}" if err else "Stopped before completion",
            "progress": percent,
            "progress_kind": "print" if percent is not None else "indeterminate",
            "icon": "error",
            "tone": "err",
            "stage_id": stg_cur,
            "is_preprint": False,
            "steps": [],
        }

    # 7. IDLE (or unknown)
    # Check if printer is performing a standalone action while IDLE (e.g. manual filament load/unload or calibration)
    meta = stage_meta(stg_cur)
    if meta and stg_cur != 0:
        return _stage_status(printer, stg_cur, meta, is_preprint=False, ams_detail=ams_detail)

    bed_t = printer.get("bed_temp")
    noz_t = printer.get("nozzle_temp")
    idle_detail = "Ready for next print"
    if noz_t is not None and noz_t >= 55:
        idle_detail = f"Cooling down · Nozzle {round(noz_t)}°C"
    elif bed_t is not None and bed_t >= 45:
        idle_detail = f"Cooling down · Bed {round(bed_t)}°C"

    return {
        "phase": "idle",
        "key": "idle",
        "label": "Idle",
        "short_label": "Idle",
        "detail": idle_detail,
        "progress": None,
        "progress_kind": "indeterminate",
        "icon": "bedtime",
        "tone": "muted",
        "stage_id": stg_cur,
        "is_preprint": False,
        "steps": [],
    }


def _stage_status(printer: dict, stg_cur: int, meta: tuple[str, str, str, str, str],
                  is_preprint: bool, ams_detail: str | None = None) -> dict:
    code, label, short_label, cat, icon = meta
    key = f"stg_{stg_cur}"
    progress = None
    progress_kind = "indeterminate"
    detail = "Pre-print routine in progress" if is_preprint else "In progress"
    tone = "err" if cat == "error" else ("warn" if cat in ("heating", "calibrating", "filament", "paused", "preparing") else "ok")

    # Enrich heating stages with real temperature target + progress bar
    if stg_cur in (2, 54):  # heatbed preheating / waiting for heatbed
        progress = _temp_progress(printer.get("bed_temp"), printer.get("bed_target"))
        progress_kind = "heating" if progress is not None else "indeterminate"
        detail = _fmt_temp_detail(printer.get("bed_temp"), printer.get("bed_target"), "Heating build plate…")
    elif stg_cur in (7, 15):  # heating hotend / checking extruder temp
        progress = _temp_progress(printer.get("nozzle_temp"), printer.get("nozzle_target"))
        progress_kind = "heating" if progress is not None else "indeterminate"
        detail = _fmt_temp_detail(printer.get("nozzle_temp"), printer.get("nozzle_target"), "Heating nozzle…")
    elif stg_cur == 49:  # heating chamber
        detail = f"Chamber {round(printer['chamber_temp'])}°C" if printer.get("chamber_temp") is not None else "Heating chamber…"
    elif cat == "filament" and ams_detail:
        detail = ams_detail
    elif stg_cur == 1:
        detail = "Probing build plate mesh…"
    elif stg_cur == 3:
        detail = "Measuring XY resonance frequencies…"
    elif stg_cur in (8, 19):
        detail = "Calibrating filament flow dynamics…"
    elif stg_cur == 13:
        detail = "Moving toolhead to home position…"
    elif stg_cur == 14:
        detail = "Wiping nozzle on cleaning pad…"
    elif stg_cur in (25, 31):
        detail = "Calibrating stepper motor acoustics…"
    elif stg_cur == 22:
        detail = ams_detail or "Retracting filament from extruder…"
    elif stg_cur == 24:
        detail = ams_detail or "Feeding filament into extruder…"
    elif stg_cur == 4:
        detail = ams_detail or "Switching filament…"

    steps = _build_steps(printer, key, is_preprint)
    if progress is None and steps:
        done_n = sum(1 for s in steps if s["state"] == "done")
        # Show approximate pre-print step progress when individual stage has no percentage
        progress = round(done_n / max(1, len(steps) - 1) * 100)
        progress_kind = "stage"

    return {
        "phase": cat,
        "key": key,
        "label": label,
        "short_label": short_label,
        "detail": detail,
        "progress": progress,
        "progress_kind": progress_kind,
        "icon": icon,
        "tone": tone,
        "stage_id": stg_cur,
        "is_preprint": is_preprint,
        "steps": steps,
    }


def _fmt_eta(mins: int) -> str:
    if mins <= 0:
        return "<1m"
    h, m = divmod(int(mins), 60)
    return f"{h}h {m}m" if h else f"{m}m"
