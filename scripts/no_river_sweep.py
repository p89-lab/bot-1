#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""去RIVER后重新扫参 — 入场条件 + 出场参数全扫"""
import sys, os, json, time, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np
from scripts.entry_compare import precompute_indicators, gen_signals_from_indicators, simulate

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"

# 入场配置（只跑有代表性的）
ENTRY_KEYS = [
    ('full', 'V0: 完整条件'),
    ('pure_st', 'V1: 纯SuperTrend'),
    ('st_vol', 'V2: ST+成交量'),
    ('st_ema', 'V3: ST+EMA'),
    ('st_ema_rsi', 'V5: ST+EMA+RSI'),
    ('st_strength', 'V7: ST+强度'),
    ('st_ema_loose_rsi', 'V8: ST+EMA+RSI(30-70)'),
]


def main():
    # 加载数据，排除RIVER
    cache_files = sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl"))
    symbols = []; indicators = []
    for cf in cache_files:
        sym = os.path.basename(cf).replace('_6m.pkl','').replace('_','/')
        if 'RIVER' in sym.upper():
            continue
        try:
            df = pd.read_pickle(cf)
            symbols.append(sym)
            indicators.append(precompute_indicators(df))
        except Exception as e:
            print(f"  ⚠️ {cf}: {e}")

    print(f"📦 加载 {len(symbols)} 个币种（已排除RIVER）\n")

    # ===== 第一阶段：快速筛出入场条件 =====
    print("="*70)
    print("阶段1: 快速筛入场条件（出场用候选参数）")
    print("="*70)

    entry_scores = []
    test_exits = [(2,6),(3,19),(4,28),(5,30),(4,24),(3,24)]

    for ek, ename in ENTRY_KEYS:
        t0 = time.time()
        # 生成信号一次
        all_sigs = []
        for ind in indicators:
            sigs = gen_signals_from_indicators(ind, ek)
            all_sigs.append(sigs)

        entries = sum(sum(1 for s in sigs if s in ('LONG','SHORT')) for sigs in all_sigs)
        avg_e = entries // len(symbols)

        best_pnl = -999999
        best_exit = None
        exit_details = []

        for esl, etp in test_exits:
            total_pnl = 0; cw = 0
            for sigs, ind in zip(all_sigs, indicators):
                pnl,_,_,_ = simulate(sigs, ind['close'], esl, etp)
                total_pnl += pnl
                if pnl > 0: cw += 1
            exit_details.append({'sl':esl, 'tp':etp, 'pnl':total_pnl, 'cw':cw})
            if total_pnl > best_pnl:
                best_pnl = total_pnl; best_exit = (esl, etp)

        elapsed = time.time() - t0
        print(f"\n  {ename} ({avg_e}信号/币)")
        for ed in exit_details:
            m = '←最佳' if (ed['sl'],ed['tp'])==best_exit else ''
            print(f"    SL={ed['sl']}%/TP={ed['tp']}% → ${ed['pnl']:<+7.2f} ({ed['cw']}/{len(symbols)}币) {m}")
        print(f"    ⏱ {elapsed:.0f}s")

        entry_scores.append({
            'key': ek, 'name': ename,
            'avg_entries': avg_e,
            'best_sl': best_exit[0], 'best_tp': best_exit[1],
            'best_pnl': best_pnl,
        })

    entry_scores.sort(key=lambda r: r['best_pnl'], reverse=True)
    best_entry = entry_scores[0]

    print(f"\n  {'─'*70}")
    print(f"  🥇 最佳入场: {best_entry['name']}")
    print(f"     SL={best_entry['best_sl']}%/TP={best_entry['best_tp']}% → ${best_entry['best_pnl']:+.2f}")
    print()

    # ===== 第二阶段：用最佳入场做全SL/TP扫参 =====
    print("="*70)
    print(f"阶段2: 用「{best_entry['name']}」做全扫参")
    print("="*70)

    sl_values = [x/10 for x in range(10, 51, 5)]   # 1.0%~5.0%
    tp_values = list(range(2, 31))                  # 2%~30%
    total_steps = len(sl_values) * len(tp_values)

    print(f"   止损: {sl_values}")
    print(f"   止盈: 2%~30% 步长1%")
    print(f"   共 {total_steps} 个组合\n")

    # 生成最佳入场的信号
    all_sigs_best = []
    for ind in indicators:
        sigs = gen_signals_from_indicators(ind, best_entry['key'])
        all_sigs_best.append(sigs)

    sweep_results = []
    count = 0
    start = time.time()

    for sl in sl_values:
        for tp in tp_values:
            total_pnl = 0; cw = 0; all_mdd = []
            for sigs, ind in zip(all_sigs_best, indicators):
                pnl,_,_,mdd = simulate(sigs, ind['close'], sl, tp)
                total_pnl += pnl
                if pnl > 0: cw += 1
                all_mdd.append(mdd)

            avg_mdd = round(np.mean(all_mdd), 1)
            ret = round(total_pnl/(len(symbols)*INITIAL_BALANCE)*100, 1)
            sweep_results.append({
                'sl': sl, 'tp': tp,
                'total_pnl': total_pnl, 'return_pct': ret,
                'coin_wins': cw, 'coin_pct': round(cw/len(symbols)*100,1),
                'avg_mdd': avg_mdd,
            })
            count += 1
            if count % 30 == 0 or count == 1 or count == total_steps:
                elapsed = time.time() - start
                eta = (elapsed/count)*(total_steps-count) if count>0 else 0
                best_so_far = max(sweep_results, key=lambda r: r['total_pnl'])
                print(f"  [{count:3d}/{total_steps}] SL={sl:3.1f}% TP={tp:2d}% → ${total_pnl:<+7.2f} | 最佳: SL={best_so_far['sl']}%/TP={best_so_far['tp']}%=${best_so_far['total_pnl']:+.2f} | ETA {eta:.0f}s")

    # ===== 结果 =====
    sweep_results.sort(key=lambda r: r['total_pnl'], reverse=True)

    print(f"\n{'='*70}")
    print(f"🏆 【去RIVER】最佳方案")
    print(f"   入场: {best_entry['name']}")
    print(f"{'='*70}")
    print(f"\n  {'排名':<4} {'止损':<8} {'止盈':<8} {'盈亏比':<10} {'总利润':<12} {'收益率':<10} {'盈利币':<12} {'回撤':<8}")
    print(f"  {'─'*4} {'─'*8} {'─'*8} {'─'*10} {'─'*12} {'─'*10} {'─'*12} {'─'*8}")

    for rank, r in enumerate(sweep_results[:20], 1):
        medal = "🥇" if rank==1 else "🥈" if rank==2 else "🥉" if rank==3 else f"{rank:>2}"
        rr = f"1:{r['tp']/r['sl']:.0f}" if r['sl']>0 else "N/A"
        print(f"  {medal:<4} {r['sl']:<7.1f}% {r['tp']:<7d}% {rr:<9s} ${r['total_pnl']:<+7.2f}  {r['return_pct']:<+8.1f}% {r['coin_wins']}/{len(symbols):<8} {r['avg_mdd']:<6.1f}%")

    # 每个SL下的最佳TP
    print(f"\n  {'─'*70}")
    print(f"  📊 各止损%下的最优止盈")
    print(f"  {'─'*70}")
    for sl in sl_values:
        slr = [r for r in sweep_results if abs(r['sl']-sl)<0.1]
        if slr:
            b = max(slr, key=lambda r: r['total_pnl'])
            print(f"  SL={sl:.1f}% → 最佳TP={b['tp']}% (1:{b['tp']/sl:.0f}) → ${b['total_pnl']:<+7.2f} | {b['coin_wins']}/{len(symbols)}币 | DD{b['avg_mdd']:.0f}%")

    # 对比V0
    v0_results = []
    for esl, etp in [(2,6),(2,3),(4,28)]:
        v0_sigs = [gen_signals_from_indicators(ind, 'full') for ind in indicators]
        v0_pnl = 0
        for sigs, ind in zip(v0_sigs, indicators):
            p,_,_,_ = simulate(sigs, ind['close'], esl, etp)
            v0_pnl += p
        v0_results.append({'sl':esl, 'tp':etp, 'pnl':v0_pnl})

    print(f"\n  {'─'*70}")
    print(f"  🔄 V0（真实引擎）对比")
    print(f"  {'─'*70}")
    for vr in v0_results:
        print(f"    V0 SL={vr['sl']}%/TP={vr['tp']}% → ${vr['pnl']:<+7.2f}")

    best = sweep_results[0]
    print(f"\n  {'─'*70}")
    print(f"  ✅ 【最终推荐】")
    print(f"     入场: {best_entry['name']} ({best_entry['avg_entries']}信号/币)")
    print(f"     出场: SL={best['sl']}% / TP={best['tp']}% (盈亏比1:{best['tp']/best['sl']:.0f})")
    print(f"     总利润: ${best['total_pnl']:+.2f} | 收益率: {best['return_pct']:+.1f}% | 盈利币: {best['coin_wins']}/{len(symbols)} ({best['coin_pct']:.0f}%)")
    print(f"     回撤: {best['avg_mdd']:.1f}%")
    print(f"  {'─'*70}")

    # 保存
    out = f"{BATCH_DIR}/no_river_result.json"
    with open(out, 'w') as f:
        json.dump({
            'best_entry': best_entry,
            'best_exit': {'sl': best['sl'], 'tp': best['tp'], 'pnl': best['total_pnl']},
            'top20': sweep_results[:20],
            'v0_comparison': v0_results,
        }, f, ensure_ascii=False, indent=2)
    print(f"\n  📄 已保存: {out}")


if __name__ == "__main__":
    main()
