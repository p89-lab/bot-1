#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""修正版：使用真实引擎的入场逻辑重新跑30币×6个月的回测"""
import sys, os, math, json, time, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

# 复用真实的 SuperTrend 引擎
from src.strategy.supertrend import SuperTrendStrategy, calculate_supertrend, calculate_atr

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
MIN_HOLD_BARS = 2
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"


def generate_signals_real(df):
    """
    完全复制真实引擎 SuperTrendStrategy.analyze() 的信号生成
    状态机：逐根K线跑，和真实引擎完全一致
    """
    n = len(df)
    if n < 60:
        return np.full(n, 'HOLD', dtype=object)

    # 一次性计算所有指标
    df_st = calculate_supertrend(df)
    st_dir = df_st['supertrend_direction'].values
    st_line = df_st['supertrend'].values

    close = df['close'].values
    vol = df['volume'].values

    # EMA50
    ema = df['close'].ewm(span=50, adjust=False).mean().values

    # RSI14
    delta = df['close'].diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_g = gain.rolling(14).mean().values
    avg_l = loss.rolling(14).mean().values
    rsi = np.full(n, 50.0)
    for i in range(14, n):
        if avg_l[i] == 0:
            rsi[i] = 100.0
        else:
            rsi[i] = 100 - 100 / (1 + avg_g[i] / avg_l[i])

    # 成交量SMA20
    vol_sma = df['volume'].rolling(20).mean().values

    # ATR
    atr = calculate_atr(df).values

    signals = np.full(n, 'HOLD', dtype=object)
    in_position = None  # None, 'LONG', 'SHORT'

    for i in range(2, n):
        if i < 50:  # 需要足够数据预热
            continue

        st_d = st_dir[i]
        prev_st_d = st_dir[i-1]

        # EMA趋势方向
        ema_trend = "UP" if ema[i] > ema[i-1] else "DOWN"
        above_ema = close[i] > ema[i]

        # 成交量
        vol_ratio = vol[i] / vol_sma[i] if vol_sma[i] > 0 else 1.0
        volume_ok = vol_ratio >= 0.3

        # RSI过滤
        not_extreme_overbought = rsi[i] < 90
        not_extreme_oversold = rsi[i] > 10

        # 趋势强度（价格距SuperTrend线的ATR倍数）
        strength = abs(close[i] - st_line[i]) / atr[i] if atr[i] > 0 else 0
        strength_ok = strength > 0.5

        # === 入场：SuperTrend方向转换 ===
        if in_position is None:
            if st_d == 1 and prev_st_d == -1:  # 空翻多
                if ema_trend == "UP" and above_ema and not_extreme_overbought and volume_ok and strength_ok:
                    in_position = 'LONG'
                    signals[i] = 'LONG'
            elif st_d == -1 and prev_st_d == 1:  # 多翻空
                if ema_trend == "DOWN" and not above_ema and not_extreme_oversold and volume_ok and strength_ok:
                    in_position = 'SHORT'
                    signals[i] = 'SHORT'

        # === 退出：SuperTrend方向反转 ===
        elif in_position == 'LONG' and st_d == -1:
            in_position = None
            signals[i] = 'EXIT_LONG'
        elif in_position == 'SHORT' and st_d == 1:
            in_position = None
            signals[i] = 'EXIT_SHORT'

    # 期末若还在持仓，强平
    if in_position:
        signals[-1] = f'EXIT_{in_position}'

    return signals


