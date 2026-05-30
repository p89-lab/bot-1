#!/usr/bin/env python3
"""查看真实交易数据统计"""
import sqlite3, sys
sys.path.insert(0,'.')
c = sqlite3.connect('trading_data.db')
rows = c.execute("SELECT symbol, side, entry_price, exit_price, pnl, reason FROM trades WHERE status='closed' AND pnl IS NOT NULL ORDER BY entry_time DESC").fetchall()
print(f'已平仓交易: {len(rows)}笔')
pnls = [r[4] for r in rows if r[4] is not None]
if pnls:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    print(f'  总盈亏: ${sum(pnls):+.2f}')
    print(f'  胜: {len(wins)} | 负: {len(losses)}')
    print(f'  胜率: {len(wins)/len(pnls)*100 if pnls else 0:.1f}%')
    if wins: print(f'  平均盈利: ${sum(wins)/len(wins):+.2f}')
    if losses: print(f'  平均亏损: ${sum(losses)/len(losses):+.2f}')
    if wins: print(f'  最大盈利: ${max(wins):+.2f}')
    if losses: print(f'  最大亏损: ${min(losses):+.2f}')
    
    reasons = c.execute("SELECT reason, COUNT(*), ROUND(AVG(pnl),2), ROUND(SUM(pnl),2) FROM trades WHERE status='closed' AND pnl IS NOT NULL GROUP BY reason").fetchall()
    print()
    print('出场方式分布:')
    for r in reasons:
        print(f'  {r[0]:15s} {r[1]:3d}笔 平均{r[2]:+.2f}U 合计{r[3]:+.2f}U')
c.close()
