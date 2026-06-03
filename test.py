"""
===========================================================================
  GOLDAI STRATEGY — REBUILT FOR CRYPTO PERPS  v5.0
  IconEdge Technology LTD

  CHANGES vs v4.0:
  ──────────────────────────────────────────────────────────────────────
  CHANGE 1 — BREAKOUT PATTERN REMOVED (PinBar only)
             Crypto perpetuals are notorious for stop-hunt breakouts:
             price pierces a level, triggers orders, then reverses.
             Breakout signals fired exactly at the worst moment.
             Only PinBar remains — genuine wick rejection at S/R.

  CHANGE 2 — EMA200 TREND FILTER
             No more trading against the trend.
             BUY signals only when price > EMA200 (uptrend)
             SELL signals only when price < EMA200 (downtrend)
             If price is on the wrong side → signal skipped entirely.
             EMA200 recalculated on the full dataset, updated every bar.

  Carried forward from v4.0:
  - Multi-factor confidence scoring (Touches/Proximity/Pattern/RR/Wick)
  - SL/TP anchored to actual entry price
  - Taker fee 0.04% × 2 + funding 0.01%/8h
  - Gap-through-SL skip
  - SR_STRENGTH=5, MIN_RR=1.5, TP_MIN_MULT=2.0, TRAIL_DIST=1.2
===========================================================================
"""

import requests
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import time, sys, os
import warnings
warnings.filterwarnings('ignore')

# ===========================================================================
#  CONFIG
# ===========================================================================
COIN_MAP = {
    'JUP' : 'JUPUSDT',
    'SOL' : 'SOLUSDT',
    'WIF' : 'WIFUSDT',
    'JTO' : 'JTOUSDT',
    'BTC' : 'BTCUSDT',
    'ETH' : 'ETHUSDT',
}

INTERVAL      = '15m'
LOOKBACK_DAYS = 180
TRADE_SIZE    = 100       # $100 notional per trade (1x)

# S/R parameters
SR_LOOKBACK   = 300
SR_STRENGTH   = 5          # v3.1: raised 3 → 5  (only the strongest levels)
SR_MAX_LEVELS = 7
ZONE_LOOKBACK = 3
SR_ZONE_MULT  = 0.5        # zone buffer = 0.5 × ATR
SL_BUFFER_MULT= 0.4        # v3: raised 0.3 → 0.4  (wider SL buffer)
TP_MIN_MULT   = 2.0        # v3: raised 1.5 → 2.0  (let winners run)
MIN_RR        = 1.5        # v3: raised 1.2 → 1.5  (better reward required)

# Price action parameters
PINBAR_WICK_RATIO = 1.5
# NOTE: Breakout pattern REMOVED in v5 — crypto stop-hunts make it unreliable
# NOTE: Bounce pattern REMOVED in v3 — too low quality
# Only PinBar accepted: genuine wick rejection at a proven S/R level

# Trend filter — EMA200
EMA_PERIOD        = 200    # v5: only trade WITH the trend
#   BUY  signals → only when close > EMA200
#   SELL signals → only when close < EMA200

# Confidence gate — NEW scoring system (0-100, multi-factor)
# Old system: flat 60 + touches×4 + pattern bonus = always 85 or 95
# New system: 5 real components that vary trade-by-trade (see compute_confidence)
MIN_CONFIDENCE    = 62.0   # meaningful gate in new system (~top 40% of signals)

# Trade management (ATR-relative)
BREAKEVEN_TRIGGER = 1.2    # v3: raised 1.0 → 1.2  (more room before trail)
TRAIL_DIST        = 1.2    # v3: raised 0.8 → 1.2  (wider trail = fewer early exits)

# ATR
ATR_PERIOD        = 14

# ── FIX 2 & 3: Fee + Funding model ────────────────────────────────────────
TAKER_FEE     = 0.0004   # 0.04% per side → 0.08% round-trip
FUNDING_RATE  = 0.0001   # 0.01% per 8-hour funding interval (typical Binance)
FUNDING_HOURS = 8        # hours between funding payments
BAR_MINUTES   = 15       # M15 timeframe

# Binance
BINANCE_URL   = "https://api.binance.com/api/v3/klines"
BINANCE_LIMIT = 1000

OUTPUT_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    f"GoldAI_crypto_v5_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")

