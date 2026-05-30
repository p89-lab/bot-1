#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""
止盈策略回测 v2 — 同步版，对比7种出场方式
开仓逻辑与真实引擎一致：SuperTrend(10,3.0) + EMA50 + RSI14 + 成交量确认
"""
import sys, os, math, json, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import ccxt
import pandas as pd
import numpy as np
from datetime import datetime
from src.strategy.supertrend import SuperTrendStrategy, calculate_atr

# ===== 固定参数 =====
INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
STOP_LOSS_PCT = 2.0
TIMEFRAME = "15m"
BACKTEST_CANDLES = 300   # ~3天的15m数据
MIN_HOLD_BARS = 2
COIN_LIMIT = 6

# ===== 7种止盈策略 =====
STRATEGIES = {
    'current': {
        'name': 'V0: 当前策略',
        'desc': '1%保本→2%平50%→追踪(3%/5%/10%/20%分档)',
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
        'desc': '1%保本→1%平30%→追踪(3%/5%/10%/20%分档)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 1.0, 'partial_tp_ratio': 0.30,
        'trailing_tiers': [(3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
    'full_trail': {
        'name': 'V5: 全额追踪',
        'desc': '1%保本→全额追踪锁利(1%/2%/3%/5%/10%/20%分档)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 999, 'partial_tp_ratio': 0,
        'trailing_tiers': [(1, 0.20), (2, 0.30), (3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
    'tp30': {
        'name': 'V6: 2%平30%+追踪',
        'desc': '1%保本→2%平30%→追踪(3%/5%/10%/20%分档)',
        'breakeven_pct': 1.0, 'partial_tp_pct': 2.0, 'partial_tp_ratio': 0.30,
        'trailing_tiers': [(3, 0.50), (5, 0.70), (10, 0.85), (20, 0.95)],
    },
}


def simulate(signals, strat):
    """模拟单个策略的交易（signals已预计算）"""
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
    pq = 0.0
    rq = 0.0
    be_act = False
    ptp_done = False
    peak_pnl = -999.0
    sl_price = 0.0

    trades = []

    for idx, s in enumerate(signals):
        sig = s['signal']
        price = s['price']

        # 开仓
        if sig in ('LONG', 'SHORT') and pos is None:
            pos = sig
            ep = price
            ei = idx
            psu = balance * POSITION_PCT
            pq = psu / price * LEVERAGE
            sl_price = price * (1 - STOP_LOSS_PCT/100) if pos == 'LONG' else price * (1 + STOP_LOSS_PCT/100)
            rq = pq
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
            trades.append({'pnl': round(pnl,2), 'reason': '止损', 'hold_bars': idx-ei})
            pos = None
            continue

        # 固定止盈 (V1/V2/V3)
        if ftp_pct < 999 and pnl_pct >= ftp_pct:
            pnl = (price/ep - 1) * psu * LEVERAGE if pos == 'LONG' else (ep/price - 1) * psu * LEVERAGE
            balance += pnl
            trades.append({'pnl': round(pnl,2), 'reason': '固定止盈', 'hold_bars': idx-ei})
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

        # 追踪止损分档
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
                    # 计算总盈亏
                    rlzd = 0
                    if ptp_done:
                        tp_pr = ep * (1 + ptp_pct/100) if pos == 'LONG' else ep * (1 - ptp_pct/100)
                        rlzd = (tp_pr-ep)/ep * LEVERAGE * psu * ptp_r if pos == 'LONG' else (ep-tp_pr)/ep * LEVERAGE * psu * ptp_r
                    rem_v = psu * LEVERAGE * (1 - ptp_r) if ptp_done else psu * LEVERAGE
                    rem_pnl = (price/ep - 1) * rem_v if pos == 'LONG' else (ep/price - 1) * rem_v
                    total = rlzd + rem_pnl
                    balance += total
                    trades.append({'pnl': round(total,2), 'reason': '追踪止损', 'hold_bars': idx-ei})
                    pos = None
                    continue

        # 退出信号
        if sig in ('EXIT_LONG', 'EXIT_SHORT') and pos:
            es = 'LONG' if sig == 'EXIT_LONG' else 'SHORT'
            if pos == es:
                if idx - ei < MIN_HOLD_BARS:
                    continue
                rlzd = 0
                if ptp_done:
                    tp_pr = ep * (1 + ptp_pct/100) if pos == 'LONG' else ep * (1 - ptp_pct/100)
                    rlzd = (tp_pr-ep)/ep * LEVERAGE * psu * ptp_r if pos == 'LONG' else (ep-tp_pr)/ep * LEVERAGE * psu * ptp_r
                rem_v = psu * LEVERAGE * (1 - ptp_r) if ptp_done else psu * LEVERAGE
                rem_pnl = (price/ep - 1) * rem_v if pos == 'LONG' else (ep/price - 1) * rem_v
                total = rlzd + rem_pnl
                balance += total
                trades.append({'pnl': round(total,2), 'reason': '趋势反转', 'hold_bars': idx-ei})
                pos = None
                continue

    # 期末
    if pos and rq > 0:
        lp = signals[-1]['price']
        rlzd = 0
        if ptp_done:
            tp_pr = ep * (1 + ptp_pct/100) if pos == 'LONG' else ep * (1 - ptp_pct/100)
            rlzd = (tp_pr-ep)/ep * LEVERAGE * psu * ptp_r if pos == 'LONG' else (ep-tp_pr)/ep * LEVERAGE * psu * ptp_r
        rem_v = psu * LEVERAGE * (1 - ptp_r) if ptp_done else psu * LEVERAGE
        rem_pnl = (lp/ep - 1) * rem_v if pos == 'LONG' else (ep/lp - 1) * rem_v
        total = rlzd + rem_pnl
        balance += total
        trades.append({'pnl': round(total,2), 'reason': '强平(期末)', 'hold_bars': len(signals)-ei})

    if not trades:
        return None

    pa = np.array([t['pnl'] for t in trades])
    wins = pa[pa > 0]
    losses = pa[pa < 0]
    tp = balance - INITIAL_BALANCE

    # 回撤
    cum = np.cumsum(pa)
    pk = np.maximum.accumulate(cum)
    dd = (pk - cum) / (INITIAL_BALANCE + pk) * 100
    mdd = round(float(np.max(dd)), 1) if len(dd) > 0 else 0

    # 出场分布
    exits = {}
    for t in trades:
        exits[t['reason']] = exits.get(t['reason'], 0) + 1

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
        'profit_factor': round(abs(float(np.mean(wins))/float(np.mean(losses))), 2) if len(losses)>0 and float(np.mean(losses)) != 0 else 999,
        'avg_hold_bars': round(np.mean([t['hold_bars'] for t in trades]), 1) if trades else 0,
        'exit_reasons': exits,
    }


def main():
    ex = ccxt.binanceusdm({'enableRateLimit': True})

    print("=" * 80)
    print("📊 止盈策略回测 — 对比7种出场方式")
    print(f"   K线: {TIMEFRAME} | 数据: {BACKTEST_CANDLES}根 (~5天)")
    print(f"   SuperTrend(10,3.0) + EMA50 + RSI14 + 成交量确认")
    print(f"   10x逐仓5%/笔 | 固定止损2% | 最低持仓{MIN_HOLD_BARS*15}分钟")
    print(f"   初始资金: ${INITIAL_BALANCE}/币 | 回测{COIN_LIMIT}个币种")
    print("=" * 80)

    # 获取币种
    print("\n📡 扫描币安合约币种...")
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
    print(f"   候选: {len(candidates)}个\n")

    all_results = {sk: [] for sk in STRATEGIES}

    for idx, sym in enumerate(candidates):
        try:
            ohlcv = ex.fetch_ohlcv(sym, TIMEFRAME, limit=BACKTEST_CANDLES)
            if len(ohlcv) < 100:
                continue

            df = pd.DataFrame(ohlcv, columns=['ts','open','high','low','close','volume'])

            # ATR过滤
            atr_all = calculate_atr(df, 10)
            atr_pct = (float(atr_all.iloc[-1]) / float(df['close'].iloc[-1])) * 100
            if atr_pct > 8:
                print(f"  [{idx+1:2d}] {sym:20s} ⏭️ ATR{atr_pct:.1f}%")
                continue

            print(f"  [{idx+1:2d}] {sym:20s} 回测中...", end="", flush=True)

            # 预计算信号（一次，所有策略共享）
            s = SuperTrendStrategy(period=10, multiplier=3.0, trend_filter_period=50)
            cl = len(df)
            signals = []
            for i in range(50, cl):
                sl = df.iloc[:i+1].copy()
                sig = s.analyze(sl)
                atr_v = float(calculate_atr(sl, 10).iloc[-1])
                cp = float(sl['close'].iloc[-1])
                vol = float(sl['volume'].iloc[-1])
                vsma = float(sl['volume'].rolling(20).mean().iloc[-1])
                vr = vol / vsma if vsma > 0 else 1.0
                signals.append({
                    'signal': sig, 'price': cp, 'atr': atr_v,
                    'vol_ratio': vr, 'ts': int(sl['ts'].iloc[-1]), 'idx': i
                })

            for skey, sval in STRATEGIES.items():
                r = simulate(signals, sval)
                if r:
                    r['symbol'] = sym
                    all_results[skey].append(r)
            print(f" ✅")
            time.sleep(0.3)

        except Exception as e:
            print(f"  [{idx+1:2d}] {sym:20s} ❌ {str(e)[:60]}")

    # ex.close()  # 同步版ccxt不需要close

    # ===== 报告 =====
    print("\n" + "=" * 80)
    print("📋 各策略详情")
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
        pfs = [r['profit_factor'] for r in rr if r['profit_factor'] < 50]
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
        print(f"  💰 总利润:   ${tp:<+7.2f} | 平均: ${av:<+5.2f}/币")
        print(f"  📈 收益率:   {tr:<+5.1f}% ({len(rr)}个币)")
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
    print("🏆 策略总排名")
    print(f"{'='*80}")
    print(f"\n  {'名次':<4} {'策略':<25} {'总利润':<12} {'收益率':<10} {'胜率':<8} {'盈利币':<10} {'回撤':<8} {'夏普':<6}")
    print(f"  {'─'*4} {'─'*25} {'─'*12} {'─'*10} {'─'*8} {'─'*10} {'─'*8} {'─'*6}")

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

    for rank, r in enumerate(rankings, 1):
        medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"{rank:>2}"
        print(f"  {medal:<4} {r['name']:<25} ${r['total_pnl']:<+7.2f}  {r['profit_pct']:<+8.1f}% {r['win_rate']:<7.1f}% {r['winners']}/{r['coins']:<5} {r['avg_dd']:<7.1f}% {r['sharpe']:<5.2f}")

    best = rankings[0]
    print(f"\n  {'─'*80}")
    print(f"  ✅ 推荐: {best['name']}")
    print(f"     总利润 ${best['total_pnl']:+.2f} | 收益率 {best['profit_pct']:+.1f}% | 胜率 {best['win_rate']:.1f}%")
    print(f"  {'─'*80}")


if __name__ == "__main__":
    main()
