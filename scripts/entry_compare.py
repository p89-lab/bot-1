#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""入场条件对比 v2 — 预计算所有指标，变体只需跑轻量逻辑"""
import sys, os, math, json, time, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
MIN_HOLD_BARS = 2
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"


def calc_supertrend_once(close, high, low, period=10, multiplier=3.0):
    """计算SuperTrend，返回方向数组"""
    n = len(close)
    hl2 = (high + low) / 2

    tr_vals = np.maximum(high - low,
               np.maximum(np.abs(high - np.roll(close, 1)),
                          np.abs(low - np.roll(close, 1))))
    tr_vals[0] = high[0] - low[0]

    # Wilder's ATR
    atr = np.zeros(n)
    atr[0] = tr_vals[0]
    for i in range(1, n):
        atr[i] = (atr[i-1] * (period-1) + tr_vals[i]) / period

    trend = np.ones(n)
    upper = np.zeros(n)
    lower = np.zeros(n)

    for i in range(period, n):
        bu = hl2[i] + multiplier * atr[i]
        bl = hl2[i] - multiplier * atr[i]

        if i == period:
            upper[i] = bu
            lower[i] = bl
            trend[i] = 1 if close[i] > bu else -1
        else:
            upper[i] = bu if bu < upper[i-1] or close[i-1] > upper[i-1] else upper[i-1]
            lower[i] = bl if bl > lower[i-1] or close[i-1] < lower[i-1] else lower[i-1]
            if trend[i-1] == 1:
                trend[i] = -1 if close[i] < lower[i] else 1
            else:
                trend[i] = 1 if close[i] > upper[i] else -1

    return trend, atr, lower, upper


def precompute_indicators(df):
    """一次性计算所有公共指标"""
    n = len(df)
    close = df['close'].values
    high = df['high'].values
    low = df['low'].values
    vol = df['volume'].values

    # SuperTrend
    trend, atr, st_low, st_up = calc_supertrend_once(close, high, low)

    # EMA50
    ema = pd.Series(close).ewm(span=50, adjust=False).mean().values

    # RSI14
    delta = np.diff(close, prepend=close[0])
    gain = np.maximum(delta, 0)
    loss = np.maximum(-delta, 0)
    avg_g = pd.Series(gain).ewm(span=14, adjust=False).mean().values
    avg_l = pd.Series(loss).ewm(span=14, adjust=False).mean().values
    rsi = np.full(n, 50.0)
    for i in range(14, n):
        rsi[i] = 100 - 100 / (1 + avg_g[i]/avg_l[i]) if avg_l[i] > 0 else 100.0

    # 成交量SMA20
    vol_sma = pd.Series(vol).rolling(20).mean().values

    return {
        'close': close, 'high': high, 'low': low, 'vol': vol,
        'trend': trend, 'atr': atr, 'st_low': st_low, 'st_up': st_up,
        'ema': ema, 'rsi': rsi, 'vol_sma': vol_sma,
        'n': n,
    }


