"""Telegram alert formatter (matching user-approved sample) & secure mobile command handler."""

from __future__ import annotations

import html
import json
import logging
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from config import Config
from confirmation import TradeSignal, ordinal

logger = logging.getLogger(__name__)


def format_price(price: float, symbol: str = "") -> str:
    sym = symbol.upper()
    if sym.endswith("JPY"):
        return f"{price:,.3f}"
    if sym in {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF", "EURGBP", "EURAUD", "EURCHF", "GBPCHF", "EURCAD", "GBPCAD", "GBPAUD"}:
        return f"{price:.5f}"
    if price >= 1000:
        return f"{price:,.2f}"
    if price >= 10:
        return f"{price:,.3f}"
    if price >= 1:
        return f"{price:.4f}"
    if price >= 0.01:
        return f"{price:.5f}"
    return f"{price:.8f}".rstrip("0")


def format_signal_alert(sig: TradeSignal, is_test: bool = False) -> str:
    """Format high-probability alert matching the approved sample style."""
    dir_emoji = "🔴" if sig.direction == "SELL" else "🟢"
    press_label = "Selling Volume" if sig.direction == "SELL" else "Buying Volume"
    vol_detail = f"{sig.volume_label} ({sig.volume_ratio:.2f}x avg | {sig.pressure_pct:.0f}% {'sell' if sig.direction == 'SELL' else 'buy'} pressure)"
    if sig.taker_pressure_pct is not None:
        vol_detail += f"\n  └ Order-flow taker: {sig.taker_pressure_pct:.0f}% | Candle: {sig.pine_pressure_pct:.0f}%"

    sl_word = "Above" if sig.direction == "SELL" else "Below"
    header = "🧪 <b>SAMPLE TEST ALERT</b>\n" if is_test else ""

    msg = (
        f"{header}"
        f"🚨 <b>HIGH PROBABILITY SETUP ({sig.direction})</b> {dir_emoji}\n"
        f"<b>Pair:</b> <code>{html.escape(sig.symbol)}</code> | <b>TF:</b> {html.escape(sig.timeframe)}\n"
        f"<b>Level:</b> {format_price(sig.level_price, sig.symbol)} ({html.escape(sig.level_type)} — <b>{ordinal(sig.touch_number)} Touch</b>)\n"
        f"<b>Probability Score:</b> <b>{sig.probability_score}%</b> ✅\n"
        f"<b>Zone Strength:</b> {sig.sr_strength_score}% ({html.escape(sig.sr_strength_tag)}) | {html.escape(sig.level_shift)}\n\n"
        f"📊 <b>Checks:</b>\n"
        f"• <b>{press_label}:</b> {html.escape(vol_detail)}\n"
        f"• <b>Liquidity:</b> {html.escape(sig.liquidity_summary)}\n"
        f"• <b>Structure:</b> {html.escape(sig.structure_summary)}\n"
        f"• <b>Market Bias:</b> {html.escape(sig.market_bias)} ({html.escape(sig.market_condition)}, ADX {sig.adx_value:.1f})\n\n"
        f"🎯 <b>Trade Reference:</b>\n"
        f"• <b>Entry Zone:</b> {format_price(sig.entry_price, sig.symbol)}\n"
        f"• <b>SL Ref:</b> {sl_word} {format_price(sig.sl_price, sig.symbol)}\n"
        f"• <b>TP1 / TP2:</b> {format_price(sig.tp1_price, sig.symbol)} / {format_price(sig.tp2_price, sig.symbol)} (RR {sig.risk_reward:.2f})\n\n"
        f"<i>Source: {html.escape(sig.source)} | Breakdown L{sig.breakdown.get('level',0)} V{sig.breakdown.get('volume',0)} "
        f"Liq{sig.breakdown.get('liquidity',0)} S{sig.breakdown.get('structure',0)} B{sig.breakdown.get('bias_rr',0)}</i>"
    )
    return msg


class TelegramBot:
    def __init__(self, cfg: Config) -> None:
        self.token = cfg.telegram_bot_token
        self.chat_id = str(cfg.telegram_chat_id).strip()
        self.timeout = max(10, cfg.request_timeout_seconds)
        self._last_update_id = 0

    @property
    def is_configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def _post(self, method: str, payload: dict[str, Any], timeout: Optional[int] = None) -> Optional[dict]:
        if not self.token:
            return None
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self._api_url(method),
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            # Never log token/URL!
            logger.warning("Telegram API %s failed: %s", method, exc.__class__.__name__)
            return None

    def send_message(self, text: str, chat_id: Optional[str] = None, disable_preview: bool = True) -> bool:
        target = str(chat_id or self.chat_id).strip()
        if not self.token or not target:
            logger.info("[DRY-RUN TELEGRAM]\n%s", text)
            return False
        res = self._post(
            "sendMessage",
            {
                "chat_id": target,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": disable_preview,
            },
        )
        return bool(res and res.get("ok"))

    def send_signal(self, sig: TradeSignal, is_test: bool = False) -> bool:
        return self.send_message(format_signal_alert(sig, is_test=is_test))

    def poll_once(self, on_command: Callable[[str, str], str]) -> None:
        """Long-poll Telegram updates and execute authorized commands from owner chat_id only."""
        if not self.is_configured:
            return
        params = urllib.parse.urlencode(
            {
                "offset": self._last_update_id + 1,
                "timeout": 20,
                "allowed_updates": json.dumps(["message"]),
            }
        )
        url = f"{self._api_url('getUpdates')}?{params}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=28) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return

        if not payload or not payload.get("ok"):
            return

        for upd in payload.get("result", []):
            upd_id = int(upd.get("update_id", 0))
            if upd_id > self._last_update_id:
                self._last_update_id = upd_id
            msg = upd.get("message") or {}
            chat = msg.get("chat") or {}
            incoming_chat_id = str(chat.get("id", "")).strip()
            text = (msg.get("text") or "").strip()
            if not text.startswith("/"):
                continue
            # Strict authorization: only the owner's configured TELEGRAM_CHAT_ID can run commands
            if incoming_chat_id != self.chat_id:
                logger.warning("Ignored unauthorized Telegram command from chat_id=%s", incoming_chat_id)
                continue
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@")[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            try:
                reply = on_command(cmd, arg)
                if reply:
                    self.send_message(reply, chat_id=incoming_chat_id)
            except Exception as exc:
                logger.exception("Command handler error for %s: %s", cmd, exc)
                self.send_message(f"⚠️ Command error: {html.escape(str(exc))}", chat_id=incoming_chat_id)
