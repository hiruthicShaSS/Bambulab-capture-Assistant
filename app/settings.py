"""Runtime settings: .env and env vars give the defaults, the dashboard can change them (saved to data/settings.json)."""
import json
import os
import threading
from pathlib import Path


def load_dotenv(path: Path | None = None):
    """Load key=value pairs from .env into os.environ without overriding existing env vars."""
    env_file = path or (Path(__file__).resolve().parents[1] / ".env")
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            os.environ.setdefault(k, v)


load_dotenv()


def _env_phone_url():
    # Old deployments set PHONE_ENDPOINT=http://phone:8080/capture; we only need the base.
    url = os.getenv("PHONE_URL") or os.getenv("PHONE_ENDPOINT") or "http://192.168.1.60:8080"
    url = url.rstrip("/")
    if url.endswith("/capture"):
        url = url[: -len("/capture")]
    return url


DEFAULTS = {
    "phone_url": _env_phone_url(),
    # Ask the phone for a batch once this many captured photos are waiting.
    "batch_size": int(os.getenv("BATCH_SIZE", "20")),
    # auto: use acks once the phone has sent one; on: always wait for acks; off: HTTP 200 = captured.
    "ack_mode": os.getenv("ACK_MODE", "auto"),
    # Seconds to wait for the phone's ack before re-sending the capture.
    "ack_timeout": float(os.getenv("ACK_TIMEOUT", "5")),
    "max_attempts": int(os.getenv("MAX_ATTEMPTS", "3")),
    # Seconds between the layer change and the shutter.
    "capture_delay": float(os.getenv("CAPTURE_DELAY", "0")),
    # Minimum seconds between two shutter presses (the phone needs time to save).
    "capture_cooldown": float(os.getenv("CAPTURE_COOLDOWN", "1")),
    # Photos per layer. More samples let the renderer pick the cleanest frame per layer.
    "samples_per_layer": int(os.getenv("SAMPLES_PER_LAYER", "1")),
    "sample_interval": float(os.getenv("SAMPLE_INTERVAL", "1.5")),
    # Seconds after FINISH before the last photo (lets the toolhead park).
    "final_capture_delay": float(os.getenv("FINAL_CAPTURE_DELAY", "4")),
    "upload_timeout": float(os.getenv("UPLOAD_TIMEOUT", "180")),
    "phone_timeout": float(os.getenv("PHONE_TIMEOUT", "8")),
    # How the phone reaches this server (sent to the phone with every request).
    "public_url": os.getenv("PUBLIC_URL", "http://192.168.1.10:1060").rstrip("/"),
    # Delete a print's photos from the phone once its video is rendered (1 = on).
    "delete_after_render": int(os.getenv("DELETE_AFTER_RENDER", "1")),
    # Failed-print detection from the photos (experimental, off by default): on/off, action, sensitivity.
    "failure_detection": int(os.getenv("FAILURE_DETECTION", "0")),
    "failure_action": os.getenv("FAILURE_ACTION", "alert"),
    "failure_sensitivity": float(os.getenv("FAILURE_SENSITIVITY", "1.0")),
    # Who presses the shutter: "phone" = the standalone agent on the phone (phone/agent.py),
    # "server" = this server, "auto" = the agent while it is checking in, otherwise the server.
    "capture_driver": os.getenv("CAPTURE_DRIVER", "auto"),
    # Render the video as soon as the last upload of a print arrives (1 = on).
    "auto_render": int(os.getenv("AUTO_RENDER", "1")),
    # Renderer
    "render_stabilize": os.getenv("RENDER_STABILIZE", "bed"),
    "render_roi": os.getenv("RENDER_ROI", "0,0.55,1,0.92"),
    "render_fps": int(os.getenv("RENDER_FPS", "30")),
    "render_width": int(os.getenv("RENDER_WIDTH", "1920")),
    "render_hold_last": float(os.getenv("RENDER_HOLD_LAST", "2")),
}

NUMERIC = {k: type(v) for k, v in DEFAULTS.items() if isinstance(v, (int, float))}
CHOICES = {"failure_action": {"alert", "pause"}, "ack_mode": {"auto", "on", "off"}, "render_stabilize": {"bed", "scene", "none"},
           "capture_driver": {"auto", "server", "phone"}}


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.values = dict(DEFAULTS)
        self.meta = {"acks_seen_at": 0}
        if path.exists():
            saved = json.loads(path.read_text())
            self.values.update({k: v for k, v in saved.get("values", {}).items() if k in DEFAULTS})
            self.meta.update(saved.get("meta", {}))

    def __getitem__(self, key):
        return self.values[key]

    def update(self, changes: dict):
        clean = {}
        for k, v in changes.items():
            if k not in DEFAULTS:
                raise ValueError(f"unknown setting {k}")
            if k in NUMERIC:
                v = NUMERIC[k](v)
                if v < 0:
                    raise ValueError(f"{k} must be >= 0")
            elif k in CHOICES and v not in CHOICES[k]:
                raise ValueError(f"{k} must be one of {sorted(CHOICES[k])}")
            else:
                v = str(v).strip()
            clean[k] = v
        if "batch_size" in clean and clean["batch_size"] < 1:
            raise ValueError("batch_size must be >= 1")
        if "samples_per_layer" in clean and not 1 <= clean["samples_per_layer"] <= 5:
            raise ValueError("samples_per_layer must be 1..5")
        if "public_url" in clean:
            clean["public_url"] = clean["public_url"].rstrip("/")
        if "phone_url" in clean:
            clean["phone_url"] = clean["phone_url"].rstrip("/").removesuffix("/capture")
        with self.lock:
            self.values.update(clean)
            self.save()

    def set_meta(self, key, value):
        with self.lock:
            self.meta[key] = value
            self.save()

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"values": self.values, "meta": self.meta}, indent=1))
        tmp.replace(self.path)
