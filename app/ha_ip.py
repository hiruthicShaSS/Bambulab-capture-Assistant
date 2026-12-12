"""Optional dynamic printer IP lookup from Home Assistant (e.g. Bambu Lab integration IP sensor)."""
import ipaddress
import logging
import os
import threading
import time

import requests

log = logging.getLogger("ha_ip")


class PrinterIPResolver:
    """Resolves the printer's LAN IP from Home Assistant, falling back to a static IP."""

    def __init__(
        self,
        fallback_ip: str | None = None,
        ha_url: str | None = None,
        ha_token: str | None = None,
        entity_id: str | None = None,
        cache_ttl: float = 15.0,
        timeout: float = 5.0,
    ):
        self.fallback_ip = (fallback_ip or "").strip() or None
        self.ha_url = (ha_url or "").strip().rstrip("/") or None
        self.ha_token = (ha_token or "").strip() or None
        self.entity_id = (entity_id or "").strip() or None
        self.cache_ttl = cache_ttl
        self.timeout = timeout

        self._lock = threading.Lock()
        self._cached_ip: str | None = self.fallback_ip
        self._last_check: float = 0.0

    @classmethod
    def from_env(cls) -> "PrinterIPResolver":
        return cls(
            fallback_ip=os.getenv("PRINTER_IP"),
            ha_url=os.getenv("HA_URL"),
            ha_token=os.getenv("HA_TOKEN"),
            entity_id=os.getenv("HA_PRINTER_IP_ENTITY"),
        )

    @property
    def ha_configured(self) -> bool:
        return bool(self.ha_url and self.ha_token and self.entity_id)

    @property
    def enabled(self) -> bool:
        return bool(self.fallback_ip or self.ha_configured)

    def current(self) -> str | None:
        with self._lock:
            return self._cached_ip

    def resolve(self, force: bool = False) -> str | None:
        """Return the latest printer IP. Queries Home Assistant if configured and cache is stale."""
        if not self.ha_configured:
            return self.fallback_ip

        now = time.monotonic()
        with self._lock:
            if not force and self._cached_ip and (now - self._last_check) < self.cache_ttl:
                return self._cached_ip

        fetched = self._fetch_from_ha()
        with self._lock:
            self._last_check = time.monotonic()
            if fetched:
                if fetched != self._cached_ip:
                    log.info("Resolved printer IP from Home Assistant (%s): %s", self.entity_id, fetched)
                self._cached_ip = fetched
            return self._cached_ip

    def _fetch_from_ha(self) -> str | None:
        url = f"{self.ha_url}/api/states/{self.entity_id}"
        try:
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {self.ha_token}"},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            state = str(resp.json().get("state", "")).strip()
            if not state or state in ("unknown", "unavailable", "none", "None"):
                log.warning("Home Assistant entity %s is currently %r", self.entity_id, state)
                return None
            ipaddress.ip_address(state)
            return state
        except Exception as exc:
            log.warning("Failed to fetch printer IP from Home Assistant (%s): %s", url, exc)
            return None