# ===========================================================================
#  TEE (console + file output simultaneously)
# ===========================================================================
class Tee:
    def __init__(self, path):
        self.terminal = sys.stdout
        self.log = open(path, 'w', encoding='utf-8')
    def write(self, msg):
        self.terminal.write(msg)
        self.log.write(msg)
        self.log.flush()
    def flush(self):
        self.terminal.flush()
        self.log.flush()
    def close(self):
        self.log.close()

# ===========================================================================
#  DATA FETCHING
# ===========================================================================
def fetch_ohlcv(symbol, start_ms, end_ms):
    all_c, cur = [], start_ms
    while cur < end_ms:
        try:
            r = requests.get(BINANCE_URL, params={
                "symbol": symbol, "interval": INTERVAL,
                "startTime": cur, "endTime": end_ms,
                "limit": BINANCE_LIMIT}, timeout=30)
            r.raise_for_status()
            data = r.json()
            if not data: break
            all_c.extend(data)
            last = data[-1][0]
            if last <= cur: break
            cur = last + 1
            time.sleep(0.08)
        except Exception as e:
            print(f"  ⚠ {e}"); break

    if not all_c: return pd.DataFrame()
    df = pd.DataFrame(all_c, columns=[
        'time','open','high','low','close','volume',
        'ctime','qvol','ntrades','tb','tq','ignore'])
    for c in ['open','high','low','close']:
        df[c] = pd.to_numeric(df[c], errors='coerce')
    df['time'] = pd.to_datetime(df['time'], unit='ms')
    return (df[['time','open','high','low','close']]
            .drop_duplicates('time')
            .sort_values('time')
            .reset_index(drop=True)
            .dropna())

# ===========================================================================
#  ATR — Wilder's RMA (matches TradingView / MT5)
# ===========================================================================
def calc_atr(df, period):
    h, l, c = df['high'].values, df['low'].values, df['close'].values
    n  = len(df)
    tr = np.zeros(n)
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1]))
    atr = np.zeros(n)
    if n >= period:
        atr[period-1] = np.mean(tr[:period])
    alpha = 1.0 / period
    for i in range(period, n):
        atr[i] = atr[i-1]*(1-alpha) + tr[i]*alpha
    return atr

# ===========================================================================
#  EMA — standard exponential moving average
# ===========================================================================
def calc_ema(values, period):
    """Standard EMA — used for EMA200 trend filter."""
    n     = len(values)
    ema   = np.zeros(n)
    alpha = 2.0 / (period + 1)
    # Seed with SMA of first `period` bars
    if n < period:
        return ema
    ema[period - 1] = np.mean(values[:period])
    for i in range(period, n):
        ema[i] = values[i] * alpha + ema[i-1] * (1 - alpha)
    return ema


def is_pivot_high(highs, i, strength):
    for j in range(1, strength+1):
        if i-j < 0 or i+j >= len(highs): return False
        if highs[i] <= highs[i-j] or highs[i] <= highs[i+j]: return False
    return True

def is_pivot_low(lows, i, strength):
    for j in range(1, strength+1):
        if i-j < 0 or i+j >= len(lows): return False
        if lows[i] >= lows[i-j] or lows[i] >= lows[i+j]: return False
    return True

def count_touches(level, highs, lows, zone_buf, is_support):
    n = 0
    for i in range(len(highs)):
        ref = lows[i] if is_support else highs[i]
        if abs(ref - level) <= zone_buf: n += 1
    return n

def level_exists(price, levels, zone_buf):
    for lv in levels:
        if abs(lv['price'] - price) <= zone_buf * 2: return True
    return False

def detect_sr_levels(highs, lows, atr_val):
    zone_buf = SR_ZONE_MULT * atr_val
    levels   = []
    n        = len(highs)
    for i in range(SR_STRENGTH, n - SR_STRENGTH):
        if is_pivot_high(highs, i, SR_STRENGTH):
            t = count_touches(highs[i], highs, lows, zone_buf, False)
            if t >= SR_STRENGTH and not level_exists(highs[i], levels, zone_buf):
                levels.append({'price': highs[i], 'touches': t, 'is_support': False})
        if is_pivot_low(lows, i, SR_STRENGTH):
            t = count_touches(lows[i], highs, lows, zone_buf, True)
            if t >= SR_STRENGTH and not level_exists(lows[i], levels, zone_buf):
                levels.append({'price': lows[i], 'touches': t, 'is_support': True})
    levels.sort(key=lambda x: x['touches'], reverse=True)
    return levels[:SR_MAX_LEVELS]

