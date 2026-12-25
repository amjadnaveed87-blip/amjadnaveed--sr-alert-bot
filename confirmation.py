"""Advanced Liquidity Sweep, Candle Close Structure, Volume/Order-Flow & Probability Scoring Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from config import Config
from pine_engine import AnalysisResult, Candle, RetestEvent, SRLevel


@dataclass
class TradeSignal:
    symbol: str
    market: str
    source: str
    timeframe: str
    direction: str  # "BUY" or "SELL"
    level_price: float
    level_type: str  # "Support" or "Resistance"
    touch_number: int
    sr_strength_score: int
    sr_strength_tag: str
    probability_score: int
    volume_ratio: float
    pressure_pct: float  # Favorable directional pressure % (Pine or blended w/ Binance taker)
    pine_pressure_pct: float
    taker_pressure_pct: Optional[float]
    volume_label: str  # "Extreme", "High", "Elevated", "Normal", "Low"
    level_shift: str
    liquidity_swept: bool
    liquidity_summary: str
    swept_price: Optional[float]
    structure_patterns: list[str] = field(default_factory=list)
    structure_summary: str = ""
    market_bias: str = "Neutral"
    market_condition: str = "Sideways"
    adx_value: float = 0.0
    entry_price: float = 0.0
    sl_price: float = 0.0
    tp1_price: float = 0.0
    tp2_price: float = 0.0
    risk_reward: float = 0.0
    candle_time_ms: int = 0
    atr: float = 0.0
    breakdown: dict[str, int] = field(default_factory=dict)


def ordinal(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _directional_pressure(candle: Candle, direction: str) -> tuple[float, Optional[float], float]:
    """Return (blended_pct, binance_taker_pct, pine_candle_pct) in 0..100 for the setup direction."""
    pine_buy = (candle.buy_vol / candle.volume * 100.0) if candle.volume > 0 else 50.0
    pine_dir = pine_buy if direction == "BUY" else (100.0 - pine_buy)

    taker_dir: Optional[float] = None
    if candle.taker_buy_volume is not None and candle.volume > 0:
        taker_buy = max(0.0, min(100.0, (candle.taker_buy_volume / candle.volume) * 100.0))
        taker_dir = taker_buy if direction == "BUY" else (100.0 - taker_buy)
        blended = pine_dir * 0.55 + taker_dir * 0.45
    else:
        blended = pine_dir
    return round(blended, 1), (round(taker_dir, 1) if taker_dir is not None else None), round(pine_dir, 1)


def _detect_liquidity_sweep(
    candles: list[Candle],
    idx: int,
    level: SRLevel,
    direction: str,
    atr: float,
    lookback: int,
) -> tuple[bool, int, str, Optional[float]]:
    """Detect level wick sweep and prior swing liquidity (BSL/SSL) sweep."""
    c = candles[idx]
    prev_slice = candles[max(0, idx - lookback) : idx]
    if direction == "SELL":
        level_depth = c.high - level.price
        level_swept = level_depth > 0 and c.close <= level.price
        swing_high = max((b.high for b in prev_slice), default=level.price)
        swing_swept = c.high > swing_high and c.close < swing_high

        if level_swept and swing_swept:
            return (
                True,
                22,
                f"Swept level & BSL swing above {max(c.high, swing_high):g} & closed inside",
                c.high,
            )
        if level_swept:
            pts = 15 if (atr > 0 and level_depth >= atr * 0.15) else 11
            return (
                True,
                pts,
                f"Swept above level to {c.high:g} & closed inside",
                c.high,
            )
        if swing_swept:
            return (
                True,
                14,
                f"Swept prior swing liquidity above {swing_high:g} & closed back down",
                c.high,
            )
        return False, 4, "Level tapped without deep wick sweep", None

    # BUY direction
    level_depth = level.price - c.low
    level_swept = level_depth > 0 and c.close >= level.price
    swing_low = min((b.low for b in prev_slice), default=level.price)
    swing_swept = c.low < swing_low and c.close > swing_low

    if level_swept and swing_swept:
        return (
            True,
            22,
            f"Swept level & SSL swing below {min(c.low, swing_low):g} & closed inside",
            c.low,
        )
    if level_swept:
        pts = 15 if (atr > 0 and level_depth >= atr * 0.15) else 11
        return (
            True,
            pts,
            f"Swept below level to {c.low:g} & closed inside",
            c.low,
        )
    if swing_swept:
        return (
            True,
            14,
            f"Swept prior swing liquidity below {swing_low:g} & closed back up",
            c.low,
        )
    return False, 4, "Level tapped without deep wick sweep", None


def _detect_candle_structure(candles: list[Candle], idx: int, direction: str) -> tuple[int, list[str]]:
    """Detect modern high-probability candle-close price action confirmations."""
    c = candles[idx]
    prev = candles[idx - 1] if idx >= 1 else None
    prev2 = candles[idx - 2] if idx >= 2 else None
    recent_bodies = [b.body for b in candles[max(0, idx - 10) : idx]] or [c.body]
    avg_body = sum(recent_bodies) / len(recent_bodies) if recent_bodies else 0.0
    rng = c.range if c.range > 0 else 1e-12

    patterns: list[str] = []
    pts = 0

    if direction == "SELL":
        # 1) Bearish Engulfing
        if prev and prev.is_bullish and c.is_bearish and c.open >= prev.close and c.close <= prev.open and c.body > prev.body * 0.9:
            patterns.append("Bearish Engulfing")
            pts += 12

        # 2) Shooting Star / Bearish Pin Bar
        if c.upper_wick / rng >= 0.55 and c.upper_wick >= max(c.body * 1.8, rng * 0.5) and (c.close - c.low) / rng <= 0.42:
            patterns.append("Bearish Pin Bar")
            pts += 11
        elif c.upper_wick / rng >= 0.40 and (c.close - c.low) / rng <= 0.45:
            patterns.append("Rejection Wick")
            pts += 7

        # 3) Fakey (Inside-bar fakeout upward then bearish close)
        if prev and prev2 and prev.high <= prev2.high and prev.low >= prev2.low:
            if c.high > prev2.high and c.close < prev.low:
                patterns.append("Fakey Reversal")
                pts += 12

        # 4) Displacement / Strong Bearish Close
        if c.is_bearish and avg_body > 0 and c.body >= avg_body * 1.25 and (c.close - c.low) / rng <= 0.28:
            patterns.append("Bearish Displacement")
            pts += 10

        # 5) Micro-BOS / CHoCH (close below prior 3-bar low)
        if idx >= 3:
            prior_low = min(b.low for b in candles[idx - 3 : idx])
            if c.close < prior_low:
                patterns.append("Micro-BOS")
                pts += 6

        # 6) Weak close confirmation fallback
        if not patterns and c.is_bearish and (c.close - c.low) / rng <= 0.35:
            patterns.append("Strong Bearish Close")
            pts += 5
    else:
        # 1) Bullish Engulfing
        if prev and prev.is_bearish and c.is_bullish and c.open <= prev.close and c.close >= prev.open and c.body > prev.body * 0.9:
            patterns.append("Bullish Engulfing")
            pts += 12

        # 2) Hammer / Bullish Pin Bar
        if c.lower_wick / rng >= 0.55 and c.lower_wick >= max(c.body * 1.8, rng * 0.5) and (c.high - c.close) / rng <= 0.42:
            patterns.append("Bullish Pin Bar")
            pts += 11
        elif c.lower_wick / rng >= 0.40 and (c.high - c.close) / rng <= 0.45:
            patterns.append("Rejection Wick")
            pts += 7

        # 3) Fakey (Inside-bar fakeout downward then bullish close)
        if prev and prev2 and prev.high <= prev2.high and prev.low >= prev2.low:
            if c.low < prev2.low and c.close > prev.high:
                patterns.append("Fakey Reversal")
                pts += 12

        # 4) Displacement / Strong Bullish Close
        if c.is_bullish and avg_body > 0 and c.body >= avg_body * 1.25 and (c.high - c.close) / rng <= 0.28:
            patterns.append("Bullish Displacement")
            pts += 10

        # 5) Micro-BOS / CHoCH (close above prior 3-bar high)
        if idx >= 3:
            prior_high = max(b.high for b in candles[idx - 3 : idx])
            if c.close > prior_high:
                patterns.append("Micro-BOS")
                pts += 6

        # 6) Strong close confirmation fallback
        if not patterns and c.is_bullish and (c.high - c.close) / rng <= 0.35:
            patterns.append("Strong Bullish Close")
            pts += 5

    return min(16, pts), patterns


def _calc_targets(
    direction: str,
    entry: float,
    candle: Candle,
    level: SRLevel,
    active_levels: list[SRLevel],
    atr: float,
    sl_atr_buffer: float,
) -> tuple[float, float, float, float]:
    """Compute SL, TP1, TP2, and R:R using sweep wick + ATR buffer + opposite S&R."""
    buffer = max(atr * sl_atr_buffer, entry * 0.00025)
    if direction == "SELL":
        sl = max(candle.high, level.price) + buffer
        risk = max(sl - entry, atr * 0.5, entry * 0.0004)
        sl = entry + risk
        opp = sorted(
            [s.price for s in active_levels if s.sr_type == "Support" and s.price < entry - risk * 0.8],
            reverse=True,
        )
        tp1 = opp[0] if opp else (entry - risk * 1.5)
        tp2 = opp[1] if len(opp) > 1 else (entry - risk * 2.5)
        rr = abs(entry - tp1) / risk if risk > 0 else 0.0
    else:
        sl = min(candle.low, level.price) - buffer
        risk = max(entry - sl, atr * 0.5, entry * 0.0004)
        sl = entry - risk
        opp = sorted(
            [s.price for s in active_levels if s.sr_type == "Resistance" and s.price > entry + risk * 0.8]
        )
        tp1 = opp[0] if opp else (entry + risk * 1.5)
        tp2 = opp[1] if len(opp) > 1 else (entry + risk * 2.5)
        rr = abs(tp1 - entry) / risk if risk > 0 else 0.0
    return sl, tp1, tp2, round(rr, 2)


def _volume_label(vol_ratio: float) -> str:
    if vol_ratio >= 2.5:
        return "Extreme"
    if vol_ratio >= 1.8:
        return "High"
    if vol_ratio >= 1.3:
        return "Elevated"
    if vol_ratio >= 0.9:
        return "Normal"
    return "Low"


def evaluate_retest(result: AnalysisResult, evt: RetestEvent, cfg: Config) -> Optional[TradeSignal]:
    """Score a confirmed 5m retest event and return a TradeSignal (even below threshold if caller inspects)."""
    candles = result.candles
    idx = evt.candle_index
    c = evt.candle
    level = evt.level
    direction = "SELL" if level.sr_type == "Resistance" else "BUY"
    atr = result.atr_series[idx] if idx < len(result.atr_series) else 0.0
    avg_vol = result.avg_vol_series[idx] if idx < len(result.avg_vol_series) else 0.0

    # 1) Level Strength component (max 22 pts) — touches are NOT bounded!
    # Scales from Pine Script strength score (touches + volume + age).
    level_pts = int(round((level.strength_score / 100.0) * 22.0))

    # 2) Volume & Order-Flow component (max 30 pts)
    vol_ratio = (c.volume / avg_vol) if avg_vol > 0 else 0.0
    if vol_ratio >= 2.5:
        vol_pts = 15
    elif vol_ratio >= 2.0:
        vol_pts = 13
    elif vol_ratio >= 1.6:
        vol_pts = 10
    elif vol_ratio >= 1.25:
        vol_pts = 7
    elif vol_ratio >= 1.0:
        vol_pts = 4
    else:
        vol_pts = 0

    pressure_pct, taker_pct, pine_pct = _directional_pressure(c, direction)
    if pressure_pct >= 75:
        press_pts = 12
    elif pressure_pct >= 68:
        press_pts = 10
    elif pressure_pct >= 60:
        press_pts = 7
    elif pressure_pct >= 55:
        press_pts = 4
    else:
        press_pts = 0

    shift_bonus = 0
    if direction == "SELL" and level.shift_tag == "Sellers Building":
        shift_bonus = 3
    elif direction == "BUY" and level.shift_tag == "Buyers Building":
        shift_bonus = 3
    volume_total_pts = min(30, vol_pts + press_pts + shift_bonus)

    # 3) Liquidity Sweep component (max 22 pts)
    swept, sweep_pts, sweep_summary, swept_price = _detect_liquidity_sweep(
        candles, idx, level, direction, atr, cfg.sweep_lookback_bars
    )

    # 4) Candle Close Structure component (max 16 pts)
    struct_pts, patterns = _detect_candle_structure(candles, idx, direction)

    # 5) Market Bias & Risk/Reward component (max 10 pts)
    bias = result.bias.overall_bias
    if direction == "SELL":
        bias_pts = 6 if bias == "Strong Bearish" else 4 if bias == "Mild Bearish" else 2 if bias == "Neutral" else 0
        flow_pts = 2 if result.bias.sell_pressure_pct >= 55 else 0
    else:
        bias_pts = 6 if bias == "Strong Bullish" else 4 if bias == "Mild Bullish" else 2 if bias == "Neutral" else 0
        flow_pts = 2 if result.bias.buy_pressure_pct >= 55 else 0

    entry = c.close
    sl, tp1, tp2, rr = _calc_targets(direction, entry, c, level, result.active_levels, atr, cfg.sl_atr_buffer)
    rr_pts = 2 if rr >= 1.5 else (1 if rr >= 1.1 else 0)
    bias_total_pts = min(10, bias_pts + flow_pts + rr_pts)

    total_score = min(100, level_pts + volume_total_pts + sweep_pts + struct_pts + bias_total_pts)

    return TradeSignal(
        symbol=result.symbol,
        market=result.market,
        source=result.source,
        timeframe=cfg.interval,
        direction=direction,
        level_price=level.price,
        level_type=level.sr_type,
        touch_number=evt.touch_number,
        sr_strength_score=level.strength_score,
        sr_strength_tag=level.strength_tag,
        probability_score=total_score,
        volume_ratio=round(vol_ratio, 2),
        pressure_pct=pressure_pct,
        pine_pressure_pct=pine_pct,
        taker_pressure_pct=taker_pct,
        volume_label=_volume_label(vol_ratio),
        level_shift=level.shift_tag or "Stable",
        liquidity_swept=swept,
        liquidity_summary=sweep_summary,
        swept_price=swept_price,
        structure_patterns=patterns,
        structure_summary=" + ".join(patterns) if patterns else "Weak/Neutral close",
        market_bias=bias,
        market_condition=result.bias.market_condition,
        adx_value=result.bias.adx_value,
        entry_price=entry,
        sl_price=sl,
        tp1_price=tp1,
        tp2_price=tp2,
        risk_reward=rr,
        candle_time_ms=c.open_time_ms,
        atr=atr,
        breakdown={
            "level": level_pts,
            "volume": volume_total_pts,
            "liquidity": sweep_pts,
            "structure": struct_pts,
            "bias_rr": bias_total_pts,
        },
    )


def passes_alert_filters(sig: TradeSignal, cfg: Config) -> bool:
    """Gate alerts strictly by probability, volume, pressure, and optional sweep requirement."""
    if sig.probability_score < cfg.min_probability:
        return False
    if sig.volume_ratio < cfg.min_volume_ratio:
        return False
    if sig.pressure_pct < cfg.min_directional_pressure_pct:
        return False
    if cfg.require_liquidity_sweep and not sig.liquidity_swept:
        return False
    if not sig.structure_patterns:
        return False
    return True
