#!/usr/bin/env python3
"""SuperTrust乘数对比回测 — 3.0 vs 3.5（优化版：一次拉数据，跑两个乘数）"""
import asyncio, ccxt.async_support as ccxt
import pandas as pd
import numpy as np
import sys
sys.path.insert(0, '.')

INIT = 100.0
TIERS = [(2.0, 0.50), (5.0, 0.70), (10.0, 0.85), (20.0, 0.95)]

def backtest_on_df(df, multiplier):
    from src.strategy.supertrend import SuperTrendStrategy, calculate_atr
    strategy = SuperTrendStrategy(10, multiplier, 50)
    balance = INIT
    position = None
    entry_p = 0
    pos_size = 0
    stop_p = 0
    trail_stop = 0
    entry_ts = 0
    trades = []

    for i in range(50, len(df)):
        sl = df.iloc[:i+1].copy()
        sig = strategy.analyze(sl)
        price = df.iloc[i]['close']
        atr_v = calculate_atr(sl, 10).iloc[-1]
        ts = df.iloc[i]['ts']

        if position:
            pnl_pct = ((price - entry_p) / entry_p * 100) if position == 'LONG' else ((entry_p - price) / entry_p * 100)
            for thresh, lock in TIERS:
                if pnl_pct >= thresh:
                    profit = abs(price - entry_p)
                    ns = (price - profit * lock) if position == 'LONG' else (price + profit * lock)
                    if position == 'LONG' and ns > trail_stop: trail_stop = ns
                    elif position == 'SHORT' and ns < trail_stop: trail_stop = ns
            if (position == 'LONG' and price <= trail_stop) or (position == 'SHORT' and price >= trail_stop):
                pnl = ((price/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/price - 1) * pos_size * 10)
                balance += pnl; trades.append(pnl); position = None
                continue
            if (position == 'LONG' and price <= stop_p) or (position == 'SHORT' and price >= stop_p):
                pnl = ((price/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/price - 1) * pos_size * 10)
                balance += pnl; trades.append(pnl); position = None
                continue

        if sig in ('EXIT_LONG', 'EXIT_SHORT') and position:
            side = 'LONG' if sig == 'EXIT_LONG' else 'SHORT'
            if position == side:
                held = (ts - entry_ts) / 60000
                if held < 15: continue
                pnl = ((price/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/price - 1) * pos_size * 10)
                balance += pnl; trades.append(pnl); position = None
                continue

        if sig in ('LONG', 'SHORT') and position is None:
            pos_size = balance * 0.05
            entry_p = price
            stop_p = price - atr_v * 1.5 if sig == 'LONG' else price + atr_v * 1.5
            trail_stop = stop_p
            entry_ts = ts
            position = sig

    if position:
        last_p = df.iloc[-1]['close']
        pnl = ((last_p/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/last_p - 1) * pos_size * 10)
        balance += pnl; trades.append(pnl)

    if not trades:
        return {'trades': 0, 'pnl': 0, 'final': INIT, 'wr': 0, 'dd': 0}
    pnl_arr = np.array(trades)
    wins = pnl_arr[pnl_arr > 0]
    total_pnl = balance - INIT
    cum = np.cumsum(pnl_arr)
    peak = np.maximum.accumulate(cum) if len(cum) > 0 else np.array([0])
    dd = float(np.max((peak - cum) / (INIT + peak) * 100)) if len(cum) > 0 else 0
    return {
        'trades': len(trades),
        'wr': round(len(wins)/len(trades)*100, 1) if trades else 0,
        'pnl': round(total_pnl, 2), 'final': round(balance, 2),
        'ret': round(total_pnl/INIT*100, 1), 'dd': dd,
    }

