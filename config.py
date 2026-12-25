"""Configuration loaded strictly from environment variables (and optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv_file(path: Path = Path(".env")) -> None:
    """Tiny dependency-free .env loader that never overwrites existing env vars."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return list(default)
    return [item.strip().upper() for item in raw.split(",") if item.strip()]


DEFAULT_FOREX_PAIRS = [
    # Major FX Pairs (sourced via real-volume CME FX futures)
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "USDCHF",
    "USDCAD",
    "AUDUSD",
    "NZDUSD",
    # Major Metals (real-volume COMEX futures)
    "XAUUSD",
    "XAGUSD",
    # Major Crosses (synthesized from CME legs with real combined volume activity)
    "EURGBP",
    "EURJPY",
    "GBPJPY",
    "AUDJPY",
    "EURAUD",
]


@dataclass(frozen=True)
class Config:
    # Telegram credentials (keep strictly in .env / cloud secrets, never commit!)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_poll_commands: bool = True

    # Market selection
    enable_crypto: bool = True
    enable_forex: bool = True
    top_crypto_count: int = 25
    crypto_extra_symbols: list[str] = field(default_factory=list)
    crypto_refresh_hours: float = 6.0
    min_crypto_24h_quote_volume: float = 5_000_000.0
    forex_pairs: list[str] = field(default_factory=lambda: list(DEFAULT_FOREX_PAIRS))

    # Timeframe (5m only per requirement)
    interval: str = "5m"
    tf_ms: int = 5 * 60 * 1000
    kline_limit: int = 750  # ~2.6 days of 5m candles (supports 15M/1H EMA50 bias too)

    # Pine Script exact parameters (PREMIUM LEVEL | SHAHZEB TRADES V2.12)
    sr_pivot_length: int = 15
    sr_strength_min: int = 1
    min_strength_to_show: float = 25.0
    max_zones_to_show: int = 6
    max_sr_info_list_size: int = 10
    min_sr_size_bars: int = 5
    retest_label_cooldown_bars: int = 3
    too_close_atr: float = 1.0 / 8.0
    atr_len: int = 20
    sr_invalidation: str = "Close"  # "Close" or "Wick"
    avoid_false_breaks: bool = False
    break_volume_threshold: float = 0.3
    inverse_broken_line_color: bool = False
    adx_length: int = 14
    adx_threshold: float = 20.0
    pressure_lookback: int = 20

    # High-probability alert filters
    min_probability: int = 70
    min_volume_ratio: float = 1.25  # Trigger candle vol vs 20-bar avg volume
    min_directional_pressure_pct: float = 55.0
    require_liquidity_sweep: bool = False  # High score still favors sweeps heavily
    alert_cooldown_minutes: int = 20
    sweep_lookback_bars: int = 16
    sl_atr_buffer: float = 0.25

    # Runtime / Cloud
    port: int = 8080
    scan_buffer_seconds: int = 12  # Seconds after 5m candle close before scanning
    request_timeout_seconds: int = 12
    max_workers: int = 6
    state_file: str = "data/state.json"
    send_startup_message: bool = True
    log_level: str = "INFO"


def load_config() -> Config:
    _load_dotenv_file()
    return Config(
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        telegram_poll_commands=_env_bool("TELEGRAM_POLL_COMMANDS", True),
        enable_crypto=_env_bool("ENABLE_CRYPTO", True),
        enable_forex=_env_bool("ENABLE_FOREX", True),
        top_crypto_count=max(1, _env_int("TOP_CRYPTO_COUNT", 25)),
        crypto_extra_symbols=_env_list("CRYPTO_EXTRA_SYMBOLS", []),
        crypto_refresh_hours=max(0.5, _env_float("CRYPTO_REFRESH_HOURS", 6.0)),
        min_crypto_24h_quote_volume=_env_float("MIN_CRYPTO_24H_QUOTE_VOL", 5_000_000.0),
        forex_pairs=_env_list("FOREX_PAIRS", DEFAULT_FOREX_PAIRS),
        kline_limit=max(200, min(1000, _env_int("KLINE_LIMIT", 750))),
        sr_pivot_length=max(3, min(50, _env_int("SR_PIVOT_LENGTH", 15))),
        min_strength_to_show=_env_float("MIN_STRENGTH_TO_SHOW", 25.0),
        max_zones_to_show=_env_int("MAX_ZONES_TO_SHOW", 6),
        max_sr_info_list_size=max(6, _env_int("MAX_SR_LIST_SIZE", 10)),
        retest_label_cooldown_bars=max(1, _env_int("RETEST_COOLDOWN_BARS", 3)),
        sr_invalidation=os.environ.get("SR_INVALIDATION", "Close").strip().capitalize(),
        avoid_false_breaks=_env_bool("AVOID_FALSE_BREAKS", False),
        break_volume_threshold=_env_float("BREAK_VOLUME_THRESHOLD", 0.3),
        inverse_broken_line_color=_env_bool("INVERSE_BROKEN_LINE_COLOR", False),
        min_probability=max(1, min(100, _env_int("MIN_PROBABILITY", 70))),
        min_volume_ratio=_env_float("MIN_VOLUME_RATIO", 1.25),
        min_directional_pressure_pct=_env_float("MIN_DIRECTIONAL_PRESSURE_PCT", 55.0),
        require_liquidity_sweep=_env_bool("REQUIRE_LIQUIDITY_SWEEP", False),
        alert_cooldown_minutes=max(5, _env_int("ALERT_COOLDOWN_MINUTES", 20)),
        sweep_lookback_bars=max(5, _env_int("SWEEP_LOOKBACK_BARS", 16)),
        sl_atr_buffer=_env_float("SL_ATR_BUFFER", 0.25),
        port=_env_int("PORT", 8080),
        scan_buffer_seconds=max(5, min(60, _env_int("SCAN_BUFFER_SECONDS", 12))),
        request_timeout_seconds=max(5, _env_int("REQUEST_TIMEOUT_SECONDS", 12)),
        max_workers=max(1, min(12, _env_int("MAX_WORKERS", 6))),
        state_file=os.environ.get("STATE_FILE", "data/state.json").strip(),
        send_startup_message=_env_bool("SEND_STARTUP_MESSAGE", True),
        log_level=os.environ.get("LOG_LEVEL", "INFO").strip().upper(),
    )
