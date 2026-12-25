"""Persistent JSON state store for cooldowns, alert history, pause flag, and last candle tracking."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any


class StateStore:
    def __init__(self, file_path: str) -> None:
        self.path = Path(file_path)
        self._lock = threading.Lock()
        self.data: dict[str, Any] = {
            "paused": False,
            "last_alert_ts": {},  # key -> unix epoch seconds
            "last_scanned_candle": {},  # symbol -> open_time_ms
            "recent_alerts": [],  # list of compact dicts for dashboard & /history
            "total_alerts_sent": 0,
        }
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass

    def is_paused(self) -> bool:
        with self._lock:
            return bool(self.data.get("paused", False))

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self.data["paused"] = paused
            self._save()

    def make_alert_key(self, symbol: str, direction: str, level_price: float) -> str:
        # Round level slightly so minor float formatting doesn't bypass cooldown
        bucket = f"{level_price:.6g}"
        return f"{symbol}|{direction}|{bucket}"

    def is_on_cooldown(self, key: str, cooldown_minutes: int) -> bool:
        with self._lock:
            last_ts = float(self.data["last_alert_ts"].get(key, 0.0))
            return (time.time() - last_ts) < (cooldown_minutes * 60)

    def mark_candle_scanned(self, symbol: str, open_time_ms: int) -> bool:
        """Return True if this candle is new for the symbol, False if already processed."""
        with self._lock:
            prev = int(self.data["last_scanned_candle"].get(symbol, -1))
            if open_time_ms <= prev:
                return False
            self.data["last_scanned_candle"][symbol] = open_time_ms
            self._save()
            return True

    def record_alert(self, key: str, summary: dict[str, Any]) -> None:
        with self._lock:
            now = time.time()
            self.data["last_alert_ts"][key] = now
            # Prune cooldown keys older than 24h
            cutoff = now - 86400
            self.data["last_alert_ts"] = {
                k: v for k, v in self.data["last_alert_ts"].items() if v >= cutoff
            }
            history = self.data.setdefault("recent_alerts", [])
            history.insert(0, summary)
            self.data["recent_alerts"] = history[:40]
            self.data["total_alerts_sent"] = int(self.data.get("total_alerts_sent", 0)) + 1
            self._save()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "paused": self.data.get("paused", False),
                "total_alerts_sent": self.data.get("total_alerts_sent", 0),
                "recent_alerts": list(self.data.get("recent_alerts", [])[:20]),
            }
