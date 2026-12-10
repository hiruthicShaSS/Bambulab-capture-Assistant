# Architecture

Bambu Capture Assistant is a single-process Python/FastAPI server with background worker threads for MQTT ingestion, job state management, camera frame streaming, failure monitoring, and FFmpeg/OpenCV subprocess rendering.

## System Overview

```mermaid
flowchart TB
    subgraph Printer["Bambu Lab Printer (LAN)"]
        MQTT["MQTT Broker (:8883 TLS)"]
        CAM["Camera Stream (:6000 TLS)"]
    end

    subgraph Server["Bambu Capture Assistant (main.py)"]
        PR["app/printer.py\nMQTT Client"]
        PC["app/camera.py\nOn-Demand Frame Reader"]
        TR["app/tracker.py\nJob State Machine & Queue"]
        PH["app/phone.py\nMacroDroid HTTP Client"]
        FM["app/monitor.py\nFailure Monitor (Optional)"]
        RN["app/render.py\nSubprocess Orchestrator"]
        TL["app/timelapse.py\nSIFT/RANSAC + FFmpeg"]
        WEB["app/web.py\nFastAPI + Static UIs"]
        DISK[("data/\nsettings.json & jobs/<id>/")]
    end

    subgraph Phone["Android Phone (LAN)"]
        MD["MacroDroid HTTP Server (:8080)"]
        OC["Open Camera\n(DCIM/OpenCamera)"]
    end

    MQTT --> PR --> TR
    CAM --> PC --> WEB
    TR --> PH --> MD --> OC
    MD --> WEB --> TR
    TR --> FM
    TR --> RN --> TL
    TR <--> DISK
    TL <--> DISK
```

## Components

| Module | Responsibility |
| --- | --- |
| `main.py` | Initializes `Settings`, `Phone`, `Tracker`, `FailureMonitor`, optional `Printer` and `PrinterCamera`, and runs Uvicorn. |
| `app/printer.py` | Connects to the printer's local MQTT broker (`bblp` / `ACCESS_CODE`, TLS with self-signed cert) on `device/<serial>/report`. Sends `pushall` on connect and `pause` if failure detection is set to `pause`. |
| `app/tracker.py` | Core state machine (runs a 0.25 s tick loop). Tracks print jobs, layer transitions, power-loss recovery resumes, capture queue, ack retries, batch upload scheduling, phone health polling (every 60 s), and atomic `job.json` persistence. |
| `app/phone.py` | Thin HTTP client sending `POST` requests to MacroDroid (`/capture`, `/upload`, `/delete`, `/alert`, `/status`) with `cb=<public_url>` attached to every call. |
| `app/web.py` | FastAPI application serving `/` (`index.html`), `/kiosk` (`kiosk.html`), phone callbacks (`/api/phone/*`), dashboard controls, thumbnail generation, streaming ZIP export, and live camera polling. |
| `app/archive.py` | Unpacks uploaded `.tar`, `.zip`, or raw JPEG/PNG images safely (stripping directory traversal components via `safe_name`) and streams ZIP downloads without buffering whole archives on disk. |
| `app/camera.py` | Reads length-prefixed JPEG frames over TLS on port `6000`. Connects lazily when a dashboard requests `/api/printer/camera.jpg` and disconnects 30 seconds after the last viewer leaves. |
| `app/render.py` | Launches `app/timelapse.py` in a subprocess, parses `PROGRESS <frac> <msg>` lines for dashboard updates, swaps `final.partial.mp4` atomically to `final.mp4`, and triggers phone cleanup if configured. |
| `app/timelapse.py` | Standalone stabilizer and encoder. Supports `bed`, `scene`, and `none` stabilization modes using OpenCV SIFT + RANSAC homography against a reference frame and keyframe pool, then pipes frames into FFmpeg. |
| `app/monitor.py` | Experimental background failure detector. Aligns incoming batch photos to the bed and compares the last 3 frames against a rolling median reference (frames `i-8..i-5`) to flag persistent unexpected material. |
| `app/settings.py` | Loads defaults from environment variables and persists runtime edits from the dashboard to `data/settings.json`. |

## Capture & Upload Protocol