def simulate(signals, prices, sl_pct, tp_pct):
    """模拟交易"""
    balance = INITIAL_BALANCE
    pos = None
    ep = 0.0
    ei = 0
    psu = 0.0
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
            sl_price = price * (1 - sl_pct/100) if pos == 'LONG' else price * (1 + sl_pct/100)
            continue

        if pos is None:
            continue

        pnl_pct = (price - ep) / ep * 100 if pos == 'LONG' else (ep - price) / ep * 100

        # 止损
        if (pos == 'LONG' and price <= sl_price) or (pos == 'SHORT' and price >= sl_price):
            pnl = (price/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/price - 1) * psu * LEVERAGE
            balance += pnl
            trades.append({'pnl': round(pnl,2), 'reason': '止损'})
            pos = None
            continue

        # 固定止盈
        if tp_pct < 999 and pnl_pct >= tp_pct:
            pnl = (price/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/price - 1) * psu * LEVERAGE
            balance += pnl
            trades.append({'pnl': round(pnl,2), 'reason': '止盈'})
            pos = None
            continue

        # 退出信号
        if sig in ('EXIT_LONG', 'EXIT_SHORT') and pos:
            es = 'LONG' if sig == 'EXIT_LONG' else 'SHORT'
            if pos == es:
                if i - ei < MIN_HOLD_BARS:
                    continue
                pnl = (price/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/price - 1) * psu * LEVERAGE
                balance += pnl
                trades.append({'pnl': round(pnl,2), 'reason': '趋势反转'})
                pos = None
                continue

    # 期末
    if pos:
        lp = prices[-1]
        pnl = (lp/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/lp - 1) * psu * LEVERAGE
        balance += pnl
        trades.append({'pnl': round(pnl,2), 'reason': '强平(期末)'})

    if not trades:
        return 0, 0, 0, 0

    pa = np.array([t['pnl'] for t in trades])
    tp = balance - INITIAL_BALANCE
    wins = pa[pa > 0]
    wr = round(len(wins)/len(trades)*100, 1) if trades else 0
    cum = np.cumsum(pa)
    pk = np.maximum.accumulate(cum)
    dd = (pk - cum) / (INITIAL_BALANCE + pk) * 100
    mdd = round(float(np.max(dd)), 1) if len(dd) > 0 else 0

    return round(tp, 2), wr, len(trades), mdd


