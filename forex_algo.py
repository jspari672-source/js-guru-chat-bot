import os
import json
import datetime as dt
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
import yfinance as yf
import requests

CFG = {
    "telegram_token": "9066551976:AAHbOkhrj-49-ixUSNXB_HLMAaglS-Tpj_M",
    "default_chat_id": "8614440597",
    "state_file": "js_forex_atoz_state.json",
    "account_balance_usd": 100.0,
    "risk_per_trade_pct": 0.02,
    "max_active_trades": 5,
    "cooldown_hours": 6,
}

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

FOREX_PAIRS = {
    "EURUSD=X": ("EUR/USD", "Major | Fiber"),
    "GBPUSD=X": ("GBP/USD", "Major | Cable"),
    "USDJPY=X": ("USD/JPY", "Major | Ninja"),
    "USDCHF=X": ("USD/CHF", "Major | Swissy"),
    "AUDUSD=X": ("AUD/USD", "Major | Aussie"),
    "USDCAD=X": ("USD/CAD", "Major | Loonie"),
    "NZDUSD=X": ("NZD/USD", "Major | Kiwi"),
    "USDINR=X": ("USD/INR", "Emerging | Rupee"),
    "EURJPY=X": ("EUR/JPY", "Cross | Yen"),
    "GBPJPY=X": ("GBP/JPY", "Cross | Beast (High Volatility)"),
    "EURGBP=X": ("EUR/GBP", "Cross | Euro-Pound"),
    "EURAUD=X": ("EUR/AUD", "Cross | Euro-Aussie"),
    "EURCAD=X": ("EUR/CAD", "Cross | Euro-Loonie"),
    "EURCHF=X": ("EUR/CHF", "Cross | Euro-Swiss"),
    "GBPAUD=X": ("GBP/AUD", "Cross | Pound-Aussie"),
    "GBPCAD=X": ("GBP/CAD", "Cross | Pound-Loonie"),
    "GBPCHF=X": ("GBP/CHF", "Cross | Pound-Swiss"),
    "AUDJPY=X": ("AUD/JPY", "Cross | Risk Barometer"),
    "CADJPY=X": ("CAD/JPY", "Cross | Oil-Linked"),
    "NZDJPY=X": ("NZD/JPY", "Cross | Carry"),
    "CHFJPY=X": ("CHF/JPY", "Cross | Safe-Haven"),
    "AUDCAD=X": ("AUD/CAD", "Cross | Commodity"),
    "AUDNZD=X": ("AUD/NZD", "Cross | Antipodean"),
    "GC=F":     ("XAU/USD", "Commodity | Gold Spot"),
    "SI=F":     ("XAG/USD", "Commodity | Silver Spot")
}

NEWS_KEYWORDS = [
    "fed", "powell", "fomc", "ecb", "lagarde", "boe", "boj", "rbi",
    "cpi", "inflation", "nfp", "payroll", "jobs", "unemployment", "gdp",
    "interest rate", "rate cut", "rate hike", "dollar", "dxy", "gold",
    "treasury", "yield", "recession", "tariff", "intervention", "central bank"
]


def now_ist():
    return dt.datetime.now(IST).replace(tzinfo=None)


def is_forex_market_open(n):
    wd = n.weekday()
    if wd == 5 and (n.hour > 3 or (n.hour == 3 and n.minute >= 30)):
        return False
    if wd == 6:
        return False
    if wd == 0 and (n.hour < 3 or (n.hour == 3 and n.minute < 30)):
        return False
    return True


def get_active_forex_sessions(n):
    h = n.hour + (n.minute / 60.0)
    sessions = []
    if 3.5 <= h < 12.5:
        sessions.append("🇦🇺 Sydney")
    if 5.5 <= h < 14.5:
        sessions.append("🇯🇵 Tokyo (Asian)")
    if 13.5 <= h < 22.5:
        sessions.append("🇬🇧 London (High Liquidity)")
    if 18.5 <= h or h < 3.5:
        sessions.append("🇺🇸 New York")

    if 18.5 <= h < 22.5:
        overlap = "🔥 PRIME TIME: London + New York Overlap (Sabse Tez Breakouts!)"
    elif 13.5 <= h < 14.5:
        overlap = "⚡ Tokyo + London Overlap (European Open Volatility)"
    elif 5.5 <= h < 12.5:
        overlap = "🐢 Asian Range Session (Range-Bound / Liquidity Build-up)"
    else:
        overlap = "🌙 Late NY / Pre-Sydney Session"

    return " + ".join(sessions) if sessions else "Weekend Closed", overlap