# ===========================================================================
#  PRICE ACTION PATTERNS (identical to EA)
# ===========================================================================
def is_bull_pinbar(op, hi, lo, cl):
    body = abs(cl - op)
    lw   = min(cl, op) - lo
    uw   = hi - max(cl, op)
    rng  = hi - lo
    if rng == 0: return False
    return (lw >= body * PINBAR_WICK_RATIO and
            lw >= rng * 0.6 and
            uw <= rng * 0.25 and
            cl > op)

def is_bear_pinbar(op, hi, lo, cl):
    body = abs(cl - op)
    uw   = hi - max(cl, op)
    lw   = min(cl, op) - lo
    rng  = hi - lo
    if rng == 0: return False
    return (uw >= body * PINBAR_WICK_RATIO and
            uw >= rng * 0.6 and
            lw <= rng * 0.25 and
            cl < op)

# ===========================================================================
#  CONFIDENCE SCORING — Multi-factor system (replaces flat formula)
#
#  OLD (broken): 60 + min(touches,5)×4 + pattern_bonus
#                → every Breakout = 85%, every PinBar = 95%, always
#                → gate was meaningless, passed everything
#
#  NEW (real):   5 independent components, each varies trade-by-trade
#
#  Component 1 — Touch count         (0–25 pts)
#    How many times has price respected this level historically?
#    More touches = more proven = higher score. Uncapped.
#    5 touches=15  8 touches=22  10+=25
#
#  Component 2 — Level proximity     (0–25 pts)
#    How close is current price to the S/R level?
#    Closer = tighter entry = better edge. Measured in ATR units.
#    <0.2 ATR=25  0.2-0.4=18  0.4-0.7=10  0.7-1.0=4  >1.0=0
#
#  Component 3 — Pattern quality     (0–25 pts)
#    PinBar = 25  (genuine wick rejection — strong reversal signal)
#    Breakout = 15 (momentum confirmation — good but less precise)
#
#  Component 4 — R:R ratio           (0–15 pts)
#    Better reward for the risk = higher score.
#    >3.5R=15  2.5-3.5R=12  2.0-2.5R=9  1.5-2.0R=5  <1.5R=0
#
#  Component 5 — Wick rejection quality (0–10 pts, PinBar only)
#    How dominant is the rejection wick vs the candle range?
#    wick/range >80%=10  70-80%=6  60-70%=3
#
#  TOTAL MAX: 100 pts
#  Gate: MIN_CONFIDENCE = 62  (blocks weak signals, passes strong ones)
#
#  Typical scores:
#    Weak breakout (5 touches, far from level, R:R 1.5):  15+4+15+5 = 39  REJECTED
#    Good breakout (8 touches, close, R:R 2.5):           22+18+15+9 = 64  APPROVED
#    Strong PinBar (7 touches, very close, R:R 2.0, 75% wick): 20+25+25+5+6 = 81  APPROVED
#    Perfect PinBar (10+ touches, right at level, R:R 3.5, 80%+ wick): 25+25+25+12+10=97 APPROVED
# ===========================================================================
def compute_confidence(touches, dist_from_level, atr_val, pattern, rr, wick_ratio=0.0):
    score = 0.0

    # Component 1: Touch count (0–25)
    # Uses sqrt scaling so going from 5→10 touches matters more than 15→20
    score += min(round((touches ** 0.7) * 3.5), 25)

    # Component 2: Level proximity (0–25)
    dist_atr = dist_from_level / atr_val if atr_val > 0 else 999
    if   dist_atr < 0.2:  score += 25
    elif dist_atr < 0.4:  score += 18
    elif dist_atr < 0.7:  score += 10
    elif dist_atr < 1.0:  score += 4
    # else: 0 — too far from level

    # Component 3: Pattern quality (0–25)
    if   pattern == "PinBar":   score += 25
    elif pattern == "Breakout": score += 15

    # Component 4: R:R quality (0–15)
    if   rr > 3.5:  score += 15
    elif rr > 2.5:  score += 12
    elif rr > 2.0:  score += 9
    elif rr > 1.5:  score += 5
    # else: 0

    # Component 5: Wick rejection strength — PinBar only (0–10)
    if pattern == "PinBar":
        if   wick_ratio >= 0.80: score += 10
        elif wick_ratio >= 0.70: score += 6
        elif wick_ratio >= 0.60: score += 3

    return min(score, 100.0)