def main():
    # 加载缓存数据
    cache_files = sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl"))
    symbols = []
    dataframes = []
    for cf in cache_files:
        try:
            df = pd.read_pickle(cf)
            sym = os.path.basename(cf).replace('_6m.pkl', '').replace('_', '/')
            symbols.append(sym)
            dataframes.append(df)
        except Exception:
            pass

    print(f"📦 加载 {len(symbols)} 个币种")

    # 用真实引擎逻辑生成信号
    print(f"🔄 生成信号（真实引擎逻辑）...")
    all_signals = []
    all_prices = []
    for idx, (sym, df) in enumerate(zip(symbols, dataframes)):
        sigs = generate_signals_real(df)
        all_signals.append(sigs)
        all_prices.append(df['close'].values)
        entry_cnt = sum(1 for s in sigs if s in ('LONG', 'SHORT'))
        if (idx+1) % 5 == 0:
            print(f"   [{idx+1}/{len(symbols)}] ✅")
    print(f"   全部信号生成完毕\n")

    # 看信号密度
    total_entries = sum(sum(1 for s in sigs if s in ('LONG', 'SHORT')) for sigs in all_signals)
    total_exits = sum(sum(1 for s in sigs if s.startswith('EXIT')) for sigs in all_signals)
    print(f"📊 信号统计: {total_entries}个入场 / {total_exits}个退出 (平均{total_entries//len(symbols)}笔/币)")
    print()

    # ===== 双参数扫参 =====
    sl_values = [x/10 for x in range(10, 51, 5)]   # 1.0% ~ 5.0%
    tp_values = list(range(2, 31))                  # 2% ~ 30%
    total_steps = len(sl_values) * len(tp_values)

    print(f"📊 双参数扫参：止损 {sl_values} | 止盈 {tp_values[0]}%~{tp_values[-1]}%")
    print(f"   总共 {total_steps} 个组合\n")

    results = []
    start = time.time()
    count = 0

    for sl in sl_values:
        for tp in tp_values:
            total_pnl = 0
            coin_wins = 0
            all_mdd = []

            for signals, prices in zip(all_signals, all_prices):
                pnl, wr, trades, mdd = simulate(signals, prices, sl, tp)
                total_pnl += pnl
                all_mdd.append(mdd)
                if pnl > 0:
                    coin_wins += 1

            avg_mdd = round(np.mean(all_mdd), 1)
            ret_pct = round(total_pnl / (len(symbols) * INITIAL_BALANCE) * 100, 1)

            results.append({
                'sl': sl, 'tp': tp,
                'total_pnl': total_pnl,
                'return_pct': ret_pct,
                'coin_wins': coin_wins,
                'coin_win_pct': round(coin_wins / len(symbols) * 100, 1),
                'avg_mdd': avg_mdd,
            })

            count += 1
            if count % 30 == 0 or count == 1 or count == total_steps:
                elapsed = time.time() - start
                eta = (elapsed / count) * (total_steps - count) if count > 0 else 0
                best_so_far = max(results, key=lambda r: r['total_pnl'])
                print(f"  [{count:3d}/{total_steps}] SL={sl:3.1f}% TP={tp:2d}% → ${total_pnl:<+8.2f} | 当前最佳: SL={best_so_far['sl']}%/TP={best_so_far['tp']}%=${best_so_far['total_pnl']:+.2f} | ETA {eta:.0f}s")

    print(f"\n  ⏱ 总耗时: {time.time()-start:.0f}s\n")

    # ===== 结果 =====
    results.sort(key=lambda r: r['total_pnl'], reverse=True)

    print(f"{'='*80}")
    print(f"🏆 【真实引擎逻辑】双参数扫参 TOP20")
    print(f"{'='*80}")
    print(f"\n  {'排名':<4} {'止损':<8} {'止盈':<8} {'盈亏比':<10} {'总利润':<12} {'收益率':<10} {'盈利币':<12} {'回撤':<8}")
    print(f"  {'─'*4} {'─'*8} {'─'*8} {'─'*10} {'─'*12} {'─'*10} {'─'*12} {'─'*8}")

    for rank, r in enumerate(results[:20], 1):
        medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"{rank:>2}"
        rr = f"1:{r['tp']/r['sl']:.1f}" if r['sl'] > 0 else "N/A"
        print(f"  {medal:<4} {r['sl']:<7.1f}% {r['tp']:<7d}% {rr:<9s} ${r['total_pnl']:<+7.2f}  {r['return_pct']:<+8.1f}% {r['coin_wins']}/{len(symbols):<8} {r['avg_mdd']:<6.1f}%")

    # 对比当前(V0)和V3
    best = results[0]

    print(f"\n  {'─'*80}")
    print(f"  🥇 最优组合: SL={best['sl']}% / TP={best['tp']}%")
    print(f"     总利润 ${best['total_pnl']:+.2f} | 收益率 {best['return_pct']:+.1f}% | {best['coin_wins']}/{len(symbols)}币盈利")

    # 看每个止损下的最优止盈
    print(f"\n  {'─'*80}")
    print(f"  📊 各止损%下的最优止盈")
    print(f"  {'─'*80}")
    for sl in sl_values:
        slr = [r for r in results if abs(r['sl']-sl) < 0.1]
        if slr:
            b = max(slr, key=lambda r: r['total_pnl'])
            print(f"  SL={sl:.1f}% → 最佳TP={b['tp']}% (1:{b['tp']/sl:.0f}) → ${b['total_pnl']:+.2f} | {b['coin_wins']}/{len(symbols)}币")

    # 保存
    out = f"{BATCH_DIR}/real_entry_sweep_result.json"
    with open(out, 'w') as f:
        json.dump({
            'method': '真实引擎入场逻辑',
            'best': {'sl': best['sl'], 'tp': best['tp'], 'pnl': best['total_pnl']},
            'top20': results[:20],
        }, f, ensure_ascii=False, indent=2)
    print(f"\n  📄 已保存: {out}")


if __name__ == "__main__":
    main()
