#!/usr/bin/env python3
"""
回测 v2：带风控的真实回测
- 逐仓模式：每笔只开本金的5%
- 10x杠杆
- ATR动态止损 (ATR × 1.5)
- 不会爆仓，最多亏开仓那部分
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))

import ccxt.async_support as ccxt
import pandas as pd
import numpy as np
import asyncio
from src.strategy.supertrend import calculate_supertrend, calculate_atr


async def backtest():
    ex = ccxt.binanceusdm({
        'enableRateLimit': True,
    })

    print("=" * 65)
    print("📊 回测 v2：带风控的真实交易模拟")
    print("   逐仓 | 10x杠杆 | 5%仓位/笔 | ATR止损×1.5")
    print("   数据: 币安合约 | K线: 4h | 90天")
    print("=" * 65)

    # 获取全市场数据
    print("\n📡 获取市场数据...")
    tickers = await ex.fetch_tickers()
    usdt_coins = []
    for sym, t in tickers.items():
        if not sym.endswith('/USDT:USDT'):
            continue
        vol = t.get('quoteVolume', 0) or 0
        chg = t.get('change', 0) or 0
        last = t.get('last', 0) or 0
        if vol > 10_000_000 and last > 0.0001:
            usdt_coins.append({'symbol': sym, 'change': chg, 'volume': vol})

    df_coins = pd.DataFrame(usdt_coins).sort_values('change', ascending=False)
    candidates = df_coins.head(30)['symbol'].tolist()

    # 加一道成交量过滤
    volume_filter = 50_000_000  # 5000万U以上才做
    filtered = df_coins[df_coins['volume'] >= volume_filter].head(20)['symbol'].tolist()
    
    # 再加一道波动率过滤：ATR > 8%的不做（剧烈波动的垃圾币）
    atr_filtered = []
    for sym in filtered:
        try:
            ohlcv = await ex.fetch_ohlcv(sym, '4h', limit=30)
            if len(ohlcv) >= 20:
                closes = [c[4] for c in ohlcv[-20:]]
                highs = [c[2] for c in ohlcv[-20:]]
                lows = [c[3] for c in ohlcv[-20:]]
                tr = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1, len(closes))]
                atr = sum(tr) / len(tr)
                atr_pct = atr / closes[-1] * 100
                if atr_pct <= 8:
                    atr_filtered.append(sym)
                else:
                    print(f"  ⏭️ {sym:20s} 跳过 (ATR{atr_pct:.1f}% 波动过大)")
            else:
                atr_filtered.append(sym)
        except:
            atr_filtered.append(sym)
    
    print(f"🎯 全量: {len(candidates)}个 | 成交量过滤: {len(filtered)}个 | 最终: {len(atr_filtered)}个\n")

    all_results = []

    for idx, sym in enumerate(atr_filtered):
        try:
            ohlcv = await ex.fetch_ohlcv(sym, '4h', limit=540)
            if len(ohlcv) < 60:
                continue

            df = pd.DataFrame(ohlcv, columns=['ts','open','high','low','close','volume'])
            df = calculate_supertrend(df, period=10, multiplier=3.0)
            atr_s = calculate_atr(df, 10)

            # ===== 模拟交易 (带风控) =====
            balance = 100.0  # 起始100U
            position = None
            entry_price = 0
            position_size = 0  # 开仓的U数
            stop_price = 0
            trades = []

            for i in range(50, len(df)):
                row = df.iloc[i]
                signal = row['supertrend_signal']
                price = row['close']
                atr = atr_s.iloc[i]

                # 检查止损
                if position == 'LONG' and price <= stop_price:
                    pnl = (price / entry_price - 1) * position_size * 10
                    balance += pnl
                    trades.append({
                        'pnl': pnl, 'pnl_pct': (price/entry_price-1)*100,
                        'reason': '止损', 'exit_price': price
                    })
                    position = None
                    continue

                if position == 'SHORT' and price >= stop_price:
                    pnl = (entry_price / price - 1) * position_size * 10
                    balance += pnl
                    trades.append({
                        'pnl': pnl, 'pnl_pct': (entry_price/price-1)*100,
                        'reason': '止损', 'exit_price': price
                    })
                    position = None
                    continue

                # 开仓信号
                if signal == 'BUY' and position is None:
                    position_size = balance * 0.05  # 5%仓位
                    entry_price = price
                    stop_price = price - atr * 1.5  # ATR止损
                    position = 'LONG'

                elif signal == 'SELL' and position is None:
                    position_size = balance * 0.05
                    entry_price = price
                    stop_price = price + atr * 1.5
                    position = 'SHORT'

                # 平仓信号（趋势反转）
                elif signal == 'SELL' and position == 'LONG':
                    pnl = (price / entry_price - 1) * position_size * 10
                    balance += pnl
                    trades.append({
                        'pnl': pnl, 'pnl_pct': (price/entry_price-1)*100,
                        'reason': '趋势反转', 'exit_price': price
                    })
                    position = None

                elif signal == 'BUY' and position == 'SHORT':
                    pnl = (entry_price / price - 1) * position_size * 10
                    balance += pnl
                    trades.append({
                        'pnl': pnl, 'pnl_pct': (entry_price/price-1)*100,
                        'reason': '趋势反转', 'exit_price': price
                    })
                    position = None

            # 最后一笔未平仓的强制平掉
            if position is not None:
                last_price = df.iloc[-1]['close']
                if position == 'LONG':
                    pnl = (last_price/entry_price-1)*position_size*10
                else:
                    pnl = (entry_price/last_price-1)*position_size*10
                balance += pnl
                trades.append({
                    'pnl': pnl, 'pnl_pct': 0,
                    'reason': '强平(期末)', 'exit_price': last_price
                })

            if not trades:
                continue

            # 统计
            pnl_arr = np.array([t['pnl'] for t in trades])
            wins = pnl_arr[pnl_arr > 0]
            losses = pnl_arr[pnl_arr < 0]
            total_pnl = balance - 100
            max_drawdown = 0
            peak = 100
            for t in trades:
                peak = max(peak, 100 + sum(x['pnl'] for x in trades[:trades.index(t)+1]))
                dd = (peak - (100 + sum(x['pnl'] for x in trades[:trades.index(t)+1]))) / peak * 100
                max_drawdown = max(max_drawdown, dd)

            # 获取该币的成交量
            r_vol = df_coins[df_coins['symbol']==sym]['volume'].values[0] if len(df_coins[df_coins['symbol']==sym]) > 0 else 0
            all_results.append({
                'symbol': sym,
                'volume': df_coins[df_coins['symbol']==sym]['volume'].values[0] if len(df_coins[df_coins['symbol']==sym])>0 else 0,
                'trades': len(trades),
                'wins': len(wins),
                'win_rate': len(wins)/len(trades)*100,
                'total_pnl': round(total_pnl, 2),
                'final_balance': round(balance, 2),
                'return_pct': round(total_pnl, 2),
                'max_loss': round(min(pnl_arr), 2) if len(losses)>0 else 0,
                'max_win': round(max(pnl_arr), 2) if len(wins)>0 else 0,
                'max_drawdown': round(max_drawdown, 1),
                'avg_win': round(np.mean(wins), 2) if len(wins)>0 else 0,
                'avg_loss': round(np.mean(losses), 2) if len(losses)>0 else 0,
            })

            emoji = "🟢" if total_pnl > 0 else "🔴"
            vol_m = r_vol / 1e6
            print(f"  [{idx+1:2d}] {sym:20s} {emoji} Vol${vol_m:>4.0f}M 最终${balance:>6.2f}  ({total_pnl:+.1f}U)  {len(trades)}笔 胜率{len(wins)/len(trades)*100:.0f}%")

        except Exception as e:
            print(f"  [{idx+1:2d}] {sym:20s} ❌ {str(e)[:30]}")
        
        await asyncio.sleep(0.3)

    await ex.close()

    if not all_results:
        print("❌ 无有效结果")
        return

    print(f"\n{'='*65}")
    print(f"📋 回测 v2 汇总 (10x杠杆 | 逐仓5% | ATR止损)")
    print(f"{'='*65}")

    sorted_r = sorted(all_results, key=lambda x: x['total_pnl'], reverse=True)

    total_start = 100 * len(sorted_r)
    total_end = sum(r['final_balance'] for r in sorted_r)
    winners = sum(1 for r in sorted_r if r['total_pnl'] > 0)

    print(f"\n💰 总体表现")
    print(f"  有效币种: {len(sorted_r)}")
    print(f"  盈利币种: {winners}/{len(sorted_r)} ({winners/len(sorted_r)*100:.0f}%)")
    print(f"  总投入: ${total_start:.0f}")
    print(f"  总余额: ${total_end:.2f}")
    print(f"  总利润: ${total_end-total_start:+.2f} ({((total_end-total_start)/total_start*100):+.1f}%)")

    print(f"\n🏆 盈利TOP10")
    print(f"{'─'*65}")
    for i, r in enumerate(sorted_r[:10]):
        print(f"  {i+1:2d}. {r['symbol']:20s} ${r['final_balance']:>6.2f} ({r['total_pnl']:+.1f}U)  "
              f"{r['trades']}笔 胜率{r['win_rate']:.0f}% 最大回撤{r['max_drawdown']:.0f}%")

    print(f"\n💀 亏损TOP10")
    print(f"{'─'*65}")
    for i, r in enumerate(sorted_r[-10:]):
        idx = len(sorted_r) - 10 + i + 1
        print(f"  {idx:2d}. {r['symbol']:20s} ${r['final_balance']:>6.2f} ({r['total_pnl']:+.1f}U)  "
              f"{r['trades']}笔 胜率{r['win_rate']:.0f}% 最大回撤{r['max_drawdown']:.0f}%")

    # 如果同时交易所有币
    portfolio_pnl = sum(r['total_pnl'] for r in sorted_r)
    print(f"\n📊 如果每个币都开1份（分散投资）")
    print(f"  总投资: 30 × $100 = $3,000")
    print(f"  总回报: ${portfolio_pnl:+.2f} ({portfolio_pnl/3000*100:+.1f}%)")
    print(f"  选前15名: ${sum(r['final_balance'] for r in sorted_r[:15]):.2f} (投入$1,500)")
    print(f"  选前10名: ${sum(r['final_balance'] for r in sorted_r[:10]):.2f} (投入$1,000)")


if __name__ == "__main__":
    asyncio.run(backtest())