def fmt_fx(ticker, price):
    if "JPY" in ticker:
        return f"{price:,.3f}"
    elif ticker in ("GC=F", "SI=F", "DX-Y.NYB", "^TNX", "USDINR=X"):
        return f"{price:,.2f}"
    else:
        return f"{price:,.5f}"


def pip_multiplier(ticker):
    if "JPY" in ticker:
        return 100.0
    elif ticker in ("GC=F", "SI=F"):
        return 10.0
    elif ticker == "USDINR=X":
        return 100.0
    else:
        return 10000.0


def notify(msg, chat_ids):
    print(f"[{now_ist():%d-%b %I:%M %p}]\n{msg}\n")
    if not CFG["telegram_token"] or not chat_ids:
        return
    for cid in chat_ids:
        try:
            requests.post(
                f"https://api.telegram.org/bot{CFG['telegram_token']}/sendMessage",
                data={"chat_id": cid, "text": msg},
                timeout=15,
            )
        except Exception as e:
            print("Telegram error:", e)


def load_state():
    default = {
        "init": False,
        "morning_date": "",
        "london_date": "",
        "ny_date": "",
        "last_update_id": 0,
        "seen_news": [],
        "alerted_cooldown": {},
        "active_trades": {}
    }
    if os.path.exists(CFG["state_file"]):
        try:
            with open(CFG["state_file"]) as f:
                return {**default, **json.load(f)}
        except Exception:
            pass
    return default


def save_state(state):
    state["seen_news"] = state["seen_news"][-60:]
    with open(CFG["state_file"], "w") as f:
        json.dump(state, f, indent=2)


def process_telegram_updates(state):
    ids = {str(CFG["default_chat_id"])} if CFG["default_chat_id"] else set()
    commands = []
    if not CFG["telegram_token"]:
        return list(ids), commands
    try:
        offset = state.get("last_update_id", 0) + 1 if state.get("last_update_id", 0) else None
        params = {"timeout": 5}
        if offset:
            params["offset"] = offset
        r = requests.get(f"https://api.telegram.org/bot{CFG['telegram_token']}/getUpdates", params=params, timeout=10).json()
        for item in r.get("result", []):
            uid = item.get("update_id", 0)
            if uid > state.get("last_update_id", 0):
                state["last_update_id"] = uid
            msg_obj = item.get("message", {})
            cid = msg_obj.get("chat", {}).get("id")
            text = (msg_obj.get("text") or "").strip().lower()
            if cid:
                ids.add(str(cid))
            if text in ("/start", "/status", "/report", "/positions", "/sessions"):
                commands.append((str(cid), text))
    except Exception:
        pass
    return list(ids), commands


def compute_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/period, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def compute_adx_atr(df, period=14):
    high, low, close = df["High"], df["Low"], df["Close"]
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/period, adjust=False).mean()

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1/period, adjust=False).mean() / atr.replace(0, 1e-9)
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1/period, adjust=False).mean() / atr.replace(0, 1e-9)
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9))
    adx = dx.ewm(alpha=1/period, adjust=False).mean()
    return float(adx.iloc[-1]), float(atr.iloc[-1])


