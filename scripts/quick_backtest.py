#!/usr/bin/env python3
"""快速回测：15m SuperTrend策略"""
import asyncio, ccxt.async_support as ccxt
import pandas as pd
import numpy as np
import sys
sys.path.insert(0, '.')
from src.strategy.supertrend import SuperTrendStrategy, calculate_atr

INIT = 100.0
TIERS = [(2.0, 0.50), (5.0, 0.70), (10.0, 0.85), (20.0, 0.95)]

async def backtest_one(sym, ex):
    ohlcv = await ex.fetch_ohlcv(sym, '15m', limit=1000)
    if len(ohlcv) < 100:
        return None
    df = pd.DataFrame(ohlcv, columns=['ts','open','high','low','close','volume'])

    strategy = SuperTrendStrategy(10, 3.0, 50)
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
                    if position == 'LONG' and ns > trail_stop:
                        trail_stop = ns
                    elif position == 'SHORT' and ns < trail_stop:
                        trail_stop = ns
            if (position == 'LONG' and price <= trail_stop) or (position == 'SHORT' and price >= trail_stop):
                pnl = ((price/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/price - 1) * pos_size * 10)
                balance += pnl
                trades.append(pnl)
                position = None
                continue
            if (position == 'LONG' and price <= stop_p) or (position == 'SHORT' and price >= stop_p):
                pnl = ((price/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/price - 1) * pos_size * 10)
                balance += pnl
                trades.append(pnl)
                position = None
                continue

        if sig in ('EXIT_LONG', 'EXIT_SHORT') and position:
            side = 'LONG' if sig == 'EXIT_LONG' else 'SHORT'
            if position == side:
                held = (ts - entry_ts) / 60000
                if held < 15:
                    continue
                pnl = ((price/entry_p - 1) * pos_size * 10) if position == 'LONG' else ((entry_p/price - 1) * pos_size * 10)
                balance += pnl
                trades.append(pnl)
                position = None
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
        balance += pnl
        trades.append(pnl)

    if not trades:
        return {'sym': sym, 'trades': 0, 'pnl': 0, 'final': INIT, 'wr': 0, 'dd': 0}
    pnl_arr = np.array(trades)
    wins = pnl_arr[pnl_arr > 0]
    losses = pnl_arr[pnl_arr < 0]
    total_pnl = balance - INIT
    cum = np.cumsum(pnl_arr)
    peak = np.maximum.accumulate(cum) if len(cum) > 0 else np.array([0])
    dd = float(np.max((peak - cum) / (INIT + peak) * 100)) if len(cum) > 0 else 0
    return {
        'sym': sym, 'trades': len(trades),
        'wr': round(len(wins)/len(trades)*100, 1) if trades else 0,
        'pnl': round(total_pnl, 2), 'final': round(balance, 2),
        'ret': round(total_pnl/INIT*100, 1), 'dd': dd,
    }

async def main():
    ex = ccxt.binanceusdm({'enableRateLimit': True})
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
    top = [c['s'] for c in coins[:15]]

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
                if atr_p <= 8:
                    filtered.append(sym)
            else:
                filtered.append(sym)
        except:
            filtered.append(sym)
        await asyncio.sleep(0.1)

    print(f'可交易: {len(filtered)}个\n', flush=True)
    results = []
    for idx, sym in enumerate(filtered):
        r = await backtest_one(sym, ex)
        if r:
            results.append(r)
            e = '🟢' if r['pnl'] > 0 else '🔴'
            print(f'  [{idx+1:2d}] {r["sym"]:20s} {e} ${r["final"]:>6.2f} ({r["pnl"]:+.1f}U)  {r["trades"]}笔 胜率{r["wr"]:.0f}% 回撤{r["dd"]:.0f}%', flush=True)
        await asyncio.sleep(0.2)

    await ex.close()

    print(f'\n{"="*70}', flush=True)
    print('📋 回测汇总 — 15m SuperTrend(10,3.0) + EMA50 + RSI + 成交量', flush=True)
    print('   10x逐仓5% | ATRx1.5止损 | 追踪止损分档', flush=True)
    print(f'{"="*70}', flush=True)

    if not results:
        print('❌ 无结果', flush=True)
        return

    results.sort(key=lambda x: x['pnl'], reverse=True)
    winners = sum(1 for r in results if r['pnl'] > 0)
    all_pnl = [r['pnl'] for r in results]
    all_wr = [r['wr'] for r in results]
    all_dd = [r['dd'] for r in results]
    pos_pnl = np.array([r['pnl'] for r in results if r['pnl'] > 0])
    neg_pnl = np.array([abs(r['pnl']) for r in results if r['pnl'] < 0])
    pf = float(np.mean(pos_pnl) / np.mean(neg_pnl)) if len(pos_pnl) > 0 and len(neg_pnl) > 0 else 0

    print(f'\n💰 总体表现', flush=True)
    print(f'  有效币种: {len(results)}', flush=True)
    print(f'  盈利币种: {winners}/{len(results)} ({winners/len(results)*100:.0f}%)', flush=True)
    print(f'  总利润: ${sum(all_pnl):+.2f}', flush=True)
    print(f'  平均收益: {np.mean(all_pnl):+.1f}U/币', flush=True)
    print(f'  平均胜率: {np.mean(all_wr):.1f}%', flush=True)
    print(f'  平均回撤: {np.mean(all_dd):.1f}%', flush=True)
    print(f'  盈亏比(均值): {pf:.2f}', flush=True)

    print(f'\n🏆 盈利TOP5', flush=True)
    for i, r in enumerate(results[:5]):
        print(f'  {i+1}. {r["sym"]:20s} ${r["final"]:>6.2f} ({r["pnl"]:+.1f}U)  {r["trades"]}笔 胜率{r["wr"]:.0f}%', flush=True)
    print(f'\n💀 亏损TOP5', flush=True)
    for i, r in enumerate(results[-5:]):
        print(f'  {len(results)-5+i+1}. {r["sym"]:20s} ${r["final"]:>6.2f} ({r["pnl"]:+.1f}U)  {r["trades"]}笔 胜率{r["wr"]:.0f}%', flush=True)

    print(f'\n📈 胜率范围: {min(all_wr):.0f}% ~ {max(all_wr):.0f}%', flush=True)
    print(f'   回撤范围: {min(all_dd):.0f}% ~ {max(all_dd):.0f}%', flush=True)

asyncio.run(main())