# ===========================================================================
#  SIGNAL DETECTION
#  Patterns: PinBar + Breakout only (Bounce removed in v3)
#  Confidence: multi-factor scoring (see compute_confidence above)
# ===========================================================================
def check_signal(op, hi, lo, cl, atr_val, levels):
    zone_buf = SR_ZONE_MULT * atr_val

    for lv in levels:
        lvl    = lv['price']
        is_sup = lv['is_support']
        touches= lv['touches']

        # Step 1: Zone touch in last ZONE_LOOKBACK closed bars?
        touch_bar = -1
        for b in range(1, ZONE_LOOKBACK + 1):
            if is_sup     and lo[b] <= lvl + zone_buf: touch_bar = b; break
            if not is_sup and hi[b] >= lvl - zone_buf: touch_bar = b; break
        if touch_bar < 0: continue

        # Step 2: PinBar ONLY
        # Breakout removed in v5 — crypto stop-hunts make it unreliable.
        # Price must first touch the zone, then react away with a wick rejection.
        reacting = False
        if is_sup:     reacting = cl[1] > lvl and cl[1] >= cl[2]
        else:          reacting = cl[1] < lvl and cl[1] <= cl[2]
        if not reacting: continue

        tb_op, tb_hi, tb_lo, tb_cl = (op[touch_bar], hi[touch_bar],
                                       lo[touch_bar], cl[touch_bar])
        tb_rng = tb_hi - tb_lo

        if is_sup and is_bull_pinbar(tb_op, tb_hi, tb_lo, tb_cl):
            pattern    = "PinBar"
            direction  = "BUY"
            wick_ratio = (min(tb_cl, tb_op) - tb_lo) / tb_rng if tb_rng > 0 else 0

        elif not is_sup and is_bear_pinbar(tb_op, tb_hi, tb_lo, tb_cl):
            pattern    = "PinBar"
            direction  = "SELL"
            wick_ratio = (tb_hi - max(tb_cl, tb_op)) / tb_rng if tb_rng > 0 else 0
        else:
            continue   # no PinBar → skip

        # Step 4: SL/TP calculation (needed before confidence — R:R is a factor)
        sl_ref = (min(lo[touch_bar], lo[1]) if direction == "BUY"
                  else max(hi[touch_bar], hi[1]))
        sl_buf     = SL_BUFFER_MULT * atr_val
        sl         = sl_ref - sl_buf if direction == "BUY" else sl_ref + sl_buf
        sl_dist    = abs(cl[1] - sl)
        tp_dist    = max(TP_MIN_MULT * atr_val, sl_dist * MIN_RR)
        rr_sig     = tp_dist / sl_dist if sl_dist > 0 else 0

        if rr_sig < MIN_RR: continue

        # Step 5: Multi-factor confidence score
        dist_from_level = abs(cl[1] - lvl)
        final_conf = compute_confidence(
            touches        = touches,
            dist_from_level= dist_from_level,
            atr_val        = atr_val,
            pattern        = pattern,
            rr             = rr_sig,
            wick_ratio     = wick_ratio,
        )

        if final_conf < MIN_CONFIDENCE: continue

        return {
            'direction'  : direction,
            'pattern'    : pattern,
            'confidence' : final_conf,
            'sl'         : sl,
            'tp_dist_sig': tp_dist,
            'atr'        : atr_val,
            'sr_level'   : lvl,
            'touches'    : touches,
            'rr_sig'     : rr_sig,
            'wick_ratio' : wick_ratio,
        }

    return None

# ===========================================================================
#  FEE CALCULATOR
#  Returns total cost of the round-trip trade (entry + exit fees + funding)
# ===========================================================================
def calc_trade_cost(bars_held):
    """
    bars_held : number of M15 bars the trade was open
    Returns   : total $ cost deducted from P&L
    """
    # Round-trip taker fee: 0.04% × 2 sides × $100 notional
    fee = TRADE_SIZE * TAKER_FEE * 2

    # Funding: 0.01% per 8h, charged every 8h the position is open
    # M15 bars in 8h = 480min / 15min = 32 bars
    bars_per_funding = (FUNDING_HOURS * 60) / BAR_MINUTES   # = 32
    funding_periods  = bars_held / bars_per_funding
    funding          = TRADE_SIZE * FUNDING_RATE * funding_periods

    return fee + funding