def gen_signals_from_indicators(ind, config_key):
    """根据预计算指标和入场配置生成信号"""
    n = ind['n']
    signals = np.full(n, 'HOLD', dtype=object)
    in_pos = None

    close = ind['close']
    trend = ind['trend']
    atr = ind['atr']
    st_low = ind['st_low']
    st_up = ind['st_up']
    ema = ind['ema']
    rsi = ind['rsi']
    vol = ind['vol']
    vol_sma = ind['vol_sma']

    for i in range(50, n):
        st_d = trend[i]
        prev_st_d = trend[i-1]
        price = close[i]

        # 基础条件
        ema_trend = "UP" if ema[i] > ema[i-1] else "DOWN"
        above_ema = price > ema[i]
        vol_ratio = vol[i] / vol_sma[i] if vol_sma[i] > 0 else 1.0
        vol_ok = vol_ratio >= 0.3
        st_line = st_low[i] if st_d == 1 else st_up[i]
        strength = abs(price - st_line) / atr[i] if atr[i] > 0 else 0

        long_signal = False
        short_signal = False

        if st_d == 1 and prev_st_d == -1:  # 空翻多
            if config_key == 'pure_st':
                long_signal = True
            elif config_key == 'st_vol':
                long_signal = vol_ok
            elif config_key == 'st_ema':
                long_signal = ema_trend == "UP" and above_ema
            elif config_key == 'st_ema_vol':
                long_signal = ema_trend == "UP" and above_ema and vol_ok
            elif config_key == 'st_ema_rsi':
                long_signal = ema_trend == "UP" and above_ema and rsi[i] < 90
            elif config_key == 'st_ema_strength':
                long_signal = ema_trend == "UP" and above_ema and strength > 0.5
            elif config_key == 'st_strength':
                long_signal = strength > 0.5 and vol_ok
            elif config_key == 'st_ema_loose_rsi':
                long_signal = ema_trend == "UP" and above_ema and 30 <= rsi[i] <= 70
            elif config_key == 'st_ema_strict_str':
                long_signal = ema_trend == "UP" and above_ema and strength > 1.0
            elif config_key == 'full':
                long_signal = ema_trend == "UP" and above_ema and rsi[i] < 90 and vol_ok and strength > 0.5

        if st_d == -1 and prev_st_d == 1:  # 多翻空
            if config_key == 'pure_st':
                short_signal = True
            elif config_key == 'st_vol':
                short_signal = vol_ok
            elif config_key == 'st_ema':
                short_signal = ema_trend == "DOWN" and not above_ema
            elif config_key == 'st_ema_vol':
                short_signal = ema_trend == "DOWN" and not above_ema and vol_ok
            elif config_key == 'st_ema_rsi':
                short_signal = ema_trend == "DOWN" and not above_ema and rsi[i] > 10
            elif config_key == 'st_ema_strength':
                short_signal = ema_trend == "DOWN" and not above_ema and strength > 0.5
            elif config_key == 'st_strength':
                short_signal = strength > 0.5 and vol_ok
            elif config_key == 'st_ema_loose_rsi':
                short_signal = ema_trend == "DOWN" and not above_ema and 30 <= rsi[i] <= 70
            elif config_key == 'st_ema_strict_str':
                short_signal = ema_trend == "DOWN" and not above_ema and strength > 1.0
            elif config_key == 'full':
                short_signal = ema_trend == "DOWN" and not above_ema and rsi[i] > 10 and vol_ok and strength > 0.5

        if long_signal and in_pos is None:
            in_pos = 'LONG'
            signals[i] = 'LONG'
        elif short_signal and in_pos is None:
            in_pos = 'SHORT'
            signals[i] = 'SHORT'

        # 退出：ST方向反转
        if in_pos == 'LONG' and st_d == -1:
            in_pos = None
            signals[i] = 'EXIT_LONG'
        elif in_pos == 'SHORT' and st_d == 1:
            in_pos = None
            signals[i] = 'EXIT_SHORT'

    if in_pos:
        signals[-1] = f'EXIT_{in_pos}'

    return signals


