#!/usr/bin/env python3
"""
回测 v3：基于当前真实策略
- 15分钟K线 | SuperTrend(10,3.0) | EMA50过滤
- RSI超买超卖过滤 | 成交量确认
- 10x逐仓5%/笔 | ATR止损×1.5 | 追踪止损分档锁定
- 最低持仓15分钟 | 总保证金≤50%
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))

import ccxt.async_support as ccxt
import pandas as pd
import numpy as np
import asyncio
from datetime import datetime, timedelta
from src.strategy.supertrend import SuperTrendStrategy, calculate_atr

# 回测参数
INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05  # 5%
TIMEFRAME = "15m"
BACKTEST_DAYS = 10  # 15m × 1000根 = 10.4天
MIN_HOLD_MINUTES = 15

# 追踪止损分档
TRAILING_TIERS = [
    (2.0, 0.50),   # 赚2% → 锁50%
    (5.0, 0.70),   # 赚5% → 锁70%
    (10.0, 0.85),  # 赚10% → 锁85%
    (20.0, 0.95),  # 赚20% → 锁95%
]

async def run_backtest():
    ex = ccxt.binanceusdm({'enableRateLimit': True})
    
    print("=" * 70)
    print("📊 回测 v3 — 当前真实策略")
    print(f"   K线: {TIMEFRAME} | 周期: {BACKTEST_DAYS}天")
    print(f"   SuperTrend(10,3.0) + EMA50 + RSI14 + 成交量确认")
    print(f"   10x逐仓5%/笔 | ATR止损×1.5 | 追踪止损分档锁定")
    print(f"   最低持仓{MIN_HOLD_MINUTES}分钟 | 总保证金≤50%")
    print("=" * 70)
    
    # 获取可交易币种
    print("\n📡 扫描币种...")
    tickers = await ex.fetch_tickers()
    coins = []
    for sym, t in tickers.items():
        if not sym.endswith('/USDT:USDT') or not t.get('active', True):
            continue
        vol = t.get('quoteVolume', 0) or 0
        chg = t.get('change', 0) or 0
        last = t.get('last', 0) or 0
        if vol >= 50_000_000 and last > 0.0001:
            coins.append({'symbol': sym, 'change': chg, 'volume': vol, 'last': last})
    
    # 涨幅榜前15（加速回测）
    df_coins = pd.DataFrame(coins).sort_values('change', ascending=False)
    candidates = df_coins.head(15)['symbol'].tolist()
    
    # ATR波动率过滤（用4h线筛）
    print("   波动率过滤...")
    filtered = []
    for sym in candidates:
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
                    filtered.append(sym)
                else:
                    print(f"    ⏭️ {sym:20s} ATR{atr_pct:.1f}%跳过")
            else:
                filtered.append(sym)
        except:
            filtered.append(sym)
    
    print(f"🎯 候选: {len(candidates)}个 → 最终: {len(filtered)}个\n")
    
    all_results = []
    
    for idx, sym in enumerate(filtered):
        try:
            # 拉15分钟K线数据（一次最多1000根≈10天）
            ohlcv = await ex.fetch_ohlcv(sym, TIMEFRAME, limit=1000)
            if len(ohlcv) < 100:
                continue
            
            df = pd.DataFrame(ohlcv, columns=['ts','open','high','low','close','volume'])
            
            # ===== 使用真实策略类跑信号 =====
            strategy = SuperTrendStrategy(period=10, multiplier=3.0, trend_filter_period=50)
            signals = []
            for i in range(50, len(df)):
                df_slice = df.iloc[:i+1].copy()
                signal = strategy.analyze(df_slice)
                # 记录每次分析的额外信息用于回测
                atr_val = calculate_atr(df_slice, 10).iloc[-1]
                close = df_slice['close'].iloc[-1]
                vol = df_slice['volume'].iloc[-1]
                vol_sma20 = df_slice['volume'].rolling(20).mean().iloc[-1]
                vol_ratio = vol / vol_sma20 if vol_sma20 > 0 else 1.0
                signals.append({
                    'signal': signal,
                    'price': close,
                    'atr': atr_val,
                    'volume_ratio': vol_ratio,
                    'ts': df_slice['ts'].iloc[-1],
                })
            
            # ===== 模拟交易 =====
            balance = INITIAL_BALANCE
            position = None  # 'LONG' or 'SHORT'
            entry_price = 0
            entry_time = None
            position_size_u = 0  # 开仓所用U数
            stop_price = 0
            trailing_stop = 0
            trades = []
            
            for i, s in enumerate(signals):
                sig = s['signal']
                price = s['price']
                atr = s['atr']
                ts = s['ts']
                
                # 有持仓时检查追踪止损
                if position:
                    # 计算当前浮盈%
                    if position == 'LONG':
                        pnl_pct = (price - entry_price) / entry_price * 100
                    else:
                        pnl_pct = (entry_price - price) / entry_price * 100
                    
                    # 分档追踪止损
                    new_stop = None
                    for pct_threshold, lock_pct in TRAILING_TIERS:
                        if pnl_pct >= pct_threshold:
                            profit_amount = abs(price - entry_price)
                            if position == 'LONG':
                                new_stop = price - profit_amount * lock_pct
                            else:
                                new_stop = price + profit_amount * lock_pct
                    
                    if new_stop is not None:
                        if position == 'LONG' and new_stop > trailing_stop:
                            trailing_stop = new_stop
                        elif position == 'SHORT' and new_stop < trailing_stop:
                            trailing_stop = new_stop
                    
                    # 检查是否触发
                    triggered = False
                    if position == 'LONG' and price <= trailing_stop:
                        triggered = True
                    elif position == 'SHORT' and price >= trailing_stop:
                        triggered = True
                    if triggered:
                        pnl = balance
                        if position == 'LONG':
                            pnl = (price / entry_price - 1) * position_size_u * LEVERAGE
                        else:
                            pnl = (entry_price / price - 1) * position_size_u * LEVERAGE
                        balance += pnl
                        trades.append({
                            'pnl': round(pnl, 2),
                            'pnl_pct': round(pnl / position_size_u * 100, 1) if position_size_u > 0 else 0,
                            'reason': '追踪止损',
                            'hold_bars': i,
                        })
                        position = None
                        continue
                    
                    # 检查最低持仓时间（用bar数量近似）
                    hold_bars = i - (signals.index({'signal': sig, 'price': price, 'atr': atr, 'volume_ratio': s['volume_ratio'], 'ts': ts}) if False else 0)
                    # 简化：检查持仓时间
                    if entry_time:
                        ts_dt = datetime.fromtimestamp(ts / 1000) if ts > 1e10 else datetime.fromtimestamp(ts)
                        entry_dt = datetime.fromtimestamp(entry_time / 1000) if entry_time > 1e10 else datetime.fromtimestamp(entry_time)
                        held_minutes = (ts_dt - entry_dt).total_seconds() / 60
                    else:
                        held_minutes = 999
                
                # 退出信号
                if sig in ('EXIT_LONG', 'EXIT_SHORT') and position:
                    exit_side = 'LONG' if sig == 'EXIT_LONG' else 'SHORT'
                    if position == exit_side:
                        # 最低持仓保护
                        if entry_time:
                            ts_dt = datetime.fromtimestamp(ts / 1000) if ts > 1e10 else datetime.fromtimestamp(ts)
                            entry_dt = datetime.fromtimestamp(entry_time / 1000) if entry_time > 1e10 else datetime.fromtimestamp(entry_time)
                            held_minutes = (ts_dt - entry_dt).total_seconds() / 60
                        else:
                            held_minutes = 999
                        
                        if held_minutes < MIN_HOLD_MINUTES:
                            continue  # 跳过退出
                        
                        pnl = (price / entry_price - 1) * position_size_u * LEVERAGE
                        if position == 'SHORT':
                            pnl = (entry_price / price - 1) * position_size_u * LEVERAGE
                        balance += pnl
                        trades.append({
                            'pnl': round(pnl, 2),
                            'pnl_pct': round(pnl / position_size_u * 100, 1) if position_size_u > 0 else 0,
                            'reason': '趋势反转',
                            'hold_bars': i,
                        })
                        position = None
                        continue
                
                # 入场信号
                if sig in ('LONG', 'SHORT') and position is None:
                    # 风控：总保证金不超过50%
                    total_used = sum(abs(t['pnl']) for t in trades if t['reason'] != '平仓')  # 简化
                    margin_used = balance * POSITION_PCT * LEVERAGE
                    
                    position_size_u = balance * POSITION_PCT  # 5%的本金
                    entry_price = price
                    stop_price = price - atr * 1.5 if sig == 'LONG' else price + atr * 1.5
                    trailing_stop = stop_price
                    entry_time = ts
                    position = sig
                
                # ATR止损检查
                if position:
                    if position == 'LONG' and price <= stop_price:
                        pnl = (price / entry_price - 1) * position_size_u * LEVERAGE
                        balance += pnl
                        trades.append({
                            'pnl': round(pnl, 2),
                            'pnl_pct': round(pnl / position_size_u * 100, 1) if position_size_u > 0 else 0,
                            'reason': 'ATR止损',
                            'hold_bars': i,
                        })
                        position = None
                    elif position == 'SHORT' and price >= stop_price:
                        pnl = (entry_price / price - 1) * position_size_u * LEVERAGE
                        balance += pnl
                        trades.append({
                            'pnl': round(pnl, 2),
                            'pnl_pct': round(pnl / position_size_u * 100, 1) if position_size_u > 0 else 0,
                            'reason': 'ATR止损',
                            'hold_bars': i,
                        })
                        position = None
            
            # 期末强制平仓
            if position:
                last_price = signals[-1]['price']
                if position == 'LONG':
                    pnl = (last_price / entry_price - 1) * position_size_u * LEVERAGE
                else:
                    pnl = (entry_price / last_price - 1) * position_size_u * LEVERAGE
                balance += pnl
                trades.append({
                    'pnl': round(pnl, 2),
                    'pnl_pct': 0,
                    'reason': '强平(期末)',
                    'hold_bars': len(signals),
                })
            
            if not trades:
                continue
            
            # 统计
            pnl_arr = np.array([t['pnl'] for t in trades])
            wins = pnl_arr[pnl_arr > 0]
            losses = pnl_arr[pnl_arr < 0]
            total_pnl = balance - INITIAL_BALANCE
            
            # 最大回撤（逐笔模拟）
            cum_pnl = np.cumsum(pnl_arr)
            peak = np.maximum.accumulate(cum_pnl)
            drawdown = (peak - cum_pnl) / (INITIAL_BALANCE + peak) * 100
            max_dd = round(np.max(drawdown), 1) if len(drawdown) > 0 else 0
            
            all_results.append({
                'symbol': sym,
                'trades': len(trades),
                'wins': len(wins),
                'win_rate': round(len(wins)/len(trades)*100, 1) if trades else 0,
                'total_pnl': round(total_pnl, 2),
                'final_balance': round(balance, 2),
                'return_pct': round(total_pnl / INITIAL_BALANCE * 100, 1),
                'max_drawdown': max_dd,
                'avg_win': round(np.mean(wins), 2) if len(wins) > 0 else 0,
                'avg_loss': round(np.mean(losses), 2) if len(losses) > 0 else 0,
                'max_loss': round(min(pnl_arr), 2) if len(losses) > 0 else 0,
                'max_win': round(max(pnl_arr), 2) if len(wins) > 0 else 0,
            })
            
            emoji = "🟢" if total_pnl > 0 else "🔴"
            vol_m = df_coins[df_coins['symbol']==sym]['volume'].values[0] / 1e6 if len(df_coins[df_coins['symbol']==sym]) > 0 else 0
            print(f"  [{idx+1:2d}] {sym:20s} {emoji} ${balance:>6.2f} ({total_pnl:+.1f}U)  {len(trades)}笔 胜率{len(wins)/len(trades)*100:.0f}% 回撤{max_dd:.0f}%")
        
        except Exception as e:
            print(f"  [{idx+1:2d}] {sym:20s} ❌ {str(e)[:50]}")
        
        await asyncio.sleep(0.2)
    
    await ex.close()
    
    if not all_results:
        print("❌ 无有效结果")
        return
    
    # ===== 汇总报告 =====
    print(f"\n{'='*70}")
    print(f"📋 回测 v3 汇总 — 当前策略")
    print(f"   SuperTrend(10,3.0) + EMA50 + RSI14 + 成交量确认")
    print(f"   10x逐仓5% | ATR×1.5止损 | 追踪止损分档")
    print(f"{'='*70}")
    
    sorted_r = sorted(all_results, key=lambda x: x['total_pnl'], reverse=True)
    
    total_start = INITIAL_BALANCE * len(sorted_r)
    total_end = sum(r['final_balance'] for r in sorted_r)
    winners = sum(1 for r in sorted_r if r['total_pnl'] > 0)
    
    all_pnls = [r['total_pnl'] for r in sorted_r]
    all_win_rates = [r['win_rate'] for r in sorted_r]
    all_dds = [r['max_drawdown'] for r in sorted_r]
    
    print(f"\n💰 总体表现")
    print(f"  有效币种: {len(sorted_r)}")
    print(f"  盈利币种: {winners}/{len(sorted_r)} ({winners/len(sorted_r)*100:.0f}%)")
    print(f"  总投入: ${total_start:.0f} ({len(sorted_r)}个×${INITIAL_BALANCE:.0f})")
    print(f"  总余额: ${total_end:.2f}")
    print(f"  总利润: ${total_end-total_start:+.2f}")
    print(f"  平均收益率: {np.mean(all_pnls):+.1f}U/币 ({np.mean(all_pnls)/INITIAL_BALANCE*100:+.1f}%)")
    print(f"  平均胜率: {np.mean(all_win_rates):.1f}%")
    print(f"  平均最大回撤: {np.mean(all_dds):.1f}%")
    
    print(f"\n🏆 盈利TOP5")
    print(f"{'─'*70}")
    for i, r in enumerate(sorted_r[:5]):
        print(f"  {i+1}. {r['symbol']:20s} ${r['final_balance']:>6.2f} ({r['total_pnl']:+.1f}U)  "
              f"{r['trades']}笔 胜率{r['win_rate']:.0f}% 回撤{r['max_drawdown']:.0f}%")
    
    print(f"\n💀 亏损TOP5")
    print(f"{'─'*70}")
    for i, r in enumerate(sorted_r[-5:]):
        idx = len(sorted_r) - 5 + i + 1
        print(f"  {idx}. {r['symbol']:20s} ${r['final_balance']:>6.2f} ({r['total_pnl']:+.1f}U)  "
              f"{r['trades']}笔 胜率{r['win_rate']:.0f}% 回撤{r['max_drawdown']:.0f}%")
    
    # 等权组合模拟
    portfolio_pnl = sum(r['total_pnl'] for r in sorted_r)
    print(f"\n📊 等权组合（每个币投一份）")
    print(f"  总投资: {len(sorted_r)}×${INITIAL_BALANCE:.0f} = ${len(sorted_r)*INITIAL_BALANCE:.0f}")
    print(f"  总回报: ${portfolio_pnl:+.2f} ({portfolio_pnl/(len(sorted_r)*INITIAL_BALANCE)*100:+.1f}%)")
    
    # 取前N个
    for n in [5, 10, 15]:
        top_n = sorted_r[:n]
        top_pnl = sum(r['total_pnl'] for r in top_n)
        print(f"  前{n}名: ${top_pnl:+.2f} (投入${n*INITIAL_BALANCE:.0f}, {top_pnl/(n*INITIAL_BALANCE)*100:+.1f}%)")
    
    print(f"\n📈 策略质量分析")
    # 盈亏比
    all_pnls_arr = np.array(all_pnls)
    pos_pnls = all_pnls_arr[all_pnls_arr > 0]
    neg_pnls = all_pnls_arr[all_pnls_arr < 0]
    if len(pos_pnls) > 0 and len(neg_pnls) > 0:
        profit_factor = abs(np.mean(pos_pnls) / np.mean(neg_pnls))
        print(f"  盈利/亏损比: {profit_factor:.2f}")
    print(f"  胜率范围: {min(all_win_rates):.0f}% ~ {max(all_win_rates):.0f}%")
    print(f"  回撤范围: {min(all_dds):.0f}% ~ {max(all_dds):.0f}%")
    
    # 夏普比（简化：用币种间回报率）
    returns = np.array(all_pnls) / INITIAL_BALANCE
    sharpe = np.mean(returns) / np.std(returns) * np.sqrt(96) if np.std(returns) > 0 else 0
    print(f"  夏普比(简化): {sharpe:.2f}")


if __name__ == "__main__":
    asyncio.run(run_backtest())
