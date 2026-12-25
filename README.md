# PREMIUM LEVEL | SHAHZEB TRADES — 24/7 Free Cloud Telegram Alert Bot

Aapke Pine Script (`PREMIUM LEVEL | SHAHZEB TRADES` — S&R V2.12) ka **100% Free & Unlimited** real-time **5m** Python automation system.

- **Zero paid TradingView plan needed** (no webhooks required)
- **Zero third-party Python dependencies** (sirf Python 3.10+ standard library — ultra fast, <40 MB RAM!)
- **Auto High-Volume Crypto:** Top 25 active USDT coins on Binance (stablecoins & leveraged tokens auto-filtered, Binance `data-api.binance.vision` + Bybit fallback, **real taker buy/sell order-flow volume**)
- **All Major Forex & Metals:** `EURUSD, GBPUSD, USDJPY, USDCHF, USDCAD, AUDUSD, NZDUSD, XAUUSD, XAGUSD` + key crosses (`EURGBP, EURJPY, GBPJPY, AUDJPY, EURAUD`) via **real CME/COMEX exchange volume**!
- **Exact Pine Script Logic + Bugfix:** `ta.pivothigh(15,15)` / `ta.pivotlow(15,15)`, ATR(20), exact `calcSRStrength` formula, Touch counter (no limit — `1st, 2nd, 3rd, 4th, 5th+`), Buy/Sell Pressure Delta & Shift, 1H/15M EMA Bias & ADX condition. *(Bonus fix: original Pine line 342 mein Resistance duplicate check ghalti se `pivotLow` use kar raha tha — Python port mein `pivotHigh` fix kar diya hai!)*
- **High-Probability Engine (0–100%, alert only ≥ 70%):**
  1. Level Strength (22 pts)
  2. Volume Spike (`RVol`) + Directional Pressure + Real Binance Order-Flow + Level Shift (30 pts)
  3. Liquidity Sweep — Level wick sweep + prior swing BSL/SSL stop-hunt (22 pts)
  4. Modern Candle Close Structure — Engulfing, Pin Bar/Shooting Star/Hammer, Fakey Reversal, Displacement, Micro-BOS/CHoCH (16 pts)
  5. 1H/15M Market Bias + Flow + R:R Room (10 pts)
- **Mobile Commands on Telegram:** `/status`, `/pairs`, `/levels BTCUSDT`, `/levels XAUUSD`, `/top`, `/history`, `/test`, `/pause`, `/resume`

---

## 📱 Mobile Se 24/7 Free Cloud Setup (5 Minutes)

### Step 1: Telegram Bot & Chat ID Banayein
1. Telegram par **@BotFather** open karein → `/newbot` bhejein → naam aur username set karein → aapko **`TELEGRAM_BOT_TOKEN`** milega (isse kisi ke saath share na karein!).
2. Apne naye bot ko open kar ke **Start** dabayein.
3. Telegram par **@userinfobot** (ya `@RawDataBot`) ko `/start` bhejein → apna numeric **`TELEGRAM_CHAT_ID`** note kar lein.

### Step 2: Code GitHub Par Upload Karein
1. Mobile browser ya PC par [github.com](https://github.com) par ek **Private** repository banayein (e.g. `shahzeb-sr-alert-bot`).
2. Is folder ki saari files upload / push kar dein (`.env` ya `data/` kabhi upload na karein).

### Step 3: Render Free Cloud Par Deploy Karein (No Credit Card!)
1. [render.com](https://render.com) par GitHub se sign in karein.
2. **New + → Web Service** (ya **Blueprint** since `render.yaml` included hai!) select karein → apni repo choose karein.
3. **Plan:** `Free`
4. **Build Command:** `pip install -r requirements.txt`
5. **Start Command:** `python main.py`
6. **Health Check Path:** `/health`
7. **Environment Variables** mein yeh add karein:
   - `TELEGRAM_BOT_TOKEN` = *(BotFather wala token)*
   - `TELEGRAM_CHAT_ID` = *(aapka numeric Chat ID)*
   - `MIN_PROBABILITY` = `70`
   - `TOP_CRYPTO_COUNT` = `25`
8. **Deploy** par click karein! 1 minute mein Telegram par startup confirmation aa jayegi ✅

### Step 4: 24/7 Free Keep-Alive (Ta ke Render Sleep Na Ho)
Render Free 15 min idle ke baad sleep karta hai. Ise 24/7 jagane ke liye:
1. [uptimerobot.com](https://uptimerobot.com) (100% Free) par account banayein.
2. **Add New Monitor → HTTP(s)**
3. URL: `https://<your-render-app>.onrender.com/health`
4. Interval: **Every 5 minutes**
5. Save! Ab aapka bot **24/7 real-time** har 5m candle close par chalega 🚀

---

## 💻 Local Test (Optional)
```bash
cp .env.example .env
# .env mein TELEGRAM_BOT_TOKEN aur TELEGRAM_CHAT_ID dalein
python3 main.py --once --dry-run
```

## 🧪 Unit Tests
```bash
python3 -m unittest discover -s tests -v
```

> **Note on Forex Data:** Free Yahoo Spot FX (`EURUSD=X`) returns `0` volume, is liye yeh bot automatically **CME/COMEX futures (`6E=F, 6B=F, 6J=F, 6S=F, 6C=F, 6A=F, 6N=F, GC=F, SI=F`)** use karta hai jismein **asli exchange volume** hota hai (`USDJPY`, `USDCHF`, `USDCAD` automatically invert hote hain aur crosses dono legs se synthesize hote hain). Futures par minor exchange spread/basis ya holiday closures par slight difference ho sakta hai — is liye trade lene se pehle apne broker chart par entry confirm zaroor karein.
