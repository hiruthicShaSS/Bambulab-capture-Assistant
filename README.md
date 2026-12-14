# Bambu Capture Assistant

**Print the model. Not a prime tower.**

*Capture every layer. Stabilize the footage. Keep your filament.*

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](requirements.txt)

Bambu Capture Assistant is a self-hosted web application and automation bridge that creates stabilized, per-layer 3D printing timelapses using a spare Android phone and local Bambu Lab MQTT telemetry.

It is designed around a straightforward engineering goal: **capture crisp, smooth timelapses without modifying printer G-code, pausing prints, parking the toolhead for photography, or printing a timelapse prime tower.**

> **Note:** Prime towers may still be required for multicolour prints (AMS filament swaps) or other slicer requirements unrelated to timelapse photography. This project only eliminates the need for timelapse-specific toolhead parking and prime towers.

---

## Why This Exists

Conventional smooth-timelapse workflows typically either:
- Use the printer's built-in camera (limited resolution, fixed angle, and low frame rate on the A1), or
- Inject custom G-code to park the toolhead at every layer change, which adds print time, increases stringing/oozing risk, and often requires a prime tower to re-pressurize the nozzle.

Bambu Capture Assistant takes a different approach:
1. It listens passively to the printer's local MQTT status stream.
2. Whenever a layer completes, it asks an external Android phone (running MacroDroid + Open Camera) to take one or more photos—without interrupting the printer.
3. Because a bed-slinger's build plate (such as the Bambu Lab A1) is at a different Y position in every photo, the post-processor aligns frames to the **print bed plane** using SIFT feature matching and RANSAC homography. The model stays locked in place while the gantry moves around it.

---

## Visual Overview

<!-- Visual placeholders: replace with real captures from your setup before publishing a release -->

| Main Dashboard (`/`) | Kiosk View (`/kiosk`) |
| :---: | :---: |
| *[Placeholder: Screenshot of the main dashboard showing live printer camera, layer progress, capture counts, and device health chips]* | *[Placeholder: Screenshot of the full-screen dark-mode kiosk display]* |

### Stabilized Timelapse Demonstration
*[Placeholder: Short GIF or MP4 link comparing raw per-layer phone frames against bed-locked stabilized output]*

---

## How It Works

```mermaid
flowchart LR
    P["Bambu Lab Printer\n(LAN Mode)"] -- "MQTT (TLS :8883)\nLayer & status reports" --> S["FastAPI Server\n(Tracker + Renderer)"]
    P -- "Camera Stream (TLS :6000)\nOn-demand JPEG frames" --> S
    S -- "HTTP POST :8080\n/capture, /upload, /delete, /status, /alert" --> M["Android Phone\n(MacroDroid + Open Camera)"]
    M -- "HTTP GET\n/api/phone/ack, /status, /deleted" --> S
    M -- "HTTP POST\n/api/phone/batch (.tar)" --> S
    S -- "SIFT + RANSAC + FFmpeg" --> V["Stabilized MP4\n& ZIP Export"]
    S -- "HTTP :1060 / :8000" --> UI["Web Dashboard\n& Kiosk UI"]
```

### End-to-End Capture Lifecycle

1. **MQTT event tracking ([app/printer.py](app/printer.py), [app/tracker.py](app/tracker.py)):** Connects to the printer's local MQTT broker (`device/<serial>/report`) over TLS. A layer is treated as completed when `layer_num` advances to the next layer. Power-loss recovery resumes are matched back to interrupted jobs when the print name, total layers, and layer progression align.
2. **Capture trigger & acknowledgement ([app/phone.py](app/phone.py)):** The server sends `POST /capture` (with `layer`, `job`, `sample`, and callback URL `cb`) to MacroDroid's HTTP server. If Open Camera is in the foreground, MacroDroid triggers the shutter, waits 2 seconds, finds the newest `IMG_*.jpg`, and calls `GET {cb}/api/phone/ack`.
3. **Retry & missed-layer tracking:** If no acknowledgement arrives within `ack_timeout`, or the phone reports a duplicate/stale filename, the server immediately retries up to `max_attempts` while that layer is still current. If the printer has already moved ahead, the older layer is marked `missed`. Three consecutive missed layers trigger a dashboard warning and phone notification.
4. **Batch uploads ([app/archive.py](app/archive.py)):** Every `batch_size` confirmed photos (default `20`), and again once the print ends, the server sends `POST /upload`. The phone packs the requested photos into a `.tar` archive and posts it to `/api/phone/batch`.
5. **Stabilization & rendering ([app/render.py](app/render.py), [app/timelapse.py](app/timelapse.py)):** Once the final batch arrives (when `auto_render` is enabled) or when triggered manually, the server runs `app/timelapse.py` in a subprocess to align frames and encode `final.mp4` via FFmpeg.
6. **Phone cleanup:** If `delete_after_render` is enabled, the server asks the phone (`POST /delete`) to remove only the `IMG_*.jpg` files already safely stored on the server, and records how many were deleted.

