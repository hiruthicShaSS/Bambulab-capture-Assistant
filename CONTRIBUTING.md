# Contributing to Bambu Capture Assistant

Thank you for your interest in contributing! This project values reliability, simplicity, and honest engineering over unnecessary complexity.

## Ways to Contribute

- **Bug reports & hardware compatibility reports:** Let us know what printer model, firmware version, Android device, and setup you are running.
- **Failure-detection datasets & tuning:** Real print-failure photo sequences help improve `app/monitor.py`.
- **Stabilization & rendering improvements:** Better bed-plane tracking, ROI selection, or encoding options in `app/timelapse.py`.
- **Documentation & UI polish:** Clarifying setup steps, MacroDroid instructions, or dashboard usability.

## Local Development Setup

1. Fork and clone the repository.
2. Create a Python 3.12+ virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. Ensure `ffmpeg` is available on your `PATH` if testing rendering.

## Testing Without Hardware

Use the built-in simulators in `sim/` to exercise the capture, ack, retry, batch upload, and rendering loop:

```bash
# Terminal 1: server with debug report endpoint
DEBUG_API=1 PHONE_URL=http://127.0.0.1:8099 PUBLIC_URL=http://127.0.0.1:8000 python main.py

# Terminal 2: fake phone serving sample JPEGs
python sim/fake_phone.py /path/to/sample/photos --drop 0.15

# Terminal 3: simulated print
python sim/fake_print.py --layers 20 --interval 1
```

## Pull Request Guidelines

- Keep changes focused and preserve existing behavior unless intentionally changing it.
- Verify that Python files compile cleanly and pass linting (`ruff` / `py_compile`) and any automated tests.
- Never commit `.env`, personal IP addresses, personal hostnames, `data/` artifacts, or `phone/*.mdr` backups.
- Update documentation (`README.md` or `docs/`) when changing configuration options, API endpoints, or user-visible behavior.
- Describe how you tested your change (simulation, real printer, or specific Android device).
