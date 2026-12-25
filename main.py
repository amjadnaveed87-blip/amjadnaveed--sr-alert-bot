"""24/7 Real-Time 5m Crypto & Forex High-Probability Alert Bot.

Based on 'PREMIUM LEVEL | SHAHZEB TRADES' (S&R V2.12 Pine Script).
Zero third-party dependencies — runs with Python 3.10+ standard library.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import html
import logging
import signal
import sys
import threading
import time
from typing import Any, Optional

from config import Config, load_config
from confirmation import TradeSignal, evaluate_retest, ordinal, passes_alert_filters
from data_feeds import fetch_binance_klines, fetch_forex_batch, fetch_top_binance_symbols
from pine_engine import AnalysisResult, analyze_symbol
from state_store import StateStore
from status_server import start_status_server
from telegram_bot import TelegramBot, format_price

logger = logging.getLogger("shahzeb_bot")


def _utc_str(ts: Optional[float] = None) -> str:
    d = dt.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=dt.timezone.utc)
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _seconds_until_next_candle_close(tf_seconds: int = 300, buffer_seconds: int = 12) -> float:
    now = time.time()
    next_close = ((int(now) // tf_seconds) + 1) * tf_seconds
    wait = (next_close + buffer_seconds) - now
    if wait < 5.0:
        wait += tf_seconds
    return wait


class ScannerApp:
    def __init__(self, cfg: Config, dry_run: bool = False) -> None:
        self.cfg = cfg
        self.dry_run = dry_run
        self.store = StateStore(cfg.state_file)
        self.bot = TelegramBot(cfg)
        self._stop = threading.Event()
        self._lock = threading.Lock()

        self.crypto_pairs: list[str] = []
        self.forex_pairs: list[str] = list(cfg.forex_pairs) if cfg.enable_forex else []
        self.last_crypto_refresh: float = 0.0
        self.last_scan_utc: str = "Starting..."
        self.last_scan_seconds: float = 0.0
        self.latest_results: dict[str, AnalysisResult] = {}

    def refresh_crypto_pairs_if_needed(self, force: bool = False) -> None:
        if not self.cfg.enable_crypto:
            self.crypto_pairs = []
            return
        age_hours = (time.time() - self.last_crypto_refresh) / 3600.0
        if not force and self.crypto_pairs and age_hours < self.cfg.crypto_refresh_hours:
            return
        pairs = fetch_top_binance_symbols(self.cfg)
        with self._lock:
            self.crypto_pairs = pairs
            self.last_crypto_refresh = time.time()
        logger.info("Monitored Binance high-volume crypto pairs (%d): %s", len(pairs), ", ".join(pairs))

    def _process_analysis(self, res: AnalysisResult, allow_alerts: bool) -> list[TradeSignal]:
        if not res.candles:
            return []
        with self._lock:
            self.latest_results[res.symbol] = res

        last_candle = res.candles[-1]
        is_new_candle = self.store.mark_candle_scanned(res.symbol, last_candle.open_time_ms)
        if not is_new_candle:
            return []

        triggered: list[TradeSignal] = []
        for evt in res.retests_on_last_bar:
            sig = evaluate_retest(res, evt, self.cfg)
            if sig is None:
                continue
            if not passes_alert_filters(sig, self.cfg):
                logger.debug(
                    "Filtered %s %s (%s): prob=%d%% vol=%.2fx press=%.0f%% sweep=%s [%s]",
                    sig.symbol,
                    sig.direction,
                    ordinal(sig.touch_number),
                    sig.probability_score,
                    sig.volume_ratio,
                    sig.pressure_pct,
                    sig.liquidity_swept,
                    sig.structure_summary,
                )
                continue

            triggered.append(sig)
            if not allow_alerts or self.store.is_paused():
                continue

            key = self.store.make_alert_key(sig.symbol, sig.direction, sig.level_price)
            if self.store.is_on_cooldown(key, self.cfg.alert_cooldown_minutes):
                logger.info("Cooldown active for %s, skipping duplicate alert.", key)
                continue

            sent = False
            if self.dry_run or not self.bot.is_configured:
                logger.info(
                    "[ALERT] %s %s | Prob %d%% | %s Touch | Level %s | Vol %.2fx (%.0f%%) | %s | %s",
                    sig.symbol,
                    sig.direction,
                    sig.probability_score,
                    ordinal(sig.touch_number),
                    format_price(sig.level_price, sig.symbol),
                    sig.volume_ratio,
                    sig.pressure_pct,
                    sig.liquidity_summary,
                    sig.structure_summary,
                )
                sent = True
            else:
                sent = self.bot.send_signal(sig)
                if sent:
                    logger.info(
                        "Telegram alert sent: %s %s (%d%%, %s touch)",
                        sig.symbol,
                        sig.direction,
                        sig.probability_score,
                        ordinal(sig.touch_number),
                    )
            if sent:
                self.store.record_alert(
                    key,
                    {
                        "symbol": sig.symbol,
                        "direction": sig.direction,
                        "probability": sig.probability_score,
                        "touch": f"{ordinal(sig.touch_number)}",
                        "level": format_price(sig.level_price, sig.symbol),
                        "time": _utc_str(),
                    },
                )
        return triggered

    def _scan_crypto_symbol(self, symbol: str) -> Optional[AnalysisResult]:
        candles, source = fetch_binance_klines(symbol, self.cfg)
        if len(candles) < (self.cfg.sr_pivot_length * 2 + 25):
            return None
        return analyze_symbol(symbol, "crypto", source, candles, self.cfg)

    def run_scan_cycle(self, allow_alerts: bool = True) -> dict[str, Any]:
        t0 = time.time()
        self.refresh_crypto_pairs_if_needed()

        scanned = 0
        signals_found: list[TradeSignal] = []

        # 1) Crypto (parallelized cleanly)
        crypto_list = list(self.crypto_pairs)
        if crypto_list:
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.cfg.max_workers) as pool:
                future_map = {pool.submit(self._scan_crypto_symbol, sym): sym for sym in crypto_list}
                for fut in concurrent.futures.as_completed(future_map):
                    sym = future_map[fut]
                    try:
                        res = fut.result()
                        if res is not None:
                            scanned += 1
                            signals_found.extend(self._process_analysis(res, allow_alerts=allow_alerts))
                    except Exception as exc:
                        logger.warning("Crypto scan error on %s: %s", sym, exc)

        # 2) Forex & Metals (shared cached CME/COMEX legs)
        if self.forex_pairs:
            try:
                fx_batch = fetch_forex_batch(self.forex_pairs, self.cfg)
                for sym, (candles, source) in fx_batch.items():
                    if len(candles) < (self.cfg.sr_pivot_length * 2 + 25):
                        continue
                    try:
                        res = analyze_symbol(sym, "forex", source, candles, self.cfg)
                        scanned += 1
                        signals_found.extend(self._process_analysis(res, allow_alerts=allow_alerts))
                    except Exception as exc:
                        logger.warning("Forex analysis error on %s: %s", sym, exc)
            except Exception as exc:
                logger.warning("Forex batch fetch error: %s", exc)

        elapsed = time.time() - t0
        with self._lock:
            self.last_scan_utc = _utc_str()
            self.last_scan_seconds = elapsed
        logger.info(
            "Scan complete: %d pairs in %.1fs | %d high-prob signal(s) >= %d%%",
            scanned,
            elapsed,
            len(signals_found),
            self.cfg.min_probability,
        )
        return {"scanned": scanned, "elapsed": elapsed, "signals": signals_found}

    def get_status(self) -> dict[str, Any]:
        snap = self.store.snapshot()
        with self._lock:
            crypto = list(self.crypto_pairs)
            forex = list(self.forex_pairs)
            last_scan = self.last_scan_utc
            last_sec = self.last_scan_seconds
        return {
            "paused": snap["paused"],
            "total_alerts_sent": snap["total_alerts_sent"],
            "recent_alerts": snap["recent_alerts"],
            "crypto_pairs": crypto,
            "forex_pairs": forex,
            "total_pairs": len(crypto) + len(forex),
            "min_probability": self.cfg.min_probability,
            "last_scan_utc": last_scan,
            "last_scan_seconds": last_sec,
            "telegram_configured": self.bot.is_configured,
        }

    def _build_sample_signal(self) -> TradeSignal:
        return TradeSignal(
            symbol="BTCUSDT",
            market="crypto",
            source="Binance",
            timeframe="5m",
            direction="SELL",
            level_price=98450.00,
            level_type="Resistance",
            touch_number=2,
            sr_strength_score=74,
            sr_strength_tag="STRONG",
            probability_score=84,
            volume_ratio=2.14,
            pressure_pct=76.0,
            pine_pressure_pct=78.0,
            taker_pressure_pct=73.5,
            volume_label="High",
            level_shift="Sellers Building",
            liquidity_swept=True,
            liquidity_summary="Swept level & BSL swing above 98,495 & closed inside",
            swept_price=98495.0,
            structure_patterns=["Bearish Engulfing", "Micro-BOS"],
            structure_summary="Bearish Engulfing + Micro-BOS",
            market_bias="Strong Bearish",
            market_condition="Trending",
            adx_value=26.4,
            entry_price=98425.00,
            sl_price=98535.00,
            tp1_price=98150.00,
            tp2_price=97920.00,
            risk_reward=2.50,
            candle_time_ms=int(time.time() * 1000),
            atr=48.0,
            breakdown={"level": 16, "volume": 26, "liquidity": 22, "structure": 16, "bias_rr": 10},
        )

    def handle_command(self, cmd: str, arg: str) -> str:
        if cmd in ("/start", "/help"):
            return (
                "🤖 <b>PREMIUM LEVEL | SHAHZEB TRADES BOT</b>\n\n"
                "Commands:\n"
                "• /status — Live scanner health &amp; stats\n"
                "• /pairs — Monitored crypto &amp; forex list\n"
                "• /levels <code>BTCUSDT</code> — Active S&amp;R levels &amp; bias\n"
                "• /top — Radar of nearest approaching levels\n"
                "• /history — Last high-probability alerts\n"
                "• /test — Send sample formatted alert\n"
                "• /pause — Pause alerts\n"
                "• /resume — Resume alerts"
            )

        if cmd == "/status":
            s = self.get_status()
            state = "⏸ PAUSED" if s["paused"] else "✅ LIVE 24/7"
            return (
                f"📡 <b>Scanner Status:</b> {state}\n"
                f"<b>Pairs:</b> {s['total_pairs']} ({len(s['crypto_pairs'])} Crypto + {len(s['forex_pairs'])} Forex)\n"
                f"<b>Timeframe:</b> {self.cfg.interval}\n"
                f"<b>Min Probability:</b> {self.cfg.min_probability}% | <b>Min Vol:</b> {self.cfg.min_volume_ratio}x\n"
                f"<b>Last Scan:</b> {html.escape(s['last_scan_utc'])} UTC ({s['last_scan_seconds']:.1f}s)\n"
                f"<b>Total Alerts Sent:</b> {s['total_alerts_sent']}"
            )

        if cmd == "/pairs":
            with self._lock:
                c = ", ".join(self.crypto_pairs) or "None"
                f = ", ".join(self.forex_pairs) or "None"
            return (
                f"🪙 <b>Binance High-Volume Crypto ({len(self.crypto_pairs)}):</b>\n<code>{html.escape(c)}</code>\n\n"
                f"💱 <b>Forex &amp; Metals ({len(self.forex_pairs)}):</b>\n<code>{html.escape(f)}</code>"
            )

        if cmd == "/pause":
            self.store.set_paused(True)
            return "⏸ Alerts paused. Send /resume anytime to continue."

        if cmd == "/resume":
            self.store.set_paused(False)
            return "✅ Alerts resumed! Monitoring every 5m close."

        if cmd == "/test":
            self.bot.send_signal(self._build_sample_signal(), is_test=True)
            return ""

        if cmd == "/history":
            hist = self.store.snapshot()["recent_alerts"][:10]
            if not hist:
                return "📭 Abhi tak koi 70%+ alert trigger nahi hua."
            lines = ["🧾 <b>Recent Alerts:</b>"]
            for h in hist:
                e = "🔴" if h.get("direction") == "SELL" else "🟢"
                lines.append(
                    f"{e} <code>{html.escape(str(h.get('symbol')))}</code> {html.escape(str(h.get('direction')))} "
                    f"<b>{h.get('probability')}%</b> ({html.escape(str(h.get('touch')))}) @ {html.escape(str(h.get('level')))}"
                )
            return "\n".join(lines)

        if cmd == "/levels":
            sym = arg.upper().replace("/", "").strip()
            if not sym:
                return "Usage: <code>/levels BTCUSDT</code> ya <code>/levels XAUUSD</code>"
            with self._lock:
                res = self.latest_results.get(sym)
            if res is None:
                return f"❌ <code>{html.escape(sym)}</code> abhi monitored cache mein nahi hai. /pairs check karein."
            last_c = res.candles[-1]
            b = res.bias
            lines = [
                f"📐 <b>{html.escape(res.symbol)} ({self.cfg.interval})</b> — Price: <code>{format_price(last_c.close, res.symbol)}</code>",
                f"<b>Bias:</b> {html.escape(b.overall_bias)} (1H: {b.trend_1h}, 15M: {b.trend_15m})",
                f"<b>Condition:</b> {b.market_condition} (ADX {b.adx_value:.1f}) | Flow: 🟢{b.buy_pressure_pct}% 🔴{b.sell_pressure_pct}%",
                "",
                "<b>Active S&amp;R Levels:</b>",
            ]
            if not res.active_levels:
                lines.append("• No active levels above minimum strength.")
            else:
                for lv in sorted(res.active_levels, key=lambda x: x.price, reverse=True):
                    tag = "RES" if lv.sr_type == "Resistance" else "SUP"
                    dist_pct = ((lv.price - last_c.close) / last_c.close) * 100.0 if last_c.close else 0.0
                    lines.append(
                        f"• <b>{tag}</b> {format_price(lv.price, res.symbol)} ({dist_pct:+.2f}%) | "
                        f"{lv.strength_score}% {lv.strength_tag} | {ordinal(lv.strength)} | "
                        f"🟢{lv.buyer_pct}% 🔴{lv.seller_pct}%"
                    )
            lines.append(f"\n<i>Source: {html.escape(res.source)}</i>")
            return "\n".join(lines)

        if cmd == "/top":
            approaching: list[tuple[float, str, str, float, int, int]] = []
            with self._lock:
                items = list(self.latest_results.values())
            for res in items:
                if not res.candles or not res.active_levels:
                    continue
                price = res.candles[-1].close
                if price <= 0:
                    continue
                for lv in res.active_levels:
                    dist = abs(lv.price - price) / price * 100.0
                    approaching.append((dist, res.symbol, lv.sr_type, lv.price, lv.strength_score, lv.strength))
            approaching.sort(key=lambda x: x[0])
            if not approaching:
                return "⏳ Radar warming up — pehle scan ka wait karein."
            lines = ["🎯 <b>Nearest Active Levels (Radar):</b>"]
            for dist, sym, ltype, lprice, sc, touches in approaching[:10]:
                tag = "R" if ltype == "Resistance" else "S"
                lines.append(
                    f"• <code>{sym}</code> [{tag}] {format_price(lprice, sym)} — <b>{dist:.2f}%</b> away | {sc}% | {ordinal(touches)}"
                )
            return "\n".join(lines)

        return "Unknown command. /help bhejein."

    def _telegram_poll_loop(self) -> None:
        logger.info("Telegram command listener active (owner chat_id protected).")
        while not self._stop.is_set():
            try:
                self.bot.poll_once(self.handle_command)
            except Exception as exc:
                logger.warning("Telegram poll loop error: %s", exc)
                time.sleep(5)

    def run_forever(self) -> None:
        start_status_server(self.cfg.port, self.get_status)
        logger.info("Status & /health server listening on port %d", self.cfg.port)

        if self.cfg.telegram_poll_commands and self.bot.is_configured and not self.dry_run:
            t = threading.Thread(target=self._telegram_poll_loop, name="tg-poll", daemon=True)
            t.start()

        # First scan warms caches and checks current confirmed candle immediately
        self.refresh_crypto_pairs_if_needed(force=True)
        if self.cfg.send_startup_message and self.bot.is_configured and not self.dry_run:
            self.bot.send_message(
                f"✅ <b>Shahzeb S&amp;R 24/7 Alert Bot Started!</b>\n"
                f"• Crypto: {len(self.crypto_pairs)} high-volume Binance pairs\n"
                f"• Forex &amp; Metals: {len(self.forex_pairs)} pairs\n"
                f"• Timeframe: {self.cfg.interval} | Min Probability: <b>{self.cfg.min_probability}%</b>\n"
                f"• Send /status or /top anytime from mobile."
            )

        self.run_scan_cycle(allow_alerts=True)

        while not self._stop.is_set():
            wait_sec = _seconds_until_next_candle_close(
                tf_seconds=self.cfg.tf_ms // 1000,
                buffer_seconds=self.cfg.scan_buffer_seconds,
            )
            logger.debug("Sleeping %.1fs until next %s candle close...", wait_sec, self.cfg.interval)
            if self._stop.wait(timeout=wait_sec):
                break
            self.run_scan_cycle(allow_alerts=True)

    def stop(self) -> None:
        self._stop.set()


def main() -> int:
    parser = argparse.ArgumentParser(description="Shahzeb S&R 5m Telegram Alert Bot")
    parser.add_argument("--once", action="store_true", help="Run a single scan cycle and exit")
    parser.add_argument("--dry-run", action="store_true", help="Log alerts to stdout instead of Telegram")
    args = parser.parse_args()

    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        if not args.dry_run:
            logger.warning(
                "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set — running in dry-run logging mode until configured."
            )

    app = ScannerApp(cfg, dry_run=args.dry_run)
    signal.signal(signal.SIGTERM, lambda *_: app.stop())
    signal.signal(signal.SIGINT, lambda *_: app.stop())

    if args.once:
        app.run_scan_cycle(allow_alerts=True)
        return 0

    app.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