For full protocol and component details, see [docs/architecture.md](docs/architecture.md).

---

## Key Features

- **Bed-locked stabilization (`bed` mode):** Aligns every frame to the print bed plane using SIFT + RANSAC homography within a configurable region of interest (`render_roi`, default `0,0.55,1,0.92`). Keeps the print stationary on bed-slinger printers.
- **Scene stabilization (`scene` mode):** Locks frames to the static background (printer frame, wall, table) to remove minor phone bumps or zoom drift without locking to bed motion. Plain concatenation (`none`) is also available.
- **Best-of-N capture (`samples_per_layer`, 1–5):** Captures multiple photos per layer spaced by `sample_interval` and selects the steadiest frame during rendering to reduce frame-to-frame jitter.
- **Capture reliability:** Acknowledgement tracking (`ack_mode`: `auto`, `on`, `off`), automatic retries for dropped shutters or duplicate filenames, missed-layer alerts, and power-loss job resume detection.
- **Printer & phone health monitoring:** Live status chips for printer nozzle/bed temperatures, cooling fan, speed level, Wi-Fi signal, and HMS/error codes, alongside phone battery, charging state, battery/thermal-zone temperatures, free storage, photo count, uptime, and Open Camera foreground status.
- **Live printer camera view ([app/camera.py](app/camera.py)):** On-demand live JPEG feed from the printer's built-in camera (port 6000). Connects only while a dashboard viewer is open and disconnects after 30 seconds of inactivity.
- **Main dashboard & Kiosk mode:** Standard management UI at `/` and a full-screen dark-mode studio view at `/kiosk`.
- **Automatic rendering & exports:** Auto-renders `final.mp4` after final upload (reusing the cached render if images and settings have not changed), plus streaming ZIP export of all raw photos with `manifest.csv` (`file,layer,batch`).
- **Manual uploads:** Drag-and-drop individual images, `.zip`, or `.tar` archives into any job directly from the dashboard.
- **Automatic phone cleanup:** Deletes verified, uploaded photos from the phone after rendering (or on demand from the dashboard).
- **Failure detection ([app/ml_detect.py](app/ml_detect.py), [app/monitor.py](app/monitor.py)):** Off by default (`failure_detection`). Uses Obico's open-source spaghetti model, run as the `obico-ml` container in docker-compose. It checks every phone photo as batches arrive (alert when 3 of the last 5 photos show a failure), and a printer camera frame every 10 s between batches (Obico's own smoothing rule). An alert shows a dashboard banner, sends a phone alert, and pauses the printer if `failure_action=pause`. Without `ML_API_URL` it falls back to the older pixel-change detector. Failure detection by [Obico](https://github.com/TheSpaghettiDetective/obico-server/tree/release/ml_api) (AGPL-3.0, their published image, unchanged).
- **Print health from telemetry ([app/health.py](app/health.py)):** Always on, no camera needed. Warns when the bed sits 8 °C or more below its target for 2 min (the main cause of warping), when the nozzle is 15 °C or more off its target for 90 s, when a layer takes over 15 min and 6× the usual layer time (clog or stuck filament), when the printer pauses itself (runout, fan, heater, cover), and for HMS warnings and printer error codes. Each issue shows on the dashboard under Maintenance, sends one phone alert, and clears itself when the condition ends. None of these pause the print.
- **Corner-lift (warping) check ([app/lift.py](app/lift.py)), experimental:** On every phone photo it finds the print's bottom edge and measures how far its ends curl up from a straight line, compared with the first layers. When 4 of the last 6 photos show the same end curling, it warns (never pauses). It only works on parts with a long straight front edge that stand out from the plate in colour; otherwise the dashboard says "not measurable".
- **Offline simulation ([sim/](sim/)):** Fake phone server (`fake_phone.py`), fake MQTT print player (`fake_print.py`), and offline failure-detector replay tool (`check_failure.py`) for development without hardware.

---

## Requirements

### Mandatory
- **3D Printer:** Bambu Lab **A1** on the local network with **LAN Access / local MQTT** reachable on port `8883` and its IP address, serial number, and LAN access code.
  - *Compatibility note:* A1 mini and P1-series printers share the same local MQTT and port-6000 camera protocol in code comments, but **only the Bambu Lab A1 has been verified on real hardware**. X1-series camera streaming (RTSP) is not implemented. Exact minimum/maximum firmware versions are **unverified** (standard local MQTT reporting is required).
- **Server Host:** Linux, Windows, or macOS machine on the same LAN running either:
  - **Docker & Docker Compose** (recommended), or
  - **Python 3.12+** and **FFmpeg** on `PATH`.
- **Android Phone:** Spare Android device on the same LAN with:
  - **MacroDroid** (requires *All files access* and HTTP server trigger on port `8080`), and
  - **Open Camera** (`net.sourceforge.opencamera`), kept in the foreground with focus/exposure locked during prints.
- **Network:** Local LAN connectivity between server, printer (TCP `8883`, optional TCP `6000`), and phone (TCP `8080` to phone; server port `1060` or `8000` from phone). A static/DHCP-reserved IP for the phone and server is strongly recommended.
- **Storage:** Enough disk space on both phone (temporary storage for one print's photos) and server (`data/jobs/` stores raw photos and rendered MP4s).

### Optional
- **Built-in printer camera stream:** Enabled by default (`PRINTER_CAMERA=1`); disable with `PRINTER_CAMERA=0`.
- **Remote access tunnel:** `ssh` locally and `ngrok` on the server host if using [scripts/dashboard_tunnel.py](scripts/dashboard_tunnel.py).

---

## Quick Start & Installation

For step-by-step instructions, see [docs/installation.md](docs/installation.md), [docs/android-setup.md](docs/android-setup.md), and [docs/macrodroid-setup.md](docs/macrodroid-setup.md).

### 1. Clone and configure

```bash
git clone https://github.com/<your-username>/bambulab-capture-assistant.git
cd bambulab-capture-assistant
cp .env.example .env
```

Edit `.env` with your printer and LAN addresses:

```ini
PRINTER_IP=192.168.1.50
PRINTER_SERIAL=YOUR_PRINTER_SERIAL
ACCESS_CODE=YOUR_LAN_ACCESS_CODE
PHONE_URL=http://192.168.1.60:8080
PUBLIC_URL=http://192.168.1.10:1060
TZ=UTC
```

### 2. Run with Docker (recommended)

```bash
docker compose up -d --build
```

The dashboard will be available at `http://<server-ip>:1060` (and kiosk mode at `http://<server-ip>:1060/kiosk`).

### 3. Run without Docker (local Python)

Requires Python 3.12+ and `ffmpeg` installed on `PATH`:

```bash
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

By default `main.py` listens on `http://0.0.0.0:8000` (override with `PORT`).

### 4. Set up the Android phone

1. Install **Open Camera** and **MacroDroid**, grant MacroDroid *All files access*, and reserve a static LAN IP for the phone.
2. Import or build the MacroDroid macro using [phone/build_macro.py](phone/build_macro.py) — see [docs/macrodroid-setup.md](docs/macrodroid-setup.md).
3. Verify connectivity from any LAN machine:
   ```bash
   curl -X POST "http://<phone-ip>:8080/alert?msg=hello"
   ```
4. Open the dashboard, confirm printer MQTT connection and phone status chips appear, open Open Camera on the phone, and use **Capture now** during an active print (or in simulation mode) to verify a test capture.

---

## Usage

- **Monitoring prints:** Start any print on the printer. The server automatically creates a job when MQTT reports an active print state (`PREPARE`, `RUNNING`, `PAUSE`, `SLICING`) and tracks printed, captured, uploaded, and missed layers.
- **Adjusting settings:** Edit batch size, timeouts, `samples_per_layer` (1–5), `render_stabilize` (`bed`, `scene`, `none`), `render_roi`, `render_fps`, `render_width`, `auto_render`, and `delete_after_render` directly in the dashboard. Changes persist to `data/settings.json` (environment variables only set initial defaults).
- **Viewing frames & downloads:** Browse captured layer thumbnails and surrounding frames in the dashboard, click **Download all** for a ZIP + `manifest.csv`, or **Download final** for the stabilized `final.mp4` (or trigger a manual re-render).
- **Kiosk mode:** Open `/kiosk` on a wall display or tablet for a full-screen status view.
- **Manual uploads:** Drop `.jpg`/`.png`/`.webp` files or `.zip`/`.tar` archives onto the dashboard to import photos into a job manually.
- **Missed captures & troubleshooting:** See [docs/troubleshooting.md](docs/troubleshooting.md).

---

## Limitations

- **No built-in authentication:** The web dashboard, API, and MacroDroid HTTP server are designed for a **trusted local network only**. Do not expose the server directly to the public internet without an authenticating reverse proxy. See [SECURITY.md](SECURITY.md).
- **Corner lift:** Tested on one real lift (a frame-shaped part whose front-left corner lifted, flagged at layer 13, 30 minutes into the print) and 8 recorded prints without lifting (no warning; most were not measurable: round, organic or tree-supported parts, white on the gold plate, or a distant view). From the front, elevated phone view a 1–2 mm lift is only a few pixels, so it warns rather than pausing. A camera at bed height, looking along the plate, would see lifting far better. A 6-class model (warping, layer shift, stringing, under-extrusion, blobs, spaghetti) was tried and rejected: on these phone photos it never flagged warping and reported under-extrusion on clean prints.
- **Failure detection:** On our own prints the ML model scored every clean photo 0 (485 of 485 on a 537-layer print) and caught a real spaghetti failure 3 layers after it began (layer 65 of a print that failed at 72). Phone photos are only judged when a batch arrives; the printer camera check covers the time in between. The older pixel detector could not handle the current close-up phone view.
- **Camera positioning:** Bed-locked stabilization requires the build plate to remain clearly visible inside `render_roi` with sufficient visual texture for SIFT feature matching. Extreme angles, heavy reflections, or out-of-focus shots degrade alignment.
- **Android background restrictions:** Open Camera must stay in the foreground with the screen awake during prints; MacroDroid skips shutter taps if Open Camera is not active. Battery optimization must be disabled for MacroDroid.
- **Network reliability:** Dropped Wi-Fi on the phone or printer can cause missed layers or delayed batch uploads.
- **Printer compatibility:** Tested on the Bambu Lab A1 only. Other Bambu Lab models (A1 mini, P1, X1) are unverified.

---

## Development & Offline Simulation

You can run and test the entire capture, upload, and render pipeline locally without a printer or phone:

```bash
# Terminal 1: start server with debug endpoint enabled
DEBUG_API=1 PHONE_URL=http://127.0.0.1:8099 PUBLIC_URL=http://127.0.0.1:8000 python main.py

# Terminal 2: start fake phone serving sample JPEGs (with 15% simulated shutter drops)
python sim/fake_phone.py /path/to/sample/photos --drop 0.15

# Terminal 3: replay a simulated 40-layer print (add --cancel-at 16 to test cancellation)
python sim/fake_print.py --layers 40 --interval 2
```

To test the experimental failure detector offline on a folder of photos:

```bash
python sim/check_failure.py /path/to/photos --fake-from 150
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow and pull request guidelines.

---

## Project Status

| Area | Status | Notes |
| --- | --- | --- |
| MQTT layer tracking & job persistence | **Stable** | Verified on Bambu Lab A1; includes power-loss resume matching |
| MacroDroid capture, ack, retry & tar batch upload | **Stable** | Verified on Android with Open Camera |
| Bed-locked & scene stabilization + MP4 rendering | **Stable** | SIFT + RANSAC homography + FFmpeg |
| Best-of-N (`1–5`) capture & auto-render + cleanup | **Stable** | Configurable from dashboard |
| Dashboard, Kiosk UI & live A1 camera view | **Stable** | Served by FastAPI |
| Phone & printer health monitoring (`/status`) | **Beta** | Sysfs thermal/battery reads vary across Android devices (falls back to MacroDroid magic text) |
| Spaghetti / failure detection | **Working (ML)** | Off by default; tested on one real failure and one clean print |
| Print health (temperatures, stalls, printer errors) | **Working** | Tested with simulated printer reports |
| Corner lift (warping) | **Experimental** | Warns only; straight-edged parts only |
| Multi-printer / non-A1 model support | **Planned / Unverified** | Protocol is similar for A1 mini/P1, not yet verified on hardware |

---

## License

Licensed under the [Apache License 2.0](LICENSE).

Third-party runtime dependencies retain their respective licenses (FastAPI/MIT, Uvicorn/BSD-3-Clause, python-multipart/Apache-2.0, paho-mqtt/EPL-2.0 & EDL-1.0, Requests/Apache-2.0, Pillow/MIT-CMU, NumPy/BSD-3-Clause, OpenCV/Apache-2.0, FFmpeg/LGPL or GPL invoked as an external process).

---

## Credits & Disclaimer

Built with [FastAPI](https://fastapi.tiangolo.com/), [OpenCV](https://opencv.org/), [FFmpeg](https://ffmpeg.org/), [Eclipse Paho MQTT](https://eclipse.dev/paho/), [Pillow](https://python-pillow.org/), [NumPy](https://numpy.org/), [MacroDroid](https://www.macrodroid.com/), and [Open Camera](https://opencamera.org.uk/).

*Bambu Capture Assistant is an independent open-source project and is not affiliated with, endorsed by, or sponsored by Bambu Lab.*
