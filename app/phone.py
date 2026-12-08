"""Talks to the MacroDroid HTTP server trigger on the phone."""
import logging

import requests

log = logging.getLogger("phone")


class Phone:
    def __init__(self, settings):
        self.settings = settings
        self.session = requests.Session()

    def _post(self, path, params):
        url = f"{self.settings['phone_url']}/{path}"
        # cb: where the phone should send acks and uploads, so the macro has no fixed server IP
        params = {**params, "cb": self.settings["public_url"]}
        timeout = (3, self.settings["phone_timeout"])
        try:
            r = self.session.post(url, params=params, timeout=timeout)
            if r.status_code >= 400:
                return False, f"HTTP {r.status_code}"
            return True, f"HTTP {r.status_code}"
        except requests.exceptions.ReadTimeout:
            # MacroDroid often answers only after its actions ran; the request still arrived.
            return True, "sent (no reply in time)"
        except Exception as ex:
            return False, type(ex).__name__ + ": " + str(ex)[:120]

    def capture(self, layer, job_id, sample=0):
        return self._post("capture", {"layer": layer, "job": job_id, "sample": sample})

    def request_upload(self, job_id, batch_id, files):
        # Empty list: the phone sends every photo newer than its last upload.
        return self._post("upload", {"job": job_id, "batch": batch_id, "files": ",".join(files)})

    def request_delete(self, job_id, batch_id, files):
        return self._post("delete", {"job": job_id, "batch": batch_id, "files": ",".join(files)})

    def alert(self, job_id, message):
        return self._post("alert", {"job": job_id, "msg": message})

    def request_status(self):
        # The phone answers by calling GET {cb}/api/phone/status with battery, storage, etc.
        return self._post("status", {})
