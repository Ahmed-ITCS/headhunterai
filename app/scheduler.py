"""Background Airtable sync: pulls new/changed candidates every N seconds.

Runs as a daemon thread started at app boot (only when Airtable is configured
and AUTO_IMPORT is on). HR users never touch imports — records simply appear.
"""

import datetime as dt
import logging
import threading

from app.config import settings

logger = logging.getLogger("hh.sync")


class SyncScheduler:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.status: dict = {
            "enabled": False,
            "interval": settings.AIRTABLE_SYNC_INTERVAL,
            "running": False,
            "cycles": 0,
            "last_run": None,     # ISO ts of last finished cycle
            "last_result": None,  # dict from sync_once() or {"error": ...}
        }

    def start(self) -> bool:
        if not (settings.AIRTABLE_API_KEY and settings.AIRTABLE_BASE_ID):
            logger.info("auto-import disabled: no Airtable credentials")
            return False
        if not settings.AUTO_IMPORT:
            logger.info("auto-import disabled by AUTO_IMPORT setting")
            return False
        interval = max(5, int(settings.AIRTABLE_SYNC_INTERVAL))
        self.status.update(enabled=True, interval=interval)
        self._thread = threading.Thread(target=self._loop, name="airtable-sync", daemon=True)
        self._thread.start()
        logger.info("auto-import started (every %ss)", interval)
        return True

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def request_sync(self) -> None:
        """Wake the loop immediately for an on-demand cycle."""
        if self.status["enabled"]:
            self._wake.set()

    def _loop(self) -> None:
        interval = max(5, int(settings.AIRTABLE_SYNC_INTERVAL))
        while not self._stop.is_set():
            self.status["running"] = True
            try:
                from app.services.airtable_import import sync_once

                result = sync_once()
                self.status["last_result"] = result
            except Exception as exc:  # noqa: BLE001
                logger.exception("sync cycle failed")
                self.status["last_result"] = {"error": f"{type(exc).__name__}: {exc}"}
            finally:
                self.status["cycles"] += 1
                self.status["running"] = False
                self.status["last_run"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            self._wake.wait(interval)
            self._wake.clear()


scheduler = SyncScheduler()