def simulate(signals, prices, sl_pct, tp_pct):
    """模拟"""
    balance = INITIAL_BALANCE
    pos = None; ep = 0.0; ei = 0; psu = 0.0; sl_price = 0.0
    trades = []
    n = len(signals)
    for i in range(n):
        sig = signals[i]; price = prices[i]
        if sig in ('LONG','SHORT') and pos is None:
            pos = sig; ep = price; ei = i
            psu = balance * POSITION_PCT
            sl_price = price * (1 - sl_pct/100) if pos == 'LONG' else price * (1 + sl_pct/100)
            continue
        if pos is None: continue
        pnl_pct = (price - ep)/ep*100 if pos == 'LONG' else (ep - price)/ep*100
        if (pos == 'LONG' and price <= sl_price) or (pos == 'SHORT' and price >= sl_price):
            pnl = (price/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/price-1)*psu*LEVERAGE
            balance += pnl; trades.append({'pnl':round(pnl,2)}); pos = None; continue
        if tp_pct < 999 and pnl_pct >= tp_pct:
            pnl = (price/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/price-1)*psu*LEVERAGE
            balance += pnl; trades.append({'pnl':round(pnl,2)}); pos = None; continue
        if sig in ('EXIT_LONG','EXIT_SHORT') and pos:
            es = 'LONG' if sig=='EXIT_LONG' else 'SHORT'
            if pos == es:
                if i - ei < MIN_HOLD_BARS: continue
                pnl = (price/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/price-1)*psu*LEVERAGE
                balance += pnl; trades.append({'pnl':round(pnl,2)}); pos = None; continue
    if pos:
        lp = prices[-1]
        pnl = (lp/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/lp-1)*psu*LEVERAGE
        balance += pnl; trades.append({'pnl':round(pnl,2)})
    if not trades: return 0, 0, 0, 0
    pa = np.array([t['pnl'] for t in trades])
    tp = balance - INITIAL_BALANCE
    wins = pa[pa > 0]
    wr = round(len(wins)/len(trades)*100,1) if trades else 0
    cum = np.cumsum(pa)
    pk = np.maximum.accumulate(cum)
    dd = (pk - cum)/(INITIAL_BALANCE+pk)*100
    mdd = round(float(np.max(dd)),1) if len(dd)>0 else 0
    return round(tp,2), wr, len(trades), mdd


