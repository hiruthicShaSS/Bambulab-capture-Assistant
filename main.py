"""Bambu capture assistant: printer MQTT -> phone captures -> batch uploads -> dashboard + timelapse."""
import logging
import os
import threading
from pathlib import Path

import uvicorn

from app.camera import PrinterCamera
from app.ha_ip import PrinterIPResolver
from app.ml_detect import MLDetector
from app.health import HealthWatch
from app.monitor import FailureMonitor
from app.phone import Phone
from app.printer import Printer
from app.settings import Settings
from app.tracker import Tracker
from app.web import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def main():
    data_dir = Path(os.getenv("DATA_DIR", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(data_dir / "settings.json")
    phone = Phone(settings)
    tracker = Tracker(data_dir, settings, phone)
    threading.Thread(target=tracker.run, daemon=True, name="tracker").start()

    printer = camera = None
    ip_resolver = PrinterIPResolver.from_env()
    if ip_resolver.enabled:
        initial_ip = ip_resolver.resolve(force=True)
        printer = Printer(initial_ip, os.environ["PRINTER_SERIAL"], os.environ["ACCESS_CODE"],
                          tracker, port=int(os.getenv("MQTT_PORT", "8883")), ip_resolver=ip_resolver)
        tracker.printer_control = printer
        printer.start()
        if os.getenv("PRINTER_CAMERA", "1") != "0":
            camera = PrinterCamera(initial_ip, os.environ["ACCESS_CODE"], ip_resolver=ip_resolver)
    else:
        logging.warning("Neither PRINTER_IP nor Home Assistant IP lookup configured: no printer connection (use DEBUG_API=1 to simulate)")

    # Failure detection: Obico's ML model when ML_API_URL is set (see docker-compose.yml),
    # otherwise the older pixel-change detector.
    ml = None
    if os.getenv("ML_API_URL"):
        ml = MLDetector(os.environ["ML_API_URL"],
                        os.getenv("ML_IMAGE_BASE", f"http://bambu-timelapse:{os.getenv('PORT', '8000')}"))
        logging.info("Failure detection: ML model at %s (%s)", ml.api_url,
                     "ready" if ml.healthy() else "not answering yet")
    tracker.monitor = FailureMonitor(tracker, ml=ml, camera=camera)
    tracker.health = HealthWatch(tracker)

    app = create_app(tracker, printer, camera)
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), log_level="warning")


if __name__ == "__main__":
    main()
