"""Zero-key real-time market data feeds for Binance high-volume crypto and CME/COMEX forex & metals."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from config import Config
from pine_engine import Candle

logger = logging.getLogger(__name__)

BINANCE_HOSTS = (
    "https://data-api.binance.vision",
    "https://api.binance.com",
)

STABLECOIN_BLOCKLIST = {
    "USDCUSDT",
    "FDUSDUSDT",
    "TUSDUSDT",
    "USDPUSDT",
    "BUSDUSDT",
    "EURUSDT",
    "DAIUSDT",
    "USTCUSDT",
    "USD1USDT",
    "RLUSDUSDT",
    "XUSDUSDT",
    "AEURUSDT",
    "USDEUSDT",
    "BFUSDUSDT",
    "UUSDT",
    "PYUSDUSDT",
    "GBPUSDT",
    "TRYUSDT",
    "BRLUSDT",
    "AUDUSDT",
    "EURIUSDT",
}

LEVERAGED_SUFFIXES = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")

# Direct CME / COMEX 5m futures feeds (real exchange volume, no API key required)
FOREX_DIRECT_MAP: dict[str, tuple[str, bool]] = {
    "EURUSD": ("6E=F", False),
    "GBPUSD": ("6B=F", False),
    "USDJPY": ("6J=F", True),  # 6J is JPY/USD -> invert for USD/JPY
    "USDCHF": ("6S=F", True),  # 6S is CHF/USD -> invert for USD/CHF
    "USDCAD": ("6C=F", True),  # 6C is CAD/USD -> invert for USD/CAD
    "AUDUSD": ("6A=F", False),
    "NZDUSD": ("6N=F", False),
    "XAUUSD": ("GC=F", False),
    "XAGUSD": ("SI=F", False),
}

# Cross pairs synthesized from two real-volume CME futures legs: (num_ticker, den_ticker)
FOREX_CROSS_MAP: dict[str, tuple[str, str]] = {
    "EURGBP": ("6E=F", "6B=F"),
    "EURJPY": ("6E=F", "6J=F"),
    "GBPJPY": ("6B=F", "6J=F"),
    "AUDJPY": ("6A=F", "6J=F"),
    "EURAUD": ("6E=F", "6A=F"),
    "CADJPY": ("6C=F", "6J=F"),
    "CHFJPY": ("6S=F", "6J=F"),
    "NZDJPY": ("6N=F", "6J=F"),
    "EURCHF": ("6E=F", "6S=F"),
    "GBPCHF": ("6B=F", "6S=F"),
    "EURCAD": ("6E=F", "6C=F"),
    "GBPCAD": ("6B=F", "6C=F"),
    "GBPAUD": ("6B=F", "6A=F"),
}

FALLBACK_CRYPTO_LIST = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT",
    "DOGEUSDT", "ADAUSDT", "SUIUSDT", "LINKUSDT", "LTCUSDT",
    "AVAXUSDT", "TRXUSDT", "DOTUSDT", "NEARUSDT", "UNIUSDT",
    "PEPEUSDT", "SHIBUSDT", "TONUSDT", "ENAUSDT", "WLDUSDT",
]


def _http_get_json(url: str, timeout: int = 12):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; ShahzebSRAlertBot/1.0)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_stable_or_pegged(ticker: dict) -> bool:
    sym = ticker.get("symbol", "")
    if sym in STABLECOIN_BLOCKLIST or any(sym.endswith(s) for s in LEVERAGED_SUFFIXES):
        return True
    try:
        last = float(ticker.get("lastPrice", 0))
        high = float(ticker.get("highPrice", 0))
        low = float(ticker.get("lowPrice", 0))
    except (TypeError, ValueError):
        return True
    if last <= 0 or low <= 0:
        return True
    # Auto-skip any new USD-pegged stablecoin hovering around $1 with tiny 24h range
    if 0.96 <= last <= 1.04 and ((high - low) / low) < 0.012:
        return True
    return False


def fetch_top_binance_symbols(cfg: Config) -> list[str]:
    """Fetch highest-volume active USDT spot pairs on Binance."""
    data = None
    for host in BINANCE_HOSTS:
        try:
            data = _http_get_json(f"{host}/api/v3/ticker/24hr", timeout=cfg.request_timeout_seconds)
            if isinstance(data, list) and data:
                break
        except Exception as exc:
            logger.warning("Binance 24hr ticker failed on %s: %s", host, exc)

    selected: list[str] = []
    if isinstance(data, list) and data:
        candidates = []
        for item in data:
            sym = str(item.get("symbol", "")).upper()
            if not sym.endswith("USDT"):
                continue
            if _is_stable_or_pegged(item):
                continue
            try:
                qvol = float(item.get("quoteVolume", 0))
            except (TypeError, ValueError):
                continue
            if qvol < cfg.min_crypto_24h_quote_volume:
                continue
            candidates.append((qvol, sym))
        candidates.sort(key=lambda x: x[0], reverse=True)
        selected = [sym for _, sym in candidates[: cfg.top_crypto_count]]

    if not selected:
        logger.warning("Using fallback crypto watchlist because Binance 24hr list was unavailable.")
        selected = list(FALLBACK_CRYPTO_LIST[: cfg.top_crypto_count])

    for extra in cfg.crypto_extra_symbols:
        if extra and extra not in selected:
            selected.append(extra)
    return selected


def fetch_binance_klines(symbol: str, cfg: Config) -> tuple[list[Candle], str]:
    """Fetch confirmed closed 5m candles from Binance (with Bybit v5 fallback)."""
    now_ms = int(time.time() * 1000)
    limit = min(1000, cfg.kline_limit + 2)  # extra buffer for dropping unclosed candle

    for host in BINANCE_HOSTS:
        params = urllib.parse.urlencode({"symbol": symbol, "interval": cfg.interval, "limit": limit})
        url = f"{host}/api/v3/klines?{params}"
        try:
            rows = _http_get_json(url, timeout=cfg.request_timeout_seconds)
            if not isinstance(rows, list) or not rows:
                continue
            candles: list[Candle] = []
            for r in rows:
                open_t = int(r[0])
                close_t = int(r[6])
                if close_t > now_ms:
                    continue  # Strictly confirmed closed candles only!
                candles.append(
                    Candle(
                        open_time_ms=open_t,
                        close_time_ms=close_t,
                        open=float(r[1]),
                        high=float(r[2]),
                        low=float(r[3]),
                        close=float(r[4]),
                        volume=float(r[5]),
                        taker_buy_volume=float(r[9]) if len(r) > 9 else None,
                    )
                )
            if candles:
                return candles[-cfg.kline_limit :], "Binance"
        except urllib.error.HTTPError as exc:
            if exc.code == 451:
                logger.debug("Binance host %s geo-restricted (451), trying fallback.", host)
                continue
            logger.warning("Binance klines HTTP %s for %s on %s", exc.code, symbol, host)
        except Exception as exc:
            logger.warning("Binance klines error for %s on %s: %s", symbol, host, exc)

    # Secondary fallback: Bybit public v5 spot kline API
    try:
        params = urllib.parse.urlencode(
            {"category": "spot", "symbol": symbol, "interval": "5", "limit": min(1000, limit)}
        )
        url = f"https://api.bybit.com/v5/market/kline?{params}"
        payload = _http_get_json(url, timeout=cfg.request_timeout_seconds)
        rows = payload.get("result", {}).get("list", [])
        if rows:
            # Bybit returns newest first
            candles = []
            for r in reversed(rows):
                open_t = int(r[0])
                close_t = open_t + cfg.tf_ms - 1
                if close_t > now_ms:
                    continue
                candles.append(
                    Candle(
                        open_time_ms=open_t,
                        close_time_ms=close_t,
                        open=float(r[1]),
                        high=float(r[2]),
                        low=float(r[3]),
                        close=float(r[4]),
                        volume=float(r[5]),
                    )
                )
            if candles:
                return candles[-cfg.kline_limit :], "Bybit"
    except Exception as exc:
        logger.warning("Bybit fallback failed for %s: %s", symbol, exc)

    return [], "unavailable"


def _fetch_yahoo_futures_raw(ticker: str, cfg: Config) -> list[Candle]:
    """Fetch 5m OHLCV bars for a CME/COMEX futures ticker from Yahoo Finance."""
    now_ms = int(time.time() * 1000)
    encoded = urllib.parse.quote(ticker, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=5m&range=5d"
    try:
        payload = _http_get_json(url, timeout=cfg.request_timeout_seconds)
        res = payload["chart"]["result"][0]
        timestamps = res.get("timestamp") or []
        quote = res["indicators"]["quote"][0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        vols = quote.get("volume") or []
    except Exception as exc:
        logger.warning("Yahoo futures fetch failed for %s: %s", ticker, exc)
        return []

    candles: list[Candle] = []
    for t, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes, vols):
        if o is None or h is None or l is None or c is None:
            continue
        open_t = int(t) * 1000
        close_t = open_t + cfg.tf_ms - 1
        if close_t > now_ms:
            continue  # Strictly confirmed closed 5m candles only
        vol_f = float(v) if (v is not None and v >= 0) else 0.0
        candles.append(
            Candle(
                open_time_ms=open_t,
                close_time_ms=close_t,
                open=float(o),
                high=float(h),
                low=float(l),
                close=float(c),
                volume=vol_f,
            )
        )
    return candles


def invert_candles(candles: list[Candle]) -> list[Candle]:
    """Invert quote-per-USD futures (e.g. 6J=F JPY/USD) into standard USD/JPY candles."""
    out: list[Candle] = []
    for c in candles:
        if c.open <= 0 or c.high <= 0 or c.low <= 0 or c.close <= 0:
            continue
        inv_o = 1.0 / c.open
        inv_c = 1.0 / c.close
        inv_h = 1.0 / c.low
        inv_l = 1.0 / c.high
        out.append(
            Candle(
                open_time_ms=c.open_time_ms,
                close_time_ms=c.close_time_ms,
                open=inv_o,
                high=max(inv_h, inv_o, inv_c),
                low=min(inv_l, inv_o, inv_c),
                close=inv_c,
                volume=c.volume,
            )
        )
    return out


def synthesize_cross_candles(num_bars: list[Candle], den_bars: list[Candle]) -> list[Candle]:
    """Synthesize a Forex cross pair (e.g. EURGBP = 6E/6B) with real combined volume activity."""
    den_map = {c.open_time_ms: c for c in den_bars if c.open > 0 and c.high > 0 and c.low > 0 and c.close > 0}
    out: list[Candle] = []
    for n in num_bars:
        d = den_map.get(n.open_time_ms)
        if d is None or n.open <= 0 or n.low <= 0 or n.close <= 0:
            continue
        o = n.open / d.open
        c = n.close / d.close
        # Bounded realistic wick estimation using same-bar anchors (avoids extreme async ratio wicks)
        candidates = [o, c, n.high / d.close, n.low / d.close, n.close / d.low, n.close / d.high]
        h = max(candidates)
        l = min(candidates)
        # Geometric mean preserves relative volume spikes from both legs
        if n.volume > 0 and d.volume > 0:
            vol = (n.volume * d.volume) ** 0.5
        else:
            vol = n.volume + d.volume
        out.append(
            Candle(
                open_time_ms=n.open_time_ms,
                close_time_ms=n.close_time_ms,
                open=o,
                high=h,
                low=l,
                close=c,
                volume=vol,
            )
        )
    return out


def fetch_forex_batch(pairs: list[str], cfg: Config) -> dict[str, tuple[list[Candle], str]]:
    """Fetch all requested forex/metals pairs using cached shared CME futures legs."""
    needed_tickers: set[str] = set()
    for p in pairs:
        if p in FOREX_DIRECT_MAP:
            needed_tickers.add(FOREX_DIRECT_MAP[p][0])
        elif p in FOREX_CROSS_MAP:
            needed_tickers.update(FOREX_CROSS_MAP[p])

    leg_cache: dict[str, list[Candle]] = {}
    for ticker in sorted(needed_tickers):
        leg_cache[ticker] = _fetch_yahoo_futures_raw(ticker, cfg)

    results: dict[str, tuple[list[Candle], str]] = {}
    for p in pairs:
        if p in FOREX_DIRECT_MAP:
            ticker, should_invert = FOREX_DIRECT_MAP[p]
            raw = leg_cache.get(ticker, [])
            bars = invert_candles(raw) if should_invert else raw
            if bars:
                src = f"COMEX ({ticker})" if p in {"XAUUSD", "XAGUSD"} else f"CME ({ticker})"
                results[p] = (bars[-cfg.kline_limit :], src)
        elif p in FOREX_CROSS_MAP:
            t1, t2 = FOREX_CROSS_MAP[p]
            b1 = leg_cache.get(t1, [])
            b2 = leg_cache.get(t2, [])
            if b1 and b2:
                cross = synthesize_cross_candles(b1, b2)
                if cross:
                    results[p] = (cross[-cfg.kline_limit :], f"CME Cross ({t1}/{t2})")
        else:
            logger.warning("Unsupported forex pair requested: %s", p)
    return results