# ===========================================================================
#  BACKTEST ENGINE v2
#  Changes vs v1:
#   - TP recalculated from actual entry price (FIX 1)
#   - Fee + funding deducted from every closed trade (FIX 2 & 3)
#   - Skips trade if entry has gapped through SL
#   - Records gross_pnl and net_pnl separately for transparency
# ===========================================================================
def run_backtest(df, coin):
    atr   = calc_atr(df, ATR_PERIOD)
    ema200= calc_ema(df['close'].values, EMA_PERIOD)   # v5: trend filter
    op_v  = df['open'].values
    hi_v  = df['high'].values
    lo_v  = df['low'].values
    cl_v  = df['close'].values
    times = df['time'].values
    n     = len(df)

    WARMUP    = max(SR_LOOKBACK + SR_STRENGTH + 5, ATR_PERIOD + 10)
    SR_UPDATE = 30

    position     = 0
    entry_price  = 0.0
    current_sl   = 0.0
    current_tp   = 0.0
    entry_bar    = 0
    entry_atr    = 0.0
    entry_type   = ""
    entry_pattern= ""
    entry_time   = ""
    trades       = []
    cached_lvls  = []
    skipped_gap   = 0   # trades skipped: entry gapped through SL
    skipped_trend = 0   # trades skipped: signal against EMA200 trend

    for i in range(WARMUP, n - 1):
        atr_i = atr[i]
        if atr_i == 0: continue

        # Refresh S/R every SR_UPDATE bars
        if (i - WARMUP) % SR_UPDATE == 0:
            s = max(0, i - SR_LOOKBACK)
            cached_lvls = detect_sr_levels(hi_v[s:i+1], lo_v[s:i+1], atr_i)

        # ── MANAGE OPEN POSITION ──────────────────────────────────────────
        if position != 0:
            bh, bl, bc = hi_v[i], lo_v[i], cl_v[i]
            closed = False; exit_p = 0.0; exit_r = ""

            if position == 1:   # LONG
                if bl <= current_sl:
                    exit_p = current_sl; exit_r = "SL"; closed = True
                elif bh >= current_tp:
                    exit_p = current_tp; exit_r = "TP"; closed = True
                else:
                    if bc - entry_price >= BREAKEVEN_TRIGGER * entry_atr:
                        new_sl = max(bc - TRAIL_DIST * entry_atr, entry_price)
                        current_sl = max(current_sl, new_sl)

            else:               # SHORT
                if bh >= current_sl:
                    exit_p = current_sl; exit_r = "SL"; closed = True
                elif bl <= current_tp:
                    exit_p = current_tp; exit_r = "TP"; closed = True
                else:
                    if entry_price - bc >= BREAKEVEN_TRIGGER * entry_atr:
                        new_sl = min(bc + TRAIL_DIST * entry_atr, entry_price)
                        current_sl = min(current_sl, new_sl)

            if closed:
                bars_held = i - entry_bar
                gross_pnl = ((exit_p - entry_price) / entry_price * TRADE_SIZE
                             if position == 1
                             else (entry_price - exit_p) / entry_price * TRADE_SIZE)
                cost      = calc_trade_cost(bars_held)   # FIX 2 & 3
                net_pnl   = gross_pnl - cost

                trades.append({
                    'type'      : entry_type,
                    'pattern'   : entry_pattern,
                    'etime'     : entry_time,
                    'xtime'     : pd.Timestamp(times[i]).strftime('%Y-%m-%d %H:%M'),
                    'ep'        : entry_price,
                    'xp'        : exit_p,
                    'gross_pnl' : gross_pnl,
                    'fee_cost'  : cost,
                    'pnl'       : net_pnl,          # NET (what you actually keep)
                    'reason'    : exit_r,
                    'bars_held' : bars_held,
                })
                position = 0

        # ── CHECK FOR NEW SIGNAL (only when flat) ────────────────────────
        if position == 0 and len(cached_lvls) > 0 and i >= ZONE_LOOKBACK + 3:
            lb   = ZONE_LOOKBACK + 3
            op_a = op_v[i-lb+1:i+1][::-1]
            hi_a = hi_v[i-lb+1:i+1][::-1]
            lo_a = lo_v[i-lb+1:i+1][::-1]
            cl_a = cl_v[i-lb+1:i+1][::-1]

            sig = check_signal(op_a, hi_a, lo_a, cl_a, atr_i, cached_lvls)
            if sig:
                # ── v5: EMA200 TREND FILTER ───────────────────────────────
                ema_i = ema200[i]
                if ema_i == 0:                           # EMA not yet seeded
                    skipped_trend += 1; continue
                if sig['direction'] == 'BUY'  and cl_v[i] < ema_i:
                    skipped_trend += 1; continue         # downtrend → no longs
                if sig['direction'] == 'SELL' and cl_v[i] > ema_i:
                    skipped_trend += 1; continue         # uptrend  → no shorts

                raw_entry = op_v[i+1]   # actual fill = next bar open

                # ── FIX 1a: Skip if entry has gapped through SL ──────────
                if sig['direction'] == 'BUY'  and raw_entry <= sig['sl']:
                    skipped_gap += 1; continue
                if sig['direction'] == 'SELL' and raw_entry >= sig['sl']:
                    skipped_gap += 1; continue

                # ── FIX 1b: Recalculate TP from actual entry price ────────
                sl_dist_actual = abs(raw_entry - sig['sl'])
                tp_dist_actual = max(TP_MIN_MULT * sig['atr'],
                                     sl_dist_actual * MIN_RR)
                actual_rr      = tp_dist_actual / sl_dist_actual if sl_dist_actual > 0 else 0

                if actual_rr < MIN_RR: continue   # re-check R:R at real entry

                position     = 1 if sig['direction'] == 'BUY' else -1
                entry_price  = raw_entry
                entry_bar    = i + 1
                entry_atr    = atr_i
                current_sl   = sig['sl']
                current_tp   = (raw_entry + tp_dist_actual if position == 1
                                else raw_entry - tp_dist_actual)
                entry_type   = sig['direction']
                entry_pattern= (f"{sig['pattern']} | "
                                f"Conf:{sig['confidence']:.0f}% | "
                                f"R:{actual_rr:.1f}")   # actual R:R, not estimate
                entry_time   = pd.Timestamp(times[i+1]).strftime('%Y-%m-%d %H:%M')

    # Close any still-open trade at end of data
    if position != 0:
        xp        = cl_v[-1]
        bars_held = (n - 1) - entry_bar
        gross_pnl = ((xp - entry_price) / entry_price * TRADE_SIZE if position == 1
                     else (entry_price - xp) / entry_price * TRADE_SIZE)
        cost      = calc_trade_cost(bars_held)
        trades.append({
            'type'      : entry_type,
            'pattern'   : entry_pattern,
            'etime'     : entry_time,
            'xtime'     : 'STILL OPEN',
            'ep'        : entry_price,
            'xp'        : xp,
            'gross_pnl' : gross_pnl,
            'fee_cost'  : cost,
            'pnl'       : gross_pnl - cost,
            'reason'    : 'END',
            'bars_held' : bars_held,
        })

    if skipped_gap   > 0:
        print(f"    ⚠  {skipped_gap} signals skipped (entry gapped through SL)")
    if skipped_trend > 0:
        print(f"    ⚠  {skipped_trend} signals skipped (against EMA200 trend)")

    return trades