def main():
    cache_files = sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl"))
    symbols = []; indicators = []
    for cf in cache_files:
        try:
            df = pd.read_pickle(cf)
            sym = os.path.basename(cf).replace('_6m.pkl','').replace('_','/')
            symbols.append(sym)
            indicators.append(precompute_indicators(df))
        except Exception as e:
            print(f"  ⚠️ {cf}: {e}")

    print(f"📦 加载 {len(symbols)} 个币种，预计算指标完成\n")

    ENTRY_CONFIGS = [
        ('full', 'V0: 完整条件（真实引擎）', 'ST转换+EMA↑+价>EMA+RSI<90+量≥30%+强度>0.5'),
        ('pure_st', 'V1: 纯SuperTrend', '仅ST方向转换，无过滤'),
        ('st_vol', 'V2: ST+成交量', 'ST转换+量≥30%'),
        ('st_ema', 'V3: ST+EMA', 'ST转换+EMA↑+价>EMA'),
        ('st_ema_vol', 'V4: ST+EMA+成交量', 'ST转换+EMA↑+价>EMA+量≥30%'),
        ('st_ema_rsi', 'V5: ST+EMA+RSI', 'ST转换+EMA↑+价>EMA+RSI<90'),
        ('st_ema_strength', 'V6: ST+EMA+强度', 'ST转换+EMA↑+价>EMA+强度>0.5'),
        ('st_strength', 'V7: ST+强度', 'ST转换+强度>0.5+量≥30%'),
        ('st_ema_loose_rsi', 'V8: ST+EMA+RSI(30/70)', 'ST转换+EMA↑+价>EMA+RSI30-70'),
        ('st_ema_strict_str', 'V9: ST+EMA+强度>1.0', 'ST转换+EMA↑+价>EMA+强度>1.0'),
    ]

    EXIT_CONFIGS = [
        ('激进', 2.0, 6),
        ('中档', 3.0, 19),
        ('保守', 4.0, 28),
    ]

    all_results = []

    for ek, ename, edesc in ENTRY_CONFIGS:
        t0 = time.time()
        print(f"🔄 {ename}")
        print(f"   {edesc}")

        # 生成信号（只跑轻量逻辑，指标已预计算）
        all_sigs = []
        for ind in indicators:
            sigs = gen_signals_from_indicators(ind, ek)
            all_sigs.append(sigs)

        entries = sum(sum(1 for s in sigs if s in ('LONG','SHORT')) for sigs in all_sigs)
        avg_entries = entries // len(symbols)
        print(f"   📊 {entries}次开仓 (平均{avg_entries}/币)")

        best_pnl = -999999
        best_exit = None
        best_ret = 0
        best_cw = 0

        for ename2, esl, etp in EXIT_CONFIGS:
            total_pnl = 0
            coin_wins = 0
            for sigs, ind in zip(all_sigs, indicators):
                pnl, _, _, _ = simulate(sigs, ind['close'], esl, etp)
                total_pnl += pnl
                if pnl > 0: coin_wins += 1
            ret = round(total_pnl/(len(symbols)*INITIAL_BALANCE)*100, 1)
            print(f"     [{ename2} SL={esl}%/TP={etp}%] → ${total_pnl:<+8.2f} | {ret:+5.1f}% | {coin_wins}/{len(symbols)}币")
            if total_pnl > best_pnl:
                best_pnl = total_pnl; best_exit = (esl, etp); best_ret = ret; best_cw = coin_wins

        elapsed = time.time() - t0
        print(f"   ✅ 最佳: SL={best_exit[0]}%/TP={best_exit[1]}% → ${best_pnl:+.2f} | ⏱ {elapsed:.0f}s\n")

        all_results.append({
            'name': ename, 'desc': edesc,
            'avg_entries': avg_entries, 'total_entries': entries,
            'best_sl': best_exit[0], 'best_tp': best_exit[1],
            'best_pnl': best_pnl, 'best_return': best_ret,
            'best_coin_wins': best_cw, 'best_coin_pct': round(best_cw/len(symbols)*100,1),
        })

    # ===== 排名 =====
    all_results.sort(key=lambda r: r['best_pnl'], reverse=True)

    print(f"{'='*80}")
    print(f"🏆 入场条件排名 (各配最优出场)")
    print(f"{'='*80}")
    print(f"\n  {'排名':<4} {'入场条件':<30} {'信号/币':<8} {'最佳出场':<14} {'总利润':<12} {'收益率':<10} {'盈利币':<10}")
    print(f"  {'─'*4} {'─'*30} {'─'*8} {'─'*14} {'─'*12} {'─'*10} {'─'*10}")

    for rank, r in enumerate(all_results, 1):
        medal = "🥇" if rank==1 else "🥈" if rank==2 else "🥉" if rank==3 else f"{rank:>2}"
        es = f"SL={r['best_sl']}/TP={r['best_tp']}"
        print(f"  {medal:<4} {r['name']:<30} {r['avg_entries']:<7} {es:<13} ${r['best_pnl']:<+7.2f}  {r['best_return']:<+8.1f}% {r['best_coin_wins']}/{len(symbols):<5}")

    # 对比当前V0（full + SL=2%/分批）
    full_result = next(r for r in all_results if r['name'].startswith('V0'))
    print(f"\n  {'─'*80}")
    print(f"  ✅ 推荐: {all_results[0]['name']}")
    print(f"     入场: {all_results[0]['desc']}")
    print(f"     出场: SL={all_results[0]['best_sl']}%/TP={all_results[0]['best_tp']}%")
    print(f"     利润: ${all_results[0]['best_pnl']:+.2f} | {all_results[0]['best_return']:+.1f}% | {all_results[0]['best_coin_wins']}/{len(symbols)}币")

    best = all_results[0]
    if best['name'] != 'V0: 完整条件（真实引擎）':
        print(f"  🔄 对比V0: SL=2%/TP=6% → ${full_result['best_pnl']:+.2f}")
        diff = best['best_pnl'] - full_result['best_pnl']
        print(f"    提升: ${diff:+.2f} (+{diff/abs(full_result['best_pnl'])*100:.0f}%)")

    out = f"{BATCH_DIR}/entry_comparison.json"
    with open(out,'w') as f:
        json.dump(all_results, f, ensure_ascii=False, indent=2)
    print(f"\n  📄 已保存: {out}")


if __name__ == "__main__":
    main()
