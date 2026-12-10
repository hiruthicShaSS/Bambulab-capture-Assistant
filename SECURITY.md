# Security Policy

## Threat Model & Deployment Scope

Bambu Capture Assistant is designed for **trusted local area networks (LANs)** only.

Keep the following security properties in mind when deploying:

- **No built-in authentication:** The web dashboard, kiosk view, and HTTP API (`app/web.py`) have no user authentication or authorization. Anyone who can reach the server port can view the printer camera, modify `phone_url` / `public_url` settings, trigger captures, delete jobs, or trigger phone cleanup.
- **Do not expose directly to the public internet:** If you need remote access, place the server behind an authenticating reverse proxy, VPN (e.g., Tailscale or WireGuard), or an access-controlled tunnel. If you use `scripts/dashboard_tunnel.py` with `ngrok`, close the tunnel when finished or configure ngrok authentication.
- **MacroDroid HTTP server on the phone:** The MacroDroid macro listens on port `8080` without authentication and passes query parameters (`files`) into a non-root Android shell script for tar packing and photo deletion. Only run the phone on a trusted LAN.
- **Debug endpoint:** `POST /api/debug/report` is disabled by default and only enabled when `DEBUG_API=1`. Never enable `DEBUG_API=1` in production or exposed deployments.
- **Upload size limits:** `/api/phone/batch` and `/api/jobs/{id}/upload` sanitize archive paths against directory traversal (`safe_name`), but do not enforce a maximum upload or uncompressed archive size. Restrict access to trusted LAN clients.
- **Printer LAN TLS:** Bambu Lab printers use self-signed certificates on ports `8883` (MQTT) and `6000` (camera). The server disables TLS certificate verification for those local connections (`ssl.CERT_NONE`), which is standard for Bambu LAN mode.
- **Credentials:** Store `PRINTER_SERIAL` and `ACCESS_CODE` only in `.env` (which is gitignored). Never commit `.env` or `phone/*.mdr` backups.

## Reporting a Vulnerability

If you discover a security vulnerability in Bambu Capture Assistant:

1. **Do not** open a public GitHub issue with exploit details.
2. Report it privately using GitHub's **Security Advisories** ("Report a vulnerability" under the repository's **Security** tab), or contact the maintainer directly.
3. Include:
   - Affected component(s) and version/commit
   - Steps to reproduce or proof of concept
   - Potential impact and any suggested remediation

We will acknowledge receipt and work with you to validate and address the issue before public disclosure.