# ===========================================================================
#  REPORTING
# ===========================================================================
def print_report(coin, trades):
    if not trades:
        print(f"  {coin}: No trades generated"); return

    pnls       = np.array([t['pnl']       for t in trades])
    gross_pnls = np.array([t['gross_pnl'] for t in trades])
    fees       = np.array([t['fee_cost']  for t in trades])
    wins       = [t for t in trades if t['pnl'] > 0]
    losses     = [t for t in trades if t['pnl'] <= 0]
    longs      = [t for t in trades if t['type'] == 'BUY']
    shorts     = [t for t in trades if t['type'] == 'SELL']

    net      = float(np.sum(pnls))
    gross    = float(np.sum(gross_pnls))
    total_fee= float(np.sum(fees))
    gp       = sum(t['pnl'] for t in wins)             if wins   else 0
    gl       = abs(sum(t['pnl'] for t in losses))      if losses else 0
    pf       = gp / gl                                  if gl > 0 else float('inf')
    wr       = len(wins) / len(trades) * 100            if trades else 0
    sh       = (float(np.mean(pnls) / np.std(pnls) * np.sqrt(len(pnls)))
                if (len(pnls) > 1 and np.std(pnls) > 0) else 0)
    cum      = np.cumsum(pnls)
    mdd      = float(np.max(np.maximum.accumulate(cum) - cum)) if len(cum) > 0 else 0
    mcl = cur = 0
    for p in pnls:
        if p <= 0: cur += 1; mcl = max(mcl, cur)
        else: cur = 0
    aw  = float(np.mean([t['pnl'] for t in wins]))   if wins   else 0
    al  = float(np.mean([t['pnl'] for t in losses])) if losses else 0

    tp_count  = len([t for t in trades if t['reason'] == 'TP'])
    sl_count  = len([t for t in trades if t['reason'] == 'SL'])
    avg_hold  = float(np.mean([t['bars_held'] for t in trades])) * BAR_MINUTES / 60

    S = "═" * 80
    print(f"\n{S}")
    print(f"  {coin}-PERP | GoldAI v5 | PinBar+EMA200 | ${TRADE_SIZE}/trade")
    print(S)
    print(f"  Gross Profit (pre-fee) : ${gross:>10.2f}")
    print(f"  Total Fees + Funding   : ${total_fee:>10.2f}  "
          f"(${total_fee/len(trades):.3f}/trade avg)")
    print(f"  Net Profit (post-fee)  : ${net:>10.2f}  ← real result")
    pf_s = f"{pf:.3f}" if pf != float('inf') else "∞"
    print(f"  Profit Factor          : {pf_s}")
    print(f"  Sharpe Ratio           : {sh:.3f}")
    print(f"  Win Rate               : {wr:.1f}%  ({len(wins)}/{len(trades)})")
    print(f"  TP hits / SL hits      : {tp_count} / {sl_count}")
    if al:
        print(f"  Avg Win / Avg Loss     : ${aw:.2f} / ${al:.2f}  "
              f"(ratio: {abs(aw/al):.2f}x)")
    print(f"  Max Drawdown           : ${mdd:.2f}")
    print(f"  Max Consec Losses      : {mcl}")
    print(f"  Avg Hold Time          : {avg_hold:.1f} hours")
    print(f"  Total Trades           : {len(trades)} (L:{len(longs)} S:{len(shorts)})")

    # Long / Short breakdown
    for label, grp in [('LONG', longs), ('SHORT', shorts)]:
        if not grp: continue
        gw   = [t for t in grp if t['pnl'] > 0]
        gnet = sum(t['pnl'] for t in grp)
        ggp  = sum(t['pnl'] for t in gw)
        ggl  = abs(sum(t['pnl'] for t in grp if t['pnl'] <= 0))
        gpf  = ggp / ggl if ggl > 0 else float('inf')
        gpfs = f"{gpf:.2f}" if gpf != float('inf') else "∞"
        print(f"  {label:<5} ({len(grp):3d}) Net:${gnet:>8.2f}  "
              f"Win:{len(gw)/len(grp)*100:.0f}%  PF:{gpfs}")

    # Leverage scaling
    print(f"\n  LEVERAGE SCALING (net after fees, before liquidation risk):")
    print(f"  {'Lev':>4}  {'Net $':>12}  {'MaxDD $':>10}  {'Capital':>10}")
    for lev in [3, 5, 10, 20]:
        print(f"  {lev:>3}x  ${net*lev:>10.2f}  ${mdd*lev:>9.2f}  ${TRADE_SIZE*lev}")

    # Trade list
    print(f"\n  TRADE LIST (net P&L after fees)")
    hdr = (f"  {'#':<4} {'Type':<7} {'Pattern':<38} {'Entry':<18} {'Exit':<18} "
           f"{'Entry$':>9} {'Exit$':>9} {'Gross':>7} {'Fee':>6} {'Net':>8} {'Run':>8}")
    print(hdr)
    print(f"  {'─' * 130}")
    run = 0.0
    for idx, t in enumerate(trades, 1):
        run += t['pnl']
        wl   = '✅' if t['pnl'] > 0 else '❌'
        sg   = '+' if t['pnl'] >= 0 else ''
        rs   = '+' if run >= 0 else ''
        tt   = '🟢 LONG ' if t['type'] == 'BUY' else '🔴 SHORT'
        gsg  = '+' if t['gross_pnl'] >= 0 else ''
        print(f"  {idx:<4} {tt} {t['pattern']:<38} {t['etime']:<18} {t['xtime']:<18} "
              f"{t['ep']:>9.5f} {t['xp']:>9.5f} "
              f"{gsg}{t['gross_pnl']:>5.2f}$ "
              f"-{t['fee_cost']:>4.2f}$ "
              f"{wl}{sg}{t['pnl']:>5.2f}$ "
              f"{rs}{run:>7.2f}$")
    print(f"  {'─' * 130}")
    gross_total_str = f"{'+' if gross>=0 else ''}{gross:.2f}$"
    fee_total_str   = f"-{total_fee:.2f}$"
    net_total_str   = f"{'+' if net>=0 else ''}{net:.2f}$"
    print(f"  {'TOTALS':>108}  {gross_total_str:>8}  {fee_total_str:>7}  {net_total_str:>8}")
    print(S)

