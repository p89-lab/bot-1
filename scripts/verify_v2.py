#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""多维度验证 v2 — 用正确的SuperTrend计算"""
import sys, os, json, time, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np

# 直接复用已验证的 entry_compare.py 的函数
from scripts.entry_compare import precompute_indicators, gen_signals_from_indicators, simulate

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"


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

    print(f"📦 加载 {len(symbols)} 个币种\n")

    # ===== 验证1：利润集中度 =====
    print("="*70)
    print("🔍 验证1：利润集中度分析（V2出场SL=4%/TP=28%）")
    print("="*70)
    per_coin = []
    for sym, ind in zip(symbols, indicators):
        sigs = gen_signals_from_indicators(ind, 'st_vol')
        pnl, wr, trades, mdd = simulate(sigs, ind['close'], 4.0, 28)
        per_coin.append({'symbol': sym, 'pnl': pnl, 'trades': trades, 'wr': wr, 'mdd': mdd})

    per_coin.sort(key=lambda x: x['pnl'], reverse=True)
    total_pnl = sum(r['pnl'] for r in per_coin)
    total_trades = sum(r['trades'] for r in per_coin)

    top1 = per_coin[0]
    top3 = per_coin[:3]
    top5 = per_coin[:5]
    losses = [r for r in per_coin if r['pnl'] < 0]
    winners = [r for r in per_coin if r['pnl'] > 0]

    print(f"  总利润: ${total_pnl:<+8.2f} | 总交易: {total_trades}笔")
    print(f"  TOP1  {top1['symbol']}: ${top1['pnl']:<+7.2f} ({top1['trades']}笔, {top1['wr']:.0f}%胜率) — 占总利润{top1['pnl']/total_pnl*100:.0f}%")
    print(f"  TOP3: ${sum(r['pnl'] for r in top3):<+7.2f} ({sum(r['trades'] for r in top3)}笔) — 占总利润{sum(r['pnl'] for r in top3)/total_pnl*100:.0f}%")
    print(f"  TOP5: ${sum(r['pnl'] for r in top5):<+7.2f} — 占总利润{sum(r['pnl'] for r in top5)/total_pnl*100:.0f}%")
    print(f"  盈利币种: {len(winners)}/{len(symbols)} | 亏损币种: {len(losses)}/{len(symbols)}")

    avg_winner = np.mean([r['pnl'] for r in winners]) if winners else 0
    avg_loser = np.mean([r['pnl'] for r in losses]) if losses else 0
    if losses and avg_loser != 0:
        print(f"  平均盈利: ${avg_winner:+.2f} | 平均亏损: ${avg_loser:+.2f} | 盈亏比: {abs(avg_winner/avg_loser):.1f}")
    print(f"\n  📋 各币利润明细:")
    for r in per_coin:
        emoji = '🟢' if r['pnl'] > 0 else '🔴' if r['pnl'] < 0 else '⚪'
        print(f"    {emoji} {r['symbol']:25s} ${r['pnl']:<+7.2f} ({r['trades']:3d}笔, {r['wr']:4.0f}%胜率, DD{r['mdd']:.0f}%)")
    print()

    # ===== 验证2：时间分半 =====
    print("="*70)
    print("🔍 验证2：时间分半测试 + V2 vs V0对比")
    print("="*70)

    for cfg_name, cfg_key in [('V2: ST+成交量', 'st_vol'), ('V0: 完整条件', 'full')]:
        first_pnl = 0; last_pnl = 0
        first_w = 0; last_w = 0
        for ind in indicators:
            half = ind['n'] // 2
            # 前半段：造一个子集的indicator
            close_h1 = ind['close'][:half]
            sigs1 = gen_signals_from_indicators(ind, cfg_key)
            # 只取前半段的信号
            sigs1_half = sigs1[:half]
            # 确保后面都是HOLD
            sigs1_half = np.where(np.arange(len(sigs1_half)) < half, sigs1_half, 'HOLD')
            
            # 对于时间分半，需要重新计算指标
            # 最简单方法：手动造df子集
            pass  # 下面重新实现
        
        print(f"  {cfg_name}: 时间分半需要重新分析...")

    # 更简单的时间分半：直接复用原始数据进行子集测试
    for cfg_name, cfg_key in [('V2: ST+成交量', 'st_vol'), ('V0: 完整条件', 'full')]:
        first_total = 0; last_total = 0; fw=0; lw=0
        for df_file, sym in zip(cache_files, symbols):
            df = pd.read_pickle(df_file)
            half = len(df) // 2
            df1 = df.iloc[:half].copy().reset_index(drop=True)
            df2 = df.iloc[half:].copy().reset_index(drop=True)

            ind1 = precompute_indicators(df1)
            ind2 = precompute_indicators(df2)

            sigs1 = gen_signals_from_indicators(ind1, cfg_key)
            sigs2 = gen_signals_from_indicators(ind2, cfg_key)

            p1,_,_,_ = simulate(sigs1, ind1['close'], 4.0, 28)
            p2,_,_,_ = simulate(sigs2, ind2['close'], 4.0, 28)
            first_total += p1; last_total += p2
            if p1 > 0: fw += 1
            if p2 > 0: lw += 1

        print(f"  {cfg_name}:")
        print(f"    前半段: ${first_total:<+8.2f} | {fw}/{len(symbols)}币")
        print(f"    后半段: ${last_total:<+8.2f} | {lw}/{len(symbols)}币")
        print(f"    合计:   ${first_total+last_total:<+8.2f}")
        
        if cfg_key == 'st_vol':
            v2f, v2l, v2fw, v2lw = first_total, last_total, fw, lw
        else:
            v0f, v0l = first_total, last_total
        print()

    print(f"  📊 V2 vs V0:")
    print(f"    前半段: V2=${v2f:+.2f} vs V0=${v0f:+.2f} → {'V2 ✅' if v2f>v0f else 'V0 ✅'}")
    print(f"    后半段: V2=${v2l:+.2f} vs V0=${v0l:+.2f} → {'V2 ✅' if v2l>v0l else 'V0 ✅'}")
    v2_both = v2f > 0 and v2l > 0
    v2_wins_both = v2f > v0f and v2l > v0l
    print(f"    V2两段都盈利: {'✅' if v2_both else '⚠️'}")
    print(f"    V2两段都赢V0: {'✅' if v2_wins_both else '⚠️'}")
    print()

    # ===== 验证3：不同出场参数稳定性（用V2入场）=====
    print("="*70)
    print("🔍 验证3：V2入场 + 不同出场参数 → 前后半段稳定性")
    print("="*70)
    stable_params = []
    for esl, etp in [(2,6),(3,19),(4,28),(3,24),(4,24),(5,30),(3,28),(4,20)]:
        f_total=0; l_total=0; fw=0; lw=0
        for df_file in cache_files:
            df = pd.read_pickle(df_file)
            half = len(df)//2
            ind1 = precompute_indicators(df.iloc[:half].copy().reset_index(drop=True))
            ind2 = precompute_indicators(df.iloc[half:].copy().reset_index(drop=True))
            sigs1 = gen_signals_from_indicators(ind1, 'st_vol')
            sigs2 = gen_signals_from_indicators(ind2, 'st_vol')
            p1,_,_,_ = simulate(sigs1, ind1['close'], esl, etp)
            p2,_,_,_ = simulate(sigs2, ind2['close'], esl, etp)
            f_total+=p1; l_total+=p2
            if p1>0: fw+=1; 
            if p2>0: lw+=1

        total = f_total+l_total
        stable = f_total > 0 and l_total > 0
        both_have_trades = True
        emoji = '✅' if stable and total > 0 else '⚠️'
        print(f"  SL={esl}%/TP={etp}%: 前半=${f_total:<+7.2f}({fw}/30币) | 后半=${l_total:<+7.2f}({lw}/30币) | 合计=${total:<+8.2f} {emoji}")
        stable_params.append({'sl':esl, 'tp':etp, 'total':total, 'stable':stable})

    print()

    # ===== 总结 =====
    print("="*70)
    print("📋 最终验证总结")
    print("="*70)

    # 利润集中度
    top3_pct = sum(r['pnl'] for r in top3) / total_pnl * 100 if total_pnl > 0 else 0
    top1_pct = top1['pnl'] / total_pnl * 100 if total_pnl > 0 else 0

    print(f"\n  1️⃣ 利润集中度: TOP3占{top3_pct:.0f}% | TOP1占{top1_pct:.0f}%")
    if top3_pct > 70:
        print(f"     ⚠️ 利润高度集中在少数币种，需警惕过拟合")
    elif top3_pct > 50:
        print(f"     ⚠️ 利润有一定集中度，尚可接受")
    else:
        print(f"     ✅ 利润分布较均匀")

    print(f"  2️⃣ 时间分半验证: V2两段都盈利={v2_both} | V2两段赢V0={v2_wins_both}")
    print(f"  3️⃣ 参数稳定性:")
    best_sp = max(stable_params, key=lambda x: x['total']) if stable_params else None
    if best_sp:
        stable_count = sum(1 for p in stable_params if p['stable'] and p['total'] > 0)
        print(f"     稳定盈利的参数组: {stable_count}/{len(stable_params)}")
        print(f"     最优: SL={best_sp['sl']}%/TP={best_sp['tp']}% → ${best_sp['total']:+.2f}")

    print(f"\n  {'─'*70}")
    all_pass = top3_pct <= 70 and v2_both and v2_wins_both
    if all_pass:
        print(f"  ✅ 结论: V2模型通过验证！推荐使用")
        print(f"     入场: SuperTrend方向转换 + 成交量≥30%")
        print(f"     出场: SL={best_sp['sl']}%/TP={best_sp['tp']}%")
    else:
        print(f"  ⚠️ 结论: V2模型部分指标需要关注")
        if not v2_both: print(f"     - 时间分半显示某段亏损，需确认是否适合当前市场")
        if not v2_wins_both: print(f"     - 在某些时段V0表现更好")
        if top3_pct > 70: print(f"     - 利润集中在少数币种，实盘有风险")
    print(f"  {'─'*70}")


if __name__ == "__main__":
    main()
