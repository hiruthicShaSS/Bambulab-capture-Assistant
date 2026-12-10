# Installation Guide

This guide covers deploying the Bambu Capture Assistant server via Docker (recommended) or native Python.

## Prerequisites

- **Bambu Lab printer** on your local network with LAN access enabled. You will need:
  - Printer IP address (`PRINTER_IP`)
  - Printer serial number (`PRINTER_SERIAL`)
  - Printer LAN access code (`ACCESS_CODE`)
- **Server host** on the same LAN as the printer and Android phone.
- **Docker + Docker Compose** (recommended), **or** **Python 3.12+** with **FFmpeg** installed on `PATH`.

## 1. Clone the Repository

```bash
git clone https://github.com/<your-username>/bambulab-capture-assistant.git
cd bambulab-capture-assistant
```

## 2. Configure Environment Variables

Copy the example environment file:

```bash
cp .env.example .env
```

Edit `.env` with your local values:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `PRINTER_IP` | Yes (for live printer) | *(unset)* | Local IP address of the Bambu Lab printer. If unset, the server starts without MQTT/camera (useful for simulation). |
| `PRINTER_SERIAL` | Yes (if `PRINTER_IP` set) | *(unset)* | Printer serial number (found on the printer screen under Device Info). |
| `ACCESS_CODE` | Yes (if `PRINTER_IP` set) | *(unset)* | 8-character LAN access code from the printer's network settings. |
| `PHONE_URL` | Yes | `http://192.168.1.60:8080` | Base URL of the MacroDroid HTTP server on your Android phone. |
| `PUBLIC_URL` | Yes | `http://192.168.1.10:1060` | URL the phone uses to reach this server (sent as `cb` on every trigger). |
| `TZ` | Recommended | `UTC` | Timezone for the container. Match your phone's timezone so `IMG_YYYYMMDD_HHMMSS.jpg` timestamps match job start times. |
| `MQTT_PORT` | No | `8883` | Printer MQTT TLS port. |
| `PRINTER_CAMERA` | No | `1` | Set to `0` to disable built-in printer camera streaming (port 6000). |
| `PORT` | No | `8000` | Internal HTTP port Uvicorn binds to (`docker-compose.yml` maps host `1060 -> 8000`). |
| `DATA_DIR` | No | `data` | Directory for `settings.json` and `jobs/`. |
| `DEBUG_API` | No | `0` | Set to `1` only for local simulation (`POST /api/debug/report`). |

Additional initial defaults (`BATCH_SIZE`, `CAPTURE_COOLDOWN`, `ACK_MODE`, `ACK_TIMEOUT`, `MAX_ATTEMPTS`, `SAMPLES_PER_LAYER`, `SAMPLE_INTERVAL`, `AUTO_RENDER`, `DELETE_AFTER_RENDER`, `RENDER_STABILIZE`, `RENDER_ROI`, `RENDER_FPS`, `RENDER_WIDTH`, `RENDER_HOLD_LAST`, `FAILURE_DETECTION`, `FAILURE_ACTION`, `FAILURE_SENSITIVITY`) can be set in `.env` or edited anytime in the web dashboard (which persists them to `data/settings.json`).

## 3. Option A: Run with Docker Compose (Recommended)

```bash
docker compose up -d --build
```

- Dashboard: `http://<server-ip>:1060`
- Kiosk view: `http://<server-ip>:1060/kiosk`
- Persistent data is stored in `./data` on the host.

Check logs to confirm MQTT connection:

```bash
docker compose logs -f
```

You should see `Connected to printer`.

## 4. Option B: Run Locally with Python

Ensure **Python 3.12+** and **FFmpeg** are installed:

```bash
ffmpeg -version
python --version
```

Install dependencies and start the server:

```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`main.py` (via `app/settings.py`) and `scripts/dashboard_tunnel.py` automatically load `.env` from the repository root if present (without overriding already-exported shell environment variables). Start the server with:

```bash
python main.py
```

By default, the server listens on `http://0.0.0.0:8000`. Set `PUBLIC_URL=http://<server-ip>:8000` so the phone calls back on port `8000`.

## 5. Set Up the Android Phone

Continue with:
1. [docs/android-setup.md](android-setup.md)
2. [docs/macrodroid-setup.md](macrodroid-setup.md)

## 6. Verify Connection & First Test Capture

1. Open the dashboard in your browser.
2. Confirm the **printer status chip** shows connected with live nozzle/bed temperatures.
3. Confirm the **phone status chip** updates within ~60 seconds with battery, storage, and Open Camera status.
4. Open **Open Camera** on the phone, start a short test print (or use [offline simulation](../README.md#development--offline-simulation)), and verify that layer 1 triggers a capture and increments the **Captured** counter.

## Optional: Temporary Remote Access via ngrok

[scripts/dashboard_tunnel.py](../scripts/dashboard_tunnel.py) opens an `ngrok` tunnel on your server over SSH and closes it cleanly on `Ctrl+C`:

```bash
python scripts/dashboard_tunnel.py --remote user@your-server --open
```

> **Security Warning:** The dashboard has no built-in authentication. Anyone with the public ngrok link can view the camera, modify settings, or delete jobs. Close the tunnel when you are done or put ngrok access controls / an authenticating reverse proxy in front of it. See [SECURITY.md](../SECURITY.md).