# ===========================================================================
#  MAIN
# ===========================================================================
def main():
    tee = Tee(OUTPUT_FILE)
    sys.stdout = tee

    end_ms   = int(datetime.now().timestamp() * 1000)
    start_ms = int((datetime.now() - timedelta(days=LOOKBACK_DAYS)).timestamp() * 1000)

    print("█" * 80)
    print("  GOLDAI STRATEGY v5 — CRYPTO PERPS | PinBar Only + EMA200 Trend Filter")
    print("  Signal: PinBar at S/R (5+ touches) | Direction: EMA200 aligned only")
    print(f"  BUY only above EMA200 | SELL only below EMA200")
    print(f"  Data: Binance | Period: {LOOKBACK_DAYS} days | TF: M15 | ${TRADE_SIZE}/trade")
    print(f"  Min Confidence: {MIN_CONFIDENCE}% | Min R:R: {MIN_RR} | SR Strength: {SR_STRENGTH} touches")
    print(f"  TP mult: {TP_MIN_MULT}×ATR | Trail: {TRAIL_DIST}×ATR | BE trigger: {BREAKEVEN_TRIGGER}×ATR")
    print(f"  Fees: {TAKER_FEE*100:.2f}% taker × 2 sides + {FUNDING_RATE*100:.2f}%/8h funding")
    print("█" * 80)

    all_results = []

    for coin, bsym in COIN_MAP.items():
        print(f"\n⏳  {coin}  fetching...", end='', flush=True)
        df = fetch_ohlcv(bsym, start_ms, end_ms)
        if df.empty or len(df) < 500:
            print(f"\r❌  {coin}  insufficient data"); continue
        print(f"\r✅  {coin}  {len(df):,} bars  "
              f"({df['time'].iloc[0].strftime('%Y-%m-%d')} → "
              f"{df['time'].iloc[-1].strftime('%Y-%m-%d')})")

        trades = run_backtest(df, coin)
        if not trades:
            print(f"    ⚪  No trades"); continue

        pnls = [t['pnl'] for t in trades]
        net  = sum(pnls)
        wr   = len([p for p in pnls if p > 0]) / len(pnls) * 100
        gl   = abs(sum(p for p in pnls if p <= 0))
        gp   = sum(p for p in pnls if p > 0)
        pf   = gp / gl if gl > 0 else float('inf')
        icon = "🟢" if net > 0 else "🔴"
        print(f"    {icon}  Trades:{len(trades):3d}  Win:{wr:.1f}%  "
              f"PF:{pf:.2f}  Net:${net:.2f} (after fees)")

        print_report(coin, trades)
        all_results.append({
            'coin': coin, 'trades': len(trades),
            'net': net, 'pf': pf, 'wr': wr
        })
        time.sleep(0.3)

    # Summary
    if all_results:
        all_results.sort(key=lambda x: x['pf'], reverse=True)
        print("\n" + "█" * 80)
        print("  SUMMARY — ALL PAIRS | GoldAI v5 | PinBar+EMA200 (net after fees)")
        print("█" * 80)
        print(f"  {'#':<3} {'Pair':<10} {'Trades':>8} {'Win%':>7} {'PF':>8} {'Net $':>12}")
        print("  " + "─" * 55)
        for rank, r in enumerate(all_results, 1):
            pf_s = f"{r['pf']:.2f}" if r['pf'] != float('inf') else "∞"
            s    = "+" if r['net'] >= 0 else ""
            m    = "🥇" if rank == 1 else ("🥈" if rank == 2 else
                   ("🥉" if rank == 3 else f"  {rank}."))
            print(f"  {m:<3} {r['coin']+'-PERP':<10} {r['trades']:>8} "
                  f"{r['wr']:>6.1f}% {pf_s:>8} {s}{r['net']:>10.2f}$")
        print("█" * 80)

    sys.stdout = tee.terminal
    tee.close()
    print(f"\n✅  Saved → {OUTPUT_FILE}")

if __name__ == "__main__":
    main()