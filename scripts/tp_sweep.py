#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""扫参：固定止盈%从1%到30%，找出利润最高的值"""
import sys, os, math, json, time, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
STOP_LOSS_PCT = 2.0
MIN_HOLD_BARS = 2
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"


def simulate(signals, prices, fixed_tp_pct):
    """模拟固定止盈策略，仅传入止盈%"""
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
            sl_price = price * (1 - STOP_LOSS_PCT/100) if pos == 'LONG' else price * (1 + STOP_LOSS_PCT/100)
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
        if pnl_pct >= fixed_tp_pct:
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
        return 0, 0, 0, 0, 0

    pa = np.array([t['pnl'] for t in trades])
    tp = balance - INITIAL_BALANCE
    wins = pa[pa > 0]
    wr = round(len(wins)/len(trades)*100, 1) if trades else 0
    cum = np.cumsum(pa)
    pk = np.maximum.accumulate(cum)
    dd = (pk - cum) / (INITIAL_BALANCE + pk) * 100
    mdd = round(float(np.max(dd)), 1) if len(dd) > 0 else 0

    return round(tp, 2), wr, len(trades), len(wins), mdd


def main():
    # 加载所有缓存数据
    cache_files = sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl"))
    symbols = []
    dataframes = []

    for cf in cache_files:
        try:
            df = pd.read_pickle(cf)
            sym = os.path.basename(cf).replace('_6m.pkl', '').replace('_', '/')
            symbols.append(sym)
            dataframes.append(df)
        except Exception as e:
            print(f"  ⚠️ 加载失败 {cf}: {e}")

    print(f"📦 加载了 {len(symbols)} 个币种的缓存数据")
    print(f"   币种: {', '.join(s[:15] for s in symbols[:5])}...")

    # 重新生成信号（因为缓存里只有原始OHLCV）
    print("\n🔄 向量化生成信号...")
    all_signals_list = []
    all_prices_list = []

    for idx, (sym, df) in enumerate(zip(symbols, dataframes)):
        from big_backtest import generate_signals  # 复用信号生成
        signals, _ = generate_signals(df)
        all_signals_list.append(signals)
        all_prices_list.append(df['close'].values)
        if (idx+1) % 10 == 0:
            print(f"   [{idx+1}/{len(symbols)}] ✅")

    print(f"   全部 {len(symbols)} 个币种信号生成完毕")

    # 扫参范围：1% ~ 30%，步长0.5%
    tp_values = [x/10 for x in range(10, 301, 5)]  # 1.0%到30.0%，步长0.5%
    print(f"\n📊 扫参：固定止盈 {tp_values[0]}% ~ {tp_values[-1]}%，共 {len(tp_values)} 个值")
    print(f"   每个值跑 {len(symbols)} 个币种\n")

    results = []

    for tp in tp_values:
        total_pnl = 0
        total_trades = 0
        total_wins = 0
        total_coin_pnl = []
        coin_wins = 0

        for signals, prices in zip(all_signals_list, all_prices_list):
            pnl, wr, trades, wins, mdd = simulate(signals, prices, tp)
            total_pnl += pnl
            total_trades += trades
            total_wins += wins
            total_coin_pnl.append(pnl)
            if pnl > 0:
                coin_wins += 1

        avg_pnl = total_pnl / len(symbols)
        wr_overall = round(total_wins / total_trades * 100, 1) if total_trades > 0 else 0
        ret_pct = round(total_pnl / (len(symbols) * INITIAL_BALANCE) * 100, 1)
        coin_win_pct = round(coin_wins / len(symbols) * 100, 1)

        results.append({
            'tp_pct': tp,
            'total_pnl': total_pnl,
            'avg_pnl': round(avg_pnl, 2),
            'return_pct': ret_pct,
            'win_rate': wr_overall,
            'total_trades': total_trades,
            'coin_wins': coin_wins,
            'coin_win_pct': coin_win_pct,
        })

        print(f"  TP={tp:4.1f}% → 总利润=${total_pnl:<+8.2f} | 收益率={ret_pct:<+5.1f}% | 胜率={wr_overall:.1f}% | 盈利币种={coin_wins}/{len(symbols)}")

    # 找最优
    results.sort(key=lambda r: r['total_pnl'], reverse=True)

    # 输出最优
    print(f"\n{'='*80}")
    print(f"🏆 固定止盈% 扫参结果 (30币 × 6个月)")
    print(f"{'='*80}")
    print(f"\n  {'排名':<4} {'止盈%':<8} {'总利润':<12} {'平均/币':<12} {'收益率':<10} {'胜率':<8} {'盈利币':<10} {'交易':<8}")
    print(f"  {'─'*4} {'─'*8} {'─'*12} {'─'*12} {'─'*10} {'─'*8} {'─'*10} {'─'*8}")

    for rank, r in enumerate(results[:15], 1):
        medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"{rank:>2}"
        print(f"  {medal:<4} {r['tp_pct']:<7.1f}% ${r['total_pnl']:<+7.2f}  ${r['avg_pnl']:<+7.2f}  {r['return_pct']:<+8.1f}% {r['win_rate']:<7.1f}% {r['coin_wins']}/{len(symbols):<5} {r['total_trades']:<6}")

    # TOP10详细
    print(f"\n  {'─'*80}")
    print(f"  📋 TOP10 详细数据")
    print(f"  {'─'*80}")
    for r in results[:10]:
        print(f"  TP={r['tp_pct']:4.1f}% → ${r['total_pnl']:<+8.2f} | {r['return_pct']:+.1f}% | 胜率{r['win_rate']:.1f}% | {r['coin_wins']}/{len(symbols)}币盈利 | {r['total_trades']}笔")

    # 对比V3 (6%)
    v3_result = next((r for r in results if abs(r['tp_pct'] - 6.0) < 0.1), None)
    best = results[0]
    print(f"\n  {'─'*80}")
    print(f"  🥇 最优: TP={best['tp_pct']}% → 总利润 ${best['total_pnl']:+.2f}")
    if v3_result:
        print(f"  🔄 V3对比: TP=6.0% → 总利润 ${v3_result['total_pnl']:+.2f}")
        diff = best['total_pnl'] - v3_result['total_pnl']
        pct_improve = (diff / abs(v3_result['total_pnl']) * 100) if v3_result['total_pnl'] != 0 else 0
        print(f"  📈 优化空间: ${diff:+.2f} ({pct_improve:+.1f}%)")
    print(f"  {'─'*80}")

    # 保存
    out = f"{BATCH_DIR}/tp_sweep_result.json"
    with open(out, 'w') as f:
        json.dump({
            'best_tp': best['tp_pct'],
            'best_pnl': best['total_pnl'],
            'v3_tp': 6.0,
            'v3_pnl': v3_result['total_pnl'] if v3_result else None,
            'top20': results[:20],
            'all_results': results,
        }, f, ensure_ascii=False, indent=2)
    print(f"\n  📄 已保存: {out}")


if __name__ == "__main__":
    main()
