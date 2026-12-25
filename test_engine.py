"""Unit tests for Pine Script S&R V2.12 port, liquidity sweep, structure, scoring, data transforms & formatting."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import Config
from confirmation import evaluate_retest, ordinal, passes_alert_filters
from data_feeds import _is_stable_or_pegged, invert_candles, synthesize_cross_candles
from pine_engine import Candle, RetestEvent, SRLevel, analyze_symbol, calc_sr_strength
from state_store import StateStore
from telegram_bot import format_price, format_signal_alert


def _make_candle(
    idx: int,
    o: float,
    h: float,
    l: float,
    c: float,
    v: float = 100.0,
    taker_buy: float | None = None,
) -> Candle:
    tf_ms = 5 * 60 * 1000
    t = 1_700_000_000_000 + idx * tf_ms
    return Candle(
        open_time_ms=t,
        close_time_ms=t + tf_ms - 1,
        open=o,
        high=h,
        low=l,
        close=c,
        volume=v,
        taker_buy_volume=taker_buy,
    )


class TestPineAndConfirmation(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = Config(sr_pivot_length=5, min_strength_to_show=20.0, min_probability=70)

    def test_ordinal_formatting(self) -> None:
        self.assertEqual(ordinal(1), "1st")
        self.assertEqual(ordinal(2), "2nd")
        self.assertEqual(ordinal(3), "3rd")
        self.assertEqual(ordinal(4), "4th")
        self.assertEqual(ordinal(11), "11th")
        self.assertEqual(ordinal(12), "12th")
        self.assertEqual(ordinal(21), "21st")

    def test_pivot_detection_retest_and_strength(self) -> None:
        candles: list[Candle] = []
        # Flat base + sharp resistance pivot at index 10 (high = 110)
        for i in range(45):
            if i == 10:
                candles.append(_make_candle(i, 102, 110, 101, 103, 250))
            elif i == 25:
                # 2nd touch (retest) sweeping slightly above 110 with weak close
                candles.append(_make_candle(i, 108, 110.8, 106.5, 107.0, 180))
            elif i == 44:
                # 3rd touch (high-volume liquidity sweep + bearish engulfing)
                candles.append(_make_candle(i, 108.5, 111.5, 104.0, 104.2, 420, taker_buy=80))
            elif i == 43:
                candles.append(_make_candle(i, 105.0, 108.6, 104.8, 108.4, 150, taker_buy=120))
            else:
                base = 100.0 + (i % 4) * 0.8
                candles.append(_make_candle(i, base, base + 2.0, base - 1.0, base + 0.5, 100))

        res = analyze_symbol("BTCUSDT", "crypto", "Binance", candles, self.cfg)
        res_levels = [lv for lv in res.active_levels if lv.sr_type == "Resistance" and abs(lv.price - 110.0) < 0.01]
        self.assertTrue(len(res_levels) >= 1, "Expected resistance level at 110.0")
        lvl = res_levels[0]
        self.assertEqual(lvl.strength, 3, "Formation (1) + 2 retests = 3 touches")
        self.assertGreaterEqual(lvl.strength_score, 60)

        # Last bar should emit a retest event on resistance 110.0
        matching = [e for e in res.retests_on_last_bar if abs(e.level.price - 110.0) < 0.01]
        self.assertEqual(len(matching), 1)
        sig = evaluate_retest(res, matching[0], self.cfg)
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig.direction, "SELL")
        self.assertEqual(sig.touch_number, 3)
        self.assertTrue(sig.liquidity_swept)
        self.assertGreaterEqual(sig.probability_score, 70)
        self.assertTrue(passes_alert_filters(sig, self.cfg))
        self.assertIn("Bearish Engulfing", sig.structure_patterns)
        self.assertIsNotNone(sig.taker_pressure_pct)

        # Alert format verification
        text = format_signal_alert(sig)
        self.assertIn("HIGH PROBABILITY SETUP (SELL)", text)
        self.assertIn("3rd Touch", text)
        self.assertIn("Probability Score:", text)
        self.assertIn("Liquidity:", text)
        self.assertIn("Structure:", text)

    def test_low_volume_weak_touch_filtered_out(self) -> None:
        candles = []
        for i in range(40):
            if i == 10:
                candles.append(_make_candle(i, 102, 110, 101, 103, 120))
            elif i == 39:
                # Weak low-volume doji touching 110 without sweep or engulfing
                candles.append(_make_candle(i, 109.2, 110.0, 108.5, 109.3, 40))
            else:
                base = 100.0 + (i % 3) * 0.5
                candles.append(_make_candle(i, base, base + 1.5, base - 0.5, base + 0.3, 100))
        res = analyze_symbol("ETHUSDT", "crypto", "Binance", candles, self.cfg)
        self.assertTrue(res.retests_on_last_bar)
        sig = evaluate_retest(res, res.retests_on_last_bar[0], self.cfg)
        assert sig is not None
        self.assertLess(sig.probability_score, 70)
        self.assertFalse(passes_alert_filters(sig, self.cfg))

    def test_resistance_duplicate_bugfix(self) -> None:
        # Ensures two distinct pivot highs with no duplicate resistance near pivotLow behave correctly
        candles = []
        for i in range(60):
            if i == 10:
                candles.append(_make_candle(i, 100, 120, 99, 101, 100))
            elif i == 25:
                candles.append(_make_candle(i, 100, 101, 80, 99, 100))
            elif i == 40:
                candles.append(_make_candle(i, 100, 130, 99, 101, 100))
            else:
                candles.append(_make_candle(i, 100, 102, 98, 100, 100))
        res = analyze_symbol("SOLUSDT", "crypto", "Binance", candles, self.cfg)
        r_prices = sorted([lv.price for lv in res.all_levels if lv.sr_type == "Resistance"])
        self.assertIn(120.0, r_prices)
        self.assertIn(130.0, r_prices)

    def test_strength_unbounded_touches_scored_properly(self) -> None:
        lvl = SRLevel(
            start_time=0,
            price=100.0,
            sr_type="Support",
            strength=7,
            formation_volume=200.0,
            volume_sum=1200.0,
        )
        score = calc_sr_strength(lvl, cur_time_ms=60 * 5 * 60 * 1000, avg_volume=100.0, tf_ms=5 * 60 * 1000)
        self.assertEqual(score, 100)

    def test_forex_invert_and_cross(self) -> None:
        jpy_fut = [_make_candle(0, 0.0062, 0.0063, 0.0061, 0.00625, 500)]
        usdjpy = invert_candles(jpy_fut)
        self.assertAlmostEqual(usdjpy[0].high, 1.0 / 0.0061, places=4)
        self.assertAlmostEqual(usdjpy[0].low, 1.0 / 0.0063, places=4)
        self.assertEqual(usdjpy[0].volume, 500)

        eur_fut = [_make_candle(0, 1.07, 1.08, 1.06, 1.075, 900)]
        gbp_fut = [_make_candle(0, 1.28, 1.29, 1.27, 1.282, 400)]
        eurgbp = synthesize_cross_candles(eur_fut, gbp_fut)
        self.assertEqual(len(eurgbp), 1)
        self.assertAlmostEqual(eurgbp[0].close, 1.075 / 1.282, places=5)
        self.assertAlmostEqual(eurgbp[0].volume, 600.0, places=3)

    def test_stablecoin_auto_filter(self) -> None:
        self.assertTrue(_is_stable_or_pegged({"symbol": "NEWUSDUSDT", "lastPrice": "1.0002", "highPrice": "1.0010", "lowPrice": "0.9994"}))
        self.assertTrue(_is_stable_or_pegged({"symbol": "UUSDT", "lastPrice": "1.0000", "highPrice": "1.005", "lowPrice": "0.995"}))
        self.assertFalse(_is_stable_or_pegged({"symbol": "BTCUSDT", "lastPrice": "98000", "highPrice": "100000", "lowPrice": "95000"}))

    def test_state_store_cooldown_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "state.json")
            s1 = StateStore(p)
            key = s1.make_alert_key("BTCUSDT", "SELL", 98450.0)
            self.assertFalse(s1.is_on_cooldown(key, 20))
            s1.record_alert(key, {"symbol": "BTCUSDT", "direction": "SELL", "probability": 80})
            self.assertTrue(s1.is_on_cooldown(key, 20))
            self.assertTrue(s1.mark_candle_scanned("BTCUSDT", 1000))
            self.assertFalse(s1.mark_candle_scanned("BTCUSDT", 1000))

            s2 = StateStore(p)
            self.assertTrue(s2.is_on_cooldown(key, 20))
            self.assertEqual(s2.snapshot()["total_alerts_sent"], 1)

    def test_price_formatting(self) -> None:
        self.assertEqual(format_price(98450.123, "BTCUSDT"), "98,450.12")
        self.assertEqual(format_price(1.0745, "EURUSD"), "1.07450")
        self.assertEqual(format_price(160.7852, "USDJPY"), "160.785")
        self.assertEqual(format_price(0.00001234, "PEPEUSDT"), "0.00001234")


if __name__ == "__main__":
    unittest.main()