def calculate_forex_anti_hunt_sl(ticker, df, curr_price, side, atr):
    high, low = df["High"], df["Low"]
    if pd.isna(atr) or atr <= 0:
        atr = curr_price * 0.003

    swing_low = float(low.iloc[-16:-1].min())
    swing_high = float(high.iloc[-16:-1].max())
    pdl = float(low.iloc[-25:-1].min())
    pdh = float(high.iloc[-25:-1].max())

    buffer = 0.6 * atr

    if side == "BUY":
        cluster_floor = min(swing_low, pdl)
        raw_sl = min(curr_price - (1.8 * atr), cluster_floor - buffer)
        sl = max(curr_price - (3.5 * atr), min(curr_price - (1.2 * atr), raw_sl))
        note = f"Protected below Swing Low {fmt_fx(ticker, swing_low)} & PDL {fmt_fx(ticker, pdl)}"
    else:
        cluster_ceil = max(swing_high, pdh)
        raw_sl = max(curr_price + (1.8 * atr), cluster_ceil + buffer)
        sl = min(curr_price + (3.5 * atr), max(curr_price + (1.2 * atr), raw_sl))
        note = f"Protected above Swing High {fmt_fx(ticker, swing_high)} & PDH {fmt_fx(ticker, pdh)}"

    risk = abs(curr_price - sl)
    t1 = curr_price + (1.8 * risk) if side == "BUY" else curr_price - (1.8 * risk)
    t2 = curr_price + (3.2 * risk) if side == "BUY" else curr_price - (3.2 * risk)

    mult = pip_multiplier(ticker)
    sl_pips = round(risk * mult, 1)
    t1_pips = round(abs(t1 - curr_price) * mult, 1)
    t2_pips = round(abs(t2 - curr_price) * mult, 1)

    return sl, t1, t2, sl_pips, t1_pips, t2_pips, note


def check_breaking_forex_news(state, chat_ids):
    feeds = [
        "https://www.fxstreet.com/rss/news",
        "https://www.forexlive.com/feed/news",
        "https://www.dailyfx.com/feeds/market-news",
        "https://www.investing.com/rss/news_1.rss"
    ]
    alerts = []
    for url in feeds:
        try:
            r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[:4]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                if not title or title in state["seen_news"]:
                    continue
                state["seen_news"].append(title)
                if any(k in title.lower() for k in NEWS_KEYWORDS):
                    alerts.append(f"• {title}\n  🔗 {link}")
        except Exception:
            pass

    if alerts:
        notify("📰 BREAKING FOREX & CENTRAL BANK NEWS\n━━━━━━━━━━━━━━━━━━━━━━\n" + "\n\n".join(alerts[:4]), chat_ids)


def get_macro_snapshot():
    snap = {}
    for t in ["DX-Y.NYB", "^TNX"]:
        try:
            df = yf.download(t, period="5d", interval="1h", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            if len(df) >= 25:
                curr = float(df["Close"].iloc[-1])
                prev = float(df["Close"].iloc[-25])
                chg = ((curr - prev) / prev) * 100
                snap[t] = (curr, chg)
        except Exception:
            pass
    return snap


def get_forex_atoz_summary(movers, macro_snap, n):
    active_sess, overlap_note = get_active_forex_sessions(n)
    dxy_val, dxy_chg = macro_snap.get("DX-Y.NYB", (0.0, 0.0))
    tnx_val, tnx_chg = macro_snap.get("^TNX", (0.0, 0.0))

    if dxy_chg > 0.25:
        usd_bias = "🟢 STRONG USD (EUR/USD, GBP/USD, Gold par Sell Pressure)"
    elif dxy_chg < -0.25:
        usd_bias = "🔴 WEAK USD (EUR/USD, GBP/USD, Gold mein Buy Momentum)"
    else:
        usd_bias = "⚪ NEUTRAL USD (Pair-Specific Technicals Active)"

    lines = [
        "🌍 GLOBAL FOREX MARKET A-TO-Z REPORT",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"🕒 IST Time: {n:%d-%b-%Y %I:%M %p}",
        f"🌐 Active Sessions: {active_sess}",
        f"⚡ Session Window: {overlap_note}",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "🏦 MACRO & CENTRAL BANK DRIVERS:",
        f"💵 US Dollar Index (DXY): {dxy_val:.2f} ({dxy_chg:+.2f}%)" if dxy_val else "💵 US Dollar Index (DXY): Live Syncing",
        f"📈 US 10Y Treasury Yield: {tnx_val:.2f}% ({tnx_chg:+.2f}%)" if tnx_val else "📈 US 10Y Treasury Yield: Live Syncing",
        f"🧭 USD Bias: {usd_bias}",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "📊 TOP MAJOR PAIRS & GOLD:"
    ]

    for t in ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "USDINR=X", "GC=F", "SI=F"]:
        if t in movers:
            name = FOREX_PAIRS[t][0]
            curr, chg = movers[t]
            icon = "🟢" if chg >= 0 else "🔴"
            lines.append(f"{icon} {name}: {fmt_fx(t, curr)} ({chg:+.2f}%)")

    sorted_m = sorted(movers.items(), key=lambda x: x[1][1], reverse=True)
    top_g = ", ".join([f"{FOREX_PAIRS[k][0]}({v[1]:+.2f}%)" for k, v in sorted_m[:3]]) if sorted_m else "N/A"
    top_l = ", ".join([f"{FOREX_PAIRS[k][0]}({v[1]:+.2f}%)" for k, v in sorted_m[-3:]]) if sorted_m else "N/A"

    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"🚀 Strongest Pairs (24h): {top_g}")
    lines.append(f"🔻 Weakest Pairs (24h): {top_l}")
    return "\n".join(lines)


