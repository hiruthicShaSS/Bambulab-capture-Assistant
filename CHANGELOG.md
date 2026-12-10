# Changelog

All notable changes to Bambu Capture Assistant will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- Full-screen dark-mode Kiosk dashboard (`/kiosk`).
- Frame browsing and per-layer thumbnail API endpoints (`/api/jobs/{id}/frames`, `/api/jobs/{id}/photo/{filename}`, `/api/jobs/{id}/layer/{layer}/photo.jpg`).
- Power-loss recovery job resume matching in `app/tracker.py`.
- Open-source release documentation (`README.md`, `docs/`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`), GitHub issue/PR templates, and CI workflow.

### Changed
- Replaced hardcoded personal LAN IPs and SSH hostnames in defaults and scripts with generic placeholders and configurable arguments/environment variables.
- Hardened `.gitignore`, `.dockerignore`, and `.env.example` for public release.

### Earlier Development Highlights
- Local Bambu Lab A1 MQTT layer tracking, job persistence, and automatic per-layer MacroDroid + Open Camera capture with acks, retries, and missed-layer alerts.
- Batch `.tar` uploads, automatic SIFT + RANSAC bed/scene stabilization and FFmpeg MP4 rendering, Best-of-N (`1–5`) per-layer capture, and post-render phone cleanup.
- Live on-demand printer camera feed (port 6000) and printer + phone device health status chips.
- Experimental bed-aligned print failure detection (`app/monitor.py`) and offline simulation suite (`sim/`).
- Optional SSH + ngrok dashboard tunnel helper (`scripts/dashboard_tunnel.py`).