1. **Layer completion:** When MQTT reports `gcode_state == "RUNNING"` and `layer_num` increments from `N` to `N+1`, layer `N` is enqueued for capture (`samples_per_layer` shots spaced by `sample_interval`). Any uncaptured older layers in the queue are marked `missed`.
2. **Acknowledgement (`ack_mode`):**
   - `auto` (default): switches to ack-verified mode once any `/api/phone/ack` has been received within the last 7 days.
   - `on`: always waits for `/api/phone/ack` before marking a layer captured.
   - `off`: treats an HTTP 200 from MacroDroid as captured.
3. **Retries:** If the newest finished layer receives no ack within `ack_timeout`, or the phone reports a duplicate/stale filename, the server retries immediately up to `max_attempts`.
4. **Batch transfer:** When pending un-uploaded photos reach `batch_size`, or after the print finishes and settles, the server calls `POST /upload` with the comma-separated filename list. The phone creates `/sdcard/Download/bambu_batch.tar` and posts it to `POST /api/phone/batch`.
5. **Cleanup:** After `final.mp4` renders on an ended job (when `delete_after_render=1`), the server sends `POST /delete` in chunks of 40 filenames, restricted to files verified on disk (`size > 0`).

## HTTP API Reference

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/` | Main web dashboard |
| `GET` | `/kiosk` | Full-screen kiosk dashboard |
| `GET` | `/api/state?job=` | Complete dashboard state snapshot (printer, phone, jobs, selected job, events) |
| `POST` | `/api/settings` | Update runtime settings (`data/settings.json`) |
| `GET/POST` | `/api/phone/ack` | Phone callback confirming saved photo (`layer`, `file`, `job`, `sample`) |
| `GET/POST` | `/api/phone/status` | Phone health report (`bat`, `st`, `bt`, `ct`, `tot`, `free`, `n`, `up`, `front`, fallback magic text) |
| `GET/POST` | `/api/phone/deleted` | Phone callback reporting deleted/remaining photo counts |
| `POST` | `/api/phone/batch` | Raw `.tar`/`.zip`/image or multipart batch upload from phone |
| `POST` | `/api/capture` | Trigger an immediate capture on the active print |
| `POST` | `/api/jobs/{id}/flush` | Ask the phone to upload pending photos immediately |
| `POST` | `/api/jobs/{id}/upload` | Manual multipart upload of images or archives |
| `POST` | `/api/jobs/{id}/phone-cleanup` | Request phone deletion of uploaded photos (ended jobs only) |
| `POST` | `/api/jobs/{id}/failure/dismiss` | Dismiss an active failure alert and reset detector streak |
| `POST` | `/api/jobs/{id}/end` | Manually mark an active job as `stopped` |
| `DELETE` | `/api/jobs/{id}` | Delete an ended job and its files from disk |
| `GET` | `/api/jobs/{id}/latest.jpg` | Thumbnail of the most recent uploaded photo |
| `GET` | `/api/jobs/{id}/frames` | Metadata window (`before`/`after`) around a frame or layer |
| `GET` | `/api/jobs/{id}/photo/{filename}` | Resized thumbnail of a specific job photo |
| `GET` | `/api/jobs/{id}/layer/{layer}/photo.jpg` | Resized thumbnail for a specific layer |
| `GET` | `/api/jobs/{id}/download/all` | Streaming ZIP of all job photos plus `manifest.csv` |
| `POST` | `/api/jobs/{id}/render?force=0` | Start timelapse rendering (reuses current render unless `force=1`) |
| `GET` | `/api/jobs/{id}/download/final` | Download rendered `final.mp4` |
| `GET` | `/api/printer/camera.jpg?after=N` | Long-poll (up to 8 s) for the next built-in printer camera JPEG frame |
| `POST` | `/api/printer/refresh` | Send MQTT `pushall` to refresh printer telemetry |
| `POST` | `/api/debug/report` | Inject a mock MQTT report (**enabled only when `DEBUG_API=1`**) |

## Disk Layout

```text
data/
├── settings.json                 # Persisted dashboard settings
├── tmp/                          # Transient upload extraction folders
└── jobs/
    └── <YYYYMMDD-HHMMSS>_<slug>/
        ├── job.json              # Job metadata, layers, files, batches, render state
        ├── render_list.txt       # Ordered layer/path input for timelapse.py
        ├── final.mp4             # Rendered stabilized timelapse
        └── images/
            ├── IMG_*.jpg         # Uploaded photos
            └── .thumb_*          # Cached resized thumbnails for the UI
```