async def main():
    ex = ccxt.binanceusdm({'enableRateLimit': True, 'options': {'defaultType': 'future'}})
    tickers = await ex.fetch_tickers()
    coins = []
    for s, t in tickers.items():
        if s.endswith('/USDT:USDT'):
            vol = t.get('quoteVolume', 0) or 0
            chg = t.get('change', 0) or 0
            lst = t.get('last', 0) or 0
            if vol >= 50_000_000 and lst > 0.0001:
                coins.append({'s': s, 'c': chg, 'v': vol})
    coins.sort(key=lambda x: x['c'], reverse=True)
    top = [c['s'] for c in coins[:20]]

    # 波动率过滤
    filtered = []
    for sym in top:
        try:
            o = await ex.fetch_ohlcv(sym, '4h', limit=20)
            if len(o) >= 10:
                c_ = [x[4] for x in o[-10:]]
                h_ = [x[2] for x in o[-10:]]
                l_ = [x[3] for x in o[-10:]]
                tr = [max(h_[i]-l_[i], abs(h_[i]-c_[i-1]), abs(l_[i]-c_[i-1])) for i in range(1, len(c_))]
                atr_p = (sum(tr)/len(tr)) / c_[-1] * 100
                if atr_p <= 8: filtered.append(sym)
            else: filtered.append(sym)
        except: filtered.append(sym)
        await asyncio.sleep(0.05)

    print(f'📊 对比回测: SuperTrust乘数 3.0 vs 3.5')
    print(f'   筛选: {len(filtered)}个币 | 15m K线 | 10x杠杆 | 5%每笔')
    print()

    results_30 = []
    results_35 = []

    for idx, sym in enumerate(filtered):
        # 拉一次K线数据，跑两个乘数
        ohlcv = await ex.fetch_ohlcv(sym, '15m', limit=1000)
        if len(ohlcv) < 100:
            print(f'  [{idx+1:2d}] {sym:22s} ⏭️ 数据不足')
            continue
        df = pd.DataFrame(ohlcv, columns=['ts','open','high','low','close','volume'])

        r3 = backtest_on_df(df, 3.0)
        r35 = backtest_on_df(df, 3.5)
        results_30.append({'sym': sym, **r3})
        results_35.append({'sym': sym, **r35})
        diff = r35['pnl'] - r3['pnl']
        arrow = '🟢' if diff > 0 else ('🔴' if diff < 0 else '⚪')
        print(f'  [{idx+1:2d}] {sym:22s} 3.0: ${r3["final"]:>6.2f} ({r3["pnl"]:+.1f}U) {r3["trades"]:2d}笔 {r3["wr"]:4.0f}%  |  '
              f'3.5: ${r35["final"]:>6.2f} ({r35["pnl"]:+.1f}U) {r35["trades"]:2d}笔 {r35["wr"]:4.0f}%  {arrow} {diff:+.1f}U', flush=True)

    await ex.close()

    if not results_30:
        print('❌ 无有效结果')
        return

    print(f'\n{"="*85}')
    print(f'🏆 汇总对比')
    print(f'{"="*85}')

    for label, results in [('SuperTrust(10, 3.0) — 当前', results_30), ('SuperTrust(10, 3.5) — 建议', results_35)]:
        winners = sum(1 for r in results if r['pnl'] > 0)
        all_pnl = [r['pnl'] for r in results]
        all_wr = [r['wr'] for r in results]
        all_dd = [r['dd'] for r in results]
        all_trades = [r['trades'] for r in results]
        pos_pnl = np.array([r['pnl'] for r in results if r['pnl'] > 0])
        neg_pnl = np.array([abs(r['pnl']) for r in results if r['pnl'] < 0])
        pf = float(np.mean(pos_pnl) / np.mean(neg_pnl)) if len(pos_pnl) > 0 and len(neg_pnl) > 0 else 0

        print(f'\n📌 {label}')
        print(f'  总利润: ${sum(all_pnl):+.2f}  |  盈利币种: {winners}/{len(results)} ({winners/len(results)*100:.0f}%)')
        print(f'  总交易数: {sum(all_trades)}笔  |  平均: {np.mean(all_trades):.0f}笔/币')
        print(f'  平均胜率: {np.mean(all_wr):.1f}%  |  均值盈亏比: {pf:.2f}')
        print(f'  平均回撤: {np.mean(all_dd):.1f}%')

    diffs = [results_35[i]['pnl'] - results_30[i]['pnl'] for i in range(len(results_30))]
    trade_diffs = [results_35[i]['trades'] - results_30[i]['trades'] for i in range(len(results_30))]
    wr_diffs = [results_35[i]['wr'] - results_30[i]['wr'] for i in range(len(results_30))]

    print(f'\n📊 3.5 vs 3.0 变化')
    print(f'  总利润差: ${sum(diffs):+.2f}  |  {"🟢 3.5更好" if sum(diffs) > 0 else "🔴 3.0更好" if sum(diffs) < 0 else "⚪ 持平"}')
    print(f'  交易数变化: {sum(trade_diffs):+d}笔 ({sum(trade_diffs)/len(trade_diffs):+.0f}笔/币)')
    print(f'  胜率变化: {np.mean(wr_diffs):+.1f}%')
    print(f'  3.5更好币数: {sum(1 for d in diffs if d > 0)}/{len(diffs)}')

asyncio.run(main())
