"""Faithful Python port of 'PREMIUM LEVEL | SHAHZEB TRADES' (S&R V2.12 Pine Script v6).

Includes one intentional bugfix vs the original Pine script:
- Line 342 (Find Resistances) checked `pivotLow` instead of `pivotHigh` for the
  too-close duplicate check. This port compares resistances against `pivotHigh`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from config import Config


@dataclass
class Candle:
    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy_volume: Optional[float] = None  # Provided natively by Binance spot klines

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def upper_wick(self) -> float:
        return self.high - max(self.open, self.close)

    @property
    def lower_wick(self) -> float:
        return min(self.open, self.close) - self.low

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open

    @property
    def buy_vol(self) -> float:
        """Exact Pine formula: volume * (close - low) / (high - low)."""
        if self.range != 0:
            return self.volume * (self.close - self.low) / self.range
        return self.volume * 0.5

    @property
    def sell_vol(self) -> float:
        """Exact Pine formula: volume * (high - close) / (high - low)."""
        if self.range != 0:
            return self.volume * (self.high - self.close) / self.range
        return self.volume * 0.5


@dataclass
class SRLevel:
    start_time: int
    price: float
    sr_type: str  # "Support" or "Resistance"
    strength: int = 1  # Total touches including formation pivot
    timeframe_str: str = "5m"
    ephemeral: bool = False
    break_time: Optional[int] = None
    retest_times: list[int] = field(default_factory=list)  # Most recent first
    formation_volume: float = 0.0
    volume_sum: float = 0.0
    buy_volume_sum: float = 0.0
    sell_volume_sum: float = 0.0
    retest_buy_vols: list[float] = field(default_factory=list)  # Most recent first
    retest_sell_vols: list[float] = field(default_factory=list)  # Most recent first

    # Computed metrics populated after replay
    strength_score: int = 0
    strength_tag: str = "WEAK"
    buyer_pct: int = 50
    seller_pct: int = 50
    recent_buy_pct: Optional[int] = None
    shift_tag: str = ""
    age_bars: int = 0


@dataclass
class MarketBias:
    overall_bias: str
    trend_1h: str
    trend_15m: str
    adx_value: float
    market_condition: str  # "Trending" or "Sideways"
    buy_pressure_pct: int
    sell_pressure_pct: int


@dataclass
class RetestEvent:
    level: SRLevel
    candle: Candle
    candle_index: int
    touch_number: int


@dataclass
class AnalysisResult:
    symbol: str
    market: str
    source: str
    candles: list[Candle]
    atr_series: list[float]
    avg_vol_series: list[float]
    active_levels: list[SRLevel]
    all_levels: list[SRLevel]
    retests_on_last_bar: list[RetestEvent]
    breaks_on_last_bar: list[SRLevel]
    bias: MarketBias


def _wilder_rma(values: list[float], length: int) -> list[float]:
    """Matches TradingView ta.rma exactly (SMA seed, then Wilder smoothing)."""
    n = len(values)
    out = [0.0] * n
    if n == 0:
        return out
    alpha = 1.0 / length
    seed_end = min(length, n)
    running = 0.0
    for i in range(seed_end):
        running += values[i]
        out[i] = running / (i + 1)
    prev = out[seed_end - 1]
    for i in range(seed_end, n):
        prev = alpha * values[i] + (1.0 - alpha) * prev
        out[i] = prev
    return out


def calc_atr(candles: list[Candle], length: int = 20) -> list[float]:
    if not candles:
        return []
    tr = [candles[0].range]
    for i in range(1, len(candles)):
        c = candles[i]
        prev_close = candles[i - 1].close
        tr.append(max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close)))
    return _wilder_rma(tr, length)


def calc_sma(values: list[float], length: int) -> list[float]:
    out = []
    window_sum = 0.0
    for i, v in enumerate(values):
        window_sum += v
        if i >= length:
            window_sum -= values[i - length]
            out.append(window_sum / length)
        else:
            out.append(window_sum / (i + 1))
    return out


def calc_ema(values: list[float], length: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (length + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def calc_adx(candles: list[Candle], length: int = 14) -> float:
    """Matches TradingView ta.dmi(length, length) ADX value on the latest bar."""
    n = len(candles)
    if n < length * 2:
        return 0.0
    tr = [0.0]
    plus_dm = [0.0]
    minus_dm = [0.0]
    for i in range(1, n):
        up = candles[i].high - candles[i - 1].high
        down = candles[i - 1].low - candles[i].low
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
        prev_c = candles[i - 1].close
        tr.append(
            max(
                candles[i].high - candles[i].low,
                abs(candles[i].high - prev_c),
                abs(candles[i].low - prev_c),
            )
        )
    tr_rma = _wilder_rma(tr, length)
    plus_rma = _wilder_rma(plus_dm, length)
    minus_rma = _wilder_rma(minus_dm, length)

    dx = []
    for i in range(n):
        if tr_rma[i] == 0:
            dx.append(0.0)
            continue
        pdi = 100.0 * plus_rma[i] / tr_rma[i]
        mdi = 100.0 * minus_rma[i] / tr_rma[i]
        denom = pdi + mdi
        dx.append(100.0 * abs(pdi - mdi) / denom if denom != 0 else 0.0)
    adx_series = _wilder_rma(dx, length)
    return adx_series[-1]


def resample_closes(candles: list[Candle], bucket_minutes: int) -> list[float]:
    """Resample 5m candles into higher-timeframe closes (15m / 1h) aligned to clock."""
    if not candles:
        return []
    bucket_ms = bucket_minutes * 60 * 1000
    closes: list[float] = []
    cur_bucket: Optional[int] = None
    for c in candles:
        b = c.open_time_ms // bucket_ms
        if cur_bucket is None or b != cur_bucket:
            closes.append(c.close)
            cur_bucket = b
        else:
            closes[-1] = c.close
    return closes


def _trend_from_closes(closes: list[float]) -> str:
    if len(closes) < 50:
        if len(closes) < 20:
            return "Neutral"
        ema20 = calc_ema(closes, 20)[-1]
        if closes[-1] > ema20:
            return "Bullish"
        if closes[-1] < ema20:
            return "Bearish"
        return "Neutral"
    ema20 = calc_ema(closes, 20)[-1]
    ema50 = calc_ema(closes, 50)[-1]
    cur = closes[-1]
    if cur > ema20 and ema20 > ema50:
        return "Bullish"
    if cur < ema20 and ema20 < ema50:
        return "Bearish"
    return "Neutral"


def calc_market_bias(candles: list[Candle], cfg: Config) -> MarketBias:
    closes_1h = resample_closes(candles, 60)
    closes_15m = resample_closes(candles, 15)
    t1h = _trend_from_closes(closes_1h)
    t15m = _trend_from_closes(closes_15m)

    if t1h == "Bullish" and t15m == "Bullish":
        overall = "Strong Bullish"
    elif t1h == "Bearish" and t15m == "Bearish":
        overall = "Strong Bearish"
    elif t1h == "Bullish" or t15m == "Bullish":
        overall = "Mild Bullish"
    elif t1h == "Bearish" or t15m == "Bearish":
        overall = "Mild Bearish"
    else:
        overall = "Neutral"

    adx_val = calc_adx(candles, cfg.adx_length)
    condition = "Trending" if adx_val >= cfg.adx_threshold else "Sideways"

    lookback = candles[-cfg.pressure_lookback :] if candles else []
    buy_sum = sum(c.buy_vol for c in lookback)
    sell_sum = sum(c.sell_vol for c in lookback)
    total = buy_sum + sell_sum
    buy_pct = round((buy_sum / total) * 100) if total > 0 else 50
    return MarketBias(
        overall_bias=overall,
        trend_1h=t1h,
        trend_15m=t15m,
        adx_value=round(adx_val, 1),
        market_condition=condition,
        buy_pressure_pct=buy_pct,
        sell_pressure_pct=100 - buy_pct,
    )


def _is_pivot_high(candles: list[Candle], center: int, length: int) -> bool:
    """Matches TradingView ta.pivothigh(length, length): strictly higher on right, >= on left."""
    val = candles[center].high
    for i in range(center - length, center):
        if candles[i].high > val:
            return False
    for i in range(center + 1, center + length + 1):
        if candles[i].high >= val:
            return False
    return True


def _is_pivot_low(candles: list[Candle], center: int, length: int) -> bool:
    """Matches TradingView ta.pivotlow(length, length): strictly lower on right, <= on left."""
    val = candles[center].low
    for i in range(center - length, center):
        if candles[i].low < val:
            return False
    for i in range(center + 1, center + length + 1):
        if candles[i].low <= val:
            return False
    return True


def calc_sr_strength(level: SRLevel, cur_time_ms: int, avg_volume: float, tf_ms: int) -> int:
    """Exact Pine Script calcSRStrength formula (45% touches, 30% volume, 25% age)."""
    touches = level.strength
    touch_factor = min(touches / 5.0, 1.0) * 100.0

    total_vol = level.formation_volume + level.volume_sum
    avg_touch_vol = total_vol / touches if touches > 0 else level.formation_volume
    if avg_volume > 0:
        vol_factor = min(avg_touch_vol / avg_volume, 2.0) / 2.0 * 100.0
    else:
        vol_factor = 50.0

    end_point = level.break_time if level.break_time is not None else cur_time_ms
    age_bars = max(0.0, (end_point - level.start_time) / max(1, tf_ms))
    age_factor = min(age_bars / 50.0, 1.0) * 100.0

    score = touch_factor * 0.45 + vol_factor * 0.30 + age_factor * 0.25
    return int(round(min(score, 100.0)))


def _strength_tag(score: int) -> str:
    if score >= 85:
        return "EXTREME"
    if score >= 70:
        return "STRONG"
    if score < 40:
        return "WEAK"
    return "MEDIUM"


def calc_sr_delta(level: SRLevel) -> int:
    total = level.buy_volume_sum + level.sell_volume_sum
    return int(round((level.buy_volume_sum / total) * 100.0)) if total > 0 else 50


def calc_sr_recent_delta(level: SRLevel, n: int = 3) -> Optional[int]:
    cnt = min(n, len(level.retest_buy_vols))
    if cnt == 0:
        return None
    rb = sum(level.retest_buy_vols[:cnt])
    rs = sum(level.retest_sell_vols[:cnt])
    tot = rb + rs
    return int(round((rb / tot) * 100.0)) if tot > 0 else None


def calc_pressure_shift(level: SRLevel, overall_buy: int, recent_buy: Optional[int]) -> str:
    if recent_buy is None or len(level.retest_buy_vols) < 2:
        return ""
    diff = recent_buy - overall_buy
    if diff >= 15:
        return "Buyers Building"
    if diff <= -15:
        return "Sellers Building"
    return "Stable"


def populate_level_metrics(level: SRLevel, cur_time_ms: int, avg_volume: float, tf_ms: int) -> None:
    level.strength_score = calc_sr_strength(level, cur_time_ms, avg_volume, tf_ms)
    level.strength_tag = _strength_tag(level.strength_score)
    level.buyer_pct = calc_sr_delta(level)
    level.seller_pct = 100 - level.buyer_pct
    level.recent_buy_pct = calc_sr_recent_delta(level, 3)
    level.shift_tag = calc_pressure_shift(level, level.buyer_pct, level.recent_buy_pct)
    end_point = level.break_time if level.break_time is not None else cur_time_ms
    level.age_bars = max(0, int((end_point - level.start_time) / max(1, tf_ms)))


def analyze_symbol(
    symbol: str,
    market: str,
    source: str,
    candles: list[Candle],
    cfg: Config,
) -> AnalysisResult:
    """Replays candles chronologically exactly like the Pine Script bar loop."""
    n = len(candles)
    atr_series = calc_atr(candles, cfg.atr_len)
    avg_vol_series = calc_sma([c.volume for c in candles], cfg.atr_len)
    sr_list: list[SRLevel] = []  # Most recent first, matching Pine array.unshift
    pivot_len = cfg.sr_pivot_length
    last_idx = n - 1

    retests_on_last: list[RetestEvent] = []
    breaks_on_last: list[SRLevel] = []

    for i in range(n):
        c = candles[i]
        atr = atr_series[i]
        avg_vol = avg_vol_series[i]

        # 1) Detect newly confirmed pivots (confirmed at bar i, centered at i - pivot_len)
        if i >= pivot_len * 2:
            center = i - pivot_len
            p_candle = candles[center]

            if _is_pivot_low(candles, center, pivot_len):
                pivot_low = p_candle.low
                valid = all(
                    not (abs(s.price - pivot_low) < atr * cfg.too_close_atr and s.break_time is None)
                    for s in sr_list
                )
                if valid:
                    sr_list.insert(
                        0,
                        SRLevel(
                            start_time=p_candle.open_time_ms,
                            price=pivot_low,
                            sr_type="Support",
                            strength=1,
                            timeframe_str=cfg.interval,
                            formation_volume=p_candle.volume,
                            buy_volume_sum=p_candle.buy_vol,
                            sell_volume_sum=p_candle.sell_vol,
                        ),
                    )
                    while len(sr_list) > cfg.max_sr_info_list_size:
                        sr_list.pop()

            if _is_pivot_high(candles, center, pivot_len):
                pivot_high = p_candle.high
                # Fixed vs original Pine line 342 (which mistakenly compared pivotLow)
                valid = all(
                    not (abs(s.price - pivot_high) < atr * cfg.too_close_atr and s.break_time is None)
                    for s in sr_list
                )
                if valid:
                    sr_list.insert(
                        0,
                        SRLevel(
                            start_time=p_candle.open_time_ms,
                            price=pivot_high,
                            sr_type="Resistance",
                            strength=1,
                            timeframe_str=cfg.interval,
                            formation_volume=p_candle.volume,
                            buy_volume_sum=p_candle.buy_vol,
                            sell_volume_sum=p_candle.sell_vol,
                        ),
                    )
                    while len(sr_list) > cfg.max_sr_info_list_size:
                        sr_list.pop()

        # 2) Handle breaks and retests on existing levels
        inv_high = c.close if cfg.sr_invalidation == "Close" else c.high
        inv_low = c.close if cfg.sr_invalidation == "Close" else c.low
        new_ephemerals: list[SRLevel] = []

        for sr in sr_list:
            # Break check
            if sr.break_time is None and c.open_time_ms > sr.start_time:
                vol_ok = (not cfg.avoid_false_breaks) or (c.volume > avg_vol * cfg.break_volume_threshold)
                if sr.sr_type == "Resistance" and inv_high > sr.price and vol_ok:
                    sr.break_time = c.open_time_ms
                    if i == last_idx:
                        breaks_on_last.append(sr)
                    if cfg.inverse_broken_line_color and (not sr.ephemeral) and sr.strength >= cfg.sr_strength_min:
                        new_ephemerals.append(
                            SRLevel(
                                start_time=c.open_time_ms,
                                price=sr.price,
                                sr_type="Support",
                                strength=sr.strength,
                                timeframe_str=sr.timeframe_str,
                                ephemeral=True,
                            )
                        )
                elif sr.sr_type == "Support" and inv_low < sr.price and vol_ok:
                    sr.break_time = c.open_time_ms
                    if i == last_idx:
                        breaks_on_last.append(sr)
                    if cfg.inverse_broken_line_color and (not sr.ephemeral) and sr.strength >= cfg.sr_strength_min:
                        new_ephemerals.append(
                            SRLevel(
                                start_time=c.open_time_ms,
                                price=sr.price,
                                sr_type="Resistance",
                                strength=sr.strength,
                                timeframe_str=sr.timeframe_str,
                                ephemeral=True,
                            )
                        )

            # Retest check (unbroken levels only, exact Pine condition)
            if sr.break_time is None and c.open_time_ms > sr.start_time:
                is_retest = (
                    (sr.sr_type == "Resistance" and c.high >= sr.price and c.close <= sr.price)
                    or (sr.sr_type == "Support" and c.low <= sr.price and c.close >= sr.price)
                )
                if is_retest:
                    last_rt = sr.retest_times[0] if sr.retest_times else 0
                    if last_rt != c.open_time_ms:
                        if not sr.ephemeral:
                            sr.strength += 1
                            sr.volume_sum += c.volume
                            sr.buy_volume_sum += c.buy_vol
                            sr.sell_volume_sum += c.sell_vol
                            sr.retest_buy_vols.insert(0, c.buy_vol)
                            sr.retest_sell_vols.insert(0, c.sell_vol)
                        cooldown_ok = (last_rt == 0) or (
                            abs(c.open_time_ms - last_rt) >= cfg.tf_ms * cfg.retest_label_cooldown_bars
                        )
                        sr.retest_times.insert(0, c.open_time_ms)
                        if i == last_idx and cooldown_ok:
                            retests_on_last.append(
                                RetestEvent(
                                    level=sr,
                                    candle=c,
                                    candle_index=i,
                                    touch_number=sr.strength,
                                )
                            )

        if new_ephemerals:
            for eph in reversed(new_ephemerals):
                sr_list.insert(0, eph)
            while len(sr_list) > cfg.max_sr_info_list_size:
                sr_list.pop()

    # 3) Compute strength scores & filter active zones
    cur_time = candles[-1].open_time_ms if candles else 0
    latest_avg_vol = avg_vol_series[-1] if avg_vol_series else 0.0
    for sr in sr_list:
        populate_level_metrics(sr, cur_time, latest_avg_vol, cfg.tf_ms)

    active_levels = [
        sr for sr in sr_list if sr.break_time is None and sr.strength_score >= cfg.min_strength_to_show
    ]
    active_levels.sort(key=lambda s: s.strength_score, reverse=True)
    if cfg.max_zones_to_show > 0:
        active_levels = active_levels[: cfg.max_zones_to_show]

    # Filter retests on last bar to levels meeting minimum strength threshold
    for evt in retests_on_last:
        populate_level_metrics(evt.level, cur_time, latest_avg_vol, cfg.tf_ms)
    retests_on_last = [
        evt for evt in retests_on_last if evt.level.strength_score >= cfg.min_strength_to_show
    ]

    bias = calc_market_bias(candles, cfg)
    return AnalysisResult(
        symbol=symbol,
        market=market,
        source=source,
        candles=candles,
        atr_series=atr_series,
        avg_vol_series=avg_vol_series,
        active_levels=active_levels,
        all_levels=sr_list,
        retests_on_last_bar=retests_on_last,
        breaks_on_last_bar=breaks_on_last,
        bias=bias,
    )
