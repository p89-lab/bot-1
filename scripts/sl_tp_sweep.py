#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""双参数扫参：同时优化 止损% × 止盈%，找出利润最高的组合"""
import sys, os, math, json, time, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np
from datetime import datetime

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
MIN_HOLD_BARS = 2
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"


def simulate(signals, prices, sl_pct, tp_pct):
    """模拟交易：sl_pct=止损%, tp_pct=止盈%"""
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

        # 止盈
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
    # 加载缓存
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

    # 生成信号
    print(f"📦 加载 {len(symbols)} 个币种，生成信号...")
    from big_backtest import generate_signals
    all_signals = []
    all_prices = []
    for idx, (sym, df) in enumerate(zip(symbols, dataframes)):
        sigs, _ = generate_signals(df)
        all_signals.append(sigs)
        all_prices.append(df['close'].values)
    print(f"   全部信号生成完毕\n")

    # ===== 双参数扫参 =====
    # 止损: 1% ~ 5% 步长0.5% (合理范围，太松亏太多，太紧被扫)
    # 止盈: 2% ~ 30% 步长1%
    sl_values = [x/10 for x in range(10, 51, 5)]   # 1.0%, 1.5%, 2.0% ... 5.0%
    tp_values = list(range(2, 31))                  # 2% ~ 30%
    total_steps = len(sl_values) * len(tp_values)

    print(f"📊 双参数扫参：止损 {sl_values} | 止盈 {tp_values[0]}%~{tp_values[-1]}%")
    print(f"   总共 {total_steps} 个组合，每个组合跑 {len(symbols)} 个币种\n")

    results = []
    start = time.time()
    count = 0

    for sl in sl_values:
        for tp in tp_values:
            total_pnl = 0
            total_trades = 0
            total_wins = 0
            all_mdd = []
            coin_wins = 0

            for signals, prices in zip(all_signals, all_prices):
                pnl, wr, trades, mdd = simulate(signals, prices, sl, tp)
                total_pnl += pnl
                total_trades += trades
                all_mdd.append(mdd)
                if pnl > 0:
                    coin_wins += 1

            wr_overall = 0
            coin_win_pct = round(coin_wins / len(symbols) * 100, 1)
            avg_mdd = round(np.mean(all_mdd), 1)
            ret_pct = round(total_pnl / (len(symbols) * INITIAL_BALANCE) * 100, 1)

            results.append({
                'sl': sl, 'tp': tp,
                'total_pnl': total_pnl,
                'return_pct': ret_pct,
                'coin_wins': coin_wins,
                'coin_win_pct': coin_win_pct,
                'total_trades': total_trades,
                'avg_mdd': avg_mdd,
            })

            count += 1
            elapsed = time.time() - start
            eta = (elapsed / count) * (total_steps - count) if count > 0 else 0

            if count % 30 == 0 or count == 1 or count == total_steps:
                print(f"  [{count:3d}/{total_steps}] SL={sl:3.1f}% TP={tp:2d}% → ${total_pnl:<+8.2f} | {ret_pct:+5.1f}% | {coin_wins}/{len(symbols)}币 | ETA {eta:.0f}s")

    total_elapsed = time.time() - start
    print(f"\n  ⏱ 总耗时: {total_elapsed:.0f}s\n")

    # ===== 结果分析 =====
    results.sort(key=lambda r: r['total_pnl'], reverse=True)

    print(f"{'='*80}")
    print(f"🏆 双参数扫参 TOP20 (SL% × TP%)")
    print(f"{'='*80}")
    print(f"\n  {'排名':<4} {'止损':<8} {'止盈':<8} {'盈亏比':<10} {'总利润':<12} {'收益率':<10} {'盈利币':<12} {'回撤':<8}")
    print(f"  {'─'*4} {'─'*8} {'─'*8} {'─'*10} {'─'*12} {'─'*10} {'─'*12} {'─'*8}")

    for rank, r in enumerate(results[:20], 1):
        medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"{rank:>2}"
        rr = f"1:{r['tp']/r['sl']:.1f}" if r['sl'] > 0 else "N/A"
        print(f"  {medal:<4} {r['sl']:<7.1f}% {r['tp']:<7d}% {rr:<9s} ${r['total_pnl']:<+7.2f}  {r['return_pct']:<+8.1f}% {r['coin_wins']}/{len(symbols):<8} {r['avg_mdd']:<6.1f}%")

    # 对比当前（SL=2%, TP=2%部分止盈）
    # 对比V3（SL=2%, TP=6%）
    # 对比最优组合
    best = results[0]
    print(f"\n  {'─'*80}")

    # 当前最优
    print(f"  🥇 最优组合: SL={best['sl']}% / TP={best['tp']}% (盈亏比1:{best['tp']/best['sl']:.1f})")
    print(f"     总利润 ${best['total_pnl']:+.2f} | 收益率 {best['return_pct']:+.1f}% | {best['coin_wins']}/{len(symbols)}币盈利")

    # 对比V3 (SL=2%, TP=6%)
    v3 = next((r for r in results if abs(r['sl']-2.0)<0.1 and r['tp']==6), None)
    if v3:
        print(f"\n  🔄 对比V3: SL=2.0% / TP=6% → ${v3['total_pnl']:+.2f}")
        diff = best['total_pnl'] - v3['total_pnl']
        print(f"    优化: ${diff:+.2f} (+{diff/abs(v3['total_pnl'])*100:.0f}%)")

    # 对比单TP最优（SL=2%, TP=19%）
    tp19 = next((r for r in results if abs(r['sl']-2.0)<0.1 and r['tp']==19), None)
    if tp19:
        print(f"\n  🔄 对比SL=2%/TP=19%: ${tp19['total_pnl']:+.2f}")
        diff2 = best['total_pnl'] - tp19['total_pnl']
        print(f"    再优化: ${diff2:+.2f}")

    # 看每个止损%下的最优止盈
    print(f"\n  {'─'*80}")
    print(f"  📊 每个止损%下的最优止盈")
    print(f"  {'─'*80}")
    for sl in sl_values:
        sl_results = [r for r in results if abs(r['sl']-sl) < 0.1]
        if sl_results:
            best_for_sl = max(sl_results, key=lambda r: r['total_pnl'])
            print(f"  SL={sl:.1f}% → 最优TP={best_for_sl['tp']}% (盈亏比1:{best_for_sl['tp']/sl:.0f}) → ${best_for_sl['total_pnl']:+.2f}")

    # 保存
    out = f"{BATCH_DIR}/sl_tp_sweep_result.json"
    with open(out, 'w') as f:
        json.dump({
            'best': {'sl': best['sl'], 'tp': best['tp'], 'pnl': best['total_pnl']},
            'v3': {'sl': 2.0, 'tp': 6, 'pnl': v3['total_pnl']} if v3 else None,
            'top20': results[:20],
        }, f, ensure_ascii=False, indent=2)
    print(f"\n  📄 已保存: {out}")


if __name__ == "__main__":
    main()