def analyze_forex_pair(ticker, pair_name, category, movers, dxy_chg):
    try:
        df = yf.download(ticker, period="30d", interval="1h", progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if len(df) < 210:
            return None

        close, high, low = df["Close"], df["High"], df["Low"]
        vol = df["Volume"] if "Volume" in df.columns and df["Volume"].sum() > 0 else (high - low) * 100000

        curr_price = float(close.iloc[-1])
        prev_1h = float(close.iloc[-2])
        prev_24h = float(close.iloc[-25])
        chg_1h = ((curr_price - prev_1h) / prev_1h) * 100
        chg_24h = ((curr_price - prev_24h) / prev_24h) * 100

        movers[ticker] = (curr_price, chg_24h)

        ema9 = float(close.ewm(span=9, adjust=False).mean().iloc[-1])
        ema15 = float(close.ewm(span=15, adjust=False).mean().iloc[-1])
        ema50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
        ema200 = float(close.ewm(span=200, adjust=False).mean().iloc[-1])
        rsi = float(compute_rsi(close, 14).iloc[-1])
        adx, atr = compute_adx_atr(df, 14)

        tp = (high + low + close) / 3
        vwap_24h = float((tp.iloc[-24:] * vol.iloc[-24:]).sum() / max(vol.iloc[-24:].sum(), 1e-9))

        df_4h = df.resample("4h").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
        ema9_4h = float(df_4h["Close"].ewm(span=9, adjust=False).mean().iloc[-1])
        ema15_4h = float(df_4h["Close"].ewm(span=15, adjust=False).mean().iloc[-1])
        ema50_4h = float(df_4h["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
        htf_bull = curr_price > ema9_4h > ema15_4h > ema50_4h
        htf_bear = curr_price < ema9_4h < ema15_4h < ema50_4h

        pdh = float(high.iloc[-25:-1].max())
        pdl = float(low.iloc[-25:-1].min())
        range_14d_high = float(high.iloc[-336:].max())
        range_14d_low = float(low.iloc[-336:].min())

        dxy_aligned = True
        if pair_name.startswith("USD/"):
            dxy_aligned = dxy_chg >= -0.25
        elif pair_name.endswith("/USD"):
            dxy_aligned = dxy_chg <= 0.25

        dxy_aligned_sell = True
        if pair_name.startswith("USD/"):
            dxy_aligned_sell = dxy_chg <= 0.25
        elif pair_name.endswith("/USD"):
            dxy_aligned_sell = dxy_chg >= -0.25

        side = None
        score = 0

        if (curr_price > ema9 > ema15 > ema50) and (curr_price > ema200) and (curr_price > vwap_24h):
            if (52 <= rsi <= 72) and (adx >= 20) and dxy_aligned:
                side = "BUY"
                score = 78 + (15 if htf_bull else 5) + (7 if abs(chg_1h) > 0.08 else 0)

        elif (curr_price < ema9 < ema15 < ema50) and (curr_price < ema200) and (curr_price < vwap_24h):
            if (28 <= rsi <= 48) and (adx >= 20) and dxy_aligned_sell:
                side = "SELL"
                score = 78 + (15 if htf_bear else 5) + (7 if abs(chg_1h) > 0.08 else 0)

        if side:
            sl, t1, t2, sl_pips, t1_pips, t2_pips, sl_note = calculate_forex_anti_hunt_sl(ticker, df, curr_price, side, atr)
            risk_usd = round(CFG["account_balance_usd"] * CFG["risk_per_trade_pct"], 2)
            rec_lot = max(0.01, round(risk_usd / max(sl_pips * 10.0, 0.1), 2))
            return {
                "side": side, "score": min(100, score),
                "ticker": ticker, "pair": pair_name, "category": category,
                "price": curr_price, "chg_1h": round(chg_1h, 2), "chg_24h": round(chg_24h, 2),
                "rsi": round(rsi, 1), "adx": round(adx, 1), "atr": atr,
                "vwap": vwap_24h, "htf_trend": "4H BULLISH ✅" if htf_bull else ("4H BEARISH ✅" if htf_bear else "4H NEUTRAL"),
                "ema9": ema9, "ema15": ema15, "ema50": ema50, "ema200": ema200,
                "pdh": pdh, "pdl": pdl, "high_14d": range_14d_high, "low_14d": range_14d_low,
                "sl": sl, "sl_pips": sl_pips, "sl_note": sl_note,
                "t1": t1, "t1_pips": t1_pips, "t2": t2, "t2_pips": t2_pips,
                "rec_lot": rec_lot, "risk_usd": risk_usd
            }
    except Exception:
        pass
    return None


def track_forex_trades(state, chat_ids):
    closed = []
    trades = state.get("active_trades", {})
    for ticker, trade in list(trades.items()):
        try:
            df = yf.download(ticker, period="1d", interval="15m", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            if df.empty:
                continue
            ltp = float(df["Close"].iloc[-1])
            pair = trade.get("pair", ticker)
            side = trade.get("side", "BUY")

            t1_hit = (ltp >= trade["t1"]) if side == "BUY" else (ltp <= trade["t1"])
            t2_hit = (ltp >= trade["t2"]) if side == "BUY" else (ltp <= trade["t2"])
            sl_hit = (ltp <= trade["sl"]) if side == "BUY" else (ltp >= trade["sl"])

            if t2_hit:
                notify(f"🏆 FOREX {side} TARGET 2 HIT! | {pair}\nEntry: {fmt_fx(ticker, trade['entry'])} -> Exit: {fmt_fx(ticker, ltp)}\n💰 Poora profit book karein!", chat_ids)
                closed.append(ticker)
            elif t1_hit and not trade.get("t1_hit"):
                trade["t1_hit"] = True
                trade["sl"] = trade["entry"]
                notify(f"🎯 FOREX {side} TARGET 1 HIT! | {pair}\nEntry: {fmt_fx(ticker, trade['entry'])} -> Current: {fmt_fx(ticker, ltp)}\n✅ 50% Profit book karein! SL automatically Entry ({fmt_fx(ticker, trade['entry'])}) par lock ho gaya hai.", chat_ids)
            elif sl_hit:
                status = "BREAKEVEN TRAIL EXIT" if trade.get("t1_hit") else "ANTI-HUNT STOP-LOSS HIT"
                notify(f"🛑 {status} | {pair}\nEntry: {fmt_fx(ticker, trade['entry'])} -> Exit: {fmt_fx(ticker, ltp)}", chat_ids)
                closed.append(ticker)
        except Exception:
            pass

    for ticker in closed:
        del trades[ticker]


def main():
    state = load_state()
    chat_ids, commands = process_telegram_updates(state)
    n = now_ist()
    today_str = n.strftime("%Y-%m-%d")
    now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())

    for cid, cmd in commands:
        if cmd in ("/start", "/status"):
            status_txt = "OPEN (24x5 Live)" if is_forex_market_open(n) else "WEEKEND CLOSED (Opens Mon 03:30 AM IST)"
            notify(f"✅ JS Forex A-to-Z Pro Bot Active!\n🕒 IST: {n:%d-%b %I:%M %p}\n📡 Market: {status_txt}\n📌 Active Trades: {len(state['active_trades'])}/{CFG['max_active_trades']}", [cid])
        elif cmd == "/sessions":
            sess, ov = get_active_forex_sessions(n)
            notify(f"🌐 FOREX SESSIONS (IST)\n━━━━━━━━━━━━━━━━━━━━━━\n🇦🇺 Sydney: 03:30 AM – 12:30 PM\n🇯🇵 Tokyo: 05:30 AM – 02:30 PM\n🇬🇧 London: 01:30 PM – 10:30 PM\n🇺🇸 New York: 06:30 PM – 03:30 AM\n━━━━━━━━━━━━━━━━━━━━━━\n🟢 Abhi Active: {sess}\n⚡ Status: {ov}", [cid])
        elif cmd == "/positions":
            if state["active_trades"]:
                pos_lines = ["📌 ACTIVE FOREX POSITIONS:"]
                for k, v in state["active_trades"].items():
                    pos_lines.append(f"• {v['pair']} ({v['side']}) | Entry: {fmt_fx(k, v['entry'])} | SL: {fmt_fx(k, v['sl'])} | T1: {fmt_fx(k, v['t1'])}")
                notify("\n".join(pos_lines), [cid])
            else:
                notify("📌 Abhi koi active Forex trade open nahi hai.", [cid])

    check_breaking_forex_news(state, chat_ids)

    if not is_forex_market_open(n):
        if any(cmd == "/report" for _, cmd in commands):
            notify("⏸️ Forex Market abhi Weekend par band hai (Monday 03:30 AM IST par khulega).", chat_ids)
        save_state(state)
        return

    track_forex_trades(state, chat_ids)

    macro_snap = get_macro_snapshot()
    dxy_chg = macro_snap.get("DX-Y.NYB", (0.0, 0.0))[1]

    movers = {}
    pending_signals = []

    for ticker, (pair_name, category) in FOREX_PAIRS.items():
        res = analyze_forex_pair(ticker, pair_name, category, movers, dxy_chg)
        last_alert = state["alerted_cooldown"].get(ticker, 0)
        if res and (now_ts - last_alert) >= (CFG["cooldown_hours"] * 3600):
            if ticker not in state["active_trades"] and len(state["active_trades"]) < CFG["max_active_trades"]:
                state["alerted_cooldown"][ticker] = now_ts
                state["active_trades"][ticker] = {
                    "pair": pair_name, "side": res["side"],
                    "entry": res["price"], "sl": res["sl"],
                    "t1": res["t1"], "t2": res["t2"], "t1_hit": False
                }
                pending_signals.append(res)

    if not state["init"]:
        state["init"] = True
        notify("🚀 JS FOREX A-TO-Z PRO BOT LIVE (24x5)!\n✅ EMA 9/15 + 4H/1H Multi-Timeframe + VWAP + ADX + DXY Macro Guard\n✅ 4-Layer Anti-Hunt Stop-Loss (PDH/PDL + Swing Clusters) + Auto Trail\n✅ Commands: /report | /sessions | /positions | /status", chat_ids)
        notify(get_forex_atoz_summary(movers, macro_snap, n), chat_ids)

    if any(cmd == "/report" for _, cmd in commands):
        for cid, cmd in commands:
            if cmd == "/report":
                notify(get_forex_atoz_summary(movers, macro_snap, n), [cid])

    if n.hour == 8 and 0 <= n.minute <= 20 and state["morning_date"] != today_str:
        state["morning_date"] = today_str
        notify("🌅 GOOD MORNING FOREX TRADER (ASIAN SESSION)!\n\n" + get_forex_atoz_summary(movers, macro_snap, n), chat_ids)

    if n.hour == 13 and 30 <= n.minute <= 50 and state["london_date"] != today_str:
        state["london_date"] = today_str
        notify("🇬🇧 LONDON SESSION OPEN ALERT (HIGH LIQUIDITY)!\n\n" + get_forex_atoz_summary(movers, macro_snap, n), chat_ids)

    if n.hour == 18 and 30 <= n.minute <= 50 and state["ny_date"] != today_str:
        state["ny_date"] = today_str
        notify("🇺🇸 NEW YORK + LONDON OVERLAP (PRIME BREAKOUT TIME)!\n\n" + get_forex_atoz_summary(movers, macro_snap, n), chat_ids)

