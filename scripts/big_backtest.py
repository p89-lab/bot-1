#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""
大规模止盈策略回测 — 30个币种 × 6个月15m数据
优化：向量化计算所有指标，信号一次性生成，7种策略共享
"""
import sys, os, math, json, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import ccxt
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

# ===== 固定参数 =====
INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
STOP_LOSS_PCT = 2.0
TIMEFRAME = "15m"
MIN_HOLD_BARS = 2
COIN_LIMIT = 30
MONTHS = 6

# ===== 7种止盈策略 =====
STRATEGIES = {
    'current': {
        'name': 'V0: 当前策略',
        'desc': '1%保本→2%平50%→追踪(3%/5%/10%/20%)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 2.0, 'partial_tp_ratio': 0.50,
        'trailing_tiers': [(3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
    'tp2': {
        'name': 'V1: 固定止盈2%',
        'desc': '2%止损 / 2%全仓止盈 (1:1)',
        'breakeven_pct': 999, 'partial_tp_pct': 999, 'partial_tp_ratio': 0,
        'fixed_tp_pct': 2.0, 'trailing_tiers': [],
    },
    'tp4': {
        'name': 'V2: 固定止盈4%',
        'desc': '2%止损 / 4%全仓止盈 (1:2)',
        'breakeven_pct': 999, 'partial_tp_pct': 999, 'partial_tp_ratio': 0,
        'fixed_tp_pct': 4.0, 'trailing_tiers': [],
    },
    'tp6': {
        'name': 'V3: 固定止盈6%',
        'desc': '2%止损 / 6%全仓止盈 (1:3)',
        'breakeven_pct': 999, 'partial_tp_pct': 999, 'partial_tp_ratio': 0,
        'fixed_tp_pct': 6.0, 'trailing_tiers': [],
    },
    'aggro': {
        'name': 'V4: 1%平30%+追踪',
        'desc': '1%保本→1%平30%→追踪(3%/5%/10%/20%)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 1.0, 'partial_tp_ratio': 0.30,
        'trailing_tiers': [(3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
    'full_trail': {
        'name': 'V5: 全额追踪',
        'desc': '1%保本→全额追踪(1%/2%/3%/5%/10%/20%)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 999, 'partial_tp_ratio': 0,
        'trailing_tiers': [(1, 0.20), (2, 0.30), (3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
    'tp30': {
        'name': 'V6: 2%平30%+追踪',
        'desc': '1%保本→2%平30%→追踪(3%/5%/10%/20%)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 2.0, 'partial_tp_ratio': 0.30,
        'trailing_tiers': [(3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
}


def calc_supertrend(df, period=10, multiplier=3.0):
    """向量化计算SuperTrend — 一次性算出所有K线的趋势信号"""
    hl2 = (df['high'] + df['low']) / 2
    tr = pd.concat([
        df['high'] - df['low'],
        (df['high'] - df['close'].shift(1)).abs(),
        (df['low'] - df['close'].shift(1)).abs()
    ], axis=1).max(axis=1)
    atr = tr.rolling(period).mean()

    hl_avg = hl2.rolling(period).mean()
    basic_upper = hl_avg + multiplier * atr
    basic_lower = hl_avg - multiplier * atr

    final_upper = pd.Series(np.nan, index=df.index)
    final_lower = pd.Series(np.nan, index=df.index)
    trend = pd.Series(1, index=df.index)  # 1=up, -1=down

    for i in range(period, len(df)):
        if i == period:
            final_upper.iloc[i] = basic_upper.iloc[i]
            final_lower.iloc[i] = basic_lower.iloc[i]
            trend.iloc[i] = 1 if df['close'].iloc[i] > final_upper.iloc[i] else -1
        else:
            prev_up = final_upper.iloc[i-1]
            prev_lo = final_lower.iloc[i-1]
            bu = basic_upper.iloc[i]
            bl = basic_lower.iloc[i]

            if np.isnan(prev_up):
                final_upper.iloc[i] = bu
                final_lower.iloc[i] = bl
            else:
                if bu < prev_up or df['close'].iloc[i-1] > prev_up:
                    final_upper.iloc[i] = bu
                else:
                    final_upper.iloc[i] = prev_up

                if bl > prev_lo or df['close'].iloc[i-1] < prev_lo:
                    final_lower.iloc[i] = bl
                else:
                    final_lower.iloc[i] = prev_lo

            price = df['close'].iloc[i]
            prev_trend = trend.iloc[i-1]
            if prev_trend == 1:
                if price < final_lower.iloc[i]:
                    trend.iloc[i] = -1
                else:
                    trend.iloc[i] = 1
            else:
                if price > final_upper.iloc[i]:
                    trend.iloc[i] = 1
                else:
                    trend.iloc[i] = -1

    return trend, final_upper, final_lower, atr


def generate_signals(df):
    """一次性向量化生成所有信号 — 比逐根调用analyze()快100倍+"""
    n = len(df)
    closes = df['close'].values
    highs = df['high'].values
    lows = df['low'].values
    volumes = df['volume'].values

    # 1. SuperTrend
    trend, up, low, atr_series = calc_supertrend(df)

    # 2. EMA50
    ema50 = df['close'].ewm(span=50, adjust=False).mean()

    # 3. RSI14
    delta = df['close'].diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.rolling(14).mean()
    avg_loss = loss.rolling(14).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))

    # 4. 成交量均线
    vol_sma20 = df['volume'].rolling(20).mean()

    # 预分配信号数组
    signals = np.full(n, 'HOLD', dtype=object)
    in_position = False
    pos_side = None

    for i in range(50, n):
        if np.isnan(trend.iloc[i]) or np.isnan(ema50.iloc[i]) or np.isnan(rsi.iloc[i]):
            continue

        close = closes[i]
        vol = volumes[i]
        vol_avg = vol_sma20.iloc[i]

        # 成交量确认 ≥ 30%均量
        vol_ok = vol >= vol_avg * 0.3 if vol_avg > 0 and not np.isnan(vol_avg) else True

        # 趋势方向
        if trend.iloc[i] == 1:  # 上升趋势
            # LONG 条件：股价 > EMA50, RSI > 40
            if close > ema50.iloc[i] and rsi.iloc[i] > 40 and rsi.iloc[i] < 85 and vol_ok:
                if not in_position:
                    signals[i] = 'LONG'
                    in_position = True
                    pos_side = 'LONG'
                elif in_position and pos_side == 'SHORT':
                    signals[i] = 'EXIT_SHORT'
                    in_position = False
                    pos_side = None
            else:
                if in_position and pos_side == 'LONG':
                    signals[i] = 'EXIT_LONG'
                    in_position = False
                    pos_side = None

        else:  # 下降趋势
            # SHORT 条件：股价 < EMA50, RSI < 60
            if close < ema50.iloc[i] and rsi.iloc[i] < 60 and rsi.iloc[i] > 15 and vol_ok:
                if not in_position:
                    signals[i] = 'SHORT'
                    in_position = True
                    pos_side = 'SHORT'
                elif in_position and pos_side == 'LONG':
                    signals[i] = 'EXIT_LONG'
                    in_position = False
                    pos_side = None
            else:
                if in_position and pos_side == 'SHORT':
                    signals[i] = 'EXIT_SHORT'
                    in_position = False
                    pos_side = None

    # 如果结束还在持仓，补一个退出信号
    if in_position and pos_side:
        signals[-1] = f'EXIT_{pos_side}'

    return signals, atr_series


def simulate(signals, prices, atrs, strat):
    """模拟单个策略的交易 — O(n)复杂度"""
    be_pct = strat.get('breakeven_pct', 999)
    ptp_pct = strat.get('partial_tp_pct', 999)
    ptp_r = strat.get('partial_tp_ratio', 0)
    ftp_pct = strat.get('fixed_tp_pct', 999)
    trail_tiers = strat.get('trailing_tiers', [])

    balance = INITIAL_BALANCE
    pos = None
    ep = 0.0
    ei = 0
    psu = 0.0
    rq = 0.0
    be_act = False
    ptp_done = False
    peak_pnl = -999.0
    sl_price = 0.0
    trades = []

    n = len(signals)

    for i in range(n):
        sig = signals[i]
        price = prices[i]

        if sig in ('LONG', 'SHORT') and pos is None:
            pos = sig
            ep = price
            ei = i
            psu = balance * POSITION_PCT
            rq = psu / price * LEVERAGE
            sl_price = price * (1 - STOP_LOSS_PCT/100) if pos == 'LONG' else price * (1 + STOP_LOSS_PCT/100)
            be_act = False
            ptp_done = False
            peak_pnl = -999.0
            continue

        if pos is None:
            continue

        # 盈亏%
        pnl_pct = (price - ep) / ep * 100 if pos == 'LONG' else (ep - price) / ep * 100
        if pnl_pct > peak_pnl:
            peak_pnl = pnl_pct

        # 止损
        if (pos == 'LONG' and price <= sl_price) or (pos == 'SHORT' and price >= sl_price):
            pnl = (price/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/price - 1) * psu * LEVERAGE
            balance += pnl
            trades.append({'pnl': round(pnl,2), 'reason': '止损', 'hold_bars': i-ei})
            pos = None
            continue

        # 固定止盈
        if ftp_pct < 999 and pnl_pct >= ftp_pct:
            pnl = (price/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/price - 1) * psu * LEVERAGE
            balance += pnl
            trades.append({'pnl': round(pnl,2), 'reason': '固定止盈', 'hold_bars': i-ei})
            pos = None
            continue

        # 保本
        if not be_act and pnl_pct >= be_pct:
            sl_price = ep
            be_act = True

        # 部分止盈
        if not ptp_done and ptp_pct < 999 and pnl_pct >= ptp_pct:
            rq -= rq * ptp_r
            ptp_done = True

        # 追踪止损
        if ptp_done or not trail_tiers:
            lock = 0
            for thr, lr in sorted(trail_tiers, key=lambda x: x[0]):
                if peak_pnl >= thr:
                    lock = lr

            if lock > 0 and peak_pnl > 0:
                pp = ep * (1 + peak_pnl/100) if pos == 'LONG' else ep * (1 - peak_pnl/100)
                prof = abs(pp - ep)
                if pos == 'LONG':
                    ds = pp - prof * lock
                    trig = price <= ds
                    if ds > sl_price and not trig:
                        sl_price = ds
                else:
                    ds = pp + prof * lock
                    trig = price >= ds
                    if ds < sl_price and not trig:
                        sl_price = ds

                if trig:
                    rlzd = 0
                    if ptp_done:
                        tp_pr = ep * (1 + ptp_pct/100) if pos == 'LONG' else ep * (1 - ptp_pct/100)
                        rlzd = (tp_pr-ep)/ep * LEVERAGE * psu * ptp_r if pos == 'LONG' else (ep-tp_pr)/ep * LEVERAGE * psu * ptp_r
                    rem_v = psu * LEVERAGE * (1 - ptp_r) if ptp_done else psu * LEVERAGE
                    rem_pnl = (price/ep - 1) * rem_v if pos == 'LONG' else (ep/price - 1) * rem_v
                    total = rlzd + rem_pnl
                    balance += total
                    trades.append({'pnl': round(total,2), 'reason': '追踪止损', 'hold_bars': i-ei})
                    pos = None
                    continue

        # 退出信号
        if sig in ('EXIT_LONG', 'EXIT_SHORT') and pos:
            es = 'LONG' if sig == 'EXIT_LONG' else 'SHORT'
            if pos == es:
                if i - ei < MIN_HOLD_BARS:
                    continue
                rlzd = 0
                if ptp_done:
                    tp_pr = ep * (1 + ptp_pct/100) if pos == 'LONG' else ep * (1 - ptp_pct/100)
                    rlzd = (tp_pr-ep)/ep * LEVERAGE * psu * ptp_r if pos == 'LONG' else (ep-tp_pr)/ep * LEVERAGE * psu * ptp_r
                rem_v = psu * LEVERAGE * (1 - ptp_r) if ptp_done else psu * LEVERAGE
                rem_pnl = (price/ep - 1) * rem_v if pos == 'LONG' else (ep/price - 1) * rem_v
                total = rlzd + rem_pnl
                balance += total
                trades.append({'pnl': round(total,2), 'reason': '趋势反转', 'hold_bars': i-ei})
                pos = None
                continue

    # 期末
    if pos and rq > 0:
        lp = prices[-1]
        rlzd = 0
        if ptp_done:
            tp_pr = ep * (1 + ptp_pct/100) if pos == 'LONG' else ep * (1 - ptp_pct/100)
            rlzd = (tp_pr-ep)/ep * LEVERAGE * psu * ptp_r if pos == 'LONG' else (ep-tp_pr)/ep * LEVERAGE * psu * ptp_r
        rem_v = psu * LEVERAGE * (1 - ptp_r) if ptp_done else psu * LEVERAGE
        rem_pnl = (lp/ep - 1) * rem_v if pos == 'LONG' else (ep/lp - 1) * rem_v
        total = rlzd + rem_pnl
        balance += total
        trades.append({'pnl': round(total,2), 'reason': '强平(期末)', 'hold_bars': n-ei})

    if not trades:
        return None

    pa = np.array([t['pnl'] for t in trades])
    wins = pa[pa > 0]
    losses = pa[pa < 0]
    tp = balance - INITIAL_BALANCE
    cum = np.cumsum(pa)
    pk = np.maximum.accumulate(cum)
    dd = (pk - cum) / (INITIAL_BALANCE + pk) * 100
    mdd = round(float(np.max(dd)), 1) if len(dd) > 0 else 0

    exits = {}
    for t in trades:
        exits[t['reason']] = exits.get(t['reason'], 0) + 1

    pf = abs(float(np.mean(wins))/float(np.mean(losses))) if len(losses)>0 and float(np.mean(losses)) != 0 else (999 if len(wins)>0 else 0)

    return {
        'trades': len(trades),
        'wins': len(wins),
        'win_rate': round(len(wins)/len(trades)*100, 1) if trades else 0,
        'total_pnl': round(tp, 2),
        'final_balance': round(balance, 2),
        'return_pct': round(tp/INITIAL_BALANCE*100, 1),
        'max_drawdown': mdd,
        'avg_win': round(float(np.mean(wins)), 2) if len(wins) > 0 else 0,
        'avg_loss': round(float(np.mean(losses)), 2) if len(losses) > 0 else 0,
        'profit_factor': round(pf, 2),
        'avg_hold_bars': round(np.mean([t['hold_bars'] for t in trades]), 1) if trades else 0,
        'exit_reasons': exits,
        'max_loss_streak': 0,
    }


def main():
    ex = ccxt.binanceusdm({'enableRateLimit': True, 'rateLimit': 120})

    # 计算需要多少根K线
    total_candles = MONTHS * 30 * 24 * 4  # 月×天×小时×4根15m
    since = int((datetime.now() - timedelta(days=MONTHS*30)).timestamp() * 1000)
    print(f"📊 30币 × {MONTHS}个月 15m回测 (~{total_candles}根K线/币)")
    print(f"   起始时间: {datetime.fromtimestamp(since/1000).strftime('%Y-%m-%d')}")
    print(f"   策略: V0-V6 共7种出场方式")
    print(f"   初始资金: ${INITIAL_BALANCE}/币\n")

    # 获取币种
    print("📡 扫描币安合约币种...")
    tickers = ex.fetch_tickers()
    coins = []
    for sym, t in tickers.items():
        if not sym.endswith('/USDT:USDT') or not t.get('active', True):
            continue
        vol = t.get('quoteVolume', 0) or 0
        chg = t.get('change', 0) or 0
        last = t.get('last', 0) or 0
        if vol >= 10_000_000 and last > 0.001:
            coins.append({'symbol': sym, 'change': chg, 'volume': vol, 'last': last})

    df_coins = pd.DataFrame(coins).sort_values('change', ascending=False)
    candidates = df_coins.head(COIN_LIMIT)['symbol'].tolist()
    print(f"   候选: {len(candidates)}个 (24h涨幅前{COIN_LIMIT})\n")

    all_results = {sk: [] for sk in STRATEGIES}
    batch_dir = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"
    os.makedirs(batch_dir, exist_ok=True)

    for idx, sym in enumerate(candidates):
        cache_file = f"{batch_dir}/{sym.replace('/','_')}_{MONTHS}m.pkl"
        t0 = time.time()

        try:
            # 尝试从缓存加载
            if os.path.exists(cache_file):
                df = pd.read_pickle(cache_file)
                print(f"  [{idx+1:2d}] {sym:20s} 📦 从缓存加载 ({len(df)}根)", end="", flush=True)
            else:
                print(f"  [{idx+1:2d}] {sym:20s} 📥 下载数据...", end="", flush=True)
                all_ohlcv = []
                current_since = since
                while True:
                    ohlcv = ex.fetch_ohlcv(sym, TIMEFRAME, since=current_since, limit=1000)
                    if not ohlcv or len(ohlcv) < 2:
                        break
                    all_ohlcv.extend(ohlcv)
                    current_since = ohlcv[-1][0] + 1
                    if len(ohlcv) < 1000:
                        break
                    time.sleep(0.15)

                df = pd.DataFrame(all_ohlcv, columns=['ts','open','high','low','close','volume'])
                # 去重
                df = df.drop_duplicates(subset=['ts'])
                df.to_pickle(cache_file)

            if len(df) < 100:
                print(f" ⏭️ 数据不足({len(df)}根)")
                continue

            print(f" ({len(df)}根)", end="", flush=True)

            # ATR过滤（用最后20根算）
            tr_vals = pd.concat([
                df['high']-df['low'],
                (df['high']-df['close'].shift(1)).abs(),
                (df['low']-df['close'].shift(1)).abs()
            ], axis=1).max(axis=1)
            atr_20 = tr_vals.tail(20).mean()
            atr_pct = (atr_20 / df['close'].iloc[-1]) * 100
            if atr_pct > 8:
                print(f" ⏭️ ATR{atr_pct:.1f}%>8%")
                continue

            # 一次性向量化生成信号
            signals, atr_series = generate_signals(df)
            prices = df['close'].values
            n = len(signals)
            entry_count = sum(1 for s in signals if s in ('LONG', 'SHORT'))
            print(f" | 信号: {entry_count}个开仓", end="", flush=True)

            for skey, sval in STRATEGIES.items():
                r = simulate(signals, prices, atr_series, sval)
                if r:
                    r['symbol'] = sym
                    all_results[skey].append(r)

            elapsed = time.time() - t0
            print(f" ✅ {elapsed:.0f}s")
            time.sleep(0.2)

        except Exception as e:
            print(f" ❌ {str(e)[:80]}")

    # ===== 输出报告 =====
    print("\n" + "=" * 80)
    print(f"📋 {COIN_LIMIT}币 × {MONTHS}个月 止盈策略对比")
    print("=" * 80)

    for skey, sval in STRATEGIES.items():
        rr = all_results[skey]
        if not rr:
            print(f"\n  {sval['name']}: ❌")
            continue

        tt = sum(r['trades'] for r in rr)
        tw = sum(r['wins'] for r in rr)
        ap = [r['total_pnl'] for r in rr]
        awr = [r['win_rate'] for r in rr]
        add = [r['max_drawdown'] for r in rr]

        tp = sum(ap)
        av = np.mean(ap)
        tr = tp / (INITIAL_BALANCE * len(rr)) * 100
        wn = sum(1 for p in ap if p > 0)
        wa = sum(r['win_rate'] * r['trades'] for r in rr) / tt if tt > 0 else 0
        pfs = [r['profit_factor'] for r in rr if isinstance(r['profit_factor'], (int, float)) and 0 < r['profit_factor'] < 50]
        apf = np.mean(pfs) if pfs else 0
        ra = np.array(ap) / INITIAL_BALANCE
        sp = float(np.mean(ra) / np.std(ra) * np.sqrt(96)) if np.std(ra) > 0 else 0
        ahold = np.mean([r['avg_hold_bars'] for r in rr])

        all_exits = {}
        for r in rr:
            for reason, count in r.get('exit_reasons', {}).items():
                all_exits[reason] = all_exits.get(reason, 0) + count
        exit_s = " | ".join(f"{r}:{c}" for r,c in sorted(all_exits.items(), key=lambda x: -x[1]))

        print(f"\n{'─'*80}")
        print(f"  {sval['name']}")
        print(f"  {sval['desc']}")
        print(f"{'─'*80}")
        print(f"  💰 总利润:   ${tp:<+8.2f} | 平均: ${av:<+6.2f}/币")
        print(f"  📈 收益率:   {tr:<+6.1f}% ({len(rr)}个币)")
        print(f"  🏆 盈利币:   {wn}/{len(rr)} ({wn/len(rr)*100:.0f}%)")
        print(f"  🎯 交易:     {tt}笔 | 加权胜率: {wa:.1f}%")
        print(f"  📊 胜率:     {np.mean(awr):.1f}% | 回撤: {np.mean(add):.1f}%")
        print(f"  ⚖️  盈亏比:  {apf:.2f} | 夏普: {sp:.2f}")
        print(f"  ⏱  持仓:    {ahold:.0f}根({ahold*15:.0f}分钟)")
        print(f"  🚪 出场:    {exit_s}")

        sr = sorted(rr, key=lambda x: x['total_pnl'], reverse=True)
        t3 = ', '.join(f"{r['symbol']}({r['total_pnl']:+.1f}U)" for r in sr[:3])
        b3 = ', '.join(f"{r['symbol']}({r['total_pnl']:+.1f}U)" for r in sr[-3:])
        print(f"  🏅 TOP3:    {t3}")
        print(f"  💀 BOTTOM3: {b3}")

    # 排名
    print(f"\n{'='*80}")
    print(f"🏆 策略总排名 ({COIN_LIMIT}币 × {MONTHS}个月)")
    print(f"{'='*80}")
    rankings = []
    for skey, sval in STRATEGIES.items():
        rr = all_results[skey]
        if not rr:
            continue
        tt = sum(r['trades'] for r in rr)
        tw = sum(r['wins'] for r in rr)
        tp = sum(r['total_pnl'] for r in rr)
        wn = sum(1 for r in rr if r['total_pnl'] > 0)
        add = [r['max_drawdown'] for r in rr]
        ap = [r['total_pnl'] for r in rr]
        ra = np.array(ap) / INITIAL_BALANCE
        sp = float(np.mean(ra) / np.std(ra) * np.sqrt(96)) if np.std(ra) > 0 else 0

        rankings.append({
            'name': sval['name'],
            'total_pnl': tp,
            'profit_pct': round(tp/(len(rr)*INITIAL_BALANCE)*100, 1),
            'win_rate': round(tw/tt*100, 1) if tt > 0 else 0,
            'winners': wn, 'coins': len(rr),
            'avg_dd': round(float(np.mean(add)), 1),
            'sharpe': round(sp, 2),
        })

    rankings.sort(key=lambda x: x['total_pnl'], reverse=True)
    print(f"\n  {'名次':<4} {'策略':<25} {'总利润':<12} {'收益率':<10} {'胜率':<8} {'盈利币':<10} {'回撤':<8} {'夏普':<6}")
    print(f"  {'─'*4} {'─'*25} {'─'*12} {'─'*10} {'─'*8} {'─'*10} {'─'*8} {'─'*6}")
    for rank, r in enumerate(rankings, 1):
        medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"{rank:>2}"
        print(f"  {medal:<4} {r['name']:<25} ${r['total_pnl']:<+7.2f}  {r['profit_pct']:<+8.1f}% {r['win_rate']:<7.1f}% {r['winners']}/{r['coins']:<5} {r['avg_dd']:<7.1f}% {r['sharpe']:<5.2f}")

    best = rankings[0]
    print(f"\n  {'─'*80}")
    print(f"  ✅ 推荐: {best['name']}")
    print(f"     总利润 ${best['total_pnl']:+.2f} | 收益率 {best['profit_pct']:+.1f}% | 胜率 {best['win_rate']:.1f}%")
    print(f"     夏普 {best['sharpe']} | 回撤 {best['avg_dd']}% | 盈利币种 {best['winners']}/{best['coins']}")
    print(f"  {'─'*80}")

    # 保存结果到JSON
    result_file = f"{batch_dir}/final_result.json"
    with open(result_file, 'w') as f:
        json.dump({
            'params': {'coins': COIN_LIMIT, 'months': MONTHS, 'candles_per_coin': total_candles},
            'rankings': rankings,
            'timestamp': datetime.now().isoformat(),
        }, f, ensure_ascii=False, indent=2)
    print(f"\n  📄 结果已保存: {result_file}")


if __name__ == "__main__":
    main()
